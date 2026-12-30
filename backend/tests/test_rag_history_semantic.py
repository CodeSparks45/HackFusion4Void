"""Semantic case memory: past cases are matched by meaning (any language), with safe fallbacks."""

from collections.abc import Sequence
from datetime import date
import hashlib
import math
from pathlib import Path

from alembic import command
import pytest
from sqlalchemy import create_engine, delete, inspect, select

from app.ai.embedding_service import EmbeddingError, EmbeddingService
from app.ai.rag_retrieval import retrieve_historical_cases
from app.models.grievance_history import MockGrievanceHistory
from app.models.user import User, UserRole
from app.services.embedding_backfill_service import backfill_history_embeddings
from tests.test_phase4_rag import (  # noqa: F401  (fixture re-export)
    _build_alembic_cfg,
    _seed_rag_users,
    rag_env,
)

DIMS = 768
CONCEPTS = {
    # concept index -> substrings (English, Hindi, Marathi) that express it
    0: ("water", "pipe", "leak", "पाणी", "पानी", "गळती", "रिसाव", "नळ", "पाइप"),
    1: ("pothole", "road", "खड्डा", "रस्ता", "सड़क", "गड्ढा"),
}


class ConceptEmbedding(EmbeddingService):
    """Offline stand-in for a multilingual embedding model: same idea in any language -> same direction."""

    provider_name = "fake"
    model_name = "fake-concepts"

    def __init__(self) -> None:
        self.calls = 0

    def _vec(self, text: str) -> list[float]:
        low = text.lower()
        v = [0.0] * DIMS
        for idx, words in CONCEPTS.items():
            v[idx] = float(sum(1 for w in words if w in low))
        digest = hashlib.sha256(low.encode("utf-8")).digest()
        for i in range(8, DIMS):
            v[i] = 0.02 * ((digest[i % 32] / 255.0) - 0.5)
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_texts(self, texts: Sequence[str], *, task_type="RETRIEVAL_DOCUMENT", title=None):
        self.calls += 1
        return [self._vec(t) for t in texts]

    def embed_query(self, query: str) -> list[float]:
        self.calls += 1
        return self._vec(query)


class DownEmbedding(ConceptEmbedding):
    def embed_query(self, query: str) -> list[float]:
        raise EmbeddingError("provider unavailable")


def _case(gid: str, text: str, *, category: str, dept: str, sensitive: bool = False) -> MockGrievanceHistory:
    return MockGrievanceHistory(
        grievance_id=gid,
        complaint_text=text,
        category_id="C003" if dept == "D002" else "C001",
        category=category,
        subcategory="General",
        department_id=dept,
        broad_location_taluka="Nanded",
        broad_location_locality="Ward 1",
        submission_date=date(2025, 1, 10),
        resolution_date=date(2025, 1, 12),
        status="RESOLVED",
        resolution_text="Fixed by the department.",
        citizen_feedback="Satisfied",
        priority="HIGH",
        sla_days=3,
        sensitive=sensitive,
        identity_hiding=sensitive,
        resolution_actor="HUMAN_OFFICER",
        ai_auto_closed=False,
        data_origin="SYNTHETIC_DEMO",
    )


@pytest.fixture()
def memory(rag_env):  # noqa: F811
    _client, sf = rag_env
    with sf() as db:
        db.execute(delete(MockGrievanceHistory))
        db.add_all(
            [
                _case("H-WATER", "A water pipe is leaking badly on the lane", category="Water Supply", dept="D002"),
                _case("H-ROAD", "A deep pothole on the main road", category="Roads", dept="D001"),
                _case("H-SENS", "Water pipe leak linked to a harassment complaint", category="Water Supply", dept="D002", sensitive=True),
            ]
        )
        db.commit()
    toks = _seed_rag_users(sf)  # noqa: F841
    return sf


def _user(db, email: str) -> User:
    return db.scalar(select(User).where(User.email == email))


ADMIN = "admin.rag@nanded.demo.invalid"
WATER_OFFICER = "officer.water.rag@nanded.demo.invalid"
MARATHI_LEAK = "नळाच्या पाइपला गळती लागली आहे आणि पाणी वाया जात आहे"


def test_backfill_skips_sensitive_cases_and_is_resumable(memory) -> None:
    svc = ConceptEmbedding()
    with memory() as db:
        processed, indexed, failed = backfill_history_embeddings(db, embedding_service=svc)
        assert (processed, indexed, failed) == (2, 2, 0)
        rows = {r.grievance_id: r for r in db.scalars(select(MockGrievanceHistory)).all()}
        assert rows["H-WATER"].embedding is not None and rows["H-WATER"].embedding_model == "fake-concepts"
        assert rows["H-SENS"].embedding is None  # sensitive text is never sent to a provider
        calls_before = svc.calls
        assert backfill_history_embeddings(db, embedding_service=svc) == (0, 0, 0)
        assert svc.calls == calls_before  # nothing left to do, no provider call


def test_marathi_complaint_finds_english_past_case_by_meaning(memory) -> None:
    svc = ConceptEmbedding()
    with memory() as db:
        backfill_history_embeddings(db, embedding_service=svc)
        admin = _user(db, ADMIN)
        keyword_only = retrieve_historical_cases(
            db, user=admin, query_text=MARATHI_LEAK, allow_semantic=False
        )
        assert keyword_only == []  # the old behaviour: no shared words, no match

        hits = retrieve_historical_cases(db, user=admin, query_text=MARATHI_LEAK, embedding_service=svc)
        assert [h.grievance_id for h in hits] == ["H-WATER"]
        assert hits[0].retrieval_source == "HISTORICAL_VECTOR"
        assert hits[0].score >= 0.6


def test_keyword_and_semantic_agreement_is_labelled_hybrid(memory) -> None:
    svc = ConceptEmbedding()
    with memory() as db:
        backfill_history_embeddings(db, embedding_service=svc)
        hits = retrieve_historical_cases(
            db, user=_user(db, ADMIN), query_text="water pipe leaking in the lane", embedding_service=svc
        )
        assert hits and hits[0].grievance_id in {"H-WATER", "H-SENS"}
        assert any(h.retrieval_source == "HISTORICAL_HYBRID_RRF" for h in hits)


def test_provider_failure_falls_back_to_keywords_without_error(memory) -> None:
    with memory() as db:
        backfill_history_embeddings(db, embedding_service=ConceptEmbedding())
        hits = retrieve_historical_cases(
            db,
            user=_user(db, ADMIN),
            query_text="water pipe leaking in the lane",
            embedding_service=DownEmbedding(),
        )
        assert hits and all(h.retrieval_source in {"HISTORICAL_LEXICAL", "HISTORICAL_FTS"} for h in hits)


def test_no_provider_call_when_nothing_is_embedded_or_semantic_disallowed(memory) -> None:
    svc = ConceptEmbedding()
    with memory() as db:
        admin = _user(db, ADMIN)
        retrieve_historical_cases(db, user=admin, query_text="water pipe leak", embedding_service=svc)
        assert svc.calls == 0  # no embeddings stored yet, so no network call
        backfill_history_embeddings(db, embedding_service=svc)
        calls = svc.calls
        retrieve_historical_cases(
            db, user=admin, query_text="water pipe leak", embedding_service=svc, allow_semantic=False
        )
        assert svc.calls == calls  # protected complaints are never sent to the provider


def test_officer_scope_and_sensitive_cases_hold_for_semantic_search(memory) -> None:
    svc = ConceptEmbedding()
    with memory() as db:
        backfill_history_embeddings(db, embedding_service=svc)
        # Force an embedding onto the sensitive row to prove scope filtering, not just skipping, protects it.
        sens = db.get(MockGrievanceHistory, "H-SENS")
        sens.embedding = svc.embed_query("water pipe leak harassment")
        db.commit()
        officer = _user(db, WATER_OFFICER)
        hits = retrieve_historical_cases(db, user=officer, query_text=MARATHI_LEAK, embedding_service=svc)
        assert [h.grievance_id for h in hits] == ["H-WATER"]
        citizen = User(user_id="c", email="c@x", role=UserRole.CITIZEN.value)
        assert retrieve_historical_cases(db, user=citizen, query_text=MARATHI_LEAK, embedding_service=svc) == []


def test_migration_adds_and_removes_embedding_columns(tmp_path: Path) -> None:
    url = f"sqlite:///{(tmp_path / 'm.db').as_posix()}"
    cfg = _build_alembic_cfg(url)
    command.upgrade(cfg, "head")
    cols = {c["name"] for c in inspect(create_engine(url)).get_columns("mock_grievance_history")}
    assert {"embedding", "embedding_provider", "embedding_model", "embedded_at"} <= cols
    command.downgrade(cfg, "0021_silent_citizen_followups")
    cols = {c["name"] for c in inspect(create_engine(url)).get_columns("mock_grievance_history")}
    assert not ({"embedding", "embedding_provider", "embedding_model", "embedded_at"} & cols)
    command.upgrade(cfg, "head")

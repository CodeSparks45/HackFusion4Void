"""Focused independent tests for citizen AI auto-triage Phase 1."""

from collections.abc import Generator
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest

from app.ai import (
    AIConfig,
    AIExecutionOutcome,
    AIInvalidStructuredOutputError,
    AIProviderName,
    AIResponse,
    AITimeoutError,
    LLMGateway,
    MockLLMProvider,
    MockStep,
    ModelMetadata,
    TokenUsage,
)
from app.api.deps import get_db
from app.config import settings
from app.core.rate_limit import reset_rate_limiters
from app.core.security import configure_argon2_concurrency, hash_password
from app.db.session import create_db_engine, create_session_factory
from app.ingestion.loader import ingest_datasets
from app.main import app
from app.models import User, UserRole
from app.services.auto_triage_service import AutoTriageModelOutput
from app.services.intake_service import get_llm_gateway
from app.services.policy_activation_service import activate_policy_version
from app.services.policy_import_service import import_policy_snapshot

BACKEND_DIR = Path(__file__).resolve().parents[1]
DATASET_DIR = BACKEND_DIR.parent / "data" / "synthetic"
TEST_JWT_SECRET = "test-only-auto-triage-phase1-secret-32b!"
OFFICIAL_ZIP_EXTRACTED = Path(
    r"C:\Users\DELL\.gemini\antigravity\brain\2a0374b9-e457-4eda-970f-0759ff3cd622\scratch\policy_updates_extracted"
)


class _StubGateway:
    def __init__(self, *, output=None, error=None):
        self._output = output
        self._error = error

    def execute_structured(self, request):
        if self._error is not None:
            raise self._error
        return AIResponse(
            outcome=AIExecutionOutcome.SUCCESS,
            output=self._output,
            model=ModelMetadata(
                provider=AIProviderName.MOCK,
                requested_model="gemini-3.5-flash-lite",
                resolved_model="gemini-3.5-flash-lite",
                approved_by_allowlist=True,
                temperature=0.0,
                max_output_tokens=256,
            ),
            usage=TokenUsage(),
            execution=request.execution,
            latency_ms=1,
        )


@pytest.fixture()
def auto_triage_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "auto_triage_p1.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(cfg, "0019_phase418_refresh_tokens")
    engine = create_db_engine(db_url)
    with create_session_factory(engine)() as db:
        ingest_datasets(db, DATASET_DIR)
        db.commit()
    engine.dispose()

    command.upgrade(cfg, "head")
    engine2 = create_db_engine(db_url)
    sf2 = create_session_factory(engine2)
    monkeypatch.setattr(settings, "jwt_secret_key", TEST_JWT_SECRET)
    monkeypatch.setattr(settings, "database_url", db_url)
    reset_rate_limiters()
    configure_argon2_concurrency(settings.argon2_max_concurrency)

    def _override_get_db() -> Generator:
        with sf2() as db:
            yield db

    app.dependency_overrides[get_db] = _override_get_db
    client = TestClient(app)
    try:
        yield client, sf2
    finally:
        client.close()
        app.dependency_overrides.clear()
        reset_rate_limiters()
        configure_argon2_concurrency(settings.argon2_max_concurrency)
        engine2.dispose()


def _login_citizen(client: TestClient, sf, email: str = "cit-at@test.local") -> dict[str, str]:
    with sf() as db:
        u = User(
            email=email,
            full_name="Citizen AT",
            password_hash=hash_password("StrongTestPassword!123"),
            role=UserRole.CITIZEN.value,
            is_active=True,
            token_version=1,
        )
        db.add(u)
        db.commit()
    r = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongTestPassword!123"},
    )
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_auto_triage_confident_autofill(auto_triage_env):
    client, sf = auto_triage_env
    hdr = _login_citizen(client, sf, "cit-1@test.local")
    app.dependency_overrides[get_llm_gateway] = lambda: _StubGateway(
        output=AutoTriageModelOutput(
            title="No water supply at residence",
            category_id="C004",
            priority="HIGH",
            confidence=0.91,
        )
    )
    r = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "Mere ghar mein paani nahi aa raha.", "preferred_language": "hi"},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["auto_filled"] is True
    assert data["needs_manual_input"] is False
    assert data["category_id"] == "C004"
    assert data["department_code"] == "D002"
    assert data["priority"] == "HIGH"
    assert data["confidence"] == 0.91


def test_auto_triage_protected_category_priority_floor(auto_triage_env):
    client, sf = auto_triage_env
    hdr = _login_citizen(client, sf, "cit-2@test.local")
    app.dependency_overrides[get_llm_gateway] = lambda: _StubGateway(
        output=AutoTriageModelOutput(
            title="Exposed electrical wire hazard",
            category_id="C010",
            priority="LOW",
            confidence=0.88,
        )
    )
    r = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "Open live electrical wire hanging on main street."},
    )
    assert r.status_code == 200
    assert r.json()["auto_filled"] is True
    assert r.json()["priority"] == "CRITICAL"


def test_auto_triage_low_confidence_fallback(auto_triage_env):
    client, sf = auto_triage_env
    hdr = _login_citizen(client, sf, "cit-3@test.local")
    app.dependency_overrides[get_llm_gateway] = lambda: _StubGateway(
        output=AutoTriageModelOutput(
            title="Unclear civic issue",
            category_id="C004",
            priority="MEDIUM",
            confidence=0.45,
        )
    )
    r = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "Something is broken near my lane."},
    )
    assert r.status_code == 200
    assert r.json()["auto_filled"] is False
    assert r.json()["needs_manual_input"] is True
    assert r.json()["fallback_reason"] == "low_confidence"


def test_auto_triage_invalid_category_rejected(auto_triage_env):
    client, sf = auto_triage_env
    hdr = _login_citizen(client, sf, "cit-4@test.local")
    app.dependency_overrides[get_llm_gateway] = lambda: _StubGateway(
        output=AutoTriageModelOutput(
            title="Fake category test",
            category_id="C999_FAKE",
            priority="HIGH",
            confidence=0.95,
        )
    )
    r = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "My street has an unusual issue."},
    )
    assert r.status_code == 200
    assert r.json()["auto_filled"] is False
    assert r.json()["needs_manual_input"] is True
    assert r.json()["fallback_reason"] == "invalid_category_from_ai"


def test_auto_triage_provider_timeout_and_exception_fallback(auto_triage_env):
    client, sf = auto_triage_env
    hdr = _login_citizen(client, sf, "cit-5@test.local")

    app.dependency_overrides[get_llm_gateway] = lambda: _StubGateway(
        error=AITimeoutError("Gemini request timed out", provider="gemini")
    )
    r_timeout = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "Mere ghar mein paani nahi aa raha."},
    )
    assert r_timeout.status_code == 200
    # AI is down, but the built-in rules still understand the Hinglish water complaint.
    assert r_timeout.json()["auto_filled"] is True
    assert r_timeout.json()["source"] == "RULES"
    assert r_timeout.json()["category_id"] == "C004"
    assert r_timeout.json()["department_code"]
    assert r_timeout.json()["needs_manual_input"] is False
    assert r_timeout.json()["fallback_reason"] == "ai_provider_unavailable"

    app.dependency_overrides[get_llm_gateway] = lambda: _StubGateway(
        error=RuntimeError("Unexpected provider exception")
    )
    r_exc = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "Mere ghar mein paani nahi aa raha."},
    )
    assert r_exc.status_code == 200
    assert r_exc.json()["auto_filled"] is True
    assert r_exc.json()["source"] == "RULES"
    assert r_exc.json()["fallback_reason"] == "ai_provider_unavailable"

    # Text the rules cannot place is the only case that asks the citizen to write it manually.
    r_vague = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "Something is wrong with my situation and nobody helps."},
    )
    assert r_vague.status_code == 200
    assert r_vague.json()["auto_filled"] is False
    assert r_vague.json()["needs_manual_input"] is True
    assert r_vague.json()["fallback_reason"] == "ai_provider_unavailable"


def test_auto_triage_invalid_structured_output_fallback(auto_triage_env):
    client, sf = auto_triage_env
    hdr = _login_citizen(client, sf, "cit-6@test.local")

    app.dependency_overrides[get_llm_gateway] = lambda: _StubGateway(
        error=AIInvalidStructuredOutputError("Malformed JSON from model", provider="gemini")
    )
    r1 = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "Mere ghar mein paani nahi aa raha."},
    )
    assert r1.status_code == 200
    assert r1.json()["auto_filled"] is True
    assert r1.json()["source"] == "RULES"

    app.dependency_overrides[get_llm_gateway] = lambda: _StubGateway(output={"wrong": "shape"})
    r2 = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "Mere ghar mein paani nahi aa raha."},
    )
    assert r2.status_code == 200
    assert r2.json()["auto_filled"] is True
    assert r2.json()["source"] == "RULES"
    assert r2.json()["fallback_reason"] == "invalid_ai_output"


def test_auto_triage_edit_manual_submission_idempotency_and_ext1_validation(auto_triage_env):
    if not OFFICIAL_ZIP_EXTRACTED.exists():
        pytest.skip("Extracted official policy ZIP directory not present.")

    client, sf = auto_triage_env
    with sf() as db:
        admin = User(
            email="admin-at@test.local",
            full_name="Admin AT",
            password_hash=hash_password("StrongTestPassword!123"),
            role=UserRole.ADMIN.value,
            is_active=True,
            token_version=1,
        )
        db.add(admin)
        db.commit()
        admin_id = admin.user_id

        v2 = {
            "department_directory": (OFFICIAL_ZIP_EXTRACTED / "V2" / "department_directory.csv").read_bytes(),
            "fields": (OFFICIAL_ZIP_EXTRACTED / "V2" / "fields.csv").read_bytes(),
            "grievance_category_master": (OFFICIAL_ZIP_EXTRACTED / "V2" / "grievance_category_master.csv").read_bytes(),
            "local_rules": (OFFICIAL_ZIP_EXTRACTED / "V2" / "local_rules.csv").read_bytes(),
        }
        import_policy_snapshot(
            db,
            version_code="V2",
            department_directory_bytes=v2["department_directory"],
            fields_bytes=v2["fields"],
            category_master_bytes=v2["grievance_category_master"],
            local_rules_bytes=v2["local_rules"],
            import_request_id="at-imp-v2",
        )
        activate_policy_version(db, version_code="V2", admin_user_id=admin_id)

    hdr = _login_citizen(client, sf, "cit-7@test.local")

    # AI auto-triage suggests C001 under V2
    app.dependency_overrides[get_llm_gateway] = lambda: _StubGateway(
        output=AutoTriageModelOutput(
            title="Road pothole near market",
            category_id="C001",
            priority="HIGH",
            confidence=0.90,
        )
    )
    triage = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "Main market road has a deep pothole."},
    )
    assert triage.status_code == 200
    assert triage.json()["auto_filled"] is True

    # Extension 1 active-policy validation still enforces V2 required_fields even with AI auto-fill
    r_missing_ext1 = client.post(
        "/api/v1/grievances",
        headers={**hdr, "Idempotency-Key": "at-ext1-missing"},
        json={
            "category_id": triage.json()["category_id"],
            "title": "Edited title: Deep pothole at market",
            "complaint_text": "Main market road has a deep pothole.",
            "input_language": "en",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Market Road",
            "confirm_submission": True,
        },
    )
    assert r_missing_ext1.status_code == 422

    # Valid submission with edited title + Extension 1 answers -> 201, replay -> 200 (no duplicate)
    payload = {
        "category_id": triage.json()["category_id"],
        "title": "Edited title: Deep pothole at market",
        "complaint_text": "Main market road has a deep pothole.",
        "input_language": "en",
        "broad_location_taluka": "Nanded",
        "broad_location_locality": "Market Road",
        "confirm_submission": True,
        "answers_json": {"landmark": "Old Bus Stand"},
    }
    r_sub_1 = client.post(
        "/api/v1/grievances",
        headers={**hdr, "Idempotency-Key": "at-sub-1"},
        json=payload,
    )
    assert r_sub_1.status_code == 201, r_sub_1.text
    gid = r_sub_1.json()["grievance_id"]
    assert r_sub_1.json()["title"] == "Edited title: Deep pothole at market"

    r_sub_2 = client.post(
        "/api/v1/grievances",
        headers={**hdr, "Idempotency-Key": "at-sub-1"},
        json=payload,
    )
    assert r_sub_2.status_code == 200
    assert r_sub_2.headers.get("X-Idempotent-Replay") == "true"
    assert r_sub_2.json()["grievance_id"] == gid



def test_auto_triage_returns_ai_written_description(auto_triage_env):
    client, sf = auto_triage_env
    hdr = _login_citizen(client, sf, "cit-desc@test.local")
    app.dependency_overrides[get_llm_gateway] = lambda: _StubGateway(
        output=AutoTriageModelOutput(
            title="No water supply at home",
            category_id="C004",
            priority="MEDIUM",
            confidence=0.9,
            summary="The citizen reports that there is no water supply at their home.",
        )
    )
    r = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "Mere ghar mein paani nahi aa raha."},
    )
    assert r.status_code == 200
    assert r.json()["auto_filled"] is True
    assert r.json()["description"] == "The citizen reports that there is no water supply at their home."


def test_auto_triage_uses_real_llm_gateway_ai_response_output_contract(auto_triage_env):
    client, sf = auto_triage_env
    hdr = _login_citizen(client, sf, "cit-real-gw@test.local")

    real_gw = LLMGateway(
        config=AIConfig(
            provider=AIProviderName.MOCK,
            default_model="gemini-3.5-flash-lite",
            approved_models=("gemini-3.5-flash-lite",),
            max_retries=0,
        ),
        provider=MockLLMProvider(
            scripted_steps=[
                MockStep(
                    payload=AutoTriageModelOutput(
                        category_id="C001",
                        title="Pothole near main market",
                        priority="HIGH",
                        confidence=0.91,
                    )
                )
            ]
        ),
    )
    app.dependency_overrides[get_llm_gateway] = lambda: real_gw

    r = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={"complaint_text": "There is a dangerous pothole near the main market road."},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["auto_filled"] is True
    assert body["category_id"] == "C001"
    assert body["title"] == "Pothole near main market"
    assert body["needs_manual_input"] is False

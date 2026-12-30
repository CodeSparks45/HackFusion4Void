"""Tests for Extension 01 Direct Rule Editor API (RBAC, validation, live enforcement, history)."""

from collections.abc import Generator
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.api.deps import get_db
from app.config import settings
from app.core.rate_limit import reset_rate_limiters
from app.core.security import configure_argon2_concurrency, hash_password
from app.db.session import create_db_engine, create_session_factory
from app.ingestion.loader import ingest_datasets
from app.main import app
from app.models import User, UserRole
from app.models.policy_version import PolicyCategory, PolicyVersion

BACKEND_DIR = Path(__file__).resolve().parents[1]
DATASET_DIR = BACKEND_DIR.parent / "data" / "synthetic"
TEST_JWT_SECRET = "test-only-direct-rule-editor-secret-32b!"


@pytest.fixture()
def rule_editor_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "rule_editor.db"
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


def _create_and_login(
    client: TestClient,
    sf,
    *,
    email: str,
    role: UserRole,
    department_id: str | None = None,
) -> dict[str, str]:
    with sf() as db:
        db.add(
            User(
                email=email,
                full_name=email,
                password_hash=hash_password("StrongTestPassword!123"),
                role=role.value,
                department_id=department_id,
                is_active=True,
                token_version=1,
            )
        )
        db.commit()
    r = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "StrongTestPassword!123"},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_direct_rule_editor_rbac_denies_citizen_and_officer(rule_editor_env):
    client, sf = rule_editor_env
    cit_hdr = _create_and_login(client, sf, email="cit@rule.test", role=UserRole.CITIZEN)
    off_hdr = _create_and_login(
        client, sf, email="off@rule.test", role=UserRole.OFFICER, department_id="D001"
    )

    assert client.get("/api/v1/admin/policies/rules", headers=cit_hdr).status_code == 403
    assert client.get("/api/v1/admin/policies/rules", headers=off_hdr).status_code == 403
    body = {
        "sla_days": 2,
        "required_fields": [],
        "evidence_mode": "officer_note",
        "require_human_review": True,
        "auto_resolution_allowed": False,
        "escalation_hours": "12|6",
        "local_overrides": [],
    }
    assert client.patch("/api/v1/admin/policies/rules/C001", headers=cit_hdr, json=body).status_code == 403
    assert client.patch("/api/v1/admin/policies/rules/C001", headers=off_hdr, json=body).status_code == 403


def test_direct_rule_editor_edit_persists_live_and_preserves_history(rule_editor_env):
    client, sf = rule_editor_env
    adm_hdr = _create_and_login(client, sf, email="adm@rule.test", role=UserRole.ADMIN)
    cit_hdr = _create_and_login(client, sf, email="cit2@rule.test", role=UserRole.CITIZEN)

    r_get = client.get("/api/v1/admin/policies/rules", headers=adm_hdr)
    assert r_get.status_code == 200, r_get.text
    snap = r_get.json()
    assert len(snap["categories"]) == 30
    assert "Nanded" in snap["supported_talukas"]

    # Edit #1 (internally V2): tighten C001 SLA 5 -> 3, require review, add Nanded override (SLA 1)
    r_upd1 = client.patch(
        "/api/v1/admin/policies/rules/C001",
        headers=adm_hdr,
        json={
            "sla_days": 3,
            "required_fields": [],
            "evidence_mode": "before_after",
            "require_human_review": True,
            "auto_resolution_allowed": False,
            "escalation_hours": "16|8",
            "local_overrides": [
                {
                    "taluka": "Nanded",
                    "department_id": "D001",
                    "sla_days": 1,
                    "require_review": True,
                }
            ],
        },
    )
    assert r_upd1.status_code == 200, r_upd1.text
    u1 = r_upd1.json()["category"]
    assert u1["sla_days"] == 3
    assert u1["evidence_mode"] == "before_after"
    assert u1["escalation_hours"] == "16|8"
    assert len(u1["local_overrides"]) == 1
    assert u1["local_overrides"][0]["sla_days"] == 1

    # Edit #2 (internally V3) & Edit #3 (internally V4) both pass strict validator seamlessly
    r_upd2 = client.patch(
        "/api/v1/admin/policies/rules/C001",
        headers=adm_hdr,
        json={
            "sla_days": 2,
            "required_fields": [],
            "evidence_mode": "before_after",
            "require_human_review": True,
            "auto_resolution_allowed": False,
            "escalation_hours": "12|6",
            "local_overrides": u1["local_overrides"],
        },
    )
    assert r_upd2.status_code == 200, r_upd2.text

    r_upd3 = client.patch(
        "/api/v1/admin/policies/rules/C004",
        headers=adm_hdr,
        json={
            "sla_days": 2,
            "required_fields": [],
            "evidence_mode": "officer_note",
            "require_human_review": True,
            "auto_resolution_allowed": False,
            "escalation_hours": "18|9",
            "local_overrides": [],
        },
    )
    assert r_upd3.status_code == 200, r_upd3.text

    # Verify V1 record was preserved as SUPERSEDED (not deleted) and V4 is ACTIVE
    with sf() as db:
        versions = {
            v.version_code: v.status
            for v in db.scalars(select(PolicyVersion)).all()
        }
        assert versions["V1"] == "SUPERSEDED"
        assert versions["V4"] == "ACTIVE"

    # New citizen grievance in Nanded for C001 immediately uses the live override (sla_days=1)
    r_g_nanded = client.post(
        "/api/v1/grievances",
        headers={**cit_hdr, "Idempotency-Key": "re-g-nanded"},
        json={
            "category_id": "C001",
            "title": "Deep pothole near station road",
            "complaint_text": "There is a deep pothole near station road in Nanded.",
            "input_language": "en",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Station Road",
            "confirm_submission": True,
        },
    )
    assert r_g_nanded.status_code == 201, r_g_nanded.text
    assert r_g_nanded.json()["policy_sla_days"] == 1

    # New citizen grievance in another taluka for C001 uses updated default (sla_days=2)
    r_g_other = client.post(
        "/api/v1/grievances",
        headers={**cit_hdr, "Idempotency-Key": "re-g-other"},
        json={
            "category_id": "C001",
            "title": "Damaged road near market",
            "complaint_text": "There is a damaged road near market in Bhokar.",
            "input_language": "en",
            "broad_location_taluka": "Bhokar",
            "broad_location_locality": "Main Market",
            "confirm_submission": True,
        },
    )
    assert r_g_other.status_code == 201, r_g_other.text
    assert r_g_other.json()["policy_sla_days"] == 2


def test_direct_rule_editor_rejects_unsafe_protected_category_autoclose(rule_editor_env):
    client, sf = rule_editor_env
    adm_hdr = _create_and_login(client, sf, email="adm-safe@rule.test", role=UserRole.ADMIN)

    with sf() as db:
        prot = db.scalar(
            select(PolicyCategory).where(
                (PolicyCategory.sensitive == True) | (PolicyCategory.identity_hiding == True)  # noqa: E712
            )
        )
        assert prot is not None
        prot_id = prot.category_id

    r_bad = client.patch(
        f"/api/v1/admin/policies/rules/{prot_id}",
        headers=adm_hdr,
        json={
            "sla_days": 2,
            "required_fields": [],
            "evidence_mode": "officer_note",
            "require_human_review": False,
            "auto_resolution_allowed": True,
            "escalation_hours": "12|6",
            "local_overrides": [],
        },
    )
    assert r_bad.status_code == 422, r_bad.text
    errs = r_bad.json()["detail"]["errors"]
    assert any(e["error_code"] == "UNSAFE_PROTECTED_CLOSURE" for e in errs)

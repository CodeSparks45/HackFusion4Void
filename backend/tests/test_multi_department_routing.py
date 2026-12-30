"""Focused tests for end-to-end multi-department grievance routing (Phases A-D)."""

from collections.abc import Generator
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select

from app.ai import (
    AIConfig,
    AIExecutionOutcome,
    AIProviderName,
    AIResponse,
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
from app.models import CrossDepartmentTask, Grievance, User, UserRole
from app.services import autonomous_routing_service
from app.services.auto_triage_service import (
    AutoTriageModelOutput,
    AutoTriageSecondaryModelOutput,
)
from app.services.intake_service import get_llm_gateway

BACKEND_DIR = Path(__file__).resolve().parents[1]
DATASET_DIR = BACKEND_DIR.parent / "data" / "synthetic"
TEST_JWT_SECRET = "test-only-multi-dept-routing-secret-32b!"


@pytest.fixture()
def multi_dept_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "multi_dept.db"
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
    monkeypatch.setattr(settings, "ai_provider", "mock")
    monkeypatch.setattr(settings, "auto_assignment_on_submit", True)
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


def _create_user_and_login(
    client: TestClient,
    sf,
    *,
    email: str,
    role: str = UserRole.CITIZEN.value,
    department_id: str | None = None,
) -> dict[str, str]:
    with sf() as db:
        db.add(
            User(
                email=email,
                full_name=email.split("@")[0],
                password_hash=hash_password("StrongTestPassword!123"),
                role=role,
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
    client.cookies.clear()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_auto_triage_three_issue_reference_complaint_and_dedup(multi_dept_env):
    client, sf = multi_dept_env
    hdr = _create_user_and_login(client, sf, email="cit-md1@test.local")

    gw = LLMGateway(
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
                        title="Broken water pipeline",
                        category_id="C003",
                        priority="HIGH",
                        confidence=0.95,
                        additional_issues=[
                            AutoTriageSecondaryModelOutput(
                                title="Road damaged due to water leak",
                                category_id="C001",
                                priority="MEDIUM",
                                confidence=0.88,
                            ),
                            AutoTriageSecondaryModelOutput(
                                title="Nearby streetlight not working",
                                category_id="C009",
                                priority="MEDIUM",
                                confidence=0.61,  # low confidence -> needs_review=True, preserved!
                            ),
                            # Same-department distinct issue (D002, C004) must be preserved
                            AutoTriageSecondaryModelOutput(
                                title="Contaminated drinking water pressure drop",
                                category_id="C004",
                                priority="HIGH",
                                confidence=0.82,
                            ),
                            # Exact duplicate of Road damaged -> deduplicated
                            AutoTriageSecondaryModelOutput(
                                title="Road damaged due to water leak",
                                category_id="C001",
                                priority="MEDIUM",
                                confidence=0.88,
                            ),
                            # Invented category ID -> dropped safely
                            AutoTriageSecondaryModelOutput(
                                title="Fake category issue",
                                category_id="C999_FAKE",
                                priority="LOW",
                                confidence=0.99,
                            ),
                        ],
                    )
                )
            ]
        ),
    )
    app.dependency_overrides[get_llm_gateway] = lambda: gw

    r = client.post(
        "/api/v1/intake/auto-triage",
        headers=hdr,
        json={
            "complaint_text": (
                "Our area has a broken water pipeline. The road is damaged because of it, "
                "and the nearby streetlight is also not working."
            )
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["auto_filled"] is True
    assert body["category_id"] == "C003"
    assert body["department_code"] == "D002"
    add = body["additional_issues"]
    assert len(add) == 3
    assert add[0]["category_id"] == "C001"
    assert add[0]["department_code"] == "D001"
    assert add[0]["needs_review"] is False
    assert add[1]["category_id"] == "C009"
    assert add[1]["department_code"] == "D005"
    assert add[1]["needs_review"] is True
    assert add[2]["category_id"] == "C004"
    assert add[2]["department_code"] == "D002"


def test_multi_department_submission_idempotency_authz_and_rollback(
    multi_dept_env, monkeypatch: pytest.MonkeyPatch
):
    client, sf = multi_dept_env
    cit_hdr = _create_user_and_login(client, sf, email="cit-md2@test.local")
    _create_user_and_login(
        client, sf, email="off-d002@test.local", role=UserRole.OFFICER.value, department_id="D002"
    )
    off_d001_hdr = _create_user_and_login(
        client, sf, email="off-d001@test.local", role=UserRole.OFFICER.value, department_id="D001"
    )
    off_d005_hdr = _create_user_and_login(
        client, sf, email="off-d005@test.local", role=UserRole.OFFICER.value, department_id="D005"
    )

    payload = {
        "category_id": "C003",
        "title": "Broken water pipeline",
        "complaint_text": (
            "Our area has a broken water pipeline. The road is damaged because of it, "
            "and the nearby streetlight is also not working."
        ),
        "input_language": "en",
        "broad_location_taluka": "Nanded",
        "broad_location_locality": "Shivajinagar",
        "confirm_submission": True,
        "additional_issues": [
            {"category_id": "C001", "title": "Road damaged by water leak"},
            {"category_id": "C009", "title": "Nearby streetlight not working"},
        ],
    }

    # 1. Invalid secondary category rejected with 422 and zero grievances created
    bad_payload = {
        **payload,
        "additional_issues": [{"category_id": "C999_NOPE", "title": "Invalid secondary issue"}],
    }
    r_bad = client.post(
        "/api/v1/grievances",
        headers={**cit_hdr, "Idempotency-Key": "md-bad-1"},
        json=bad_payload,
    )
    assert r_bad.status_code == 422

    # 2. Valid 3-issue submission -> 1 parent grievance + 2 CrossDepartmentTasks (D001 & D005)
    r_ok = client.post(
        "/api/v1/grievances",
        headers={**cit_hdr, "Idempotency-Key": "md-ok-1"},
        json=payload,
    )
    assert r_ok.status_code == 201, r_ok.text
    g_body = r_ok.json()
    gid = g_body["grievance_id"]
    assert g_body["department_id"] == "D002"
    assert len(g_body["linked_tasks"]) == 2
    depts = {t["department_id"] for t in g_body["linked_tasks"]}
    assert depts == {"D001", "D005"}
    for t in g_body["linked_tasks"]:
        assert "assigned_officer_user_id" not in t
        assert "email" not in t

    # 3. Idempotent replay -> 200 and zero duplicate tasks
    r_rep = client.post(
        "/api/v1/grievances",
        headers={**cit_hdr, "Idempotency-Key": "md-ok-1"},
        json=payload,
    )
    assert r_rep.status_code == 200
    assert r_rep.headers.get("X-Idempotent-Replay") == "true"
    assert len(r_rep.json()["linked_tasks"]) == 2

    # 4. Conflicting retry with different additional_issues -> 409 Conflict
    r_conflict = client.post(
        "/api/v1/grievances",
        headers={**cit_hdr, "Idempotency-Key": "md-ok-1"},
        json={**payload, "additional_issues": [{"category_id": "C001", "title": "Only road damage"}]},
    )
    assert r_conflict.status_code == 409

    # 5. Officer authorization: D001 officer can update D001 task, D005 officer gets 403 on D001 task
    d001_task = next(t for t in g_body["linked_tasks"] if t["department_id"] == "D001")
    r_forbid = client.patch(
        f"/api/v1/routing/cross-department-tasks/{d001_task['subtask_id']}",
        headers=off_d005_hdr,
        json={"status": "ACKNOWLEDGED"},
    )
    assert r_forbid.status_code == 403
    r_allow = client.patch(
        f"/api/v1/routing/cross-department-tasks/{d001_task['subtask_id']}",
        headers=off_d001_hdr,
        json={"status": "ACKNOWLEDGED"},
    )
    assert r_allow.status_code == 200
    assert r_allow.json()["status"] == "ACKNOWLEDGED"

    # Citizen detail shows updated sub-task status independently of parent
    r_cit_get = client.get(f"/api/v1/grievances/{gid}", headers=cit_hdr)
    assert r_cit_get.status_code == 200
    statuses = {t["department_id"]: t["status"] for t in r_cit_get.json()["linked_tasks"]}
    assert statuses == {"D001": "ACKNOWLEDGED", "D005": "OPEN"}

    # 6. Transaction safety: failure during task creation rolls back parent grievance
    def _boom_tasks(*args, **kwargs):
        raise RuntimeError("simulated task failure")

    monkeypatch.setattr(
        autonomous_routing_service,
        "create_secondary_cross_department_tasks",
        _boom_tasks,
    )
    with sf() as db:
        before_count = db.scalar(select(func.count(Grievance.grievance_id)))
    with pytest.raises(RuntimeError, match="simulated task failure"):
        client.post(
            "/api/v1/grievances",
            headers={**cit_hdr, "Idempotency-Key": "md-boom-1"},
            json=payload,
        )
    with sf() as db:
        after_count = db.scalar(select(func.count(Grievance.grievance_id)))
    assert after_count == before_count


def test_legacy_single_issue_fallback_detects_road_and_streetlight(multi_dept_env):
    client, sf = multi_dept_env
    cit_hdr = _create_user_and_login(client, sf, email="cit-md3@test.local")

    r = client.post(
        "/api/v1/grievances",
        headers={**cit_hdr, "Idempotency-Key": "md-legacy-1"},
        json={
            "category_id": "C003",
            "title": "Pipeline leak with road and streetlight issues",
            "complaint_text": (
                "Broken water pipeline is flooding the road with potholes and the streetlight is dark."
            ),
            "input_language": "en",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Market",
            "confirm_submission": True,
        },
    )
    assert r.status_code == 201, r.text
    linked_depts = {t["department_id"] for t in r.json()["linked_tasks"]}
    assert "D001" in linked_depts
    assert "D005" in linked_depts

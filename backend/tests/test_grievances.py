"""Phase 3 Increment 3 tests for grievances, policy snapshot, idempotency, and DB immutability."""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.api.deps import get_db
from app.config import ROOT_DIR, settings
from app.core.rate_limit import reset_rate_limiters
from app.core.security import configure_argon2_concurrency
from app.db.session import create_db_engine, create_session_factory
from app.db.types import utc_now
from app.ingestion.loader import ingest_datasets
from app.main import app
from app.models import (
    DepartmentDirectory,
    Grievance,
    GrievanceCategoryMaster,
    GrievanceLanguage,
    GrievanceStatus,
    User,
)
from app.schemas.grievance import GrievanceCreateRequest
from app.services.auth_service import bootstrap_admin_user
import app.services.grievance_service as grievance_service_mod
from app.services.grievance_service import submit_grievance

BACKEND_DIR = Path(__file__).resolve().parents[1]
SYNTHETIC_DATA_DIR = ROOT_DIR / "data" / "synthetic"
TEST_JWT_SECRET = "test-only-phase3-increment3-jwt-secret-key-32bytes!"

CITIZEN_GRIEVANCE_KEYS = {
    "grievance_id",
    "category_id",
    "department_id",
    "policy_category",
    "policy_subcategory",
    "policy_department_name",
    "policy_sla_days",
    "policy_requires_human_review",
    "title",
    "complaint_text",
    "input_language",
    "broad_location_taluka",
    "broad_location_locality",
    "status",
    "priority",
    "sla_due_at",
    "created_at",
    "updated_at",
    "reopened_count",
    "resolution_summary",
    "resolved_at",
    "closed_at",
}


def _make_alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register_and_login_citizen(
    client: TestClient,
    *,
    email: str,
    full_name: str,
) -> tuple[str, str]:
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "full_name": full_name,
            "password": "CitizenPassword!123",
        },
    )
    assert reg.status_code == 201
    from app.services.email_otp_service import get_last_mock_otp_for_test

    otp = get_last_mock_otp_for_test(email)
    if otp is not None:
        vr = client.post("/api/v1/auth/verify-email", json={"email": email, "otp": otp})
        assert vr.status_code == 200, vr.text
    login = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "CitizenPassword!123"},
    )
    assert login.status_code == 200
    client.cookies.clear()
    return reg.json()["user_id"], login.json()["access_token"]


def _valid_payload(
    *,
    category_id: str = "C001",
    title: str = "Deep pothole near main bus stand",
    complaint_text: str = "Large pothole has formed near the main bus stand causing traffic hazards.",
    input_language: str = "en",
    taluka: str = "Nanded",
    locality: str = "Vazirabad",
    confirm_submission: object = True,
) -> dict:
    return {
        "category_id": category_id,
        "title": title,
        "complaint_text": complaint_text,
        "input_language": input_language,
        "broad_location_taluka": taluka,
        "broad_location_locality": locality,
        "confirm_submission": confirm_submission,
    }


@pytest.fixture()
def grievance_test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provision an isolated migrated SQLite DB with synthetic master datasets and users."""
    db_file = tmp_path / "increment3_grievances.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    command.upgrade(_make_alembic_config(db_url), "head")

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    with session_factory() as db:
        ingest_datasets(db, SYNTHETIC_DATA_DIR)
        db.commit()

    monkeypatch.setattr(settings, "jwt_secret_key", TEST_JWT_SECRET)
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "auto_assignment_on_submit", False)
    reset_rate_limiters()
    configure_argon2_concurrency(settings.argon2_max_concurrency)

    def _override_get_db() -> Generator:
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override_get_db
    client = TestClient(app)
    try:
        with session_factory() as db:
            bootstrap_admin_user(
                db,
                email="admin.inc3@example.invalid",
                full_name="Increment Three Admin",
                password="StrongAdminPassword!123",
            )

        admin_login = client.post(
            "/api/v1/auth/login",
            json={
                "email": "admin.inc3@example.invalid",
                "password": "StrongAdminPassword!123",
            },
        )
        assert admin_login.status_code == 200
        admin_token = admin_login.json()["access_token"]

        officer_create = client.post(
            "/api/v1/admin/users",
            headers=_auth_header(admin_token),
            json={
                "email": "officer.inc3@example.invalid",
                "full_name": "Increment Three Officer",
                "password": "OfficerPassword!123",
                "role": "OFFICER",
                "department_id": "D001",
                "can_handle_sensitive": True,
            },
        )
        assert officer_create.status_code == 201
        officer_login = client.post(
            "/api/v1/auth/login",
            json={
                "email": "officer.inc3@example.invalid",
                "password": "OfficerPassword!123",
            },
        )
        assert officer_login.status_code == 200
        client.cookies.clear()
        officer_token = officer_login.json()["access_token"]

        citizen1_id, citizen1_token = _register_and_login_citizen(
            client,
            email="citizen1.inc3@example.invalid",
            full_name="Citizen One",
        )
        citizen2_id, citizen2_token = _register_and_login_citizen(
            client,
            email="citizen2.inc3@example.invalid",
            full_name="Citizen Two",
        )

        yield {
            "client": client,
            "session_factory": session_factory,
            "db_url": db_url,
            "admin_token": admin_token,
            "officer_token": officer_token,
            "citizen1_id": citizen1_id,
            "citizen1_token": citizen1_token,
            "citizen2_id": citizen2_id,
            "citizen2_token": citizen2_token,
        }
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()
        configure_argon2_concurrency(settings.argon2_max_concurrency)
        engine.dispose()


def test_migration_0003_and_postgresql_offline_trigger_ddl(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db_file = tmp_path / "inc3_migration.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = _make_alembic_config(db_url)

    command.upgrade(cfg, "0003_phase3_grievances")

    engine = create_db_engine(db_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert "grievances" in tables
        # Verify no Increment 4/5 tables exist yet
        assert "grievance_assignments" not in tables
        assert "grievance_status_history" not in tables
        assert "audit_logs" not in tables
    finally:
        engine.dispose()

    command.downgrade(cfg, "0002_phase3_users_auth")
    engine = create_db_engine(db_url)
    try:
        tables_after = set(inspect(engine).get_table_names())
        assert "grievances" not in tables_after
        assert "users" in tables_after
    finally:
        engine.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg)

    # Verify PostgreSQL offline DDL emits immutability trigger functions & triggers
    capsys.readouterr()
    pg_cfg = _make_alembic_config("postgresql+psycopg://user:pass@localhost:5432/postgres")
    command.upgrade(pg_cfg, "head", sql=True)
    pg_sql = capsys.readouterr().out
    assert "prevent_grievance_immutable_update" in pg_sql
    assert "trg_grievances_immutable_update" in pg_sql
    assert "prevent_grievance_delete" in pg_sql
    assert "trg_grievances_prevent_delete" in pg_sql


def _build_valid_grievance_row(
    *,
    citizen_user_id: str,
    idempotency_key: str,
    **overrides,
) -> Grievance:
    now = utc_now()
    defaults = {
        "grievance_id": str(uuid.uuid4()),
        "citizen_user_id": citizen_user_id,
        "title": "Constraint test grievance",
        "complaint_text": "Detailed complaint text for DB constraint validation.",
        "input_language": "en",
        "broad_location_taluka": "Nanded",
        "broad_location_locality": "Vazirabad",
        "citizen_confirmed": True,
        "category_id": "C001",
        "department_id": "D001",
        "policy_category": "Roads and Infrastructure",
        "policy_subcategory": "Potholes / damaged roads",
        "policy_department_id": "D001",
        "policy_department_name": "Public Works Department",
        "policy_sla_days": 5,
        "policy_sensitive": False,
        "policy_identity_hiding": False,
        "policy_default_priority": "HIGH",
        "policy_auto_resolution_allowed": True,
        "policy_requires_human_review": False,
        "policy_auto_close_allowed": True,
        "policy_routing_mode": "STANDARD_ELIGIBLE",
        "policy_note": "Standard test policy",
        "status": GrievanceStatus.SUBMITTED.value,
        "priority": "HIGH",
        "resolution_actor": None,
        "ai_auto_closed": False,
        "resolution_summary": None,
        "reopened_count": 0,
        "created_at": now,
        "sla_due_at": now + timedelta(days=5),
        "updated_at": now,
        "resolved_at": None,
        "closed_at": None,
        "idempotency_key": idempotency_key,
        "idempotency_request_hash": "a" * 64,
    }
    defaults.update(overrides)
    return Grievance(**defaults)


def test_database_check_constraints_and_restrict_foreign_keys(grievance_test_env) -> None:
    session_factory = grievance_test_env["session_factory"]
    citizen1_id: str = grievance_test_env["citizen1_id"]

    invalid_cases = [
        ("unconfirmed", {"citizen_confirmed": False}),
        ("legacy_under_review_banned", {"status": "UNDER_REVIEW"}),
        (
            "human_review_cannot_start_submitted",
            {
                "policy_auto_resolution_allowed": False,
                "policy_requires_human_review": True,
                "policy_auto_close_allowed": False,
                "policy_routing_mode": "HUMAN_REVIEW_REQUIRED",
                "status": GrievanceStatus.SUBMITTED.value,
            },
        ),
        (
            "sensitive_cannot_allow_auto_close",
            {
                "policy_sensitive": True,
                "policy_requires_human_review": True,
                "policy_auto_close_allowed": True,
                "policy_routing_mode": "HUMAN_REVIEW_REQUIRED",
                "status": GrievanceStatus.UNDER_HUMAN_REVIEW.value,
            },
        ),
        (
            "identity_hiding_requires_human_review",
            {
                "policy_identity_hiding": True,
                "policy_requires_human_review": False,
                "policy_auto_close_allowed": False,
            },
        ),
        (
            "sensitive_cannot_ai_auto_close",
            {
                "policy_sensitive": True,
                "policy_requires_human_review": True,
                "policy_auto_close_allowed": False,
                "policy_routing_mode": "HUMAN_REVIEW_REQUIRED",
                "status": GrievanceStatus.UNDER_HUMAN_REVIEW.value,
                "ai_auto_closed": True,
            },
        ),
        (
            "ai_system_cannot_close",
            {
                "status": GrievanceStatus.CLOSED.value,
                "resolution_actor": "AI_SYSTEM",
            },
        ),
        (
            "ai_system_cannot_reject",
            {
                "status": GrievanceStatus.REJECTED.value,
                "resolution_actor": "AI_SYSTEM",
            },
        ),
        (
            "rejected_cannot_ai_auto_close",
            {
                "status": GrievanceStatus.REJECTED.value,
                "ai_auto_closed": True,
            },
        ),
        ("sla_days_zero", {"policy_sla_days": 0}),
        ("bad_hash_length", {"idempotency_request_hash": "short-hash"}),
        ("sla_not_after_created", {"sla_due_at": utc_now() - timedelta(minutes=1)}),
    ]

    with session_factory() as db:
        for idx, (_label, overrides) in enumerate(invalid_cases):
            row = _build_valid_grievance_row(
                citizen_user_id=citizen1_id,
                idempotency_key=f"invalid-{idx}",
                **overrides,
            )
            db.add(row)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

        # Insert one valid row and verify ON DELETE RESTRICT on parent tables
        valid = _build_valid_grievance_row(
            citizen_user_id=citizen1_id,
            idempotency_key="restrict-check",
        )
        db.add(valid)
        db.commit()

        user = db.get(User, citizen1_id)
        assert user is not None
        db.delete(user)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        category = db.get(GrievanceCategoryMaster, "C001")
        assert category is not None
        db.delete(category)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        dept = db.get(DepartmentDirectory, "D001")
        assert dept is not None
        db.delete(dept)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_database_immutability_triggers_block_immutable_updates_and_deletes(
    grievance_test_env,
) -> None:
    client: TestClient = grievance_test_env["client"]
    session_factory = grievance_test_env["session_factory"]
    citizen_headers = _auth_header(grievance_test_env["citizen1_token"])
    citizen2_id: str = grievance_test_env["citizen2_id"]

    create_resp = client.post(
        "/api/v1/grievances",
        headers={**citizen_headers, "Idempotency-Key": "trigger-test-1"},
        json=_valid_payload(category_id="C001"),
    )
    assert create_resp.status_code == 201
    grievance_id = create_resp.json()["grievance_id"]

    immutable_mutations = [
        ("grievance_id", str(uuid.uuid4())),
        ("citizen_user_id", citizen2_id),
        ("title", "Tampered title"),
        ("complaint_text", "Tampered complaint text"),
        ("input_language", "mr"),
        ("broad_location_taluka", "Bhokar"),
        ("broad_location_locality", "Other Locality"),
        ("citizen_confirmed", 0),
        ("category_id", "C002"),
        ("policy_category", "Tampered Category"),
        ("policy_subcategory", "Tampered Subcategory"),
        ("policy_department_id", "D002"),
        ("policy_department_name", "Tampered Department"),
        ("policy_sla_days", 99),
        ("policy_sensitive", 1),
        ("policy_identity_hiding", 1),
        ("policy_default_priority", "CRITICAL"),
        ("policy_auto_resolution_allowed", 0),
        ("policy_requires_human_review", 1),
        ("policy_auto_close_allowed", 0),
        ("policy_routing_mode", "HUMAN_REVIEW_REQUIRED"),
        ("policy_note", "Tampered policy note"),
        ("created_at", "2020-01-01 00:00:00.000000"),
        ("sla_due_at", "2030-01-01 00:00:00.000000"),
        ("idempotency_key", "tampered-key"),
        ("idempotency_request_hash", "b" * 64),
    ]

    with session_factory() as db:
        for column, new_value in immutable_mutations:
            with pytest.raises(IntegrityError, match="Immutable grievance fields"):
                db.execute(
                    text(f"UPDATE grievances SET {column} = :val WHERE grievance_id = :gid"),
                    {"val": new_value, "gid": grievance_id},
                )
            db.rollback()

        # Direct DELETE must be blocked by BEFORE DELETE trigger
        with pytest.raises(IntegrityError, match="Grievance records cannot be deleted"):
            db.execute(
                text("DELETE FROM grievances WHERE grievance_id = :gid"),
                {"gid": grievance_id},
            )
        db.rollback()

        # Mutable Increment 4 lifecycle fields (including department_id) MUST succeed
        now_str = utc_now().strftime("%Y-%m-%d %H:%M:%S.%f")
        db.execute(
            text(
                "UPDATE grievances SET "
                "department_id = :dept, "
                "status = :status, "
                "priority = :priority, "
                "resolution_actor = :actor, "
                "resolution_summary = :summary, "
                "reopened_count = :reopened, "
                "updated_at = :updated_at, "
                "resolved_at = :resolved_at "
                "WHERE grievance_id = :gid"
            ),
            {
                "dept": "D002",
                "status": GrievanceStatus.RESOLVED.value,
                "priority": "CRITICAL",
                "actor": "HUMAN_OFFICER",
                "summary": "Rerouted and resolved by human officer.",
                "reopened": 1,
                "updated_at": now_str,
                "resolved_at": now_str,
                "gid": grievance_id,
            },
        )
        db.commit()

        updated = db.get(Grievance, grievance_id)
        assert updated is not None
        assert updated.department_id == "D002"
        assert updated.policy_department_id == "D001"
        assert updated.status == GrievanceStatus.RESOLVED.value
        assert updated.reopened_count == 1


def test_policy_abstraction_initial_status_sla_and_snapshot_isolation(
    grievance_test_env,
) -> None:
    client: TestClient = grievance_test_env["client"]
    session_factory = grievance_test_env["session_factory"]
    citizen_headers = _auth_header(grievance_test_env["citizen1_token"])

    # Add an unprotected category with auto_resolution_allowed=False (requires_human_review=True)
    # to prove initial status uses policy.requires_human_review rather than sensitive/identity_hiding.
    with session_factory() as db:
        db.add(
            GrievanceCategoryMaster(
                category_id="C_MANUAL_UNPROT",
                category="Manual Review Category",
                subcategory="Unprotected manual review",
                responsible_department_id="D001",
                responsible_department="Public Works Department",
                default_assignee="Duty Officer",
                sla_days=4,
                sensitive=False,
                identity_hiding=False,
                default_priority="MEDIUM",
                auto_resolution_allowed=False,
                policy_note="Unprotected but requires human review",
            )
        )
        db.commit()

    # 1. Standard category -> SUBMITTED
    std_resp = client.post(
        "/api/v1/grievances",
        headers={**citizen_headers, "Idempotency-Key": "policy-std-1"},
        json=_valid_payload(category_id="C001"),
    )
    assert std_resp.status_code == 201
    std_data = std_resp.json()
    assert std_data["status"] == "SUBMITTED"
    assert std_data["policy_requires_human_review"] is False
    assert std_data["policy_sla_days"] == 5
    created_dt = datetime.fromisoformat(std_data["created_at"])
    sla_dt = datetime.fromisoformat(std_data["sla_due_at"])
    assert created_dt.tzinfo == timezone.utc
    assert sla_dt == created_dt + timedelta(days=5)

    # 2. Protected category -> UNDER_HUMAN_REVIEW
    sens_resp = client.post(
        "/api/v1/grievances",
        headers={**citizen_headers, "Idempotency-Key": "policy-sens-1"},
        json=_valid_payload(category_id="C010", input_language="mr"),
    )
    assert sens_resp.status_code == 201
    sens_data = sens_resp.json()
    assert sens_data["status"] == "UNDER_HUMAN_REVIEW"
    assert sens_data["policy_requires_human_review"] is True
    assert sens_data["input_language"] == "mr"

    # 3. Unprotected manual-review category -> UNDER_HUMAN_REVIEW
    manual_resp = client.post(
        "/api/v1/grievances",
        headers={**citizen_headers, "Idempotency-Key": "policy-manual-1"},
        json=_valid_payload(category_id="C_MANUAL_UNPROT"),
    )
    assert manual_resp.status_code == 201
    assert manual_resp.json()["status"] == "UNDER_HUMAN_REVIEW"
    assert manual_resp.json()["policy_requires_human_review"] is True

    # 4. Mutate C001 in Category Master after submission -> existing grievance snapshot is unaffected
    with session_factory() as db:
        c001 = db.get(GrievanceCategoryMaster, "C001")
        assert c001 is not None
        c001.sla_days = 14
        c001.sensitive = True
        c001.responsible_department_id = "D002"
        c001.responsible_department = "Water Supply Department"
        db.commit()

    fetched = client.get(
        f"/api/v1/grievances/{std_data['grievance_id']}",
        headers=citizen_headers,
    )
    assert fetched.status_code == 200
    assert fetched.json()["policy_sla_days"] == 5
    assert fetched.json()["policy_requires_human_review"] is False
    assert fetched.json()["department_id"] == "D001"
    assert fetched.json()["sla_due_at"] == std_data["sla_due_at"]


def test_idempotency_pre_policy_order_conflict_isolation_and_race_recovery(
    grievance_test_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = grievance_test_env["client"]
    session_factory = grievance_test_env["session_factory"]
    c1_headers = _auth_header(grievance_test_env["citizen1_token"])
    c2_headers = _auth_header(grievance_test_env["citizen2_token"])

    payload = _valid_payload(category_id="C001")
    first = client.post(
        "/api/v1/grievances",
        headers={**c1_headers, "Idempotency-Key": "  idem-key-1  "},
        json=payload,
    )
    assert first.status_code == 201
    first_data = first.json()

    # Mutate C001 so policy lookup would differ; idempotent replay must check key FIRST and return 200
    with session_factory() as db:
        c001 = db.get(GrievanceCategoryMaster, "C001")
        assert c001 is not None
        c001.sla_days = 30
        c001.sensitive = True
        db.commit()

    normalized_equiv = _valid_payload(
        category_id=" C001 ",
        title=f"  {payload['title']}  ",
        complaint_text=f" {payload['complaint_text']} ",
        input_language="EN",
        taluka=f" {payload['broad_location_taluka']} ",
        locality=f" {payload['broad_location_locality']} ",
    )
    replay = client.post(
        "/api/v1/grievances",
        headers={**c1_headers, "Idempotency-Key": "idem-key-1"},
        json=normalized_equiv,
    )
    assert replay.status_code == 200
    assert replay.headers.get("X-Idempotent-Replay") == "true"
    assert replay.json()["grievance_id"] == first_data["grievance_id"]
    assert replay.json()["policy_sla_days"] == 5

    # Same citizen + same key + different payload -> 409 Conflict without leaking existing grievance
    conflict_payload = _valid_payload(
        category_id="C001",
        title="Different complaint title altogether",
    )
    conflict = client.post(
        "/api/v1/grievances",
        headers={**c1_headers, "Idempotency-Key": "idem-key-1"},
        json=conflict_payload,
    )
    assert conflict.status_code == 409
    assert first_data["grievance_id"] not in conflict.text
    assert payload["complaint_text"] not in conflict.text

    # Different citizen with the exact same Idempotency-Key remains independent
    c2_resp = client.post(
        "/api/v1/grievances",
        headers={**c2_headers, "Idempotency-Key": "idem-key-1"},
        json=payload,
    )
    assert c2_resp.status_code == 201
    assert c2_resp.json()["grievance_id"] != first_data["grievance_id"]

    # Simulated IntegrityError concurrency race: pre-check misses once, INSERT fails,
    # rollback + re-query resolves cleanly to 200 replay (and 409 on hash mismatch).
    real_finder = grievance_service_mod._find_by_citizen_idempotency_key
    call_count = {"n": 0}

    def _race_miss_once(db, *, citizen_user_id: str, idempotency_key: str):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return None
        return real_finder(
            db,
            citizen_user_id=citizen_user_id,
            idempotency_key=idempotency_key,
        )

    monkeypatch.setattr(
        grievance_service_mod,
        "_find_by_citizen_idempotency_key",
        _race_miss_once,
    )
    raced_replay = client.post(
        "/api/v1/grievances",
        headers={**c1_headers, "Idempotency-Key": "idem-key-1"},
        json=payload,
    )
    assert raced_replay.status_code == 200
    assert raced_replay.json()["grievance_id"] == first_data["grievance_id"]

    call_count["n"] = 0
    raced_conflict = client.post(
        "/api/v1/grievances",
        headers={**c1_headers, "Idempotency-Key": "idem-key-1"},
        json=conflict_payload,
    )
    assert raced_conflict.status_code == 409


def test_validation_authorization_privacy_and_cors(grievance_test_env) -> None:
    client: TestClient = grievance_test_env["client"]
    session_factory = grievance_test_env["session_factory"]
    c1_headers = _auth_header(grievance_test_env["citizen1_token"])
    c2_headers = _auth_header(grievance_test_env["citizen2_token"])
    officer_headers = _auth_header(grievance_test_env["officer_token"])
    admin_headers = _auth_header(grievance_test_env["admin_token"])

    # Unauthenticated -> 401
    assert client.post("/api/v1/grievances", json=_valid_payload()).status_code == 401
    assert client.get("/api/v1/grievances").status_code == 401
    assert client.get(f"/api/v1/grievances/{uuid.uuid4()}").status_code == 401

    # OFFICER & ADMIN -> 403 on all Increment 3 citizen endpoints
    for priv_headers in (officer_headers, admin_headers):
        assert (
            client.post(
                "/api/v1/grievances",
                headers={**priv_headers, "Idempotency-Key": "priv-1"},
                json=_valid_payload(),
            ).status_code
            == 403
        )
        assert client.get("/api/v1/grievances", headers=priv_headers).status_code == 403
        assert (
            client.get(f"/api/v1/grievances/{uuid.uuid4()}", headers=priv_headers).status_code
            == 403
        )

    # Explicit confirmation & header validation -> 422
    no_confirm = _valid_payload()
    del no_confirm["confirm_submission"]
    assert (
        client.post(
            "/api/v1/grievances",
            headers={**c1_headers, "Idempotency-Key": "val-1"},
            json=no_confirm,
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/grievances",
            headers={**c1_headers, "Idempotency-Key": "val-2"},
            json=_valid_payload(confirm_submission=False),
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/grievances",
            headers={**c1_headers, "Idempotency-Key": "val-3"},
            json=_valid_payload(confirm_submission="true"),
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/grievances",
            headers={**c1_headers, "Idempotency-Key": "val-4"},
            json=_valid_payload(confirm_submission=1),
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/grievances",
            headers={**c1_headers, "Idempotency-Key": "val-5"},
            json=_valid_payload(confirm_submission=0),
        ).status_code
        == 422
    )
    with session_factory() as db:
        assert int(db.scalar(select(func.count(Grievance.grievance_id))) or 0) == 0
    assert (
        client.post("/api/v1/grievances", headers=c1_headers, json=_valid_payload()).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/grievances",
            headers={**c1_headers, "Idempotency-Key": "   "},
            json=_valid_payload(),
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/grievances",
            headers={**c1_headers, "Idempotency-Key": "k" * 129},
            json=_valid_payload(),
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/grievances",
            headers={**c1_headers, "Idempotency-Key": "bad-cat"},
            json=_valid_payload(category_id="C999"),
        ).status_code
        == 422
    )

    # Create grievances for Citizen 1 and verify Citizen-safe projection & isolation
    c1_create = client.post(
        "/api/v1/grievances",
        headers={**c1_headers, "Idempotency-Key": "c1-owned"},
        json=_valid_payload(category_id="C010", input_language="hi"),
    )
    assert c1_create.status_code == 201
    c1_data = c1_create.json()
    assert set(c1_data.keys()) == CITIZEN_GRIEVANCE_KEYS

    c2_create = client.post(
        "/api/v1/grievances",
        headers={**c2_headers, "Idempotency-Key": "c2-owned"},
        json=_valid_payload(category_id="C001"),
    )
    assert c2_create.status_code == 201

    # Citizen 1 lists only own grievances; Citizen 2 cannot read Citizen 1's ID (404)
    c1_list = client.get("/api/v1/grievances", headers=c1_headers)
    assert c1_list.status_code == 200
    assert c1_list.json()["total"] == 1
    assert len(c1_list.json()["items"]) == 1
    assert set(c1_list.json()["items"][0].keys()) == CITIZEN_GRIEVANCE_KEYS
    assert c1_list.json()["items"][0]["grievance_id"] == c1_data["grievance_id"]

    # Status filter works
    assert (
        client.get("/api/v1/grievances?status=UNDER_HUMAN_REVIEW", headers=c1_headers).json()[
            "total"
        ]
        == 1
    )
    assert (
        client.get("/api/v1/grievances?status=SUBMITTED", headers=c1_headers).json()["total"]
        == 0
    )

    # Citizen 1 detail endpoint returns exact citizen-safe keys without internal/identity fields
    c1_detail = client.get(f"/api/v1/grievances/{c1_data['grievance_id']}", headers=c1_headers)
    assert c1_detail.status_code == 200
    c1_detail_json = c1_detail.json()
    assert set(c1_detail_json.keys()) == CITIZEN_GRIEVANCE_KEYS
    for forbidden in (
        "citizen_user_id",
        "policy_sensitive",
        "policy_identity_hiding",
        "policy_default_priority",
        "policy_auto_resolution_allowed",
        "policy_auto_close_allowed",
        "policy_routing_mode",
        "policy_note",
        "resolution_actor",
        "ai_auto_closed",
        "idempotency_key",
        "idempotency_request_hash",
    ):
        assert forbidden not in c1_detail_json

    # Cross-citizen access returns 404 identical to nonexistent ID
    assert (
        client.get(f"/api/v1/grievances/{c1_data['grievance_id']}", headers=c2_headers).status_code
        == 404
    )
    assert (
        client.get(f"/api/v1/grievances/{uuid.uuid4()}", headers=c2_headers).status_code == 404
    )

    # CORS preflight permits Idempotency-Key header
    preflight = client.options(
        "/api/v1/grievances",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type, Idempotency-Key",
        },
    )
    assert preflight.status_code == 200
    allowed_headers = {
        h.strip().lower()
        for h in preflight.headers.get("access-control-allow-headers", "").split(",")
        if h.strip()
    }
    assert {"authorization", "content-type", "idempotency-key"}.issubset(allowed_headers)


def test_service_rejects_unconfirmed_payload_bypassing_pydantic(grievance_test_env) -> None:
    session_factory = grievance_test_env["session_factory"]
    citizen1_id: str = grievance_test_env["citizen1_id"]

    with session_factory() as db:
        citizen = db.get(User, citizen1_id)
        assert citizen is not None

        for bad_confirm in (False, 1, 0, "true"):
            bypassed_payload = GrievanceCreateRequest.model_construct(
                category_id="C001",
                title="Direct service bypass test",
                complaint_text="Payload constructed without Pydantic validation.",
                input_language=GrievanceLanguage.EN,
                broad_location_taluka="Nanded",
                broad_location_locality="Vazirabad",
                confirm_submission=bad_confirm,
            )
            with pytest.raises(HTTPException) as exc_info:
                submit_grievance(
                    db,
                    citizen=citizen,
                    idempotency_key=f"bypass-{bad_confirm}",
                    payload=bypassed_payload,
                )
            assert exc_info.value.status_code == 422

        assert int(db.scalar(select(func.count(Grievance.grievance_id))) or 0) == 0

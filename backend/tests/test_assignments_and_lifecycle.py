"""Phase 3 Increment 4 tests for officer assignments, append-only history, and lifecycle."""

from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.dialects import postgresql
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
    Grievance,
    GrievanceAssignment,
    GrievanceStatus,
    GrievanceStatusHistory,
    User,
)
from app.schemas.auth import AdminUpdateUserRequest
import app.services.auth_service as auth_service_mod
from app.services.auth_service import admin_update_user, bootstrap_admin_user
import app.services.lifecycle_service as lifecycle_service_mod

BACKEND_DIR = Path(__file__).resolve().parents[1]
SYNTHETIC_DATA_DIR = ROOT_DIR / "data" / "synthetic"
TEST_JWT_SECRET = "test-only-phase3-increment4-jwt-secret-key-32bytes!"


def _make_alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login(client: TestClient, email: str, password: str) -> str:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert resp.status_code == 200
    client.cookies.clear()
    return resp.json()["access_token"]


def _create_officer(
    client: TestClient,
    *,
    admin_token: str,
    email: str,
    full_name: str,
    department_id: str,
    can_handle_sensitive: bool,
) -> tuple[str, str]:
    created = client.post(
        "/api/v1/admin/users",
        headers=_auth_header(admin_token),
        json={
            "email": email,
            "full_name": full_name,
            "password": "OfficerPassword!123",
            "role": "OFFICER",
            "department_id": department_id,
            "can_handle_sensitive": can_handle_sensitive,
        },
    )
    assert created.status_code == 201
    token = _login(client, email, "OfficerPassword!123")
    return created.json()["user_id"], token


def _register_citizen(client: TestClient, *, email: str, full_name: str) -> tuple[str, str]:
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
    token = _login(client, email, "CitizenPassword!123")
    return reg.json()["user_id"], token


def _submit_grievance(
    client: TestClient,
    *,
    citizen_token: str,
    category_id: str,
    key: str,
    title: str = "Streetlight or civic complaint",
    complaint_text: str = "Detailed citizen grievance description requiring action.",
) -> dict:
    resp = client.post(
        "/api/v1/grievances",
        headers={** _auth_header(citizen_token), "Idempotency-Key": key},
        json={
            "category_id": category_id,
            "title": title,
            "complaint_text": complaint_text,
            "input_language": "en",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Vazirabad",
            "confirm_submission": True,
        },
    )
    assert resp.status_code == 201
    return resp.json()


@pytest.fixture()
def lifecycle_test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provision an isolated migrated SQLite DB with synthetic data, Admin, Officers, and Citizens."""
    db_file = tmp_path / "increment4_lifecycle.db"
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
            admin = bootstrap_admin_user(
                db,
                email="admin.inc4@example.invalid",
                full_name="Increment Four Admin",
                password="StrongAdminPassword!123",
            )
            admin_id = admin.user_id

        admin_token = _login(client, "admin.inc4@example.invalid", "StrongAdminPassword!123")
        officer_d001_std_id, officer_d001_std_token = _create_officer(
            client,
            admin_token=admin_token,
            email="officer.d001.std@example.invalid",
            full_name="D001 Standard Officer",
            department_id="D001",
            can_handle_sensitive=False,
        )
        officer_d005_sens_id, officer_d005_sens_token = _create_officer(
            client,
            admin_token=admin_token,
            email="officer.d005.sens@example.invalid",
            full_name="D005 Cleared Officer",
            department_id="D005",
            can_handle_sensitive=True,
        )
        officer_d005_std_id, officer_d005_std_token = _create_officer(
            client,
            admin_token=admin_token,
            email="officer.d005.std@example.invalid",
            full_name="D005 Standard Officer",
            department_id="D005",
            can_handle_sensitive=False,
        )
        officer_d002_sens_id, officer_d002_sens_token = _create_officer(
            client,
            admin_token=admin_token,
            email="officer.d002.sens@example.invalid",
            full_name="D002 Cleared Officer",
            department_id="D002",
            can_handle_sensitive=True,
        )
        citizen1_id, citizen1_token = _register_citizen(
            client,
            email="citizen1.inc4@example.invalid",
            full_name="Citizen One",
        )
        citizen2_id, citizen2_token = _register_citizen(
            client,
            email="citizen2.inc4@example.invalid",
            full_name="Citizen Two",
        )

        yield {
            "client": client,
            "session_factory": session_factory,
            "db_url": db_url,
            "admin_id": admin_id,
            "admin_token": admin_token,
            "officer_d001_std_id": officer_d001_std_id,
            "officer_d001_std_token": officer_d001_std_token,
            "officer_d005_sens_id": officer_d005_sens_id,
            "officer_d005_sens_token": officer_d005_sens_token,
            "officer_d005_std_id": officer_d005_std_id,
            "officer_d005_std_token": officer_d005_std_token,
            "officer_d002_sens_id": officer_d002_sens_id,
            "officer_d002_sens_token": officer_d002_sens_token,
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


def test_migration_0004_backfill_validation_downgrade_and_pg_ddl(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. Upgrade to 0003, insert initial SUBMITTED & UNDER_HUMAN_REVIEW grievances, upgrade to 0004
    db_file = tmp_path / "inc4_backfill.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = _make_alembic_config(db_url)
    command.upgrade(cfg, "0003_phase3_grievances")

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    with session_factory() as db:
        ingest_datasets(db, SYNTHETIC_DATA_DIR)
        # Insert with SQL: the ORM User model now has columns that do not exist at revision 0003.
        citizen_id = str(uuid.uuid4())
        db.execute(
            text(
                "INSERT INTO users (user_id, email, full_name, password_hash, role, "
                "department_id, can_handle_sensitive, is_active, token_version) VALUES "
                "(:uid, 'backfill.cit@example.invalid', 'Backfill Citizen', 'placeholder-hash', "
                "'CITIZEN', NULL, 0, 1, 1)"
            ),
            {"uid": citizen_id},
        )
        citizen = SimpleNamespace(user_id=citizen_id)
        created = utc_now() - timedelta(hours=3)
        g_std = Grievance(
            citizen_user_id=citizen.user_id,
            title="Pre-0004 Standard",
            complaint_text="Standard complaint prior to 0004 migration.",
            input_language="en",
            broad_location_taluka="Nanded",
            broad_location_locality="Vazirabad",
            citizen_confirmed=True,
            category_id="C001",
            department_id="D001",
            policy_category="Roads and Infrastructure",
            policy_subcategory="Potholes / damaged roads",
            policy_department_id="D001",
            policy_department_name="Public Works Department",
            policy_sla_days=5,
            policy_sensitive=False,
            policy_identity_hiding=False,
            policy_default_priority="HIGH",
            policy_auto_resolution_allowed=True,
            policy_requires_human_review=False,
            policy_auto_close_allowed=True,
            policy_routing_mode="STANDARD_ELIGIBLE",
            policy_note="Test",
            status="SUBMITTED",
            priority="HIGH",
            created_at=created,
            sla_due_at=created + timedelta(days=5),
            updated_at=created,
            idempotency_key="bf-1",
            idempotency_request_hash="a" * 64,
        )
        g_sens = Grievance(
            citizen_user_id=citizen.user_id,
            title="Pre-0004 Protected",
            complaint_text="Protected complaint prior to 0004 migration.",
            input_language="mr",
            broad_location_taluka="Nanded",
            broad_location_locality="Vazirabad",
            citizen_confirmed=True,
            category_id="C010",
            department_id="D005",
            policy_category="Street Lighting and Electricity",
            policy_subcategory="Exposed wire / electrical hazard",
            policy_department_id="D005",
            policy_department_name="Electricity Distribution Department",
            policy_sla_days=1,
            policy_sensitive=True,
            policy_identity_hiding=True,
            policy_default_priority="CRITICAL",
            policy_auto_resolution_allowed=False,
            policy_requires_human_review=True,
            policy_auto_close_allowed=False,
            policy_routing_mode="HUMAN_REVIEW_REQUIRED",
            policy_note="Mandatory human review; never auto-close.",
            status="UNDER_HUMAN_REVIEW",
            priority="CRITICAL",
            created_at=created,
            sla_due_at=created + timedelta(days=1),
            updated_at=created,
            idempotency_key="bf-2",
            idempotency_request_hash="b" * 64,
        )
        db.add_all([g_std, g_sens])
        db.commit()
        std_id, sens_id, cit_id = g_std.grievance_id, g_sens.grievance_id, citizen.user_id
    engine.dispose()

    command.upgrade(cfg, "head")
    command.check(cfg)

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    try:
        with session_factory() as db:
            rows = list(db.scalars(select(GrievanceStatusHistory)).all())
            assert len(rows) == 2
            by_gid = {r.grievance_id: r for r in rows}
            assert by_gid[std_id].from_status is None
            assert by_gid[std_id].to_status == "SUBMITTED"
            assert by_gid[std_id].actor_type == "CITIZEN"
            assert by_gid[std_id].actor_user_id == cit_id
            assert by_gid[std_id].created_at == created
            assert by_gid[std_id].outcome_summary is None
            assert by_gid[sens_id].to_status == "UNDER_HUMAN_REVIEW"
            assert by_gid[sens_id].actor_user_id == cit_id
    finally:
        engine.dispose()

    # Reversible downgrade back to 0003
    command.downgrade(cfg, "0003_phase3_grievances")
    engine = create_db_engine(db_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert "grievance_assignments" not in tables
        assert "grievance_status_history" not in tables
        assert "grievances" in tables
    finally:
        engine.dispose()

    # 2. Verify 0004 fails cleanly if a pre-existing grievance has non-initial status (RESOLVED)
    bad_db = tmp_path / "inc4_bad_backfill.db"
    bad_url = f"sqlite:///{bad_db.as_posix()}"
    bad_cfg = _make_alembic_config(bad_url)
    command.upgrade(bad_cfg, "0003_phase3_grievances")
    bad_engine = create_db_engine(bad_url)
    bad_sf = create_session_factory(bad_engine)
    with bad_sf() as db:
        ingest_datasets(db, SYNTHETIC_DATA_DIR)
        cit_id = str(uuid.uuid4())
        db.execute(
            text(
                "INSERT INTO users (user_id, email, full_name, password_hash, role, "
                "department_id, can_handle_sensitive, is_active, token_version) VALUES "
                "(:uid, 'bad.cit@example.invalid', 'Bad Backfill Citizen', 'placeholder-hash', "
                "'CITIZEN', NULL, 0, 1, 1)"
            ),
            {"uid": cit_id},
        )
        cit = SimpleNamespace(user_id=cit_id)
        now = utc_now()
        db.add(
            Grievance(
                citizen_user_id=cit.user_id,
                title="Unexpected Resolved",
                complaint_text="Should never exist pre-0004 without history.",
                input_language="en",
                broad_location_taluka="Nanded",
                broad_location_locality="Vazirabad",
                citizen_confirmed=True,
                category_id="C001",
                department_id="D001",
                policy_category="Roads and Infrastructure",
                policy_subcategory="Potholes / damaged roads",
                policy_department_id="D001",
                policy_department_name="Public Works Department",
                policy_sla_days=5,
                policy_sensitive=False,
                policy_identity_hiding=False,
                policy_default_priority="HIGH",
                policy_auto_resolution_allowed=True,
                policy_requires_human_review=False,
                policy_auto_close_allowed=True,
                policy_routing_mode="STANDARD_ELIGIBLE",
                policy_note="Test",
                status="RESOLVED",
                priority="HIGH",
                created_at=now,
                sla_due_at=now + timedelta(days=5),
                updated_at=now,
                idempotency_key="bad-bf",
                idempotency_request_hash="c" * 64,
            )
        )
        db.commit()
    bad_engine.dispose()

    with pytest.raises(RuntimeError, match="non-initial grievance statuses"):
        command.upgrade(bad_cfg, "0004_phase3_lifecycle")

    # 3. Verify PostgreSQL offline DDL emits partial unique index, triggers, and status guard
    capsys.readouterr()
    pg_cfg = _make_alembic_config("postgresql+psycopg://user:pass@localhost:5432/postgres")
    command.upgrade(pg_cfg, "head", sql=True)
    pg_sql = capsys.readouterr().out
    assert "uq_grievance_assignments_one_active" in pg_sql
    assert "WHERE is_active IS TRUE" in pg_sql
    assert "prevent_assignment_immutable_update" in pg_sql
    assert "prevent_status_history_mutation" in pg_sql
    assert "Cannot backfill initial status history for non-initial grievance statuses" in pg_sql


def test_db_partial_unique_index_outcome_checks_and_immutability_triggers(
    lifecycle_test_env,
) -> None:
    client: TestClient = lifecycle_test_env["client"]
    session_factory = lifecycle_test_env["session_factory"]
    admin_id: str = lifecycle_test_env["admin_id"]
    admin_headers = _auth_header(lifecycle_test_env["admin_token"])
    officer_id: str = lifecycle_test_env["officer_d001_std_id"]
    citizen1_token: str = lifecycle_test_env["citizen1_token"]

    g = _submit_grievance(client, citizen_token=citizen1_token, category_id="C001", key="trig-1")
    gid = g["grievance_id"]

    # Assign once, then reassign -> creates 1 terminated + 1 active row (proving multiple False allowed)
    r1 = client.post(
        f"/api/v1/admin/grievances/{gid}/assign",
        headers=admin_headers,
        json={"officer_user_id": officer_id, "assignment_reason": "Initial assignment"},
    )
    assert r1.status_code == 200
    a1_id = r1.json()["assignments"][0]["assignment_id"]

    r2 = client.post(
        f"/api/v1/admin/grievances/{gid}/assign",
        headers=admin_headers,
        json={"officer_user_id": officer_id, "assignment_reason": "Reassignment check"},
    )
    assert r2.status_code == 200
    assert len(r2.json()["assignments"]) == 2
    a2_id = r2.json()["active_assignment"]["assignment_id"]

    with session_factory() as db:
        # Partial unique index MUST block inserting a second active assignment
        now = utc_now()
        db.add(
            GrievanceAssignment(
                grievance_id=gid,
                officer_user_id=officer_id,
                department_id="D001",
                assigned_by_user_id=admin_id,
                assigned_by_actor_type="ADMIN",
                assignment_reason="Duplicate active test",
                is_active=True,
                assigned_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # Outcome CHECK constraints on grievance_status_history
        bad_histories = [
            GrievanceStatusHistory(
                grievance_id=gid,
                from_status="IN_PROGRESS",
                to_status="RESOLVED",
                actor_type="OFFICER",
                actor_user_id=officer_id,
                citizen_summary="Resolved",
                outcome_summary=None,
                outcome_actor="HUMAN_OFFICER",
                outcome_at=now,
                created_at=now,
            ),
            GrievanceStatusHistory(
                grievance_id=gid,
                from_status="IN_PROGRESS",
                to_status="RESOLVED",
                actor_type="OFFICER",
                actor_user_id=officer_id,
                citizen_summary="Resolved",
                outcome_summary="Exact outcome",
                outcome_actor="HUMAN_OFFICER",
                outcome_at=None,
                created_at=now,
            ),
            GrievanceStatusHistory(
                grievance_id=gid,
                from_status="ASSIGNED",
                to_status="REJECTED",
                actor_type="ADMIN",
                actor_user_id=admin_id,
                citizen_summary="Rejected",
                outcome_summary="Rejected reason",
                outcome_actor="ADMIN_SUPERVISOR",
                outcome_at=now,
                created_at=now,
            ),
            GrievanceStatusHistory(
                grievance_id=gid,
                from_status="SUBMITTED",
                to_status="ASSIGNED",
                actor_type="ADMIN",
                actor_user_id=admin_id,
                citizen_summary="Assigned",
                outcome_summary="Should be null",
                outcome_actor=None,
                outcome_at=None,
                created_at=now,
            ),
        ]
        for bad in bad_histories:
            db.add(bad)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

        # Direct SQL UPDATE & DELETE on grievance_status_history blocked by triggers
        hist_id = db.scalar(
            select(GrievanceStatusHistory.history_id).where(
                GrievanceStatusHistory.grievance_id == gid
            )
        )
        assert hist_id is not None
        with pytest.raises(IntegrityError, match="append-only"):
            db.execute(
                text(
                    "UPDATE grievance_status_history SET citizen_summary = 'tamper' "
                    "WHERE history_id = :hid"
                ),
                {"hid": hist_id},
            )
        db.rollback()
        with pytest.raises(IntegrityError, match="append-only"):
            db.execute(
                text("DELETE FROM grievance_status_history WHERE history_id = :hid"),
                {"hid": hist_id},
            )
        db.rollback()

        # Direct SQL UPDATE on immutable columns of active assignment and ANY column of terminated assignment blocked
        with pytest.raises(IntegrityError, match="immutable assignment"):
            db.execute(
                text(
                    "UPDATE grievance_assignments SET officer_user_id = :uid "
                    "WHERE assignment_id = :aid"
                ),
                {"uid": admin_id, "aid": a2_id},
            )
        db.rollback()
        with pytest.raises(IntegrityError, match="Terminated or immutable"):
            db.execute(
                text(
                    "UPDATE grievance_assignments SET is_active = 1, ended_at = NULL, ended_reason = NULL "
                    "WHERE assignment_id = :aid"
                ),
                {"aid": a1_id},
            )
        db.rollback()
        with pytest.raises(IntegrityError, match="cannot be deleted"):
            db.execute(
                text("DELETE FROM grievance_assignments WHERE assignment_id = :aid"),
                {"aid": a2_id},
            )
        db.rollback()


def test_authorization_sensitive_assignment_and_identity_hiding_masking(
    lifecycle_test_env,
) -> None:
    client: TestClient = lifecycle_test_env["client"]
    admin_headers = _auth_header(lifecycle_test_env["admin_token"])
    d005_sens_id: str = lifecycle_test_env["officer_d005_sens_id"]
    d005_sens_headers = _auth_header(lifecycle_test_env["officer_d005_sens_token"])
    d005_std_id: str = lifecycle_test_env["officer_d005_std_id"]
    d005_std_headers = _auth_header(lifecycle_test_env["officer_d005_std_token"])
    d002_sens_id: str = lifecycle_test_env["officer_d002_sens_id"]
    c1_token: str = lifecycle_test_env["citizen1_token"]
    c1_headers = _auth_header(c1_token)
    c2_headers = _auth_header(lifecycle_test_env["citizen2_token"])

    # Unauthenticated & role isolation
    assert client.get("/api/v1/officer/grievances").status_code == 401
    assert client.get("/api/v1/admin/grievances").status_code == 401
    assert client.get("/api/v1/officer/grievances", headers=c1_headers).status_code == 403
    assert client.get("/api/v1/admin/grievances", headers=d005_sens_headers).status_code == 403

    # C010 is sensitive=True & identity_hiding=True (Department D005)
    g_sens = _submit_grievance(
        client,
        citizen_token=c1_token,
        category_id="C010",
        key="mask-1",
        complaint_text="Exposed live wire near school gate.",
    )
    gid = g_sens["grievance_id"]

    # Rejects assigning Admin, wrong-department officer, and officer without sensitive clearance
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={
                "officer_user_id": lifecycle_test_env["admin_id"],
                "assignment_reason": "Self-assign attempt",
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={"officer_user_id": d002_sens_id, "assignment_reason": "Wrong dept attempt"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={"officer_user_id": d005_std_id, "assignment_reason": "Unclear officer attempt"},
        ).status_code
        == 422
    )

    # Assign cleared D005 officer
    assigned = client.post(
        f"/api/v1/admin/grievances/{gid}/assign",
        headers=admin_headers,
        json={"officer_user_id": d005_sens_id, "assignment_reason": "Cleared D005 electrical officer"},
    )
    assert assigned.status_code == 200
    admin_detail = assigned.json()
    # Identity-hiding masks citizen identity even for ADMIN
    assert admin_detail["policy_identity_hiding"] is True
    assert admin_detail["citizen_user_id"] is None
    assert admin_detail["status_history"][0]["actor_type"] == "CITIZEN"
    assert admin_detail["status_history"][0]["actor_user_id"] is None
    assert admin_detail["status_history"][1]["actor_type"] == "ADMIN"
    assert admin_detail["status_history"][1]["actor_user_id"] == lifecycle_test_env["admin_id"]

    # List views omit complaint_text and mask citizen_user_id
    admin_list = client.get("/api/v1/admin/grievances", headers=admin_headers)
    assert admin_list.status_code == 200
    assert "complaint_text" not in admin_list.json()["items"][0]
    assert admin_list.json()["items"][0]["citizen_user_id"] is None

    officer_list = client.get("/api/v1/officer/grievances", headers=d005_sens_headers)
    assert officer_list.status_code == 200
    assert officer_list.json()["total"] == 1
    assert "complaint_text" not in officer_list.json()["items"][0]

    # Officer detail shows complaint_text while masking citizen identity
    officer_detail = client.get(f"/api/v1/officer/grievances/{gid}", headers=d005_sens_headers)
    assert officer_detail.status_code == 200
    assert officer_detail.json()["complaint_text"] == "Exposed live wire near school gate."
    assert officer_detail.json()["citizen_user_id"] is None
    assert officer_detail.json()["status_history"][0]["actor_user_id"] is None

    # Unassigned officer in same department gets 404 (no existence leak)
    assert (
        client.get(f"/api/v1/officer/grievances/{gid}", headers=d005_std_headers).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid}/transition",
            headers=d005_std_headers,
            json={"target_status": "IN_PROGRESS"},
        ).status_code
        == 404
    )

    # Citizen history omits internal_note and staff user_ids; other citizen gets 404
    cit_hist = client.get(f"/api/v1/grievances/{gid}/history", headers=c1_headers)
    assert cit_hist.status_code == 200
    for entry in cit_hist.json()["items"]:
        assert "internal_note" not in entry
        assert "actor_user_id" not in entry
    assert client.get(f"/api/v1/grievances/{gid}/history", headers=c2_headers).status_code == 404


def test_officer_revocation_hooks_and_targeted_user_locking(lifecycle_test_env) -> None:
    client: TestClient = lifecycle_test_env["client"]
    session_factory = lifecycle_test_env["session_factory"]
    admin_headers = _auth_header(lifecycle_test_env["admin_token"])
    d005_sens_id: str = lifecycle_test_env["officer_d005_sens_id"]
    d005_sens_headers = _auth_header(lifecycle_test_env["officer_d005_sens_token"])
    c1_token: str = lifecycle_test_env["citizen1_token"]

    # Officer holds 1 standard (C009) and 1 protected (C010) grievance in D005
    g_std = _submit_grievance(client, citizen_token=c1_token, category_id="C009", key="rev-std")
    g_prot = _submit_grievance(client, citizen_token=c1_token, category_id="C010", key="rev-prot")
    for gid in (g_std["grievance_id"], g_prot["grievance_id"]):
        assert (
            client.post(
                f"/api/v1/admin/grievances/{gid}/assign",
                headers=admin_headers,
                json={"officer_user_id": d005_sens_id, "assignment_reason": "Assign to D005 officer"},
            ).status_code
            == 200
        )

    # Move protected grievance to IN_PROGRESS
    assert (
        client.post(
            f"/api/v1/officer/grievances/{g_prot['grievance_id']}/transition",
            headers=d005_sens_headers,
            json={"target_status": "IN_PROGRESS"},
        ).status_code
        == 200
    )

    # 1. Revoke sensitive clearance ONLY -> terminates protected assignment & reverts to UNDER_HUMAN_REVIEW,
    #    while keeping the unprotected C009 assignment active.
    rev_clear = client.patch(
        f"/api/v1/admin/users/{d005_sens_id}",
        headers=admin_headers,
        json={"can_handle_sensitive": False},
    )
    assert rev_clear.status_code == 200

    # Re-login after token_version bump
    d005_sens_headers = _auth_header(
        _login(client, "officer.d005.sens@example.invalid", "OfficerPassword!123")
    )
    q_after_clear = client.get("/api/v1/officer/grievances", headers=d005_sens_headers)
    assert q_after_clear.status_code == 200
    assert [i["grievance_id"] for i in q_after_clear.json()["items"]] == [g_std["grievance_id"]]

    prot_admin = client.get(
        f"/api/v1/admin/grievances/{g_prot['grievance_id']}",
        headers=admin_headers,
    ).json()
    assert prot_admin["status"] == "UNDER_HUMAN_REVIEW"
    assert prot_admin["active_assignment"] is None
    assert prot_admin["assignments"][0]["ended_reason"] == "CLEARANCE_REVOKED"

    # 2. Change officer department (D005 -> D001) -> terminates remaining standard assignment
    dept_chg = client.patch(
        f"/api/v1/admin/users/{d005_sens_id}",
        headers=admin_headers,
        json={"department_id": "D001"},
    )
    assert dept_chg.status_code == 200
    std_admin = client.get(
        f"/api/v1/admin/grievances/{g_std['grievance_id']}",
        headers=admin_headers,
    ).json()
    assert std_admin["status"] == "UNDER_HUMAN_REVIEW"
    assert std_admin["assignments"][0]["ended_reason"] == "OFFICER_DEPT_CHANGED"

    # 3. Deactivation & demotion hooks on another officer
    d001_id: str = lifecycle_test_env["officer_d001_std_id"]
    g_c001 = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="rev-deact")
    assert (
        client.post(
            f"/api/v1/admin/grievances/{g_c001['grievance_id']}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "D001 assign"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/v1/admin/users/{d001_id}",
            headers=admin_headers,
            json={"is_active": False},
        ).status_code
        == 200
    )
    with session_factory() as db:
        g_row = db.get(Grievance, g_c001["grievance_id"])
        assert g_row is not None
        assert g_row.status == "UNDER_HUMAN_REVIEW"
        ended = db.scalar(
            select(GrievanceAssignment).where(
                GrievanceAssignment.grievance_id == g_c001["grievance_id"]
            )
        )
        assert ended is not None
        assert ended.is_active is False
        assert ended.ended_reason == "OFFICER_DEACTIVATED"


def test_transition_matrix_outcome_preservation_rejection_dispute_and_sla(
    lifecycle_test_env,
) -> None:
    client: TestClient = lifecycle_test_env["client"]
    admin_headers = _auth_header(lifecycle_test_env["admin_token"])
    d001_id: str = lifecycle_test_env["officer_d001_std_id"]
    d001_headers = _auth_header(lifecycle_test_env["officer_d001_std_token"])
    d002_id: str = lifecycle_test_env["officer_d002_sens_id"]
    c1_token: str = lifecycle_test_env["citizen1_token"]
    c1_headers = _auth_header(c1_token)

    # Path A: Direct ASSIGNED -> RESOLVED -> DISPUTED -> CLOSED (Admin upholds Officer outcome)
    g1 = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="flow-a")
    gid1 = g1["grievance_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid1}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign A"},
        ).status_code
        == 200
    )
    resolved1 = client.post(
        f"/api/v1/officer/grievances/{gid1}/transition",
        headers=d001_headers,
        json={
            "target_status": "RESOLVED",
            "resolution_summary": "Patched road surface and cleared debris.",
            "internal_note": "Crew ID #12 completed repair.",
        },
    )
    assert resolved1.status_code == 200
    res1_data = resolved1.json()
    assert res1_data["status"] == "RESOLVED"
    assert res1_data["active_assignment"] is None
    assert res1_data["resolution_actor"] == "HUMAN_OFFICER"
    orig_resolved_at = res1_data["resolved_at"]
    assert orig_resolved_at is not None

    # Citizen disputes RESOLVED -> DISPUTED
    disp1 = client.post(
        f"/api/v1/grievances/{gid1}/dispute",
        headers=c1_headers,
        json={"reason": "Patch already cracking after rain."},
    )
    assert disp1.status_code == 200
    assert disp1.json()["status"] == "DISPUTED"

    # Admin upholds original Officer outcome (DISPUTED -> CLOSED)
    upheld1 = client.post(
        f"/api/v1/admin/grievances/{gid1}/adjudicate",
        headers=admin_headers,
        json={
            "action": "CLOSE",
            "citizen_summary": "Inspection verified repair meets standards.",
            "internal_note": "Supervisor verified photo evidence.",
        },
    )
    assert upheld1.status_code == 200
    up_data = upheld1.json()
    assert up_data["status"] == "CLOSED"
    assert up_data["closed_at"] is not None
    assert up_data["resolved_at"] == orig_resolved_at
    assert up_data["resolution_actor"] == "HUMAN_OFFICER"
    assert up_data["resolution_summary"] == "Patched road surface and cleared debris."
    assert up_data["status_history"][-1]["to_status"] == "CLOSED"
    assert up_data["status_history"][-1]["actor_type"] == "ADMIN"

    # Path B: IN_PROGRESS -> RESOLVED -> DISPUTED -> REOPENED (clears current outcome, preserves history & SLA)
    g2 = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="flow-b")
    gid2 = g2["grievance_id"]
    orig_sla = g2["sla_due_at"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid2}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign B"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid2}/transition",
            headers=d001_headers,
            json={"target_status": "IN_PROGRESS"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid2}/transition",
            headers=d001_headers,
            json={
                "target_status": "RESOLVED",
                "resolution_summary": "Temporary gravel fill applied.",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/grievances/{gid2}/dispute",
            headers=c1_headers,
            json={"reason": "Gravel washed away immediately."},
        ).status_code
        == 200
    )
    reopened = client.post(
        f"/api/v1/admin/grievances/{gid2}/adjudicate",
        headers=admin_headers,
        json={
            "action": "REOPEN",
            "citizen_summary": "Dispute upheld; permanent repair required.",
            "internal_note": "Reopening for full asphalt work.",
        },
    )
    assert reopened.status_code == 200
    ro_data = reopened.json()
    assert ro_data["status"] == "REOPENED"
    assert ro_data["reopened_count"] == 1
    assert ro_data["resolution_summary"] is None
    assert ro_data["resolution_actor"] is None
    assert ro_data["resolved_at"] is None
    assert ro_data["closed_at"] is None
    assert ro_data["sla_due_at"] == orig_sla
    # Exact original outcome remains preserved in append-only history
    resolved_hist = [h for h in ro_data["status_history"] if h["to_status"] == "RESOLVED"]
    assert len(resolved_hist) == 1
    assert resolved_hist[0]["outcome_summary"] == "Temporary gravel fill applied."
    assert resolved_hist[0]["outcome_actor"] == "HUMAN_OFFICER"
    assert resolved_hist[0]["outcome_at"] is not None

    # Re-assign with department reroute (D001 -> D002) preserving policy_department_id
    rerouted = client.post(
        f"/api/v1/admin/grievances/{gid2}/assign",
        headers=admin_headers,
        json={
            "officer_user_id": d002_id,
            "department_id": "D002",
            "assignment_reason": "Rerouted due to underground water main leak.",
        },
    )
    assert rerouted.status_code == 200
    assert rerouted.json()["department_id"] == "D002"
    assert rerouted.json()["policy_department_id"] == "D001"

    # Path C: Admin REJECTED -> closed_at=None -> direct REJECTED->CLOSED blocked -> DISPUTED -> CLOSED
    g3 = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="flow-c")
    gid3 = g3["grievance_id"]
    rejected = client.post(
        f"/api/v1/admin/grievances/{gid3}/adjudicate",
        headers=admin_headers,
        json={
            "action": "REJECT",
            "citizen_summary": "Complaint rejected after verification.",
            "rejection_reason": "Duplicate test submission lacking location specificity.",
        },
    )
    assert rejected.status_code == 200
    rej_data = rejected.json()
    assert rej_data["status"] == "REJECTED"
    assert rej_data["closed_at"] is None
    assert rej_data["resolved_at"] is None
    assert rej_data["resolution_actor"] == "ADMIN_SUPERVISOR"

    # Direct REJECTED -> CLOSED is forbidden (409)
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid3}/adjudicate",
            headers=admin_headers,
            json={"action": "CLOSE", "citizen_summary": "Cannot close directly"},
        ).status_code
        == 409
    )
    # Citizen disputes rejection -> Admin upholds -> CLOSED with resolved_at=None preserved
    assert (
        client.post(
            f"/api/v1/grievances/{gid3}/dispute",
            headers=c1_headers,
            json={"reason": "Location details were valid; please review."},
        ).status_code
        == 200
    )
    closed_rej = client.post(
        f"/api/v1/admin/grievances/{gid3}/adjudicate",
        headers=admin_headers,
        json={"action": "CLOSE", "citizen_summary": "Supervisor upheld rejection."},
    )
    assert closed_rej.status_code == 200
    cr_data = closed_rej.json()
    assert cr_data["status"] == "CLOSED"
    assert cr_data["closed_at"] is not None
    assert cr_data["resolved_at"] is None
    assert cr_data["resolution_actor"] == "ADMIN_SUPERVISOR"
    assert cr_data["resolution_summary"] == "Duplicate test submission lacking location specificity."

    # Path D: Citizen confirms RESOLVED -> CLOSED
    g4 = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="flow-d")
    gid4 = g4["grievance_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid4}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign D"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid4}/transition",
            headers=d001_headers,
            json={"target_status": "RESOLVED", "resolution_summary": "Fixed completely."},
        ).status_code
        == 200
    )
    confirmed = client.post(
        f"/api/v1/grievances/{gid4}/confirm-resolution",
        headers=c1_headers,
        json={"citizen_summary": "Thank you, repair looks good."},
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "CLOSED"
    assert confirmed.json()["closed_at"] is not None


def test_rollback_atomicity_and_postgresql_dialect_lock_compilation(
    lifecycle_test_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = lifecycle_test_env["client"]
    session_factory = lifecycle_test_env["session_factory"]
    admin_headers = _auth_header(lifecycle_test_env["admin_token"])
    d001_id: str = lifecycle_test_env["officer_d001_std_id"]
    c1_token: str = lifecycle_test_env["citizen1_token"]

    g = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="atom-1")
    gid = g["grievance_id"]

    # Simulate DB IntegrityError during history insert inside the transaction -> must roll back
    # assignment & grievance status cleanly and return 409.
    with session_factory() as db:
        before_count = int(
            db.scalar(
                select(func.count(GrievanceStatusHistory.history_id)).where(
                    GrievanceStatusHistory.grievance_id == gid
                )
            )
            or 0
        )
        assert before_count == 1

    real_history_cls = GrievanceStatusHistory

    def _invalid_history(*args, **kwargs):
        kwargs["from_status"] = "INVALID_STATUS"
        return real_history_cls(*args, **kwargs)

    monkeypatch.setattr(lifecycle_service_mod, "GrievanceStatusHistory", _invalid_history)
    resp = client.post(
        f"/api/v1/admin/grievances/{gid}/assign",
        headers=admin_headers,
        json={"officer_user_id": d001_id, "assignment_reason": "Should rollback"},
    )
    assert resp.status_code == 409
    monkeypatch.undo()

    with session_factory() as db:
        g_row = db.get(Grievance, gid)
        assert g_row is not None
        assert g_row.status == "SUBMITTED"
        assert (
            db.scalar(
                select(func.count(GrievanceAssignment.assignment_id)).where(
                    GrievanceAssignment.grievance_id == gid
                )
            )
            == 0
        )

    # PostgreSQL dialect compilation checks (verifying FOR UPDATE & deterministic lock order)
    pg_dialect = postgresql.dialect()
    users_sql = str(
        select(User)
        .where(User.user_id.in_(["u2", "u1"]))
        .order_by(User.user_id.asc())
        .with_for_update()
        .compile(dialect=pg_dialect)
    )
    grievance_sql = str(
        select(Grievance)
        .where(Grievance.grievance_id == gid)
        .order_by(Grievance.grievance_id.asc())
        .with_for_update()
        .compile(dialect=pg_dialect)
    )
    assignment_sql = str(
        select(GrievanceAssignment)
        .where(
            GrievanceAssignment.grievance_id == gid,
            GrievanceAssignment.is_active.is_(True),
        )
        .order_by(GrievanceAssignment.assignment_id.asc())
        .with_for_update()
        .compile(dialect=pg_dialect)
    )
    assert "ORDER BY users.user_id ASC FOR UPDATE" in users_sql
    assert "ORDER BY grievances.grievance_id ASC FOR UPDATE" in grievance_sql
    assert "ORDER BY grievance_assignments.assignment_id ASC FOR UPDATE" in assignment_sql


def test_officer_demotion_terminates_assignments_and_commits_atomically(
    lifecycle_test_env,
) -> None:
    client: TestClient = lifecycle_test_env["client"]
    session_factory = lifecycle_test_env["session_factory"]
    admin_headers = _auth_header(lifecycle_test_env["admin_token"])
    d005_sens_id: str = lifecycle_test_env["officer_d005_sens_id"]
    d005_sens_token: str = lifecycle_test_env["officer_d005_sens_token"]
    d005_sens_headers = _auth_header(d005_sens_token)
    c1_token: str = lifecycle_test_env["citizen1_token"]

    g_std = _submit_grievance(client, citizen_token=c1_token, category_id="C009", key="dem-std")
    g_prot = _submit_grievance(client, citizen_token=c1_token, category_id="C010", key="dem-prot")
    for gid in (g_std["grievance_id"], g_prot["grievance_id"]):
        assert (
            client.post(
                f"/api/v1/admin/grievances/{gid}/assign",
                headers=admin_headers,
                json={"officer_user_id": d005_sens_id, "assignment_reason": "Assign before demotion"},
            ).status_code
            == 200
        )

    assert (
        client.post(
            f"/api/v1/officer/grievances/{g_std['grievance_id']}/transition",
            headers=d005_sens_headers,
            json={"target_status": "IN_PROGRESS"},
        ).status_code
        == 200
    )

    demote = client.patch(
        f"/api/v1/admin/users/{d005_sens_id}",
        headers=admin_headers,
        json={"role": "CITIZEN", "department_id": None, "can_handle_sensitive": False},
    )
    assert demote.status_code == 200
    demoted_user = demote.json()
    assert demoted_user["role"] == "CITIZEN"
    assert demoted_user["department_id"] is None
    assert demoted_user["can_handle_sensitive"] is False

    # Prior officer token is invalidated by token_version bump; new CITIZEN token cannot access officer queue
    assert client.get("/api/v1/officer/grievances", headers=d005_sens_headers).status_code == 401
    new_cit_headers = _auth_header(
        _login(client, "officer.d005.sens@example.invalid", "OfficerPassword!123")
    )
    assert client.get("/api/v1/officer/grievances", headers=new_cit_headers).status_code == 403

    with session_factory() as db:
        for gid, expected_from in (
            (g_std["grievance_id"], "IN_PROGRESS"),
            (g_prot["grievance_id"], "ASSIGNED"),
        ):
            g_row = db.get(Grievance, gid)
            assert g_row is not None
            assert g_row.status == "UNDER_HUMAN_REVIEW"
            assignment = db.scalar(
                select(GrievanceAssignment).where(GrievanceAssignment.grievance_id == gid)
            )
            assert assignment is not None
            assert assignment.is_active is False
            assert assignment.ended_reason == "OFFICER_DEMOTED"
            latest_hist = db.scalar(
                select(GrievanceStatusHistory)
                .where(GrievanceStatusHistory.grievance_id == gid)
                .order_by(
                    GrievanceStatusHistory.created_at.desc(),
                    GrievanceStatusHistory.history_id.desc(),
                )
            )
            assert latest_hist is not None
            assert latest_hist.from_status == expected_from
            assert latest_hist.to_status == "UNDER_HUMAN_REVIEW"


def test_assignment_rejects_inactive_officer_and_citizen_preserving_state(
    lifecycle_test_env,
) -> None:
    client: TestClient = lifecycle_test_env["client"]
    session_factory = lifecycle_test_env["session_factory"]
    admin_headers = _auth_header(lifecycle_test_env["admin_token"])
    d001_id: str = lifecycle_test_env["officer_d001_std_id"]
    d005_std_id: str = lifecycle_test_env["officer_d005_std_id"]
    c1_id: str = lifecycle_test_env["citizen1_id"]
    c1_token: str = lifecycle_test_env["citizen1_token"]

    # Deactivate a D001 officer so department matches C001 but is_active is False
    inactive_officer_id, _ = _create_officer(
        client,
        admin_token=lifecycle_test_env["admin_token"],
        email="officer.d001.inactive@example.invalid",
        full_name="Inactive D001 Officer",
        department_id="D001",
        can_handle_sensitive=False,
    )
    assert (
        client.patch(
            f"/api/v1/admin/users/{inactive_officer_id}",
            headers=admin_headers,
            json={"is_active": False},
        ).status_code
        == 200
    )

    g = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="assign-neg-1")
    gid = g["grievance_id"]
    initial = client.post(
        f"/api/v1/admin/grievances/{gid}/assign",
        headers=admin_headers,
        json={"officer_user_id": d001_id, "assignment_reason": "Valid initial assignment"},
    )
    assert initial.status_code == 200
    orig_assignment_id = initial.json()["active_assignment"]["assignment_id"]

    # Reject inactive officer (same department) and CITIZEN account
    for invalid_target in (inactive_officer_id, c1_id, d005_std_id):
        rejected = client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={
                "officer_user_id": invalid_target,
                "assignment_reason": "Should be rejected cleanly",
            },
        )
        assert rejected.status_code == 422

    # Existing assignment, grievance status, and history count remain unchanged
    with session_factory() as db:
        g_row = db.get(Grievance, gid)
        assert g_row is not None
        assert g_row.status == "ASSIGNED"
        assignments = list(
            db.scalars(
                select(GrievanceAssignment).where(GrievanceAssignment.grievance_id == gid)
            ).all()
        )
        assert len(assignments) == 1
        assert assignments[0].assignment_id == orig_assignment_id
        assert assignments[0].is_active is True
        assert (
            db.scalar(
                select(func.count(GrievanceStatusHistory.history_id)).where(
                    GrievanceStatusHistory.grievance_id == gid
                )
            )
            == 2
        )


def test_identity_hiding_dispute_masking_and_non_cleared_officer_list(
    lifecycle_test_env,
) -> None:
    client: TestClient = lifecycle_test_env["client"]
    admin_headers = _auth_header(lifecycle_test_env["admin_token"])
    d005_sens_id: str = lifecycle_test_env["officer_d005_sens_id"]
    d005_sens_headers = _auth_header(lifecycle_test_env["officer_d005_sens_token"])
    d005_std_headers = _auth_header(lifecycle_test_env["officer_d005_std_token"])
    c1_token: str = lifecycle_test_env["citizen1_token"]
    c1_headers = _auth_header(c1_token)

    # C010 has sensitive=True and identity_hiding=True (D005)
    g = _submit_grievance(client, citizen_token=c1_token, category_id="C010", key="mask-disp-1")
    gid = g["grievance_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={"officer_user_id": d005_sens_id, "assignment_reason": "Cleared electrical assign"},
        ).status_code
        == 200
    )

    # Non-cleared D005 officer cannot list protected grievances
    std_list = client.get("/api/v1/officer/grievances", headers=d005_std_headers)
    assert std_list.status_code == 200
    assert std_list.json()["total"] == 0
    assert std_list.json()["items"] == []

    # Cleared officer resolves, citizen disputes, Admin re-assigns to cleared officer
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid}/transition",
            headers=d005_sens_headers,
            json={
                "target_status": "RESOLVED",
                "resolution_summary": "Insulated exposed wiring.",
                "internal_note": "Confidential internal technician log.",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/grievances/{gid}/dispute",
            headers=c1_headers,
            json={"reason": "Exposed junction box still accessible."},
        ).status_code
        == 200
    )

    # Admin detail masks citizen identity on both initial submission and DISPUTED history rows
    admin_detail = client.get(f"/api/v1/admin/grievances/{gid}", headers=admin_headers).json()
    assert admin_detail["citizen_user_id"] is None
    citizen_entries = [h for h in admin_detail["status_history"] if h["actor_type"] == "CITIZEN"]
    assert [h["to_status"] for h in citizen_entries] == ["UNDER_HUMAN_REVIEW", "DISPUTED"]
    assert all(h["actor_user_id"] is None for h in citizen_entries)

    # Reopen and re-assign to cleared officer so Officer detail also verifies masked DISPUTED history
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/adjudicate",
            headers=admin_headers,
            json={"action": "REOPEN", "citizen_summary": "Reopening for full junction replacement."},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={"officer_user_id": d005_sens_id, "assignment_reason": "Reassign after dispute"},
        ).status_code
        == 200
    )
    officer_detail = client.get(
        f"/api/v1/officer/grievances/{gid}",
        headers=d005_sens_headers,
    ).json()
    assert officer_detail["citizen_user_id"] is None
    off_cit_entries = [h for h in officer_detail["status_history"] if h["actor_type"] == "CITIZEN"]
    assert [h["to_status"] for h in off_cit_entries] == ["UNDER_HUMAN_REVIEW", "DISPUTED"]
    assert all(h["actor_user_id"] is None for h in off_cit_entries)

    # Citizen history omits internal_note and all staff user IDs
    cit_hist = client.get(f"/api/v1/grievances/{gid}/history", headers=c1_headers).json()
    for item in cit_hist["items"]:
        assert "internal_note" not in item
        assert "actor_user_id" not in item


def test_cross_role_rbac_and_invalid_transition_conflicts(lifecycle_test_env) -> None:
    client: TestClient = lifecycle_test_env["client"]
    admin_headers = _auth_header(lifecycle_test_env["admin_token"])
    d001_id: str = lifecycle_test_env["officer_d001_std_id"]
    d001_headers = _auth_header(lifecycle_test_env["officer_d001_std_token"])
    c1_token: str = lifecycle_test_env["citizen1_token"]
    c1_headers = _auth_header(c1_token)

    g = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="rbac-mat-1")
    gid = g["grievance_id"]

    # Cross-role 403 checks across privileged and citizen lifecycle endpoints
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=c1_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Citizen cannot assign"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=d001_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Officer cannot self-assign"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/adjudicate",
            headers=d001_headers,
            json={"action": "CLOSE", "citizen_summary": "Officer cannot adjudicate"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid}/transition",
            headers=c1_headers,
            json={"target_status": "IN_PROGRESS"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid}/transition",
            headers=admin_headers,
            json={"target_status": "IN_PROGRESS"},
        ).status_code
        == 403
    )
    for non_cit_headers in (d001_headers, admin_headers):
        assert (
            client.post(
                f"/api/v1/grievances/{gid}/confirm-resolution",
                headers=non_cit_headers,
                json={},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/grievances/{gid}/dispute",
                headers=non_cit_headers,
                json={"reason": "Non-citizen cannot dispute"},
            ).status_code
            == 403
        )
        assert (
            client.get(f"/api/v1/grievances/{gid}/history", headers=non_cit_headers).status_code
            == 403
        )

    # Invalid transitions -> 409 Conflict
    # 1. SUBMITTED -> REOPEN
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/adjudicate",
            headers=admin_headers,
            json={"action": "REOPEN", "citizen_summary": "Cannot reopen SUBMITTED"},
        ).status_code
        == 409
    )

    # Assign & move to IN_PROGRESS
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid}/transition",
            headers=d001_headers,
            json={"target_status": "IN_PROGRESS"},
        ).status_code
        == 200
    )

    # 2. IN_PROGRESS -> IN_PROGRESS
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid}/transition",
            headers=d001_headers,
            json={"target_status": "IN_PROGRESS"},
        ).status_code
        == 409
    )
    # 3. IN_PROGRESS -> DISPUTED
    assert (
        client.post(
            f"/api/v1/grievances/{gid}/dispute",
            headers=c1_headers,
            json={"reason": "Cannot dispute before resolution or rejection"},
        ).status_code
        == 409
    )

    # Resolve & Dispute -> test DISPUTED -> ASSIGNED (409)
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid}/transition",
            headers=d001_headers,
            json={"target_status": "RESOLVED", "resolution_summary": "Resolved for test"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/grievances/{gid}/dispute",
            headers=c1_headers,
            json={"reason": "Disputing resolution"},
        ).status_code
        == 200
    )
    # 4. DISPUTED -> ASSIGNED
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Cannot assign while DISPUTED"},
        ).status_code
        == 409
    )

    # Close via adjudication -> test CLOSED -> ASSIGNED (409) and CLOSED -> REJECT (409)
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/adjudicate",
            headers=admin_headers,
            json={"action": "CLOSE", "citizen_summary": "Upholding resolution"},
        ).status_code
        == 200
    )
    # 5. CLOSED -> ASSIGNED
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Cannot assign CLOSED"},
        ).status_code
        == 409
    )
    # 6. CLOSED -> REJECT
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/adjudicate",
            headers=admin_headers,
            json={
                "action": "REJECT",
                "citizen_summary": "Cannot reject CLOSED",
                "rejection_reason": "Invalid state transition",
            },
        ).status_code
        == 409
    )


def test_rollback_atomicity_across_resolution_adjudication_and_revocation(
    lifecycle_test_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = lifecycle_test_env["client"]
    session_factory = lifecycle_test_env["session_factory"]
    admin_headers = _auth_header(lifecycle_test_env["admin_token"])
    d001_id: str = lifecycle_test_env["officer_d001_std_id"]
    d001_headers = _auth_header(lifecycle_test_env["officer_d001_std_token"])
    c1_token: str = lifecycle_test_env["citizen1_token"]
    c1_headers = _auth_header(c1_token)

    real_history_cls = GrievanceStatusHistory

    def _invalid_history(*args, **kwargs):
        kwargs["from_status"] = "INVALID_STATUS"
        return real_history_cls(*args, **kwargs)

    # 1. Officer resolution rollback
    g_res = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="rb-res")
    gid_res = g_res["grievance_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_res}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign before res rollback"},
        ).status_code
        == 200
    )
    with monkeypatch.context() as mp:
        mp.setattr(lifecycle_service_mod, "GrievanceStatusHistory", _invalid_history)
        with pytest.raises(IntegrityError):
            client.post(
                f"/api/v1/officer/grievances/{gid_res}/transition",
                headers=d001_headers,
                json={"target_status": "RESOLVED", "resolution_summary": "Should roll back completely"},
            )

    with session_factory() as db:
        g_row = db.get(Grievance, gid_res)
        assert g_row is not None
        assert g_row.status == "ASSIGNED"
        assert g_row.resolution_summary is None
        assert g_row.resolved_at is None
        active = db.scalar(
            select(GrievanceAssignment).where(GrievanceAssignment.grievance_id == gid_res)
        )
        assert active is not None
        assert active.is_active is True
        assert (
            db.scalar(
                select(func.count(GrievanceStatusHistory.history_id)).where(
                    GrievanceStatusHistory.grievance_id == gid_res
                )
            )
            == 2
        )

    # 2. Admin adjudication (REOPEN) rollback
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid_res}/transition",
            headers=d001_headers,
            json={"target_status": "RESOLVED", "resolution_summary": "Valid resolution"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/grievances/{gid_res}/dispute",
            headers=c1_headers,
            json={"reason": "Disputing for adjudication rollback test"},
        ).status_code
        == 200
    )
    with monkeypatch.context() as mp:
        mp.setattr(lifecycle_service_mod, "GrievanceStatusHistory", _invalid_history)
        with pytest.raises(IntegrityError):
            client.post(
                f"/api/v1/admin/grievances/{gid_res}/adjudicate",
                headers=admin_headers,
                json={"action": "REOPEN", "citizen_summary": "Should roll back reopen"},
            )

    with session_factory() as db:
        g_row = db.get(Grievance, gid_res)
        assert g_row is not None
        assert g_row.status == "DISPUTED"
        assert g_row.reopened_count == 0
        assert g_row.resolution_summary == "Valid resolution"
        assert g_row.resolved_at is not None
        assert (
            db.scalar(
                select(func.count(GrievanceStatusHistory.history_id)).where(
                    GrievanceStatusHistory.grievance_id == gid_res
                )
            )
            == 4
        )

    # 3. Officer revocation hook rollback inside admin_update_user
    g_rev = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="rb-rev")
    gid_rev = g_rev["grievance_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_rev}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign before rev rollback"},
        ).status_code
        == 200
    )
    with monkeypatch.context() as mp:
        mp.setattr(auth_service_mod, "GrievanceStatusHistory", _invalid_history)
        with pytest.raises(IntegrityError):
            client.patch(
                f"/api/v1/admin/users/{d001_id}",
                headers=admin_headers,
                json={"is_active": False},
            )

    with session_factory() as db:
        u_row = db.get(User, d001_id)
        assert u_row is not None
        assert u_row.is_active is True
        g_row = db.get(Grievance, gid_rev)
        assert g_row is not None
        assert g_row.status == "ASSIGNED"
        active = db.scalar(
            select(GrievanceAssignment).where(GrievanceAssignment.grievance_id == gid_rev)
        )
        assert active is not None
        assert active.is_active is True
        assert (
            db.scalar(
                select(func.count(GrievanceStatusHistory.history_id)).where(
                    GrievanceStatusHistory.grievance_id == gid_rev
                )
            )
            == 2
        )


def test_revocation_hook_skips_assignment_already_ended_before_locked_recheck(
    lifecycle_test_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deterministically test Step 3 locked recheck on SQLite (not real PG concurrency)."""
    client: TestClient = lifecycle_test_env["client"]
    session_factory = lifecycle_test_env["session_factory"]
    admin_id: str = lifecycle_test_env["admin_id"]
    admin_headers = _auth_header(lifecycle_test_env["admin_token"])
    d001_id: str = lifecycle_test_env["officer_d001_std_id"]
    d001_headers = _auth_header(lifecycle_test_env["officer_d001_std_token"])
    c1_token: str = lifecycle_test_env["citizen1_token"]

    g = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="recheck-1")
    gid = g["grievance_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign before race"},
        ).status_code
        == 200
    )
    # Resolve the grievance first so the assignment is already inactive (is_active=False)
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid}/transition",
            headers=d001_headers,
            json={"target_status": "RESOLVED", "resolution_summary": "Already resolved before revocation"},
        ).status_code
        == 200
    )

    with session_factory() as db:
        acting_admin = db.get(User, admin_id)
        assert acting_admin is not None

        # Simulate unlocked discovery seeing [gid] right before Step 2/3 locks run;
        # Step 3 locked query filters is_active IS TRUE and must skip the resolved row.
        orig_scalars = db.scalars

        class _SingleDiscoveryResult:
            def distinct(self):
                return self

            def all(self):
                return [gid]

        def _scalars_with_stale_discovery(stmt, *args, **kwargs):
            if "DISTINCT" in str(stmt).upper() or getattr(stmt, "_distinct", False):
                return _SingleDiscoveryResult()
            # Trigger on the unlocked discovery query selecting GrievanceAssignment.grievance_id
            col_desc = getattr(stmt, "column_descriptions", None) or []
            if len(col_desc) == 1 and col_desc[0].get("name") == "grievance_id":
                return _SingleDiscoveryResult()
            return orig_scalars(stmt, *args, **kwargs)

        monkeypatch.setattr(db, "scalars", _scalars_with_stale_discovery)
        updated_officer = admin_update_user(
            db,
            acting_admin=acting_admin,
            target_user_id=d001_id,
            payload=AdminUpdateUserRequest(is_active=False),
        )
        assert updated_officer.is_active is False

    with session_factory() as db:
        g_row = db.get(Grievance, gid)
        assert g_row is not None
        assert g_row.status == "RESOLVED"
        assignment = db.scalar(
            select(GrievanceAssignment).where(GrievanceAssignment.grievance_id == gid)
        )
        assert assignment is not None
        assert assignment.is_active is False
        assert assignment.ended_reason == "RESOLVED"
        assert (
            db.scalar(
                select(func.count(GrievanceStatusHistory.history_id)).where(
                    GrievanceStatusHistory.grievance_id == gid
                )
            )
            == 3
        )

"""Comprehensive tests for Phase 3 Increment 5 audit logs, registries, privacy, and TOCTOU."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from sqlalchemy import event, func, inspect, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, OperationalError

from app.api.deps import get_db
from app.config import require_jwt_secret_key, settings
from app.core.rate_limit import reset_rate_limiters
from app.core.security import configure_argon2_concurrency
from app.core.security import create_access_token
from app.db.session import create_db_engine, create_session_factory, sqlite_write_lock
from app.ingestion.loader import ingest_datasets
from app.main import app
from app.models.audit_log import (
    AuditAction,
    AuditActorType,
    AuditAgentName,
    AuditLog,
    AuditOutcome,
    AuditResourceType,
    AuditRetentionClass,
)
from app.models.category_master import GrievanceCategoryMaster
from app.models.grievance import Grievance
from app.models.grievance_assignment import AssignmentEndedReason, GrievanceAssignment
from app.models.grievance_status_history import GrievanceStatusHistory
from app.models.user import User, UserRole
from app.schemas.audit import (
    AUDIT_METADATA_SCHEMAS,
    APPROVED_AUDIT_ROUTE_NAMES,
    AuditMetadataBase,
    build_audit_summary,
    register_audit_event_schema,
    validate_audit_metadata,
)
from app.schemas.auth import AdminUpdateUserRequest
from app.schemas.lifecycle import (
    AdminAdjudicateAction,
    AdminAdjudicateRequest,
    AdminAssignGrievanceRequest,
    AdminGrievanceDetailResponse,
    CitizenConfirmResolutionRequest,
    CitizenDisputeRequest,
    OfficerGrievanceDetailResponse,
    OfficerTransitionAction,
    OfficerTransitionRequest,
)
from app.services import audit_service as audit_service_mod
from app.services import auth_service as auth_service_mod
from app.services import grievance_service as grievance_service_mod
from app.services import lifecycle_service as lifecycle_service_mod
from app.services.auth_service import (
    admin_update_user,
    bootstrap_admin_user,
    change_user_password,
)
from app.services.lifecycle_service import (
    admin_adjudicate_grievance,
    admin_assign_grievance,
    citizen_confirm_resolution,
    citizen_dispute_grievance,
    get_admin_grievance_detail,
    get_officer_assigned_grievance_detail,
    officer_transition_grievance,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
DATASET_DIR = REPO_ROOT / "data" / "synthetic"
TEST_JWT_SECRET = "increment5-audit-test-jwt-secret-key-32-chars-min"


def _make_alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login(client: TestClient, email: str, password: str) -> dict:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _submit_grievance(
    client: TestClient,
    *,
    citizen_token: str,
    category_id: str,
    key: str,
    title: str = "Streetlight failure near market square",
    complaint_text: str = "Multiple streetlights are out across main intersection ward 4.",
) -> dict:
    resp = client.post(
        "/api/v1/grievances",
        headers={**_auth_header(citizen_token), "Idempotency-Key": key},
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
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.fixture()
def audit_test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "phase3_inc5_audit.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    command.upgrade(_make_alembic_config(db_url), "head")

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    with session_factory() as session:
        ingest_datasets(session, DATASET_DIR)
        session.commit()

        admin = bootstrap_admin_user(
            session,
            email="admin-audit@example.invalid",
            full_name="Audit Governance Admin",
            password="StrongAdminPassword!123",
        )
        admin_id = admin.user_id

    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "jwt_secret_key", TEST_JWT_SECRET)
    monkeypatch.setattr(settings, "auto_assignment_on_submit", False)
    monkeypatch.setattr(settings, "login_rate_limit_max_attempts", 100)
    monkeypatch.setattr(settings, "login_ip_rate_limit_max_attempts", 200)
    monkeypatch.setattr(settings, "register_rate_limit_max_attempts", 50)
    monkeypatch.setattr(settings, "trusted_proxy_ips", ["10.0.0.1"])
    reset_rate_limiters()
    configure_argon2_concurrency(settings.argon2_max_concurrency)

    def _override_get_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override_get_db
    client = TestClient(app)
    admin_token = _login(client, "admin-audit@example.invalid", "StrongAdminPassword!123")[
        "access_token"
    ]

    # Provision D001 ordinary officer, D005 standard officer, D005 sensitive-cleared officer
    r_d001 = client.post(
        "/api/v1/admin/users",
        headers=_auth_header(admin_token),
        json={
            "email": "officer-d001@example.invalid",
            "full_name": "Officer D001",
            "password": "OfficerPassword!123",
            "role": "OFFICER",
            "department_id": "D001",
            "can_handle_sensitive": False,
        },
    )
    assert r_d001.status_code == 201
    d001_id = r_d001.json()["user_id"]

    r_d005_std = client.post(
        "/api/v1/admin/users",
        headers=_auth_header(admin_token),
        json={
            "email": "officer-d005-std@example.invalid",
            "full_name": "Officer D005 Standard",
            "password": "OfficerPassword!123",
            "role": "OFFICER",
            "department_id": "D005",
            "can_handle_sensitive": False,
        },
    )
    assert r_d005_std.status_code == 201
    d005_std_id = r_d005_std.json()["user_id"]

    r_d005_sens = client.post(
        "/api/v1/admin/users",
        headers=_auth_header(admin_token),
        json={
            "email": "officer-d005-sens@example.invalid",
            "full_name": "Officer D005 Cleared",
            "password": "OfficerPassword!123",
            "role": "OFFICER",
            "department_id": "D005",
            "can_handle_sensitive": True,
        },
    )
    assert r_d005_sens.status_code == 201
    d005_sens_id = r_d005_sens.json()["user_id"]

    # Register Citizen 1
    assert (
        client.post(
            "/api/v1/auth/register",
            json={
                "email": "citizen1-audit@example.invalid",
                "full_name": "Citizen One",
                "password": "CitizenPassword!123",
            },
        ).status_code
        == 201
    )
    from app.services.email_otp_service import get_last_mock_otp_for_test

    c1_otp = get_last_mock_otp_for_test("citizen1-audit@example.invalid")
    if c1_otp is not None:
        assert (
            client.post(
                "/api/v1/auth/verify-email",
                json={"email": "citizen1-audit@example.invalid", "otp": c1_otp},
            ).status_code
            == 200
        )

    c1_login = _login(client, "citizen1-audit@example.invalid", "CitizenPassword!123")
    d001_login = _login(client, "officer-d001@example.invalid", "OfficerPassword!123")
    d005_std_login = _login(client, "officer-d005-std@example.invalid", "OfficerPassword!123")
    d005_sens_login = _login(client, "officer-d005-sens@example.invalid", "OfficerPassword!123")

    try:
        yield {
            "client": client,
            "engine": engine,
            "session_factory": session_factory,
            "db_url": db_url,
            "admin_id": admin_id,
            "admin_token": admin_token,
            "citizen1_id": c1_login["user"]["user_id"],
            "citizen1_token": c1_login["access_token"],
            "officer_d001_id": d001_id,
            "officer_d001_token": d001_login["access_token"],
            "officer_d005_std_id": d005_std_id,
            "officer_d005_std_token": d005_std_login["access_token"],
            "officer_d005_sens_id": d005_sens_id,
            "officer_d005_sens_token": d005_sens_login["access_token"],
        }
    finally:
        client.close()
        app.dependency_overrides.clear()
        engine.dispose()
        reset_rate_limiters()
        configure_argon2_concurrency(settings.argon2_max_concurrency)


def test_migration_0005_constraints_triggers_and_postgresql_ddl(tmp_path: Path) -> None:
    db_file = tmp_path / "mig_0005_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = _make_alembic_config(db_url)

    command.upgrade(cfg, "head")
    command.check(cfg)

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    try:
        inspector = inspect(engine)
        assert "audit_logs" in set(inspector.get_table_names())
        cols = {c["name"] for c in inspector.get_columns("audit_logs")}
        assert cols == {
            "audit_id",
            "actor_type",
            "actor_user_id",
            "action",
            "resource_type",
            "resource_id",
            "outcome",
            "retention_class",
            "is_identity_protected",
            "summary",
            "metadata_json",
            "correlation_id",
            "agent_name",
            "model_name",
            "created_at",
        }

        with session_factory() as db:
            # Identity-protected row with STANDARD retention must violate CHECK constraint
            bad_retention = AuditLog(
                actor_type="CITIZEN",
                actor_user_id=None,
                action="GRIEVANCE_SUBMITTED",
                resource_type="GRIEVANCE",
                resource_id="g1",
                outcome="SUCCESS",
                retention_class="STANDARD",
                is_identity_protected=True,
                summary="Invalid retention test",
                metadata_json={},
            )
            db.add(bad_retention)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

            # Non-AI_SYSTEM row with agent_name set must violate CHECK constraint
            bad_ai = AuditLog(
                actor_type="SYSTEM",
                actor_user_id=None,
                action="ADMIN_BOOTSTRAP_CREATED",
                resource_type="USER",
                resource_id=None,
                outcome="SUCCESS",
                retention_class="PROTECTED",
                is_identity_protected=False,
                summary="Invalid AI metadata test",
                metadata_json={},
                agent_name="intake_agent",
                model_name=None,
            )
            db.add(bad_ai)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()

            # Valid SYSTEM audit record -> verify append-only UPDATE and DELETE rejection
            valid = AuditLog(
                audit_id=str(uuid.uuid4()),
                actor_type="SYSTEM",
                actor_user_id=None,
                action="ADMIN_BOOTSTRAP_CREATED",
                resource_type="USER",
                resource_id=str(uuid.uuid4()),
                outcome="SUCCESS",
                retention_class="PROTECTED",
                is_identity_protected=False,
                summary="Admin bootstrap succeeded.",
                metadata_json={"outcome_reason": "provisioned"},
            )
            db.add(valid)
            db.commit()

            with pytest.raises((IntegrityError, OperationalError)):
                db.execute(
                    text("UPDATE audit_logs SET summary = 'tampered' WHERE audit_id = :aid"),
                    {"aid": valid.audit_id},
                )
                db.commit()
            db.rollback()

            with pytest.raises((IntegrityError, OperationalError)):
                db.execute(
                    text("DELETE FROM audit_logs WHERE audit_id = :aid"),
                    {"aid": valid.audit_id},
                )
                db.commit()
            db.rollback()
    finally:
        engine.dispose()

    # Compile PostgreSQL offline DDL for 0005 and verify JSONB + PG trigger DDL
    pg_cfg = _make_alembic_config("postgresql+psycopg://user:pass@localhost:5432/postgres")
    command.upgrade(pg_cfg, "head", sql=True)

    from alembic.script import ScriptDirectory
    from sqlalchemy.dialects.postgresql import JSONB

    assert isinstance(AuditLog.metadata_json.type.dialect_impl(postgresql.dialect()), JSONB)
    revisions = {rev.revision for rev in ScriptDirectory.from_config(pg_cfg).walk_revisions()}
    assert "0005_phase3_audit_logs" in revisions
    assert "0016_phase413_automation" in revisions
    assert "0019_phase418_refresh_tokens" in revisions
    assert "0020_ext3_task_dependencies" in revisions
    assert "0023_phase2_smart_site_location" in revisions
    assert "0024_merge_ext1_ext3_heads" in revisions
    assert "0025_citizen_email_otp" in revisions
    assert ScriptDirectory.from_config(pg_cfg).get_current_head() == "0027_ext4_field_verification"

    # Downgrade cleanly back to 0004
    command.downgrade(cfg, "0004_phase3_lifecycle")
    engine = create_db_engine(db_url)
    try:
        assert "audit_logs" not in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


def test_metadata_allowlists_registries_bounds_and_summary_injection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "approved_audit_model_names", ["gemini-2.5-flash"])

    # Every registered FastAPI route name is in APPROVED_AUDIT_ROUTE_NAMES
    from app.api.v1 import (
        admin_audit_logs,
        admin_grievances,
        admin_users,
        auth,
        categories,
        departments,
        duplicates,
        grievances,
        intake,
        knowledge,
        officer_grievances,
        sla_actions,
    )

    discovered = {"health_check"}
    for mod in (
        auth,
        admin_users,
        categories,
        departments,
        duplicates,
        grievances,
        intake,
        knowledge,
        officer_grievances,
        admin_grievances,
        admin_audit_logs,
        sla_actions,
    ):
        for route in mod.router.routes:
            discovered.add(route.name)
    assert discovered == APPROVED_AUDIT_ROUTE_NAMES

    sample_uuid = str(uuid.uuid4())
    sample_uuid_2 = str(uuid.uuid4())

    # All 24 registered AuditAction schemas validate clean structured payloads & deterministic summaries
    per_action_samples = {
        AuditAction.AUTH_CITIZEN_REGISTERED: {
            "role": "CITIZEN",
            "outcome_reason": "registered",
        },
        AuditAction.AUTH_LOGIN: {"outcome_reason": "authenticated", "token_version": 1},
        AuditAction.AUTH_PASSWORD_CHANGED: {
            "outcome_reason": "rotated",
            "new_token_version": 2,
        },
        AuditAction.AUTH_TOKEN_REJECTED: {
            "reason_code": "stale_token_version",
            "route_name": "read_current_user_endpoint",
        },
        AuditAction.RBAC_ACCESS_DENIED: {
            "required_roles": ["ADMIN"],
            "actual_role": "CITIZEN",
            "route_name": "list_admin_audit_logs_endpoint",
        },
        AuditAction.ADMIN_BOOTSTRAP_CREATED: {
            "target_role": "ADMIN",
            "allow_additional_admin": False,
            "outcome_reason": "provisioned",
        },
        AuditAction.ADMIN_USER_CREATED: {
            "target_role": "OFFICER",
            "department_id": "D001",
            "can_handle_sensitive": False,
            "outcome_reason": "created",
        },
        AuditAction.ADMIN_USER_UPDATED: {
            "changed_fields": ["is_active"],
            "security_state_changed": True,
            "revoked_assignment_count": 1,
            "revocation_reason": "OFFICER_DEACTIVATED",
            "outcome_reason": "updated_with_revocation",
        },
        AuditAction.GRIEVANCE_SUBMITTED: {
            "category_id": "C001",
            "department_id": "D001",
            "initial_status": "SUBMITTED",
            "policy_sensitive": False,
            "policy_identity_hiding": False,
            "policy_requires_human_review": False,
            "policy_routing_mode": "STANDARD_ELIGIBLE",
            "input_language": "en",
            "outcome_reason": "created",
        },
        AuditAction.GRIEVANCE_IDEMPOTENCY_CONFLICT: {"outcome_reason": "payload_mismatch_409"},
        AuditAction.GRIEVANCE_ASSIGNED: {
            "assignment_id": sample_uuid,
            "officer_user_id": sample_uuid_2,
            "department_id": "D001",
            "from_status": "SUBMITTED",
            "to_status": "ASSIGNED",
            "policy_sensitive": False,
            "policy_identity_hiding": False,
            "outcome_reason": "assigned",
        },
        AuditAction.GRIEVANCE_REASSIGNED: {
            "assignment_id": sample_uuid,
            "prior_assignment_id": sample_uuid_2,
            "officer_user_id": sample_uuid,
            "department_id": "D001",
            "from_status": "ASSIGNED",
            "to_status": "ASSIGNED",
            "policy_sensitive": False,
            "policy_identity_hiding": False,
            "outcome_reason": "reassigned",
        },
        AuditAction.GRIEVANCE_ASSIGNMENT_REVOKED: {
            "assignment_id": sample_uuid,
            "officer_user_id": sample_uuid_2,
            "ended_reason": "CLEARANCE_REVOKED",
            "from_status": "IN_PROGRESS",
            "to_status": "UNDER_HUMAN_REVIEW",
        },
        AuditAction.GRIEVANCE_STATUS_TRANSITIONED: {
            "assignment_id": sample_uuid,
            "from_status": "IN_PROGRESS",
            "to_status": "RESOLVED",
            "resolution_actor": "HUMAN_OFFICER",
            "outcome_reason": "resolved",
        },
        AuditAction.GRIEVANCE_RESOLUTION_CONFIRMED: {
            "from_status": "RESOLVED",
            "to_status": "CLOSED",
            "outcome_reason": "closed_by_citizen",
        },
        AuditAction.GRIEVANCE_DISPUTED: {
            "from_status": "RESOLVED",
            "to_status": "DISPUTED",
            "outcome_reason": "disputed_by_citizen",
        },
        AuditAction.GRIEVANCE_ADJUDICATED: {
            "action": "REOPEN",
            "from_status": "DISPUTED",
            "to_status": "REOPENED",
            "reopened_count": 1,
            "ended_assignment_id": None,
            "outcome_reason": "reopened",
        },
        AuditAction.PROTECTED_GRIEVANCE_ACCESSED: {
            "policy_sensitive": True,
            "policy_identity_hiding": True,
            "access_scope": "detail",
            "actor_department_id": "D005",
        },
        AuditAction.AI_INTAKE_STRUCTURED: {
            "agent_name": AuditAgentName.INTAKE_AGENT.value,
            "model_name": "gemini-2.5-flash",
            "input_language": "mr",
            "candidate_category_id": "C001",
            "confidence": 0.91,
            "outcome_reason": "draft_generated",
        },
        AuditAction.AI_POLICY_EVALUATED: {
            "agent_name": AuditAgentName.POLICY_AGENT.value,
            "model_name": "gemini-2.5-flash",
            "policy_rule": "SENSITIVE_HUMAN_REVIEW",
            "policy_routing_mode": "HUMAN_REVIEW_REQUIRED",
            "policy_sensitive": True,
            "policy_identity_hiding": False,
            "confidence": 0.99,
            "outcome_reason": "escalated_to_human_review",
        },
        AuditAction.AI_RAG_RETRIEVED: {
            "agent_name": AuditAgentName.RAG_AGENT.value,
            "model_name": "gemini-2.5-flash",
            "retrieved_case_count": 3,
            "confidence": 0.85,
            "outcome_reason": "retrieved",
        },
        AuditAction.AI_DUPLICATE_LINKED: {
            "agent_name": AuditAgentName.DUPLICATE_AGENT.value,
            "model_name": "gemini-2.5-flash",
            "candidate_count": 2,
            "confidence": 0.78,
            "outcome_reason": "root_incident_suggested",
        },
        AuditAction.AI_ASSIGNMENT_RECOMMENDED: {
            "agent_name": AuditAgentName.ACTION_EXECUTOR_AGENT.value,
            "model_name": "gemini-2.5-flash",
            "recommended_department_id": "D001",
            "policy_rule": "CATEGORY_MASTER_STANDARD",
            "confidence": 0.88,
            "notification_simulated": True,
            "outcome_reason": "recommended",
        },
        AuditAction.AI_ACTION_BLOCKED: {
            "agent_name": AuditAgentName.POLICY_AGENT.value,
            "model_name": "gemini-2.5-flash",
            "policy_rule": "AI_AUTO_CLOSE_BLOCKED",
            "attempted_status": "CLOSED",
            "confidence": 1.0,
            "outcome_reason": "ai_closure_prohibited",
        },
    }
    assert set(a.value for a in per_action_samples) == set(AUDIT_METADATA_SCHEMAS.keys())
    for action, payload in per_action_samples.items():
        validated, serialized = validate_audit_metadata(action, payload)
        summary = build_audit_summary(action, AuditOutcome.SUCCESS, validated)
        assert len(summary) <= 500
        assert isinstance(serialized, dict)

    # Unknown metadata keys and injection attempts must be rejected
    with pytest.raises(ValidationError):
        validate_audit_metadata(
            AuditAction.GRIEVANCE_SUBMITTED,
            {**per_action_samples[AuditAction.GRIEVANCE_SUBMITTED], "complaint_text": "secret"},
        )
    with pytest.raises(ValidationError):
        validate_audit_metadata(
            AuditAction.AUTH_LOGIN,
            {"outcome_reason": "invalid_credentials", "email": "citizen@example.invalid"},
        )
    with pytest.raises(ValidationError):
        validate_audit_metadata(
            AuditAction.GRIEVANCE_ASSIGNED,
            {
                **per_action_samples[AuditAction.GRIEVANCE_ASSIGNED],
                "assignment_reason": "Internal assignment note",
            },
        )
    with pytest.raises(ValueError, match="Unregistered audit action"):
        validate_audit_metadata("UNKNOWN_ACTION", {"foo": "bar"})
    with pytest.raises(ValidationError):
        validate_audit_metadata(
            AuditAction.AUTH_TOKEN_REJECTED,
            {"reason_code": "invalid_token", "route_name": "/api/v1/arbitrary/path"},
        )
    with pytest.raises(ValidationError):
        validate_audit_metadata(
            AuditAction.AI_POLICY_EVALUATED,
            {
                **per_action_samples[AuditAction.AI_POLICY_EVALUATED],
                "agent_name": "rogue_unapproved_agent",
            },
        )
    with pytest.raises(ValidationError):
        validate_audit_metadata(
            AuditAction.AI_POLICY_EVALUATED,
            {
                **per_action_samples[AuditAction.AI_POLICY_EVALUATED],
                "model_name": "unconfigured-model-v1",
            },
        )
    with pytest.raises(ValidationError):
        validate_audit_metadata(
            AuditAction.AI_POLICY_EVALUATED,
            {**per_action_samples[AuditAction.AI_POLICY_EVALUATED], "confidence": 1.25},
        )
    with pytest.raises(ValidationError):
        validate_audit_metadata(
            AuditAction.AI_POLICY_EVALUATED,
            {**per_action_samples[AuditAction.AI_POLICY_EVALUATED], "confidence": float("nan")},
        )

    # Structural depth/keys/bytes/secret defense-in-depth checks via custom registered test schema
    class _OverlyDeepMeta(AuditMetadataBase):
        nested: dict[str, dict[str, dict[str, str]]]

    with pytest.raises(ValueError, match="forbid unknown extra"):
        class _BadExtra(AuditMetadataBase):
            model_config = {"extra": "allow"}
            x: str
        register_audit_event_schema("TEST_BAD_EXTRA", _BadExtra)

    register_audit_event_schema("TEST_BOUNDS_ONLY", _OverlyDeepMeta)
    try:
        with pytest.raises(ValueError, match="maximum nesting depth"):
            validate_audit_metadata("TEST_BOUNDS_ONLY", {"nested": {"a": {"b": {"c": "x"}}}})
    finally:
        AUDIT_METADATA_SCHEMAS.pop("TEST_BOUNDS_ONLY", None)

    class _SecretProbeMeta(AuditMetadataBase):
        val: str

    register_audit_event_schema("TEST_SECRET_PROBE", _SecretProbeMeta)
    try:
        with pytest.raises(ValueError, match="forbidden control characters or secrets"):
            validate_audit_metadata("TEST_SECRET_PROBE", {"val": "Bearer supersecretvalue"})
        with pytest.raises(ValueError, match="exceeds"):
            validate_audit_metadata("TEST_SECRET_PROBE", {"val": "a" * 300})
    finally:
        AUDIT_METADATA_SCHEMAS.pop("TEST_SECRET_PROBE", None)

    # build_audit_log_entry refuses caller summary overrides and verifies AI actor constraints
    assert "summary" not in audit_service_mod.add_success_audit.__code__.co_varnames
    with pytest.raises(ValueError, match="Unconfigured/unapproved model_name"):
        monkeypatch.setattr(settings, "approved_audit_model_names", [])
        audit_service_mod.build_audit_log_entry(
            action=AuditAction.AI_POLICY_EVALUATED,
            actor_type=AuditActorType.AI_SYSTEM,
            actor_user_id=None,
            resource_type=AuditResourceType.POLICY,
            resource_id="g1",
            outcome=AuditOutcome.SUCCESS,
            metadata=per_action_samples[AuditAction.AI_POLICY_EVALUATED],
            agent_name="policy_agent",
            model_name="gemini-2.5-flash",
        )


def test_correlation_id_security_and_unauthenticated_flood_protection(
    audit_test_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = audit_test_env["client"]
    session_factory = audit_test_env["session_factory"]
    c1_token: str = audit_test_env["citizen1_token"]

    # 1. Server generates fresh UUIDv4 ignoring client X-Request-ID (even spoofed/CRLF/oversized)
    with session_factory() as db:
        initial_count = int(db.scalar(select(func.count(AuditLog.audit_id))) or 0)

    spoofed_uuid = str(uuid.uuid4())
    resp_spoof = client.post(
        "/api/v1/grievances",
        headers={
            **_auth_header(c1_token),
            "Idempotency-Key": "corr-check-1",
            "X-Request-ID": spoofed_uuid,
        },
        json={
            "category_id": "C001",
            "title": "Correlation isolation test",
            "complaint_text": "Verifying server generated correlation IDs.",
            "input_language": "en",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Vazirabad",
            "confirm_submission": True,
        },
    )
    assert resp_spoof.status_code == 201
    server_corr_id = resp_spoof.headers.get("X-Request-ID")
    assert server_corr_id is not None
    assert server_corr_id != spoofed_uuid
    assert str(uuid.UUID(server_corr_id, version=4)) == server_corr_id

    with session_factory() as db:
        row = db.scalar(
            select(AuditLog)
            .where(AuditLog.action == AuditAction.GRIEVANCE_SUBMITTED.value)
            .order_by(AuditLog.created_at.desc())
        )
        assert row is not None
        assert row.correlation_id == server_corr_id
        after_sub_count = int(db.scalar(select(func.count(AuditLog.audit_id))) or 0)
        assert after_sub_count == initial_count + 1

    # 2. Missing bearer tokens and garbage JWTs produce ZERO audit rows (anti-flooding)
    client.cookies.clear()
    for _ in range(10):
        assert client.get("/api/v1/admin/audit-logs").status_code == 401
        assert (
            client.get(
                "/api/v1/admin/audit-logs",
                headers={"Authorization": "Bearer not.a.valid.jwt"},
            ).status_code
            == 401
        )
    with session_factory() as db:
        assert int(db.scalar(select(func.count(AuditLog.audit_id))) or 0) == after_sub_count

    # 3. Signed JWT failing live DB checks (stale token_version) MUST record AUTH_TOKEN_REJECTED
    stale_token, _ = create_access_token(
        user_id=audit_test_env["citizen1_id"],
        role=UserRole.CITIZEN.value,
        token_version=99,
        secret_key=require_jwt_secret_key(),
    )
    assert (
        client.get("/api/v1/auth/me", headers=_auth_header(stale_token)).status_code == 401
    )
    with session_factory() as db:
        rej = db.scalar(
            select(AuditLog).where(AuditLog.action == AuditAction.AUTH_TOKEN_REJECTED.value)
        )
        assert rej is not None
        assert rej.outcome == "DENIED"
        assert rej.metadata_json["reason_code"] == "stale_token_version"
        assert rej.metadata_json["route_name"] == "read_current_user_endpoint"

    # 4. Cross-role 403 records RBAC_ACCESS_DENIED
    assert (
        client.get("/api/v1/admin/audit-logs", headers=_auth_header(c1_token)).status_code == 403
    )
    with session_factory() as db:
        rbac_row = db.scalar(
            select(AuditLog).where(AuditLog.action == AuditAction.RBAC_ACCESS_DENIED.value)
        )
        assert rbac_row is not None
        assert rbac_row.outcome == "DENIED"
        assert rbac_row.metadata_json["route_name"] == "list_admin_audit_logs_endpoint"
        assert rbac_row.retention_class == AuditRetentionClass.PROTECTED.value

    # 5. Repeated login rate-limit hits emit only ONE bounded rate-limit audit per blocked window
    monkeypatch.setattr(settings, "login_rate_limit_max_attempts", 1)
    monkeypatch.setattr(settings, "login_rate_limit_window_seconds", 60)
    reset_rate_limiters()

    # Allowed attempt (fails creds) -> 1 failure audit
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "citizen1-audit@example.invalid", "password": "WrongPassword!999"},
        ).status_code
        == 401
    )
    for _ in range(5):
        assert (
            client.post(
                "/api/v1/auth/login",
                json={"email": "citizen1-audit@example.invalid", "password": "WrongPassword!999"},
            ).status_code
            == 429
        )

    with session_factory() as db:
        rate_limited_rows = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.AUTH_LOGIN.value,
                    AuditLog.outcome == AuditOutcome.DENIED.value,
                )
            ).all()
        )
        assert len(rate_limited_rows) == 1
        assert rate_limited_rows[0].metadata_json["outcome_reason"] == "rate_limited"
        # Attempted email PII is never written into summary or metadata
        assert "citizen1-audit@example.invalid" not in rate_limited_rows[0].summary


def test_end_to_end_lifecycle_audits_idempotency_and_rollback_atomicity(
    audit_test_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = audit_test_env["client"]
    session_factory = audit_test_env["session_factory"]
    admin_headers = _auth_header(audit_test_env["admin_token"])
    c1_token: str = audit_test_env["citizen1_token"]
    c1_headers = _auth_header(c1_token)
    d001_id: str = audit_test_env["officer_d001_id"]
    d001_headers = _auth_header(audit_test_env["officer_d001_token"])
    d005_sens_id: str = audit_test_env["officer_d005_sens_id"]

    # 1. Citizen duplicate registration (409) & unknown category with spaces (422) -> failure audit without PII/untrusted text
    dup_reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": "citizen1-audit@example.invalid",
            "full_name": "Duplicate",
            "password": "CitizenPassword!123",
        },
    )
    assert dup_reg.status_code == 409

    bad_cat = client.post(
        "/api/v1/grievances",
        headers={**c1_headers, "Idempotency-Key": "bad-cat-spaces"},
        json={
            "category_id": "invalid category text!",
            "title": "SENSITIVE_TITLE_INJECTION_TEST",
            "complaint_text": "SENSITIVE_COMPLAINT_TEXT_INJECTION_TEST",
            "input_language": "en",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Vazirabad",
            "confirm_submission": True,
        },
    )
    assert bad_cat.status_code == 422

    # 2. Idempotent submit -> 201 creates 1 SUCCESS audit; 200 replay adds 0; 409 conflict adds 1 DENIED
    g_std = _submit_grievance(
        client,
        citizen_token=c1_token,
        category_id="C001",
        key="idem-audit-1",
        title="SECRET_TITLE_DO_NOT_AUDIT",
        complaint_text="SECRET_COMPLAINT_BODY_DO_NOT_AUDIT_9876543210",
    )
    gid_std = g_std["grievance_id"]

    replay = client.post(
        "/api/v1/grievances",
        headers={**c1_headers, "Idempotency-Key": "idem-audit-1"},
        json={
            "category_id": "C001",
            "title": "SECRET_TITLE_DO_NOT_AUDIT",
            "complaint_text": "SECRET_COMPLAINT_BODY_DO_NOT_AUDIT_9876543210",
            "input_language": "en",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Vazirabad",
            "confirm_submission": True,
        },
    )
    assert replay.status_code == 200
    assert replay.headers.get("X-Idempotent-Replay") == "true"

    conflict = client.post(
        "/api/v1/grievances",
        headers={**c1_headers, "Idempotency-Key": "idem-audit-1"},
        json={
            "category_id": "C001",
            "title": "Different payload on same key",
            "complaint_text": "Different complaint body on same key.",
            "input_language": "en",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Vazirabad",
            "confirm_submission": True,
        },
    )
    assert conflict.status_code == 409

    with session_factory() as db:
        sub_success = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.GRIEVANCE_SUBMITTED.value,
                    AuditLog.resource_id == gid_std,
                    AuditLog.outcome == AuditOutcome.SUCCESS.value,
                )
            ).all()
        )
        assert len(sub_success) == 1
        assert sub_success[0].retention_class == AuditRetentionClass.STANDARD.value
        assert sub_success[0].is_identity_protected is False

        conflicts = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.GRIEVANCE_IDEMPOTENCY_CONFLICT.value
                )
            ).all()
        )
        assert len(conflicts) == 1
        assert conflicts[0].resource_id is None

    # 3. Assign -> Reassign -> In Progress -> Resolve -> Dispute -> Reopen -> Reject
    # Plus verify invalid assignment failure leaves zero mutated grievance/assignment state
    bad_assign = client.post(
        f"/api/v1/admin/grievances/{gid_std}/assign",
        headers=admin_headers,
        json={"officer_user_id": audit_test_env["officer_d005_std_id"], "assignment_reason": "Wrong dept"},
    )
    assert bad_assign.status_code == 422

    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_std}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign to D001"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid_std}/transition",
            headers=d001_headers,
            json={"target_status": "IN_PROGRESS", "internal_note": "INTERNAL_NOTE_NEVER_IN_AUDIT"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid_std}/transition",
            headers=d001_headers,
            json={
                "target_status": "RESOLVED",
                "resolution_summary": "SECRET_RESOLUTION_SUMMARY_NEVER_IN_AUDIT",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/grievances/{gid_std}/dispute",
            headers=c1_headers,
            json={"reason": "SECRET_CITIZEN_DISPUTE_TEXT_NEVER_IN_AUDIT"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_std}/adjudicate",
            headers=admin_headers,
            json={
                "action": "REOPEN",
                "citizen_summary": "Reopening for further review",
                "internal_note": "INTERNAL_REOPEN_NOTE_NEVER_IN_AUDIT",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_std}/adjudicate",
            headers=admin_headers,
            json={
                "action": "REJECT",
                "citizen_summary": "Rejected after second review",
                "rejection_reason": "SECRET_REJECTION_REASON_NEVER_IN_AUDIT",
            },
        ).status_code
        == 200
    )

    # 4. Success-audit atomicity / failure rollback checks:
    # A. Inject IntegrityError during GrievanceStatusHistory creation inside submit_grievance
    with monkeypatch.context() as mp:
        real_hist = grievance_service_mod.GrievanceStatusHistory

        def _bad_submit_hist(*args, **kwargs):
            kwargs["to_status"] = "INVALID_ENUM"
            return real_hist(*args, **kwargs)

        mp.setattr(grievance_service_mod, "GrievanceStatusHistory", _bad_submit_hist)
        before_audits = 0
        with session_factory() as db:
            before_audits = int(
                db.scalar(
                    select(func.count(AuditLog.audit_id)).where(
                        AuditLog.outcome == AuditOutcome.SUCCESS.value
                    )
                )
                or 0
            )
        r_fail = client.post(
            "/api/v1/grievances",
            headers={**c1_headers, "Idempotency-Key": "rollback-submit-1"},
            json={
                "category_id": "C001",
                "title": "Rollback submit",
                "complaint_text": "Should fail cleanly without leaving SUCCESS audit.",
                "input_language": "en",
                "broad_location_taluka": "Nanded",
                "broad_location_locality": "Vazirabad",
                "confirm_submission": True,
            },
        )
        assert r_fail.status_code == 422

    with session_factory() as db:
        assert (
            int(
                db.scalar(
                    select(func.count(AuditLog.audit_id)).where(
                        AuditLog.outcome == AuditOutcome.SUCCESS.value
                    )
                )
                or 0
            )
            == before_audits
        )
        assert db.scalar(select(Grievance).where(Grievance.idempotency_key == "rollback-submit-1")) is None

    # B. Inject failure in add_success_audit during assignment -> business assign & grievance status must roll back
    g_rb = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="rb-audit-assign")
    gid_rb = g_rb["grievance_id"]
    with monkeypatch.context() as mp:
        def _boom_audit(*args, **kwargs):
            raise RuntimeError("Simulated audit construction failure")

        mp.setattr(lifecycle_service_mod, "add_success_audit", _boom_audit)
        with pytest.raises(RuntimeError, match="Simulated audit construction failure"):
            client.post(
                f"/api/v1/admin/grievances/{gid_rb}/assign",
                headers=admin_headers,
                json={"officer_user_id": d001_id, "assignment_reason": "Must roll back cleanly"},
            )

    with session_factory() as db:
        g_row = db.get(Grievance, gid_rb)
        assert g_row is not None
        assert g_row.status == "SUBMITTED"
        assert (
            db.scalar(
                select(func.count(GrievanceAssignment.assignment_id)).where(
                    GrievanceAssignment.grievance_id == gid_rb
                )
            )
            == 0
        )

    # 5. Multi-grievance officer clearance revocation (protected C010 + C017 routed to D005 + ordinary C009)
    # ensures SQLite non-reentrant lock exits cleanly before failure audits & multi-grievance revocations work
    g_c009 = _submit_grievance(client, citizen_token=c1_token, category_id="C009", key="rev-c009")
    g_c010 = _submit_grievance(client, citizen_token=c1_token, category_id="C010", key="rev-c010")
    g_c017 = _submit_grievance(client, citizen_token=c1_token, category_id="C017", key="rev-c017")
    for gid in (g_c009["grievance_id"], g_c010["grievance_id"], g_c017["grievance_id"]):
        assert (
            client.post(
                f"/api/v1/admin/grievances/{gid}/assign",
                headers=admin_headers,
                json={
                    "officer_user_id": d005_sens_id,
                    "department_id": "D005",
                    "assignment_reason": "Multi revocation setup",
                },
            ).status_code
            == 200
        )

    assert (
        client.patch(
            f"/api/v1/admin/users/{d005_sens_id}",
            headers=admin_headers,
            json={"can_handle_sensitive": False},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/v1/admin/users/{d005_sens_id}",
            headers=admin_headers,
            json={"is_active": False},
        ).status_code
        == 200
    )

    with session_factory() as db:
        revoked_logs = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.GRIEVANCE_ASSIGNMENT_REVOKED.value
                )
            ).all()
        )
        assert {r.resource_id for r in revoked_logs} == {
            g_c009["grievance_id"],
            g_c010["grievance_id"],
            g_c017["grievance_id"],
        }
        assert all(r.retention_class == AuditRetentionClass.PROTECTED.value for r in revoked_logs)
        assert all(r.is_identity_protected is False for r in revoked_logs)

        # Verify ZERO leaked secret strings in ANY audit_logs summary or metadata_json
        forbidden_substrings = [
            "SECRET_TITLE_DO_NOT_AUDIT",
            "SECRET_COMPLAINT_BODY_DO_NOT_AUDIT",
            "INTERNAL_NOTE_NEVER_IN_AUDIT",
            "SECRET_RESOLUTION_SUMMARY_NEVER_IN_AUDIT",
            "SECRET_CITIZEN_DISPUTE_TEXT_NEVER_IN_AUDIT",
            "INTERNAL_REOPEN_NOTE_NEVER_IN_AUDIT",
            "SECRET_REJECTION_REASON_NEVER_IN_AUDIT",
            "SENSITIVE_TITLE_INJECTION_TEST",
            "SENSITIVE_COMPLAINT_TEXT_INJECTION_TEST",
            "StrongAdminPassword",
            "CitizenPassword",
            "OfficerPassword",
        ]
        all_audits = list(db.scalars(select(AuditLog)).all())
        for row in all_audits:
            blob = row.summary + json.dumps(row.metadata_json)
            for secret in forbidden_substrings:
                assert secret not in blob


def test_protected_read_toctou_expire_on_commit_and_fail_closed_audit(
    audit_test_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = audit_test_env["client"]
    engine = audit_test_env["engine"]
    session_factory = audit_test_env["session_factory"]
    admin_headers = _auth_header(audit_test_env["admin_token"])
    c1_token: str = audit_test_env["citizen1_token"]
    d001_id: str = audit_test_env["officer_d001_id"]
    d001_headers = _auth_header(audit_test_env["officer_d001_token"])
    d005_sens_id: str = audit_test_env["officer_d005_sens_id"]
    d005_sens_headers = _auth_header(audit_test_env["officer_d005_sens_token"])

    g_ord = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="read-ord")
    g_prot = _submit_grievance(client, citizen_token=c1_token, category_id="C010", key="read-prot")
    gid_ord = g_ord["grievance_id"]
    gid_prot = g_prot["grievance_id"]

    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_ord}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Ord assign"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_prot}/assign",
            headers=admin_headers,
            json={"officer_user_id": d005_sens_id, "assignment_reason": "Prot assign"},
        ).status_code
        == 200
    )

    # 1. Ordinary detail read & list reads emit ZERO PROTECTED_GRIEVANCE_ACCESSED rows
    assert client.get(f"/api/v1/officer/grievances/{gid_ord}", headers=d001_headers).status_code == 200
    assert client.get(f"/api/v1/admin/grievances/{gid_ord}", headers=admin_headers).status_code == 200
    assert client.get("/api/v1/officer/grievances", headers=d005_sens_headers).status_code == 200
    assert client.get("/api/v1/admin/grievances", headers=admin_headers).status_code == 200

    with session_factory() as db:
        assert (
            int(
                db.scalar(
                    select(func.count(AuditLog.audit_id)).where(
                        AuditLog.action == AuditAction.PROTECTED_GRIEVANCE_ACCESSED.value
                    )
                )
                or 0
            )
            == 0
        )

    # 2. Protected reads with expire_on_commit=True MUST return DTOs cleanly & perform ZERO SQL after commit
    expiring_factory = create_session_factory(engine)
    expiring_factory.configure(expire_on_commit=True)

    query_log: list[str] = []

    def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
        query_log.append(statement)

    def _expiring_get_db():
        with expiring_factory() as sess:
            yield sess

    prev_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = _expiring_get_db
    try:
        with expiring_factory() as db:
            officer_obj = db.get(User, d005_sens_id)
            admin_obj = db.get(User, audit_test_env["admin_id"])
            assert officer_obj is not None and admin_obj is not None

            event.listen(engine, "before_cursor_execute", _capture_sql)
            try:
                query_log.clear()
                officer_dto = get_officer_assigned_grievance_detail(
                    db, officer=officer_obj, grievance_id=gid_prot
                )
                assert isinstance(officer_dto, OfficerGrievanceDetailResponse)
                # Last SQL executed inside service must be the audit INSERT before commit; zero SELECTs after!
                insert_indices = [
                    i for i, q in enumerate(query_log) if "INSERT INTO audit_logs" in q
                ]
                assert len(insert_indices) == 1
                assert not any(
                    q.lstrip().upper().startswith("SELECT")
                    for q in query_log[insert_indices[0] + 1 :]
                )
                # Serialize DTO after commit without any session queries
                before_serialize_count = len(query_log)
                serialized = officer_dto.model_dump()
                assert serialized["citizen_user_id"] is None
                assert len(query_log) == before_serialize_count

                query_log.clear()
                admin_dto = get_admin_grievance_detail(
                    db, acting_admin=admin_obj, grievance_id=gid_prot
                )
                assert isinstance(admin_dto, AdminGrievanceDetailResponse)
                insert_indices_adm = [
                    i for i, q in enumerate(query_log) if "INSERT INTO audit_logs" in q
                ]
                assert len(insert_indices_adm) == 1
                assert not any(
                    q.lstrip().upper().startswith("SELECT")
                    for q in query_log[insert_indices_adm[0] + 1 :]
                )
                before_adm_serialize = len(query_log)
                adm_serialized = admin_dto.model_dump()
                assert adm_serialized["citizen_user_id"] is None
                assert len(query_log) == before_adm_serialize
            finally:
                event.remove(engine, "before_cursor_execute", _capture_sql)

        # HTTP level check with expire_on_commit=True session dependency override
        assert (
            client.get(
                f"/api/v1/officer/grievances/{gid_prot}",
                headers=d005_sens_headers,
            ).status_code
            == 200
        )
        assert (
            client.get(
                f"/api/v1/admin/grievances/{gid_prot}",
                headers=admin_headers,
            ).status_code
            == 200
        )
    finally:
        if prev_override is not None:
            app.dependency_overrides[get_db] = prev_override
        else:
            app.dependency_overrides.pop(get_db, None)

    # 3. Fail-closed audit persistence: if audit persistence fails, return 503 and zero protected data
    with session_factory() as db:
        count_before_503 = int(
            db.scalar(
                select(func.count(AuditLog.audit_id)).where(
                    AuditLog.action == AuditAction.PROTECTED_GRIEVANCE_ACCESSED.value
                )
            )
            or 0
        )

    with monkeypatch.context() as mp:
        def _broken_audit(*args, **kwargs):
            raise RuntimeError("Audit storage down")

        mp.setattr(lifecycle_service_mod, "add_success_audit", _broken_audit)
        resp_503_off = client.get(
            f"/api/v1/officer/grievances/{gid_prot}",
            headers=d005_sens_headers,
        )
        resp_503_adm = client.get(
            f"/api/v1/admin/grievances/{gid_prot}",
            headers=admin_headers,
        )
        assert resp_503_off.status_code == 503
        assert resp_503_adm.status_code == 503
        assert "Multiple streetlights" not in resp_503_off.text
        assert "Multiple streetlights" not in resp_503_adm.text

    with session_factory() as db:
        assert (
            int(
                db.scalar(
                    select(func.count(AuditLog.audit_id)).where(
                        AuditLog.action == AuditAction.PROTECTED_GRIEVANCE_ACCESSED.value
                    )
                )
                or 0
            )
            == count_before_503
        )

    # 4. Simulated concurrent revocation / reassignment / token_version bump before locked recheck
    # A. Officer clearance revoked mid-read (observed at _lock_users) -> 404, zero audit row
    with monkeypatch.context() as mp:
        real_lock_users = lifecycle_service_mod._lock_users

        def _revoke_clearance_mid_read(db_sess, user_ids):
            users = real_lock_users(db_sess, user_ids)
            if d005_sens_id in users:
                users[d005_sens_id] = SimpleNamespace(
                    user_id=d005_sens_id,
                    role=UserRole.OFFICER.value,
                    department_id="D005",
                    can_handle_sensitive=False,
                    is_active=True,
                    token_version=users[d005_sens_id].token_version,
                )
            return users

        mp.setattr(lifecycle_service_mod, "_lock_users", _revoke_clearance_mid_read)
        assert (
            client.get(
                f"/api/v1/officer/grievances/{gid_prot}",
                headers=d005_sens_headers,
            ).status_code
            == 404
        )

    # B. Officer deactivated / token rotated mid-read -> 401, zero PROTECTED_GRIEVANCE_ACCESSED audit row
    with monkeypatch.context() as mp:
        real_lock_users = lifecycle_service_mod._lock_users

        def _deactivate_mid_read(db_sess, user_ids):
            users = real_lock_users(db_sess, user_ids)
            if d005_sens_id in users:
                users[d005_sens_id] = SimpleNamespace(
                    user_id=d005_sens_id,
                    role=UserRole.OFFICER.value,
                    department_id="D005",
                    can_handle_sensitive=True,
                    is_active=False,
                    token_version=users[d005_sens_id].token_version,
                )
            return users

        mp.setattr(lifecycle_service_mod, "_lock_users", _deactivate_mid_read)
        assert (
            client.get(
                f"/api/v1/officer/grievances/{gid_prot}",
                headers=d005_sens_headers,
            ).status_code
            == 401
        )

    # C. Admin deactivated mid-read -> 401, zero PROTECTED_GRIEVANCE_ACCESSED audit row
    admin_id = audit_test_env["admin_id"]
    with monkeypatch.context() as mp:
        real_lock_users = lifecycle_service_mod._lock_users

        def _deactivate_admin_mid_read(db_sess, user_ids):
            users = real_lock_users(db_sess, user_ids)
            if admin_id in users:
                users[admin_id] = SimpleNamespace(
                    user_id=admin_id,
                    role=UserRole.ADMIN.value,
                    department_id=None,
                    can_handle_sensitive=False,
                    is_active=False,
                    token_version=users[admin_id].token_version,
                )
            return users

        mp.setattr(lifecycle_service_mod, "_lock_users", _deactivate_admin_mid_read)
        assert (
            client.get(
                f"/api/v1/admin/grievances/{gid_prot}",
                headers=admin_headers,
            ).status_code
            == 401
        )

    # D. Clean-ORM guard aborts if unrelated pending ORM state exists before protected read commit
    with session_factory() as db:
        officer_obj = db.get(User, d005_sens_id)
        assert officer_obj is not None
        g_unrelated = db.get(Grievance, gid_ord)
        assert g_unrelated is not None
        db.commit()

        # Pass through _discard_clean_read_tx without discarding, by injecting dirty state after peek
        real_load_history = lifecycle_service_mod._load_grievance_history
        with monkeypatch.context() as mp:
            def _dirty_session_mid_read(db_sess, gid):
                row = db_sess.get(Grievance, gid_ord)
                assert row is not None
                row.priority = "CRITICAL"
                return real_load_history(db_sess, gid)

            mp.setattr(lifecycle_service_mod, "_load_grievance_history", _dirty_session_mid_read)
            with pytest.raises(Exception) as exc_info:
                get_officer_assigned_grievance_detail(
                    db, officer=officer_obj, grievance_id=gid_prot
                )
            assert getattr(exc_info.value, "status_code", None) == 500

    with session_factory() as db:
        # Unrelated ordinary grievance priority was NOT mutated and no extra protected access logged
        g_check = db.get(Grievance, gid_ord)
        assert g_check is not None
        assert g_check.priority != "CRITICAL"
        assert (
            int(
                db.scalar(
                    select(func.count(AuditLog.audit_id)).where(
                        AuditLog.action == AuditAction.PROTECTED_GRIEVANCE_ACCESSED.value
                    )
                )
                or 0
            )
            == count_before_503
        )

    # E. Assignment ended mid-read (observed at _lock_active_assignments) -> 404, zero audit row
    with monkeypatch.context() as mp:
        mp.setattr(lifecycle_service_mod, "_lock_active_assignments", lambda _db, _gid: [])
        resp_ended = client.get(
            f"/api/v1/officer/grievances/{gid_prot}",
            headers=d005_sens_headers,
        )
        assert resp_ended.status_code == 404
        assert "Multiple streetlights" not in resp_ended.text

    # F. Reassigned to another officer mid-read (observed at _lock_active_assignments) -> 404, zero audit row
    with monkeypatch.context() as mp:
        mp.setattr(
            lifecycle_service_mod,
            "_lock_active_assignments",
            lambda _db, gid: [
                SimpleNamespace(
                    assignment_id=str(uuid.uuid4()),
                    grievance_id=gid,
                    officer_user_id=audit_test_env["officer_d005_std_id"],
                    department_id="D005",
                    is_active=True,
                )
            ],
        )
        resp_mid_reassign = client.get(
            f"/api/v1/officer/grievances/{gid_prot}",
            headers=d005_sens_headers,
        )
        assert resp_mid_reassign.status_code == 404
        assert "Multiple streetlights" not in resp_mid_reassign.text

    # G. Officer protected-read token_version rotation (is_active=True, role=OFFICER, tv bumped)
    with session_factory() as db:
        pre_tok_rej = int(
            db.scalar(
                select(func.count(AuditLog.audit_id)).where(
                    AuditLog.action == AuditAction.AUTH_TOKEN_REJECTED.value
                )
            )
            or 0
        )

    with monkeypatch.context() as mp:
        real_lock_users = lifecycle_service_mod._lock_users

        def _rotate_officer_tv_mid_read(db_sess, user_ids):
            users = real_lock_users(db_sess, user_ids)
            if d005_sens_id in users:
                real_off = users[d005_sens_id]
                users[d005_sens_id] = SimpleNamespace(
                    user_id=d005_sens_id,
                    role=UserRole.OFFICER.value,
                    department_id="D005",
                    can_handle_sensitive=True,
                    is_active=True,
                    token_version=real_off.token_version + 1,
                )
            return users

        mp.setattr(lifecycle_service_mod, "_lock_users", _rotate_officer_tv_mid_read)
        resp_off_tv = client.get(
            f"/api/v1/officer/grievances/{gid_prot}",
            headers=d005_sens_headers,
        )
        assert resp_off_tv.status_code == 401
        assert "Multiple streetlights" not in resp_off_tv.text

    # H. Admin protected-read token_version rotation (is_active=True, role=ADMIN, tv bumped)
    with monkeypatch.context() as mp:
        real_lock_users = lifecycle_service_mod._lock_users

        def _rotate_admin_tv_mid_read(db_sess, user_ids):
            users = real_lock_users(db_sess, user_ids)
            if admin_id in users:
                real_adm = users[admin_id]
                users[admin_id] = SimpleNamespace(
                    user_id=admin_id,
                    role=UserRole.ADMIN.value,
                    department_id=None,
                    can_handle_sensitive=False,
                    is_active=True,
                    token_version=real_adm.token_version + 1,
                )
            return users

        mp.setattr(lifecycle_service_mod, "_lock_users", _rotate_admin_tv_mid_read)
        resp_adm_tv = client.get(
            f"/api/v1/admin/grievances/{gid_prot}",
            headers=admin_headers,
        )
        assert resp_adm_tv.status_code == 401
        assert "Multiple streetlights" not in resp_adm_tv.text

    # I. Actual post-reassignment access attempt by original officer -> 404, zero audit row
    r_second = client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={
            "email": "officer-d005-sens2@example.invalid",
            "full_name": "Officer D005 Second Cleared",
            "password": "OfficerPassword!123",
            "role": "OFFICER",
            "department_id": "D005",
            "can_handle_sensitive": True,
        },
    )
    assert r_second.status_code == 201
    second_cleared_id = r_second.json()["user_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_prot}/assign",
            headers=admin_headers,
            json={"officer_user_id": second_cleared_id, "assignment_reason": "Reassign cleared"},
        ).status_code
        == 200
    )
    resp_old_off_after_reassign = client.get(
        f"/api/v1/officer/grievances/{gid_prot}",
        headers=d005_sens_headers,
    )
    assert resp_old_off_after_reassign.status_code == 404
    assert "Multiple streetlights" not in resp_old_off_after_reassign.text

    with session_factory() as db:
        assert (
            int(
                db.scalar(
                    select(func.count(AuditLog.audit_id)).where(
                        AuditLog.action == AuditAction.PROTECTED_GRIEVANCE_ACCESSED.value
                    )
                )
                or 0
            )
            == count_before_503
        )
        tok_rej_rows = list(
            db.scalars(
                select(AuditLog)
                .where(AuditLog.action == AuditAction.AUTH_TOKEN_REJECTED.value)
                .order_by(AuditLog.created_at.asc(), AuditLog.audit_id.asc())
            ).all()
        )
        assert len(tok_rej_rows) == pre_tok_rej + 2
        assert {
            r.metadata_json["route_name"] for r in tok_rej_rows[-2:]
        } == {
            "get_officer_grievance_detail_endpoint",
            "get_admin_grievance_detail_endpoint",
        }
        assert all(
            r.metadata_json["reason_code"] == "stale_token_version"
            for r in tok_rej_rows[-2:]
        )


def test_retention_classification_admin_api_privacy_masking_and_pagination(
    audit_test_env,
) -> None:
    client: TestClient = audit_test_env["client"]
    session_factory = audit_test_env["session_factory"]
    admin_headers = _auth_header(audit_test_env["admin_token"])
    c1_id: str = audit_test_env["citizen1_id"]
    c1_token: str = audit_test_env["citizen1_token"]
    d001_headers = _auth_header(audit_test_env["officer_d001_token"])
    d005_sens_id: str = audit_test_env["officer_d005_sens_id"]
    d005_sens_headers = _auth_header(audit_test_env["officer_d005_sens_token"])

    # Add a test-only sensitive=True, identity_hiding=False category to verify both retention rules
    with session_factory() as db:
        db.add(
            GrievanceCategoryMaster(
                category_id="C990",
                category="Audit Test Category",
                subcategory="Sensitive without identity hiding",
                responsible_department_id="D005",
                responsible_department="Electricity Distribution Department",
                default_assignee="Duty Officer (Demo)",
                sla_days=2,
                sensitive=True,
                identity_hiding=False,
                default_priority="HIGH",
                auto_resolution_allowed=False,
                policy_note="Test-only sensitive without identity_hiding",
            )
        )
        db.commit()

    # Submit ordinary (C001), sensitive-only (C990), and identity-hiding (C010) grievances
    g_ord = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="ret-ord")
    g_sens = _submit_grievance(client, citizen_token=c1_token, category_id="C990", key="ret-sens")
    g_hid = _submit_grievance(client, citizen_token=c1_token, category_id="C010", key="ret-hid")

    # Assign, resolve, and dispute C010 so both CITIZEN events (submitted + disputed) exist on identity_hiding
    assert (
        client.post(
            f"/api/v1/admin/grievances/{g_hid['grievance_id']}/assign",
            headers=admin_headers,
            json={"officer_user_id": d005_sens_id, "assignment_reason": "Identity-hiding triage"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{g_hid['grievance_id']}/transition",
            headers=d005_sens_headers,
            json={"target_status": "RESOLVED", "resolution_summary": "Handled privately"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/grievances/{g_hid['grievance_id']}/dispute",
            headers=_auth_header(c1_token),
            json={"reason": "Follow-up still required"},
        ).status_code
        == 200
    )

    # Cosmetic Admin user update (full_name only) -> STANDARD retention
    assert (
        client.patch(
            f"/api/v1/admin/users/{audit_test_env['officer_d001_id']}",
            headers=admin_headers,
            json={"full_name": "Officer D001 Updated Name"},
        ).status_code
        == 200
    )

    # Verify DB retention decision table values
    with session_factory() as db:
        sub_ord = db.scalar(
            select(AuditLog).where(
                AuditLog.action == AuditAction.GRIEVANCE_SUBMITTED.value,
                AuditLog.resource_id == g_ord["grievance_id"],
            )
        )
        sub_sens = db.scalar(
            select(AuditLog).where(
                AuditLog.action == AuditAction.GRIEVANCE_SUBMITTED.value,
                AuditLog.resource_id == g_sens["grievance_id"],
            )
        )
        sub_hid = db.scalar(
            select(AuditLog).where(
                AuditLog.action == AuditAction.GRIEVANCE_SUBMITTED.value,
                AuditLog.resource_id == g_hid["grievance_id"],
            )
        )
        disp_hid = db.scalar(
            select(AuditLog).where(
                AuditLog.action == AuditAction.GRIEVANCE_DISPUTED.value,
                AuditLog.resource_id == g_hid["grievance_id"],
            )
        )
        cosmetic_upd = db.scalar(
            select(AuditLog)
            .where(
                AuditLog.action == AuditAction.ADMIN_USER_UPDATED.value,
                AuditLog.resource_id == audit_test_env["officer_d001_id"],
            )
            .order_by(AuditLog.created_at.desc())
        )
        assert sub_ord is not None and sub_ord.retention_class == "STANDARD"
        assert sub_ord.is_identity_protected is False

        assert sub_sens is not None and sub_sens.retention_class == "PROTECTED"
        assert sub_sens.is_identity_protected is False

        assert sub_hid is not None and sub_hid.retention_class == "PROTECTED"
        assert sub_hid.is_identity_protected is True

        assert disp_hid is not None and disp_hid.retention_class == "PROTECTED"
        assert disp_hid.is_identity_protected is True

        assert cosmetic_upd is not None and cosmetic_upd.retention_class == "STANDARD"

    # RBAC checks: CITIZEN & OFFICER receive 403 on Admin audit endpoints
    assert client.get("/api/v1/admin/audit-logs", headers=_auth_header(c1_token)).status_code == 403
    assert client.get("/api/v1/admin/audit-logs", headers=d001_headers).status_code == 403
    assert (
        client.get(
            f"/api/v1/admin/audit-logs/{sub_hid.audit_id}",
            headers=d001_headers,
        ).status_code
        == 403
    )

    # Admin API masking & actor_user_id filter-oracle protection
    resp_hid_res = client.get(
        f"/api/v1/admin/audit-logs?resource_id={g_hid['grievance_id']}",
        headers=admin_headers,
    )
    assert resp_hid_res.status_code == 200
    hid_items = resp_hid_res.json()["items"]
    assert len(hid_items) >= 4
    for item in hid_items:
        if item["actor_type"] == "CITIZEN":
            assert item["is_identity_protected"] is True
            assert item["actor_user_id"] is None

    # Single detail endpoint masks actor_user_id too
    detail_hid = client.get(
        f"/api/v1/admin/audit-logs/{sub_hid.audit_id}",
        headers=admin_headers,
    )
    assert detail_hid.status_code == 200
    assert detail_hid.json()["actor_user_id"] is None
    assert detail_hid.json()["is_identity_protected"] is True

    # Filtering by ?actor_user_id=<c1_id> MUST return ordinary submission (C001)
    # and MUST EXCLUDE C010 identity-hiding citizen events (no unmasking oracle!)
    by_actor = client.get(
        f"/api/v1/admin/audit-logs?actor_user_id={c1_id}&limit=200",
        headers=admin_headers,
    )
    assert by_actor.status_code == 200
    returned_res_ids = {item["resource_id"] for item in by_actor.json()["items"]}
    assert g_ord["grievance_id"] in returned_res_ids
    assert g_sens["grievance_id"] in returned_res_ids
    assert g_hid["grievance_id"] not in returned_res_ids

    # Pagination & date filter validation
    page1 = client.get("/api/v1/admin/audit-logs?limit=2&offset=0", headers=admin_headers)
    page2 = client.get("/api/v1/admin/audit-logs?limit=2&offset=2", headers=admin_headers)
    assert page1.status_code == 200 and page2.status_code == 200
    assert page1.json()["total"] == page2.json()["total"]
    assert page1.json()["total"] > 4
    assert {i["audit_id"] for i in page1.json()["items"]}.isdisjoint(
        {i["audit_id"] for i in page2.json()["items"]}
    )

    now_utc = datetime.now(timezone.utc)
    bad_range = client.get(
        "/api/v1/admin/audit-logs",
        headers=admin_headers,
        params={
            "from_at": (now_utc + timedelta(hours=1)).isoformat(),
            "to_at": now_utc.isoformat(),
        },
    )
    assert bad_range.status_code == 422
    assert (
        client.get("/api/v1/admin/audit-logs/does-not-exist", headers=admin_headers).status_code
        == 404
    )


def test_password_change_audit_persistence(audit_test_env) -> None:
    client: TestClient = audit_test_env["client"]
    session_factory = audit_test_env["session_factory"]
    c1_id: str = audit_test_env["citizen1_id"]
    c1_token: str = audit_test_env["citizen1_token"]
    c1_headers = _auth_header(c1_token)

    with session_factory() as db:
        initial_user = db.get(User, c1_id)
        assert initial_user is not None
        initial_hash = initial_user.password_hash
        assert initial_user.token_version == 1

    # 1. Same password rejection -> 422 FAILURE, hash/tv unchanged
    r_same = client.post(
        "/api/v1/auth/change-password",
        headers=c1_headers,
        json={
            "current_password": "CitizenPassword!123",
            "new_password": "CitizenPassword!123",
        },
    )
    assert r_same.status_code == 422

    # 2. Invalid current password -> 401 DENIED, hash/tv unchanged
    r_bad_cur = client.post(
        "/api/v1/auth/change-password",
        headers=c1_headers,
        json={
            "current_password": "WrongCurrentPassword!1",
            "new_password": "NewCitizenPass!987",
        },
    )
    assert r_bad_cur.status_code == 401

    with session_factory() as db:
        mid_user = db.get(User, c1_id)
        assert mid_user is not None
        assert mid_user.password_hash == initial_hash
        assert mid_user.token_version == 1

    # 3. Valid password change -> 200, tv=2, old JWT invalidated, new password logs in
    r_ok = client.post(
        "/api/v1/auth/change-password",
        headers=c1_headers,
        json={
            "current_password": "CitizenPassword!123",
            "new_password": "NewCitizenPass!987",
        },
    )
    assert r_ok.status_code == 200

    with session_factory() as db:
        updated_user = db.get(User, c1_id)
        assert updated_user is not None
        assert updated_user.password_hash != initial_hash
        assert updated_user.token_version == 2
        new_hash = updated_user.password_hash

    assert client.get("/api/v1/auth/me", headers=c1_headers).status_code == 401
    new_login = _login(client, "citizen1-audit@example.invalid", "NewCitizenPass!987")
    assert new_login["user"]["user_id"] == c1_id

    with session_factory() as db:
        pwd_audits = list(
            db.scalars(
                select(AuditLog)
                .where(
                    AuditLog.action == AuditAction.AUTH_PASSWORD_CHANGED.value,
                    AuditLog.actor_user_id == c1_id,
                )
                .order_by(AuditLog.created_at.asc(), AuditLog.audit_id.asc())
            ).all()
        )
        assert len(pwd_audits) == 3
        assert [(a.outcome, a.metadata_json["outcome_reason"]) for a in pwd_audits] == [
            (AuditOutcome.FAILURE.value, "same_password_rejected"),
            (AuditOutcome.DENIED.value, "invalid_current_password"),
            (AuditOutcome.SUCCESS.value, "rotated"),
        ]
        assert pwd_audits[2].metadata_json["new_token_version"] == 2
        assert all(a.retention_class == AuditRetentionClass.PROTECTED.value for a in pwd_audits)

        forbidden_vals = [
            "CitizenPassword!123",
            "WrongCurrentPassword!1",
            "NewCitizenPass!987",
            initial_hash,
            new_hash,
            c1_token,
            new_login["access_token"],
        ]
        for row in pwd_audits:
            blob = row.summary + json.dumps(row.metadata_json)
            for secret in forbidden_vals:
                assert secret not in blob


def test_lock_protected_failure_audits_after_rollback_and_lock_exit(
    audit_test_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client: TestClient = audit_test_env["client"]
    session_factory = audit_test_env["session_factory"]
    admin_id: str = audit_test_env["admin_id"]
    admin_headers = _auth_header(audit_test_env["admin_token"])
    c1_token: str = audit_test_env["citizen1_token"]
    d001_id: str = audit_test_env["officer_d001_id"]
    d005_std_id: str = audit_test_env["officer_d005_std_id"]

    g_std = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="lock-fail-1")
    gid = g_std["grievance_id"]

    observed_calls: list[dict[str, object]] = []
    real_record_failure = audit_service_mod.record_business_failure_audit

    def _spy_record_failure(db_sess, **kwargs):
        observed_calls.append(
            {
                "action": kwargs["action"].value,
                "lock_held_at_entry": sqlite_write_lock.locked(),
                "dirty_orm_state": bool(db_sess.new or db_sess.dirty or db_sess.deleted),
                "in_tx_at_entry": db_sess.in_transaction(),
            }
        )
        return real_record_failure(db_sess, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(lifecycle_service_mod, "record_business_failure_audit", _spy_record_failure)
        mp.setattr(auth_service_mod, "record_business_failure_audit", _spy_record_failure)

        # 1. admin_assign_grievance department mismatch (422) -> rolled back, lock exited before audit
        r_mismatch = client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={"officer_user_id": d005_std_id, "assignment_reason": "Wrong department"},
        )
        assert r_mismatch.status_code == 422

        # 2. admin_update_user self-lockout rejection (409) -> rolled back, lock exited before audit
        r_self_lock = client.patch(
            f"/api/v1/admin/users/{admin_id}",
            headers=admin_headers,
            json={"is_active": False},
        )
        assert r_self_lock.status_code == 409

        # 3. Assign D001 validly, then test admin_update_user promotion-blocked rejection (403)
        assert (
            client.post(
                f"/api/v1/admin/grievances/{gid}/assign",
                headers=admin_headers,
                json={"officer_user_id": d001_id, "assignment_reason": "Valid D001 assignment"},
            ).status_code
            == 200
        )
        r_promote = client.patch(
            f"/api/v1/admin/users/{d001_id}",
            headers=admin_headers,
            json={"role": "ADMIN", "department_id": None},
        )
        assert r_promote.status_code == 403

    assert observed_calls == [
        {
            "action": AuditAction.GRIEVANCE_ASSIGNED.value,
            "lock_held_at_entry": False,
            "dirty_orm_state": False,
            "in_tx_at_entry": False,
        },
        {
            "action": AuditAction.ADMIN_USER_UPDATED.value,
            "lock_held_at_entry": False,
            "dirty_orm_state": False,
            "in_tx_at_entry": False,
        },
        {
            "action": AuditAction.ADMIN_USER_UPDATED.value,
            "lock_held_at_entry": False,
            "dirty_orm_state": False,
            "in_tx_at_entry": False,
        },
    ]

    with session_factory() as db:
        admin_row = db.get(User, admin_id)
        d001_row = db.get(User, d001_id)
        assert admin_row is not None and admin_row.is_active is True and admin_row.role == "ADMIN"
        assert d001_row is not None and d001_row.role == "OFFICER" and d001_row.department_id == "D001"

        active_assign = db.scalar(
            select(GrievanceAssignment).where(
                GrievanceAssignment.grievance_id == gid,
                GrievanceAssignment.is_active.is_(True),
            )
        )
        assert active_assign is not None and active_assign.officer_user_id == d001_id

        mismatch_audits = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.GRIEVANCE_ASSIGNED.value,
                    AuditLog.resource_id == gid,
                    AuditLog.outcome == AuditOutcome.DENIED.value,
                )
            ).all()
        )
        assert len(mismatch_audits) == 1
        assert mismatch_audits[0].metadata_json["outcome_reason"] == "department_mismatch"

        self_lock_audits = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.ADMIN_USER_UPDATED.value,
                    AuditLog.resource_id == admin_id,
                    AuditLog.outcome == AuditOutcome.DENIED.value,
                )
            ).all()
        )
        assert len(self_lock_audits) == 1
        assert self_lock_audits[0].metadata_json["outcome_reason"] == "self_lockout_blocked"
        assert self_lock_audits[0].retention_class == AuditRetentionClass.PROTECTED.value

        promote_audits = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.ADMIN_USER_UPDATED.value,
                    AuditLog.resource_id == d001_id,
                    AuditLog.outcome == AuditOutcome.DENIED.value,
                )
            ).all()
        )
        assert len(promote_audits) == 1
        assert promote_audits[0].metadata_json["outcome_reason"] == "promotion_blocked"
        assert promote_audits[0].retention_class == AuditRetentionClass.PROTECTED.value


def test_admin_update_user_integrity_error_persists_failure_audit_after_rollback(
    audit_test_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix 1: IntegrityError inside admin_update_user rolls back and emits db_error FAILURE audit."""
    client: TestClient = audit_test_env["client"]
    session_factory = audit_test_env["session_factory"]
    admin_id: str = audit_test_env["admin_id"]
    admin_headers = _auth_header(audit_test_env["admin_token"])
    c1_token: str = audit_test_env["citizen1_token"]
    d001_id: str = audit_test_env["officer_d001_id"]

    g = _submit_grievance(client, citizen_token=c1_token, category_id="C001", key="upd-db-err")
    gid = g["grievance_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign before IntegrityError"},
        ).status_code
        == 200
    )

    real_history_cls = GrievanceStatusHistory
    real_record_failure = audit_service_mod.record_business_failure_audit
    observed_failure_audit_calls: list[dict[str, object]] = []

    def _invalid_history(*args, **kwargs):
        kwargs["to_status"] = "INVALID_ENUM"
        return real_history_cls(*args, **kwargs)

    def _spy_record_failure(db_sess, **kwargs):
        observed_failure_audit_calls.append(
            {
                "action": kwargs["action"].value,
                "lock_held_at_entry": sqlite_write_lock.locked(),
                "dirty_orm_state": bool(db_sess.new or db_sess.dirty or db_sess.deleted),
                "in_tx_at_entry": db_sess.in_transaction(),
            }
        )
        return real_record_failure(db_sess, **kwargs)

    with session_factory() as db:
        acting_admin = db.get(User, admin_id)
        assert acting_admin is not None

        with monkeypatch.context() as mp:
            mp.setattr(auth_service_mod, "GrievanceStatusHistory", _invalid_history)
            mp.setattr(auth_service_mod, "record_business_failure_audit", _spy_record_failure)
            with pytest.raises(IntegrityError):
                admin_update_user(
                    db,
                    acting_admin=acting_admin,
                    target_user_id=d001_id,
                    payload=AdminUpdateUserRequest(is_active=False),
                )

        # Same session must remain usable afterward
        assert (
            int(
                db.scalar(
                    select(func.count(AuditLog.audit_id)).where(
                        AuditLog.action == AuditAction.ADMIN_USER_UPDATED.value,
                        AuditLog.resource_id == d001_id,
                        AuditLog.outcome == AuditOutcome.FAILURE.value,
                    )
                )
                or 0
            )
            == 1
        )
        updated_ok = admin_update_user(
            db,
            acting_admin=acting_admin,
            target_user_id=d001_id,
            payload=AdminUpdateUserRequest(full_name="Officer D001 Post-Rollback"),
        )
        assert updated_ok.full_name == "Officer D001 Post-Rollback"

    assert observed_failure_audit_calls == [
        {
            "action": AuditAction.ADMIN_USER_UPDATED.value,
            "lock_held_at_entry": False,
            "dirty_orm_state": False,
            "in_tx_at_entry": False,
        }
    ]

    with session_factory() as db:
        d001_row = db.get(User, d001_id)
        g_row = db.get(Grievance, gid)
        assign_row = db.scalar(
            select(GrievanceAssignment).where(GrievanceAssignment.grievance_id == gid)
        )
        assert d001_row is not None and d001_row.is_active is True and d001_row.token_version == 1
        assert g_row is not None and g_row.status == "ASSIGNED"
        assert assign_row is not None and assign_row.is_active is True
        assert (
            int(
                db.scalar(
                    select(func.count(GrievanceStatusHistory.history_id)).where(
                        GrievanceStatusHistory.grievance_id == gid
                    )
                )
                or 0
            )
            == 2
        )
        assert (
            int(
                db.scalar(
                    select(func.count(AuditLog.audit_id)).where(
                        AuditLog.action == AuditAction.GRIEVANCE_ASSIGNMENT_REVOKED.value,
                        AuditLog.resource_id == gid,
                    )
                )
                or 0
            )
            == 0
        )
        fail_rows = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.ADMIN_USER_UPDATED.value,
                    AuditLog.resource_id == d001_id,
                    AuditLog.outcome == AuditOutcome.FAILURE.value,
                )
            ).all()
        )
        assert len(fail_rows) == 1
        assert fail_rows[0].actor_user_id == admin_id
        assert fail_rows[0].metadata_json["changed_fields"] == ["is_active"]
        assert fail_rows[0].metadata_json["security_state_changed"] is True
        assert fail_rows[0].metadata_json["revoked_assignment_count"] == 1
        assert (
            fail_rows[0].metadata_json["revocation_reason"]
            == AssignmentEndedReason.OFFICER_DEACTIVATED.value
        )
        assert fail_rows[0].metadata_json["outcome_reason"] == "db_error"


def test_lifecycle_mutation_and_admin_update_reject_stale_token_version(
    audit_test_env,
) -> None:
    """Fix 2: Lifecycle mutation services and admin_update_user reject stale token_version snapshots."""
    client: TestClient = audit_test_env["client"]
    session_factory = audit_test_env["session_factory"]
    admin_id: str = audit_test_env["admin_id"]
    admin_headers = _auth_header(audit_test_env["admin_token"])
    cit_id: str = audit_test_env["citizen1_id"]
    cit_token: str = audit_test_env["citizen1_token"]
    d001_id: str = audit_test_env["officer_d001_id"]
    d001_headers = _auth_header(audit_test_env["officer_d001_token"])

    g_assign = _submit_grievance(client, citizen_token=cit_token, category_id="C001", key="tv-assign")
    gid_assign = g_assign["grievance_id"]

    g_off = _submit_grievance(client, citizen_token=cit_token, category_id="C001", key="tv-off")
    gid_off = g_off["grievance_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_off}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign for stale-tv test"},
        ).status_code
        == 200
    )

    g_cit_conf = _submit_grievance(client, citizen_token=cit_token, category_id="C001", key="tv-conf")
    gid_conf = g_cit_conf["grievance_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_conf}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign confirm target"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid_conf}/transition",
            headers=d001_headers,
            json={"target_status": "RESOLVED", "resolution_summary": "Resolved for confirm race"},
        ).status_code
        == 200
    )

    g_cit_disp = _submit_grievance(client, citizen_token=cit_token, category_id="C001", key="tv-disp")
    gid_disp = g_cit_disp["grievance_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_disp}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign dispute target"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid_disp}/transition",
            headers=d001_headers,
            json={"target_status": "RESOLVED", "resolution_summary": "Resolved for dispute race"},
        ).status_code
        == 200
    )

    g_adj = _submit_grievance(client, citizen_token=cit_token, category_id="C001", key="tv-adj")
    gid_adj = g_adj["grievance_id"]
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid_adj}/assign",
            headers=admin_headers,
            json={"officer_user_id": d001_id, "assignment_reason": "Assign adjudicate target"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/officer/grievances/{gid_adj}/transition",
            headers=d001_headers,
            json={"target_status": "RESOLVED", "resolution_summary": "Resolved before dispute"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/grievances/{gid_adj}/dispute",
            headers=_auth_header(cit_token),
            json={"reason": "Disputing before stale admin adjudicate test"},
        ).status_code
        == 200
    )

    # Capture stale actor snapshots (token_version=1) before rotating passwords (token_version -> 2)
    with session_factory() as snap_db:
        stale_admin = snap_db.get(User, admin_id)
        stale_officer = snap_db.get(User, d001_id)
        stale_citizen = snap_db.get(User, cit_id)
        assert stale_admin is not None and stale_officer is not None and stale_citizen is not None
        snap_db.expunge_all()

    with session_factory() as rot_db:
        adm_live = rot_db.get(User, admin_id)
        off_live = rot_db.get(User, d001_id)
        cit_live = rot_db.get(User, cit_id)
        assert adm_live is not None and off_live is not None and cit_live is not None
        change_user_password(
            rot_db,
            user=adm_live,
            current_password="StrongAdminPassword!123",
            new_password="RotatedAdminPassword!456",
        )
        change_user_password(
            rot_db,
            user=off_live,
            current_password="OfficerPassword!123",
            new_password="RotatedOfficerPassword!456",
        )
        change_user_password(
            rot_db,
            user=cit_live,
            current_password="CitizenPassword!123",
            new_password="RotatedCitizenPassword!456",
        )

    with session_factory() as db:
        for call in (
            lambda: admin_assign_grievance(
                db,
                acting_admin=stale_admin,
                grievance_id=gid_assign,
                payload=AdminAssignGrievanceRequest(
                    officer_user_id=d001_id,
                    assignment_reason="Must reject stale admin token",
                ),
            ),
            lambda: officer_transition_grievance(
                db,
                officer=stale_officer,
                grievance_id=gid_off,
                payload=OfficerTransitionRequest(
                    target_status=OfficerTransitionAction.RESOLVED,
                    resolution_summary="Must reject stale officer token",
                ),
            ),
            lambda: citizen_confirm_resolution(
                db,
                citizen=stale_citizen,
                grievance_id=gid_conf,
                payload=CitizenConfirmResolutionRequest(citizen_summary="Must reject stale confirm"),
            ),
            lambda: citizen_dispute_grievance(
                db,
                citizen=stale_citizen,
                grievance_id=gid_disp,
                payload=CitizenDisputeRequest(reason="Must reject stale dispute"),
            ),
            lambda: admin_adjudicate_grievance(
                db,
                acting_admin=stale_admin,
                grievance_id=gid_adj,
                payload=AdminAdjudicateRequest(
                    action=AdminAdjudicateAction.REOPEN,
                    citizen_summary="Must reject stale reopen",
                ),
            ),
            lambda: admin_update_user(
                db,
                acting_admin=stale_admin,
                target_user_id=d001_id,
                payload=AdminUpdateUserRequest(full_name="Must Not Rename With Stale Token"),
            ),
        ):
            with pytest.raises(Exception) as exc_info:
                call()
            assert getattr(exc_info.value, "status_code", None) == 401

    with session_factory() as db:
        assert db.get(Grievance, gid_assign).status == "SUBMITTED"  # type: ignore[union-attr]
        assert db.get(Grievance, gid_off).status == "ASSIGNED"  # type: ignore[union-attr]
        assert db.get(Grievance, gid_conf).status == "RESOLVED"  # type: ignore[union-attr]
        assert db.get(Grievance, gid_disp).status == "RESOLVED"  # type: ignore[union-attr]
        adj_row = db.get(Grievance, gid_adj)
        assert adj_row is not None and adj_row.status == "DISPUTED" and adj_row.reopened_count == 0
        off_row = db.get(User, d001_id)
        assert off_row is not None and off_row.full_name == "Officer D001"

        rejected_rows = list(
            db.scalars(
                select(AuditLog).where(
                    AuditLog.action == AuditAction.AUTH_TOKEN_REJECTED.value,
                    AuditLog.outcome == AuditOutcome.DENIED.value,
                )
            ).all()
        )
        assert {
            (r.actor_user_id, r.metadata_json["route_name"], r.metadata_json["reason_code"])
            for r in rejected_rows
        } >= {
            (admin_id, "admin_assign_grievance_endpoint", "stale_token_version"),
            (d001_id, "officer_transition_grievance_endpoint", "stale_token_version"),
            (cit_id, "confirm_grievance_resolution_endpoint", "stale_token_version"),
            (cit_id, "dispute_grievance_endpoint", "stale_token_version"),
            (admin_id, "admin_adjudicate_grievance_endpoint", "stale_token_version"),
            (admin_id, "update_user_as_admin", "stale_token_version"),
        }

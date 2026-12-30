"""Phase 3 Increment 1 tests for authentication, Argon2id, JWT, RBAC, and Admin bootstrap."""

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
import threading
import time
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import jwt
import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

import app.api.deps as deps_mod
from app.api.deps import dispose_cached_engines, get_db
from app.cli.bootstrap_admin import main as bootstrap_admin_main
from app.config import Settings, require_jwt_secret_key, settings
from app.core.rate_limit import (
    SlidingWindowRateLimiter,
    login_ip_rate_limiter,
    login_rate_limiter,
    reset_rate_limiters,
)
import app.core.security as security_mod
from app.core.security import (
    Argon2ConcurrencyExceededError,
    argon2_execution_slot,
    configure_argon2_concurrency,
    create_access_token,
)
from app.db.session import create_db_engine, create_session_factory
from app.db.types import utc_now
from app.main import app
from app.models import DepartmentDirectory, User, UserRole
from app.schemas.auth import AdminUpdateUserRequest
import app.services.auth_service as auth_service_mod
from app.services.auth_service import admin_update_user, bootstrap_admin_user

BACKEND_DIR = Path(__file__).resolve().parents[1]
TEST_JWT_SECRET = "test-only-phase3-increment1-jwt-secret-key-32bytes!"


def _make_alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def _seed_department(session_factory, department_id: str = "D001") -> None:
    with session_factory() as db:
        db.add(
            DepartmentDirectory(
                department_id=department_id,
                department_name="Water Supply & Sanitation",
                service_scope="Water supply",
                jurisdiction_type="Urban/Rural",
                jurisdiction_mapping="District-wide",
                contact_email_demo="water.demo@example.invalid",
                contact_channel="Demo Portal",
                mock_webhook_id="WH-DEMO-001",
                is_real_contact=False,
                notes="Synthetic test department",
            )
        )
        db.commit()


@pytest.fixture()
def auth_test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provision an isolated migrated SQLite DB, seeded department, and TestClient."""
    db_file = tmp_path / "increment1_auth.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    command.upgrade(_make_alembic_config(db_url), "head")

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    _seed_department(session_factory, "D001")
    _seed_department(session_factory, "D002")

    monkeypatch.setattr(settings, "jwt_secret_key", TEST_JWT_SECRET)
    monkeypatch.setattr(settings, "database_url", db_url)
    reset_rate_limiters()
    configure_argon2_concurrency(settings.argon2_max_concurrency)

    def _override_get_db() -> Generator:
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override_get_db
    client = TestClient(app)
    try:
        yield client, session_factory, db_url
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()
        configure_argon2_concurrency(settings.argon2_max_concurrency)
        engine.dispose()


def _create_bootstrap_admin(session_factory, email: str = "admin@example.invalid") -> User:
    with session_factory() as db:
        return bootstrap_admin_user(
            db,
            email=email,
            full_name="System Administrator",
            password="StrongAdminPassword!123",
        )


def _login(client: TestClient, email: str, password: str) -> dict:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert response.status_code == 200
    return response.json()


def test_jwt_secret_and_algorithm_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    fresh = Settings(_env_file=None)
    assert fresh.jwt_secret_key is None

    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        require_jwt_secret_key(None)
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        require_jwt_secret_key("too-short-secret")
    with pytest.raises(ValueError, match="HS256"):
        Settings(_env_file=None, jwt_algorithm="none")


def test_migration_0002_users_table_and_reversible_downgrade(tmp_path: Path) -> None:
    db_file = tmp_path / "migration_0002_roundtrip.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = _make_alembic_config(db_url)

    command.upgrade(cfg, "head")
    command.check(cfg)

    engine = create_db_engine(db_url)
    try:
        inspector = inspect(engine)
        assert "users" in set(inspector.get_table_names())
        cols = {col["name"] for col in inspector.get_columns("users")}
        assert cols == {
            "user_id",
            "email",
            "full_name",
            "password_hash",
            "role",
            "department_id",
            "officer_level",
            "can_handle_sensitive",
            "is_active",
            "email_verified",
            "email_verified_at",
            "mfa_enabled",
            "mfa_secret_encrypted",
            "mfa_last_used_step",
            "mfa_enrolled_at",
            "token_version",
            "created_at",
            "updated_at",
            "last_login_at",
        }
    finally:
        engine.dispose()

    command.downgrade(cfg, "0001_phase2_dataset_tables")
    engine = create_db_engine(db_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert "users" not in tables
        assert "department_directory" in tables
    finally:
        engine.dispose()


def test_user_db_constraints_enforce_roles_and_clearance(auth_test_env) -> None:
    _, session_factory, _ = auth_test_env

    # 1. Invalid role rejected
    with session_factory() as db:
        db.add(
            User(
                email="badrole@example.invalid",
                full_name="Bad Role",
                password_hash="hash",
                role="SUPERUSER",
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    # 2. Officer without department_id rejected
    with session_factory() as db:
        db.add(
            User(
                email="nodept@example.invalid",
                full_name="No Dept Officer",
                password_hash="hash",
                role=UserRole.OFFICER.value,
                department_id=None,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    # 3. Citizen with sensitive clearance rejected
    with session_factory() as db:
        db.add(
            User(
                email="cleancitizen@example.invalid",
                full_name="Clearance Citizen",
                password_hash="hash",
                role=UserRole.CITIZEN.value,
                can_handle_sensitive=True,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_citizen_registration_argon2_login_and_safe_response(auth_test_env) -> None:
    client, session_factory, _ = auth_test_env

    # Cannot escalate role via public registration payload
    forbidden_field = client.post(
        "/api/v1/auth/register",
        json={
            "email": "attacker@example.invalid",
            "full_name": "Attacker",
            "password": "Password123!",
            "role": "ADMIN",
        },
    )
    assert forbidden_field.status_code == 422

    reg_resp = client.post(
        "/api/v1/auth/register",
        json={
            "email": "  Citizen.One@Example.INVALID ",
            "full_name": "Citizen One",
            "password": "CitizenPassword!123",
        },
    )
    assert reg_resp.status_code == 201
    reg_body = reg_resp.json()
    assert reg_body["email"] == "citizen.one@example.invalid"
    assert reg_body["role"] == "CITIZEN"
    assert reg_body["can_handle_sensitive"] is False
    assert "password_hash" not in reg_body
    assert "password" not in reg_body
    assert "token_version" not in reg_body

    # Duplicate email returns 409
    dup_resp = client.post(
        "/api/v1/auth/register",
        json={
            "email": "citizen.one@example.invalid",
            "full_name": "Duplicate",
            "password": "CitizenPassword!123",
        },
    )
    assert dup_resp.status_code == 409

    # Stored hash must be Argon2id, never plaintext
    with session_factory() as db:
        stored = db.get(User, reg_body["user_id"])
        assert stored is not None
        assert stored.password_hash.startswith("$argon2id$")
        assert stored.password_hash != "CitizenPassword!123"

    login_data = _login(client, "citizen.one@example.invalid", "CitizenPassword!123")
    assert login_data["token_type"] == "bearer"
    assert "password_hash" not in login_data["user"]
    assert "token_version" not in login_data["user"]

    me_resp = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {login_data['access_token']}"},
    )
    assert me_resp.status_code == 200
    assert me_resp.json()["email"] == "citizen.one@example.invalid"
    assert me_resp.json()["last_login_at"] is not None


def test_generic_login_failure_for_bad_credentials_and_inactive_users(auth_test_env) -> None:
    client, session_factory, _ = auth_test_env

    client.post(
        "/api/v1/auth/register",
        json={
            "email": "inactive.user@example.invalid",
            "full_name": "Inactive Citizen",
            "password": "CitizenPassword!123",
        },
    )
    # Wrong password
    bad_pw = client.post(
        "/api/v1/auth/login",
        json={"email": "inactive.user@example.invalid", "password": "WrongPassword!999"},
    )
    # Unknown email
    unknown = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.invalid", "password": "CitizenPassword!123"},
    )
    # Deactivated account
    with session_factory() as db:
        user = db.query(User).filter(User.email == "inactive.user@example.invalid").one()
        user.is_active = False
        db.commit()
    inactive = client.post(
        "/api/v1/auth/login",
        json={"email": "inactive.user@example.invalid", "password": "CitizenPassword!123"},
    )

    assert bad_pw.status_code == 401
    assert unknown.status_code == 401
    assert inactive.status_code == 401
    assert bad_pw.json()["detail"] == unknown.json()["detail"] == inactive.json()["detail"]


def test_token_validation_rejects_missing_expired_and_tampered_tokens(auth_test_env) -> None:
    client, session_factory, _ = auth_test_env
    admin = _create_bootstrap_admin(session_factory)

    assert client.get("/api/v1/auth/me").status_code == 401
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": "Bearer not-a-jwt"},
        ).status_code
        == 401
    )

    # Expired token
    now = utc_now()
    expired_token = jwt.encode(
        {
            "sub": admin.user_id,
            "role": admin.role,
            "tv": admin.token_version,
            "iat": int((now - timedelta(hours=2)).timestamp()),
            "exp": int((now - timedelta(minutes=5)).timestamp()),
            "jti": str(uuid.uuid4()),
        },
        TEST_JWT_SECRET,
        algorithm="HS256",
    )
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {expired_token}"},
        ).status_code
        == 401
    )

    # Wrong signature
    wrong_sig, _ = create_access_token(
        user_id=admin.user_id,
        role=admin.role,
        token_version=admin.token_version,
        secret_key="completely-different-secret-key-at-least-32-bytes!",
    )
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {wrong_sig}"},
        ).status_code
        == 401
    )

    # Unsigned alg=none token rejected
    alg_none_token = jwt.encode(
        {
            "sub": admin.user_id,
            "role": admin.role,
            "tv": admin.token_version,
            "type": "access",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        key="",
        algorithm="none",
    )
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {alg_none_token}"},
        ).status_code
        == 401
    )

    # Signed token missing `type` claim rejected
    missing_type_token = jwt.encode(
        {
            "sub": admin.user_id,
            "role": admin.role,
            "tv": admin.token_version,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        TEST_JWT_SECRET,
        algorithm="HS256",
    )
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {missing_type_token}"},
        ).status_code
        == 401
    )

    # Signed token with non-access type (`refresh`) rejected
    refresh_type_token = jwt.encode(
        {
            "sub": admin.user_id,
            "role": admin.role,
            "tv": admin.token_version,
            "type": "refresh",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
        },
        TEST_JWT_SECRET,
        algorithm="HS256",
    )
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {refresh_type_token}"},
        ).status_code
        == 401
    )

    # Valid access token with type="access" succeeds
    valid_token, _ = create_access_token(
        user_id=admin.user_id,
        role=admin.role,
        token_version=admin.token_version,
        secret_key=TEST_JWT_SECRET,
    )
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {valid_token}"},
        ).status_code
        == 200
    )


def test_token_invalidation_on_password_clearance_role_and_deactivation(auth_test_env) -> None:
    client, session_factory, _ = auth_test_env
    _create_bootstrap_admin(session_factory)
    admin_token = _login(client, "admin@example.invalid", "StrongAdminPassword!123")[
        "access_token"
    ]
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    # Admin provisions an Officer in D001
    create_officer = client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={
            "email": "officer1@example.invalid",
            "full_name": "Officer One",
            "password": "OfficerPassword!123",
            "role": "OFFICER",
            "department_id": "D001",
            "can_handle_sensitive": False,
        },
    )
    assert create_officer.status_code == 201
    officer_id = create_officer.json()["user_id"]

    # 1. Password rotation invalidates prior token
    tok_v1 = _login(client, "officer1@example.invalid", "OfficerPassword!123")["access_token"]
    ch_pw = client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {tok_v1}"},
        json={
            "current_password": "OfficerPassword!123",
            "new_password": "OfficerNewPassword!456",
        },
    )
    assert ch_pw.status_code == 200
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_v1}"}).status_code
        == 401
    )

    # 2. Sensitive clearance change invalidates prior token
    tok_v2 = _login(client, "officer1@example.invalid", "OfficerNewPassword!456")["access_token"]
    grant_clearance = client.patch(
        f"/api/v1/admin/users/{officer_id}",
        headers=admin_headers,
        json={"can_handle_sensitive": True},
    )
    assert grant_clearance.status_code == 200
    assert grant_clearance.json()["can_handle_sensitive"] is True
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_v2}"}).status_code
        == 401
    )

    # 3. Role change (OFFICER -> CITIZEN) invalidates prior token
    tok_v3 = _login(client, "officer1@example.invalid", "OfficerNewPassword!456")["access_token"]
    role_change = client.patch(
        f"/api/v1/admin/users/{officer_id}",
        headers=admin_headers,
        json={
            "role": "CITIZEN",
            "department_id": None,
            "can_handle_sensitive": False,
        },
    )
    assert role_change.status_code == 200
    assert role_change.json()["role"] == "CITIZEN"
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_v3}"}).status_code
        == 401
    )

    # 4. Deactivation invalidates active token immediately
    tok_v4 = _login(client, "officer1@example.invalid", "OfficerNewPassword!456")["access_token"]
    deactivate = client.patch(
        f"/api/v1/admin/users/{officer_id}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deactivate.status_code == 200
    assert deactivate.json()["is_active"] is False
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_v4}"}).status_code
        == 401
    )


def test_rbac_blocks_non_admins_and_protects_admin_self_lockout(auth_test_env) -> None:
    client, session_factory, _ = auth_test_env
    admin = _create_bootstrap_admin(session_factory)
    admin_headers = {
        "Authorization": f"Bearer {_login(client, 'admin@example.invalid', 'StrongAdminPassword!123')['access_token']}"
    }

    # Citizen cannot access Admin endpoints
    client.post(
        "/api/v1/auth/register",
        json={
            "email": "citizen.rbac@example.invalid",
            "full_name": "Citizen RBAC",
            "password": "CitizenPassword!123",
        },
    )
    cit_headers = {
        "Authorization": f"Bearer {_login(client, 'citizen.rbac@example.invalid', 'CitizenPassword!123')['access_token']}"
    }
    assert client.get("/api/v1/admin/users", headers=cit_headers).status_code == 403
    assert (
        client.post(
            "/api/v1/admin/users",
            headers=cit_headers,
            json={
                "email": "unauth.officer@example.invalid",
                "full_name": "Blocked Officer",
                "password": "OfficerPassword!123",
                "role": "OFFICER",
                "department_id": "D001",
            },
        ).status_code
        == 403
    )

    # Officer cannot access Admin endpoints
    officer_resp = client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={
            "email": "officer.rbac@example.invalid",
            "full_name": "Officer RBAC",
            "password": "OfficerPassword!123",
            "role": "OFFICER",
            "department_id": "D001",
        },
    )
    assert officer_resp.status_code == 201
    off_headers = {
        "Authorization": f"Bearer {_login(client, 'officer.rbac@example.invalid', 'OfficerPassword!123')['access_token']}"
    }
    assert client.get("/api/v1/admin/users", headers=off_headers).status_code == 403
    assert (
        client.patch(
            f"/api/v1/admin/users/{officer_resp.json()['user_id']}",
            headers=off_headers,
            json={"can_handle_sensitive": True},
        ).status_code
        == 403
    )

    # Unknown department is rejected
    unknown_dept = client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={
            "email": "baddept@example.invalid",
            "full_name": "Bad Dept Officer",
            "password": "OfficerPassword!123",
            "role": "OFFICER",
            "department_id": "D999",
        },
    )
    assert unknown_dept.status_code == 422

    # Admin self-deactivation and self-downgrade are blocked
    self_deactivate = client.patch(
        f"/api/v1/admin/users/{admin.user_id}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert self_deactivate.status_code == 409

    self_downgrade = client.patch(
        f"/api/v1/admin/users/{admin.user_id}",
        headers=admin_headers,
        json={"role": "CITIZEN"},
    )
    assert self_downgrade.status_code == 409

    # Admin password shorter than 12 chars is rejected
    weak_admin = client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={
            "email": "weakadmin@example.invalid",
            "full_name": "Weak Admin",
            "password": "Short8!!",
            "role": "ADMIN",
        },
    )
    assert weak_admin.status_code == 422

    # Officer department transfer invalidates active officer JWT
    transfer = client.patch(
        f"/api/v1/admin/users/{officer_resp.json()['user_id']}",
        headers=admin_headers,
        json={"department_id": "D002"},
    )
    assert transfer.status_code == 200
    assert transfer.json()["department_id"] == "D002"
    assert client.get("/api/v1/auth/me", headers=off_headers).status_code == 401

    # Admin list filtering works
    listed = client.get("/api/v1/admin/users?role=OFFICER", headers=admin_headers)
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["email"] == "officer.rbac@example.invalid"


def test_admin_bootstrap_cli_security_and_repeat_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "bootstrap_cli.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    command.upgrade(_make_alembic_config(db_url), "head")

    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setenv("ADMIN_BOOTSTRAP_PASSWORD", "ShortPass!")
    weak_rc = bootstrap_admin_main(
        ["--email", "rootadmin@example.invalid", "--full-name", "Root Admin"]
    )
    assert weak_rc == 1

    monkeypatch.setenv("ADMIN_BOOTSTRAP_PASSWORD", "BootstrapAdminSecret!123")
    ok_rc = bootstrap_admin_main(
        ["--email", "rootadmin@example.invalid", "--full-name", "Root Admin"]
    )
    assert ok_rc == 0

    # Repeat run without --allow-additional-admin must refuse safely
    dup_rc = bootstrap_admin_main(
        ["--email", "secondadmin@example.invalid", "--full-name", "Second Admin"]
    )
    assert dup_rc == 1

    # Explicit --allow-additional-admin succeeds for a distinct email
    second_rc = bootstrap_admin_main(
        [
            "--email",
            "secondadmin@example.invalid",
            "--full-name",
            "Second Admin",
            "--allow-additional-admin",
        ]
    )
    assert second_rc == 0


def test_last_active_admin_invariant_and_concurrent_cross_admin_lockout(auth_test_env) -> None:
    client, session_factory, _ = auth_test_env
    admin_a = _create_bootstrap_admin(session_factory, email="admin.a@example.invalid")
    admin_a_headers = {
        "Authorization": f"Bearer {_login(client, 'admin.a@example.invalid', 'StrongAdminPassword!123')['access_token']}"
    }

    # Provision an active second Admin (Admin B) and an inactive third Admin (Admin C)
    create_b = client.post(
        "/api/v1/admin/users",
        headers=admin_a_headers,
        json={
            "email": "admin.b@example.invalid",
            "full_name": "Admin B",
            "password": "AdminBStrongPassword!123",
            "role": "ADMIN",
        },
    )
    assert create_b.status_code == 201
    admin_b_id = create_b.json()["user_id"]

    # Normal update works when 2 active Admins exist; also test sequential last-admin invariant.
    deactivate_b = client.patch(
        f"/api/v1/admin/users/{admin_b_id}",
        headers=admin_a_headers,
        json={"is_active": False},
    )
    assert deactivate_b.status_code == 200

    # Sequential self-deactivation/demotion of the sole remaining active Admin fails (409)
    assert (
        client.patch(
            f"/api/v1/admin/users/{admin_a.user_id}",
            headers=admin_a_headers,
            json={"is_active": False},
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/api/v1/admin/users/{admin_a.user_id}",
            headers=admin_a_headers,
            json={"role": "CITIZEN", "department_id": None},
        ).status_code
        == 409
    )

    # Reactivate Admin B so 2 active Admins exist, then race cross-Admin deactivation vs demotion
    assert (
        client.patch(
            f"/api/v1/admin/users/{admin_b_id}",
            headers=admin_a_headers,
            json={"is_active": True},
        ).status_code
        == 200
    )

    barrier = threading.Barrier(2)

    def _deactivate_b() -> int:
        with session_factory() as db:
            acting = db.get(User, admin_a.user_id)
            assert acting is not None
            barrier.wait(timeout=5)
            try:
                admin_update_user(
                    db,
                    acting_admin=acting,
                    target_user_id=admin_b_id,
                    payload=AdminUpdateUserRequest(is_active=False),
                )
                return 200
            except Exception as exc:
                return getattr(exc, "status_code", 500)

    def _demote_a() -> int:
        with session_factory() as db:
            acting = db.get(User, admin_b_id)
            assert acting is not None
            barrier.wait(timeout=5)
            try:
                admin_update_user(
                    db,
                    acting_admin=acting,
                    target_user_id=admin_a.user_id,
                    payload=AdminUpdateUserRequest(role=UserRole.CITIZEN, department_id=None),
                )
                return 200
            except Exception as exc:
                return getattr(exc, "status_code", 500)

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_a = pool.submit(_deactivate_b)
        fut_b = pool.submit(_demote_a)
        statuses = sorted([fut_a.result(timeout=10), fut_b.result(timeout=10)])

    assert statuses[0] == 200
    assert statuses[1] in {401, 409}

    with session_factory() as db:
        active_admins = (
            db.query(User)
            .filter(User.role == UserRole.ADMIN.value, User.is_active.is_(True))
            .count()
        )
        assert active_admins == 1


def test_atomic_token_version_and_consecutive_security_updates(auth_test_env) -> None:
    client, session_factory, _ = auth_test_env
    _create_bootstrap_admin(session_factory)
    admin_headers = {
        "Authorization": f"Bearer {_login(client, 'admin@example.invalid', 'StrongAdminPassword!123')['access_token']}"
    }

    officer_resp = client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={
            "email": "officer.tv@example.invalid",
            "full_name": "Officer TV",
            "password": "OfficerPassword!123",
            "role": "OFFICER",
            "department_id": "D001",
            "can_handle_sensitive": False,
        },
    )
    assert officer_resp.status_code == 201
    officer_id = officer_resp.json()["user_id"]

    # Change 1: grant clearance -> token_version 1 -> 2
    assert (
        client.patch(
            f"/api/v1/admin/users/{officer_id}",
            headers=admin_headers,
            json={"can_handle_sensitive": True},
        ).status_code
        == 200
    )
    with session_factory() as db:
        assert db.get(User, officer_id).token_version == 2  # type: ignore[union-attr]

    # Token issued between change #1 and change #2 (tv=2)
    between_token = _login(client, "officer.tv@example.invalid", "OfficerPassword!123")[
        "access_token"
    ]
    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {between_token}"},
        ).status_code
        == 200
    )

    # Change 2: transfer department -> token_version 2 -> 3
    assert (
        client.patch(
            f"/api/v1/admin/users/{officer_id}",
            headers=admin_headers,
            json={"department_id": "D002"},
        ).status_code
        == 200
    )
    with session_factory() as db:
        assert db.get(User, officer_id).token_version == 3  # type: ignore[union-attr]

    assert (
        client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {between_token}"},
        ).status_code
        == 401
    )


def test_patch_blocks_admin_promotion_and_explicit_null_non_nullable_fields(auth_test_env) -> None:
    client, session_factory, _ = auth_test_env
    _create_bootstrap_admin(session_factory)
    admin_headers = {
        "Authorization": f"Bearer {_login(client, 'admin@example.invalid', 'StrongAdminPassword!123')['access_token']}"
    }

    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": "promote.target@example.invalid",
            "full_name": "Citizen Target",
            "password": "CitizenPassword!123",
        },
    )
    assert reg.status_code == 201
    target_id = reg.json()["user_id"]

    # Promoting CITIZEN -> ADMIN via PATCH is blocked (403)
    promote_resp = client.patch(
        f"/api/v1/admin/users/{target_id}",
        headers=admin_headers,
        json={"role": "ADMIN"},
    )
    assert promote_resp.status_code == 403

    # Explicit null on non-nullable PATCH fields is rejected (422)
    for bad_payload in (
        {"role": None},
        {"is_active": None},
        {"can_handle_sensitive": None},
        {"full_name": None},
    ):
        resp = client.patch(
            f"/api/v1/admin/users/{target_id}",
            headers=admin_headers,
            json=bad_payload,
        )
        assert resp.status_code == 422

    # Promote to OFFICER then demote back with explicit nullable department_id=None
    to_officer = client.patch(
        f"/api/v1/admin/users/{target_id}",
        headers=admin_headers,
        json={"role": "OFFICER", "department_id": "D001"},
    )
    assert to_officer.status_code == 200
    assert to_officer.json()["department_id"] == "D001"

    back_to_citizen = client.patch(
        f"/api/v1/admin/users/{target_id}",
        headers=admin_headers,
        json={"role": "CITIZEN", "department_id": None},
    )
    assert back_to_citizen.status_code == 200
    assert back_to_citizen.json()["department_id"] is None


def test_cors_allow_headers_restricted_without_wildcard(auth_test_env) -> None:
    client, _, _ = auth_test_env
    preflight = client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Authorization, Content-Type",
        },
    )
    assert preflight.status_code == 200
    allowed = {
        h.strip().lower()
        for h in preflight.headers.get("access-control-allow-headers", "").split(",")
        if h.strip()
    }
    assert "*" not in allowed
    assert {"authorization", "content-type"}.issubset(allowed)


def test_rate_limit_unit_window_expiry_and_bounded_key_eviction() -> None:
    fake_now = [100.0]
    limiter = SlidingWindowRateLimiter(
        max_requests=2,
        window_seconds=10.0,
        max_keys=3,
        clock=lambda: fake_now[0],
    )

    assert limiter.check_and_record("ip1:a")[0] is True
    assert limiter.check_and_record("ip1:a")[0] is True
    blocked, retry_after = limiter.check_and_record("ip1:a")
    assert blocked is False
    assert retry_after >= 1

    # Independent key still allowed
    assert limiter.check_and_record("ip1:b")[0] is True
    # Fill 3rd active slot
    assert limiter.check_and_record("k3")[0] is True
    assert limiter.key_count() == 3

    # Cache is full with 3 unexpired buckets: unseen keys fail closed and MUST NOT evict active blocked "ip1:a"
    overflow_allowed, overflow_retry = limiter.check_and_record("k4")
    assert overflow_allowed is False
    assert overflow_retry >= 1
    assert limiter.key_count() == 3
    assert limiter.check_and_record("ip1:a")[0] is False

    # Advance past expiry: expired buckets are purged safely, allowing both previously blocked and new keys
    fake_now[0] = 111.0
    assert limiter.check_and_record("k4")[0] is True
    assert limiter.check_and_record("ip1:a")[0] is True
    assert limiter.key_count() <= 3


def test_login_register_rate_limits_and_trusted_proxy_handling(
    auth_test_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = auth_test_env
    monkeypatch.setattr(settings, "login_rate_limit_max_attempts", 2)
    monkeypatch.setattr(settings, "login_rate_limit_window_seconds", 60)
    monkeypatch.setattr(settings, "login_ip_rate_limit_max_attempts", 5)
    monkeypatch.setattr(settings, "login_ip_rate_limit_window_seconds", 60)
    monkeypatch.setattr(settings, "register_rate_limit_max_attempts", 2)
    monkeypatch.setattr(settings, "register_rate_limit_window_seconds", 60)
    monkeypatch.setattr(settings, "trusted_proxy_ips", [])
    reset_rate_limiters()

    # Malformed login requests fail at 422 before creating rate-limiter keys
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "not-an-email", "password": "pw"},
        ).status_code
        == 422
    )
    assert login_rate_limiter.key_count() == 0
    assert login_ip_rate_limiter.key_count() == 0

    # Registration threshold (2 per client IP); spoofed X-Forwarded-For must be ignored
    r1 = client.post(
        "/api/v1/auth/register",
        headers={"X-Forwarded-For": "203.0.113.1"},
        json={
            "email": "rl1@example.invalid",
            "full_name": "Rate User 1",
            "password": "CitizenPassword!123",
        },
    )
    r2 = client.post(
        "/api/v1/auth/register",
        headers={"X-Forwarded-For": "203.0.113.2"},
        json={
            "email": "rl2@example.invalid",
            "full_name": "Rate User 2",
            "password": "CitizenPassword!123",
        },
    )
    r3 = client.post(
        "/api/v1/auth/register",
        headers={"X-Forwarded-For": "203.0.113.3"},
        json={
            "email": "rl3@example.invalid",
            "full_name": "Rate User 3",
            "password": "CitizenPassword!123",
        },
    )
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r3.status_code == 429
    assert "retry-after" in r3.headers

    # Login threshold keyed by (client IP + normalized email): separate emails are independent
    for _ in range(2):
        assert (
            client.post(
                "/api/v1/auth/login",
                json={"email": "rl1@example.invalid", "password": "WrongPassword!1"},
            ).status_code
            == 401
        )
    blocked_login = client.post(
        "/api/v1/auth/login",
        json={"email": "rl1@example.invalid", "password": "WrongPassword!1"},
    )
    assert blocked_login.status_code == 429
    assert "retry-after" in blocked_login.headers

    # Different normalized email still succeeds on its own key (4th attempt for this IP < aggregate 5)
    other_login = client.post(
        "/api/v1/auth/login",
        json={"email": "rl2@example.invalid", "password": "CitizenPassword!123"},
    )
    assert other_login.status_code == 200

    # 5th IP attempt succeeds against a new email, then 6th attempt from same IP across yet another
    # distinct email hits the aggregate per-IP limit (429 + Retry-After) BEFORE Argon2 runs.
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "spray1@example.invalid", "password": "WrongPassword!1"},
        ).status_code
        == 401
    )

    import app.core.security as sec_mod

    argon2_calls_on_blocked: list[str] = []
    orig_verify = sec_mod.verify_password

    def _spy_verify(plain: str, hashed: str) -> bool:
        argon2_calls_on_blocked.append(plain)
        return orig_verify(plain, hashed)

    monkeypatch.setattr(sec_mod, "verify_password", _spy_verify)
    ip_blocked = client.post(
        "/api/v1/auth/login",
        json={"email": "spray2@example.invalid", "password": "WrongPassword!1"},
    )
    assert ip_blocked.status_code == 429
    assert "retry-after" in ip_blocked.headers
    assert argon2_calls_on_blocked == []

    # When direct client IS trusted proxy (`testclient`), distinct X-Forwarded-For IPs have independent limits
    monkeypatch.setattr(settings, "trusted_proxy_ips", ["testclient"])
    different_ip_login = client.post(
        "/api/v1/auth/login",
        headers={"X-Forwarded-For": "198.51.100.99"},
        json={"email": "rl2@example.invalid", "password": "CitizenPassword!123"},
    )
    assert different_ip_login.status_code == 200

    reset_rate_limiters()
    r4 = client.post(
        "/api/v1/auth/register",
        headers={"X-Forwarded-For": "198.51.100.10"},
        json={
            "email": "rl4@example.invalid",
            "full_name": "Proxy User 4",
            "password": "CitizenPassword!123",
        },
    )
    assert r4.status_code == 201


def test_argon2_semaphore_bounds_releases_on_exception_and_no_open_db_tx(
    auth_test_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = auth_test_env
    configure_argon2_concurrency(1)
    monkeypatch.setattr(settings, "argon2_acquire_timeout_seconds", 0.05)

    # Semaphore must release cleanly even when the guarded body raises an exception
    with pytest.raises(RuntimeError, match="boom"):
        with argon2_execution_slot(timeout_seconds=0.1):
            raise RuntimeError("boom")

    # Holding the single slot forces a concurrent registration to fail fast with HTTP 429
    entered = threading.Event()
    release_holder = threading.Event()

    def _hold_slot() -> None:
        with argon2_execution_slot(timeout_seconds=0.5):
            entered.set()
            release_holder.wait(timeout=2)

    holder = threading.Thread(target=_hold_slot)
    holder.start()
    try:
        assert entered.wait(timeout=1)
        resp = client.post(
            "/api/v1/auth/register",
            json={
                "email": "saturated@example.invalid",
                "full_name": "Saturated User",
                "password": "CitizenPassword!123",
            },
        )
        assert resp.status_code == 429
    finally:
        release_holder.set()
        holder.join(timeout=2)

    # After release, registration succeeds again and Argon2 never holds an open DB tx
    after = client.post(
        "/api/v1/auth/register",
        json={
            "email": "recovered@example.invalid",
            "full_name": "Recovered User",
            "password": "CitizenPassword!123",
        },
    )
    assert after.status_code == 201

    # Concurrency across multiple threads never exceeds configured limit (2)
    configure_argon2_concurrency(2)
    monkeypatch.setattr(settings, "argon2_acquire_timeout_seconds", 2.0)
    counter_lock = threading.Lock()
    active_count = 0
    max_observed = 0

    def _slot_worker() -> None:
        nonlocal active_count, max_observed
        with argon2_execution_slot(timeout_seconds=2.0):
            with counter_lock:
                active_count += 1
                max_observed = max(max_observed, active_count)
            time.sleep(0.03)
            with counter_lock:
                active_count -= 1

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_slot_worker) for _ in range(4)]
        for fut in futures:
            fut.result(timeout=5)
    assert 1 <= max_observed <= 2

    # Verify the live request DB session has no open transaction during Argon2 in
    # /register, /login, and /change-password.
    _, session_factory, _ = auth_test_env
    tx_states_during_argon2: list[bool] = []
    orig_slot = security_mod.argon2_execution_slot
    active_sessions: list = []

    @contextmanager
    def _tracking_slot(*args, **kwargs):
        assert len(active_sessions) == 1
        tx_states_during_argon2.append(active_sessions[0].in_transaction())
        with orig_slot(*args, **kwargs):
            yield

    monkeypatch.setattr(security_mod, "argon2_execution_slot", _tracking_slot)

    def _tracking_get_db():
        with session_factory() as s:
            active_sessions.append(s)
            try:
                yield s
            finally:
                active_sessions.clear()

    app.dependency_overrides[get_db] = _tracking_get_db
    reg_tx_res = client.post(
        "/api/v1/auth/register",
        json={
            "email": "txcheck@example.invalid",
            "full_name": "Tx Check User",
            "password": "CitizenPassword!123",
        },
    )
    assert reg_tx_res.status_code == 201
    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": "txcheck@example.invalid", "password": "CitizenPassword!123"},
    )
    assert login_res.status_code == 200
    tok = login_res.json()["access_token"]
    pw_res = client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {tok}"},
        json={
            "current_password": "CitizenPassword!123",
            "new_password": "CitizenNewPassword!456",
        },
    )
    assert pw_res.status_code == 200
    # 1 hash in /register + 1 verify in /login + (1 verify + 1 hash) in /change-password
    assert len(tx_states_during_argon2) == 4
    assert all(state is False for state in tx_states_during_argon2)


def test_negative_patch_and_change_password_leave_db_state_unchanged(auth_test_env) -> None:
    client, session_factory, _ = auth_test_env
    admin = _create_bootstrap_admin(session_factory)
    admin_token = _login(client, "admin@example.invalid", "StrongAdminPassword!123")[
        "access_token"
    ]
    admin_headers = {"Authorization": f"Bearer {admin_token}"}

    officer_resp = client.post(
        "/api/v1/admin/users",
        headers=admin_headers,
        json={
            "email": "neg.officer@example.invalid",
            "full_name": "Negative Officer",
            "password": "OfficerPassword!123",
            "role": "OFFICER",
            "department_id": "D001",
            "can_handle_sensitive": False,
        },
    )
    assert officer_resp.status_code == 201
    officer_id = officer_resp.json()["user_id"]
    officer_tok = _login(client, "neg.officer@example.invalid", "OfficerPassword!123")[
        "access_token"
    ]
    officer_headers = {"Authorization": f"Bearer {officer_tok}"}

    # 1. PATCH unknown user ID -> 404
    assert (
        client.patch(
            f"/api/v1/admin/users/{uuid.uuid4()}",
            headers=admin_headers,
            json={"full_name": "Nobody"},
        ).status_code
        == 404
    )

    # 2. Empty PATCH payload -> 422 and state unchanged
    assert (
        client.patch(
            f"/api/v1/admin/users/{officer_id}",
            headers=admin_headers,
            json={},
        ).status_code
        == 422
    )

    # 3. OFFICER -> CITIZEN without explicit department_id=null -> 422 and state unchanged
    assert (
        client.patch(
            f"/api/v1/admin/users/{officer_id}",
            headers=admin_headers,
            json={"role": "CITIZEN"},
        ).status_code
        == 422
    )

    with session_factory() as db:
        stored_officer = db.get(User, officer_id)
        assert stored_officer is not None
        assert stored_officer.role == UserRole.OFFICER.value
        assert stored_officer.department_id == "D001"
        assert stored_officer.token_version == 1
        orig_officer_hash = stored_officer.password_hash

    # 4. Wrong current_password -> 401; token_version and password_hash unchanged
    assert (
        client.post(
            "/api/v1/auth/change-password",
            headers=officer_headers,
            json={
                "current_password": "WrongPassword!999",
                "new_password": "OfficerNewPassword!456",
            },
        ).status_code
        == 401
    )

    # 5. Identical current and new password -> 422; token_version and password_hash unchanged
    assert (
        client.post(
            "/api/v1/auth/change-password",
            headers=officer_headers,
            json={
                "current_password": "OfficerPassword!123",
                "new_password": "OfficerPassword!123",
            },
        ).status_code
        == 422
    )

    with session_factory() as db:
        stored_officer = db.get(User, officer_id)
        assert stored_officer is not None
        assert stored_officer.password_hash == orig_officer_hash
        assert stored_officer.token_version == 1
    assert client.get("/api/v1/auth/me", headers=officer_headers).status_code == 200

    # 6. ADMIN attempting a password below the 12-character minimum -> 422; state unchanged
    with session_factory() as db:
        stored_admin = db.get(User, admin.user_id)
        assert stored_admin is not None
        orig_admin_hash = stored_admin.password_hash

    assert (
        client.post(
            "/api/v1/auth/change-password",
            headers=admin_headers,
            json={
                "current_password": "StrongAdminPassword!123",
                "new_password": "TooShort1!",
            },
        ).status_code
        == 422
    )
    with session_factory() as db:
        stored_admin = db.get(User, admin.user_id)
        assert stored_admin is not None
        assert stored_admin.password_hash == orig_admin_hash
        assert stored_admin.token_version == 1
    assert client.get("/api/v1/auth/me", headers=admin_headers).status_code == 200


def test_authenticate_user_rechecks_live_state_after_argon2(
    auth_test_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, session_factory, _ = auth_test_env
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": "race.login@example.invalid",
            "full_name": "Race Login User",
            "password": "CitizenPassword!123",
        },
    )
    assert reg.status_code == 201
    user_id = reg.json()["user_id"]

    # Case 1: role and token_version change committed by another session while Argon2 runs
    orig_verify = auth_service_mod.verify_password
    promoted_once = False

    def _bump_tv_during_verify(plain: str, hashed: str) -> bool:
        nonlocal promoted_once
        ok = orig_verify(plain, hashed)
        if not promoted_once:
            promoted_once = True
            with session_factory() as other_db:
                target = other_db.get(User, user_id)
                assert target is not None
                target.role = UserRole.OFFICER.value
                target.department_id = "D001"
                target.token_version = 2
                other_db.commit()
        return ok

    monkeypatch.setattr(auth_service_mod, "verify_password", _bump_tv_during_verify)
    login_updated = client.post(
        "/api/v1/auth/login",
        json={"email": "race.login@example.invalid", "password": "CitizenPassword!123"},
    )
    assert login_updated.status_code == 200
    assert login_updated.json()["user"]["role"] == "OFFICER"
    tok = login_updated.json()["access_token"]
    me_res = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"})
    assert me_res.status_code == 200
    assert me_res.json()["role"] == "OFFICER"

    # Case 2: user deactivated while Argon2 runs -> login must fail with 401
    def _deactivate_during_verify(plain: str, hashed: str) -> bool:
        ok = orig_verify(plain, hashed)
        with session_factory() as other_db:
            target = other_db.get(User, user_id)
            assert target is not None
            target.is_active = False
            other_db.commit()
        return ok

    monkeypatch.setattr(auth_service_mod, "verify_password", _deactivate_during_verify)
    login_deactivated = client.post(
        "/api/v1/auth/login",
        json={"email": "race.login@example.invalid", "password": "CitizenPassword!123"},
    )
    assert login_deactivated.status_code == 401


def test_engine_cache_thread_safe_and_lifespan_db_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dispose_cached_engines()

    # FastAPI lifespan startup & shutdown must keep /health working without DATABASE_URL
    monkeypatch.setattr(settings, "database_url", None)
    with TestClient(app) as lifespan_client:
        health = lifespan_client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
    assert deps_mod._engine_cache == {}

    # Concurrent _get_session_factory initialization for a URL creates a single engine
    db_file = tmp_path / "engine_cache_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    monkeypatch.setattr(settings, "database_url", db_url)

    created_engines: list = []
    orig_create_db_engine = deps_mod.create_db_engine

    def _counting_create_db_engine(url: str):
        eng = orig_create_db_engine(url)
        created_engines.append(eng)
        return eng

    monkeypatch.setattr(deps_mod, "create_db_engine", _counting_create_db_engine)
    barrier = threading.Barrier(4)
    try:
        def _worker():
            barrier.wait(timeout=5)
            return deps_mod._get_session_factory()

        with ThreadPoolExecutor(max_workers=4) as pool:
            factories = [fut.result(timeout=5) for fut in [pool.submit(_worker) for _ in range(4)]]

        assert len(created_engines) == 1
        assert len({id(f) for f in factories}) == 1
        assert db_url in deps_mod._engine_cache
    finally:
        dispose_cached_engines()
    assert deps_mod._engine_cache == {}


def test_httponly_cookie_session_restore_and_logout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Login sets an HttpOnly cookie, /me restores session without Bearer header, and /logout invalidates."""
    db_file = tmp_path / "cookie_auth_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    command.upgrade(_make_alembic_config(db_url), "head")

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    monkeypatch.setattr(settings, "jwt_secret_key", TEST_JWT_SECRET)
    monkeypatch.setattr(settings, "database_url", db_url)
    reset_rate_limiters()
    configure_argon2_concurrency(settings.argon2_max_concurrency)

    def _override_get_db() -> Generator:
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as client:
            reg = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "cookie.citizen@nanded.demo.invalid",
                    "full_name": "Cookie Citizen",
                    "password": "StrongCookiePass!123",
                },
            )
            assert reg.status_code == 201, reg.text

            login_resp = client.post(
                "/api/v1/auth/login",
                json={
                    "email": "cookie.citizen@nanded.demo.invalid",
                    "password": "StrongCookiePass!123",
                },
            )
            assert login_resp.status_code == 200, login_resp.text
            set_cookie = login_resp.headers.get("set-cookie", "")
            assert f"{settings.auth_cookie_name}=" in set_cookie
            assert "httponly" in set_cookie.lower()
            token = login_resp.json()["access_token"]

            # Session restore via cookie without Authorization header
            me_resp = client.get("/api/v1/auth/me")
            assert me_resp.status_code == 200, me_resp.text
            assert me_resp.json()["email"] == "cookie.citizen@nanded.demo.invalid"
            assert me_resp.json()["role"] == "CITIZEN"

            # Explicit logout clears cookie and bumps token_version
            logout_resp = client.post("/api/v1/auth/logout")
            assert logout_resp.status_code == 200
            assert logout_resp.json()["status"] == "logged_out"

            # Cookie is cleared -> /me returns 401
            assert client.get("/api/v1/auth/me").status_code == 401

            # Old Bearer JWT is also rejected server-side because token_version was incremented
            assert (
                client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {token}"},
                ).status_code
                == 401
            )
    finally:
        app.dependency_overrides.clear()
        engine.dispose()

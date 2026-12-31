"""Focused tests verifying standard email/password auth with zero email OTP or MFA challenges."""

from collections.abc import Generator
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.api.deps import get_db
from app.config import ROOT_DIR, settings
from app.core.rate_limit import reset_rate_limiters
from app.core.security import hash_password
from app.db.session import create_db_engine, create_session_factory
from app.ingestion.loader import ingest_datasets
from app.main import app
from app.models.category_master import GrievanceCategoryMaster
from app.models.user import User, UserRole

TEST_JWT_SECRET = "normal-password-auth-test-secret-key-at-least-32-chars!"
TRUSTED_ORIGIN = "http://localhost:5173"


def _make_alembic_config(db_url: str) -> Config:
    backend_dir = ROOT_DIR / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture()
def auth_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict, None, None]:
    db_file = tmp_path / "normal_auth.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    monkeypatch.setattr(settings, "grs_db_mode", "sqlite")
    monkeypatch.setattr(settings, "sqlite_db_path", db_file)
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "jwt_secret_key", TEST_JWT_SECRET)
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "cors_origins", [TRUSTED_ORIGIN])
    reset_rate_limiters()

    command.upgrade(_make_alembic_config(db_url), "head")
    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    ids: dict[str, str] = {}
    with sf() as db:
        ingest_datasets(db, ROOT_DIR / "data" / "synthetic")
        cat = db.scalar(select(GrievanceCategoryMaster).limit(1))
        assert cat is not None
        cat_id = cat.category_id
        for email, name, pw, role, dept, email_verified, is_active in [
            ("admin@auth.test", "Admin User", "AdminStrong!123", UserRole.ADMIN, None, False, True),
            ("officer@auth.test", "Officer User", "OfficerPass!123", UserRole.OFFICER, "D002", False, True),
            ("legacy@auth.test", "Legacy Citizen", "LegacyPass!123", UserRole.CITIZEN, None, False, True),
            ("inactive@auth.test", "Inactive User", "InactivePass!123", UserRole.CITIZEN, None, True, False),
        ]:
            uid = str(uuid.uuid4())
            db.add(
                User(
                    user_id=uid,
                    email=email,
                    full_name=name,
                    password_hash=hash_password(pw),
                    role=role.value,
                    department_id=dept,
                    can_handle_sensitive=False,
                    is_active=is_active,
                    email_verified=email_verified,
                    token_version=1,
                )
            )
            ids[email] = uid
        db.commit()

    def _override_db() -> Generator:
        with sf() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        with TestClient(app, base_url="https://testserver") as client:
            yield {"client": client, "sf": sf, "ids": ids, "cat_id": cat_id}
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()
        engine.dispose()


def test_citizen_signup_immediate_login_and_role_restriction(auth_env: dict) -> None:
    client: TestClient = auth_env["client"]

    # Public signup cannot request elevated roles.
    bad_role = client.post(
        "/api/v1/auth/register",
        json={
            "email": "attacker@auth.test",
            "full_name": "Bad Actor",
            "password": "StrongPassword!123",
            "role": "ADMIN",
        },
    )
    assert bad_role.status_code == 422

    # Citizen registration succeeds immediately without OTP.
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "email": "new.citizen@auth.test",
            "full_name": "New Citizen",
            "password": "CitizenPass!123",
        },
    )
    assert reg.status_code == 201, reg.text
    assert reg.json()["role"] == "CITIZEN"
    assert "email_verified" not in reg.json()
    assert "mfa_enabled" not in reg.json()

    # Immediate login works with email + password only.
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "new.citizen@auth.test", "password": "CitizenPass!123"},
    )
    assert login.status_code == 200, login.text
    body = login.json()
    assert body["access_token"]
    assert body["user"]["role"] == "CITIZEN"
    assert "mfa_required" not in body

    # Grievance submission works immediately with no email verification barrier.
    submit = client.post(
        "/api/v1/grievances",
        headers={
            "Authorization": f"Bearer {body['access_token']}",
            "Idempotency-Key": "normal-auth-grievance-1",
        },
        json={
            "category_id": auth_env["cat_id"],
            "title": "Broken water pipe near market",
            "complaint_text": "Water has been leaking onto the road near the market since morning.",
            "input_language": "en",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Market Road",
            "confirm_submission": True,
        },
    )
    assert submit.status_code == 201, submit.text


def test_legacy_unverified_citizen_and_staff_login_directly_in_production(auth_env: dict) -> None:
    client: TestClient = auth_env["client"]

    # Legacy citizen with email_verified=False logs in and submits grievances without email OTP.
    cit_login = client.post(
        "/api/v1/auth/login",
        json={"email": "legacy@auth.test", "password": "LegacyPass!123"},
    )
    assert cit_login.status_code == 200, cit_login.text
    cit_token = cit_login.json()["access_token"]
    assert cit_token
    submit = client.post(
        "/api/v1/grievances",
        headers={
            "Authorization": f"Bearer {cit_token}",
            "Idempotency-Key": "legacy-unverified-grievance-1",
        },
        json={
            "category_id": auth_env["cat_id"],
            "title": "Street drainage blocked",
            "complaint_text": "Drainage overflow has caused standing water on the main street.",
            "input_language": "en",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Station Road",
            "confirm_submission": True,
        },
    )
    assert submit.status_code == 201, submit.text

    # Officer and Admin log in directly in production mode without any MFA/OTP challenge.
    for email, password, expected_role in [
        ("officer@auth.test", "OfficerPass!123", "OFFICER"),
        ("admin@auth.test", "AdminStrong!123", "ADMIN"),
    ]:
        client.cookies.clear()
        resp = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["access_token"]
        assert data["user"]["role"] == expected_role
        assert "mfa_required" not in data

    # Wrong password and inactive accounts remain blocked.
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "officer@auth.test", "password": "WrongPassword!999"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": "inactive@auth.test", "password": "InactivePass!123"},
        ).status_code
        == 401
    )


def test_removed_email_otp_and_mfa_endpoints_and_refresh_csrf_intact(auth_env: dict) -> None:
    client: TestClient = auth_env["client"]

    # Obsolete email verification / OTP / MFA endpoints are removed.
    for path in [
        "/api/v1/auth/verify-email",
        "/api/v1/auth/resend-verification-otp",
        "/api/v1/auth/mfa/resend",
        "/api/v1/auth/mfa/enroll/start",
        "/api/v1/auth/mfa/enroll/confirm",
        "/api/v1/auth/mfa/verify",
        f"/api/v1/admin/users/{auth_env['ids']['officer@auth.test']}/mfa/reset",
    ]:
        resp = client.post(path, json={})
        assert resp.status_code in {404, 405}, f"{path} returned {resp.status_code}"

    # Refresh rotation + CSRF protection + logout revocation remain active.
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@auth.test", "password": "AdminStrong!123"},
    )
    assert login.status_code == 200, login.text
    admin_tok = login.json()["access_token"]

    assert client.post("/api/v1/auth/refresh").status_code == 403
    refreshed = client.post("/api/v1/auth/refresh", headers={"Origin": TRUSTED_ORIGIN})
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["access_token"]

    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {admin_tok}"})
    assert me.status_code == 200, me.text

    logout = client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {admin_tok}"})
    assert logout.status_code == 200, logout.text
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {admin_tok}"}).status_code == 401

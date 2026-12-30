"""Isolated tests for Two-Step Auth: Mandatory Officer/Admin Email OTP on every login."""

from collections.abc import Generator
from datetime import timedelta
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
from app.db.types import utc_now
from app.ingestion.loader import ingest_datasets
from app.main import app
from app.models.audit_log import AuditLog
from app.models.email_otp import EmailVerificationOtp
from app.models.mfa import MfaLoginChallenge
from app.models.user import User, UserRole
from app.services.email_otp_service import (
    clear_mock_sent_emails_for_test,
    get_last_mock_otp_for_test,
)

TEST_JWT_SECRET = "official-email-otp-test-secret-key-at-least-32-chars!"


def _make_alembic_config(db_url: str) -> Config:
    backend_dir = ROOT_DIR / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture()
def mfa_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict, None, None]:
    db_file = tmp_path / "official_email_otp.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    monkeypatch.setattr(settings, "grs_db_mode", "sqlite")
    monkeypatch.setattr(settings, "sqlite_db_path", db_file)
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "jwt_secret_key", TEST_JWT_SECRET)
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "email_provider", "mock")
    monkeypatch.setattr(settings, "mfa_enforce_for_staff", True)
    monkeypatch.setattr(settings, "mfa_max_attempts", 5)
    monkeypatch.setattr(settings, "email_otp_max_attempts", 5)
    monkeypatch.setattr(settings, "email_otp_resend_cooldown_seconds", 60)
    monkeypatch.setattr(settings, "mfa_rate_limit_max_attempts", 30)
    clear_mock_sent_emails_for_test()
    reset_rate_limiters()

    command.upgrade(_make_alembic_config(db_url), "head")
    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    ids: dict[str, str] = {}
    with sf() as db:
        ingest_datasets(db, ROOT_DIR / "data" / "synthetic")
        db.commit()
        for email, name, pw, role, dept in [
            ("admin@mfa.test", "MFA Admin", "AdminStrong!123", UserRole.ADMIN, None),
            ("officer@mfa.test", "MFA Officer", "OfficerPass!123", UserRole.OFFICER, "D002"),
            ("citizen@mfa.test", "MFA Citizen", "CitizenPass!123", UserRole.CITIZEN, None),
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
                    is_active=True,
                    email_verified=True,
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
        with TestClient(app) as client:
            yield {"client": client, "sf": sf, "ids": ids, "db_url": db_url}
    finally:
        app.dependency_overrides.clear()
        clear_mock_sent_emails_for_test()
        reset_rate_limiters()
        engine.dispose()


def test_migration_0026_upgrade_check_and_downgrade(tmp_path: Path) -> None:
    db_file = tmp_path / "mig_0026.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = _make_alembic_config(db_url)
    command.upgrade(cfg, "0025_citizen_email_otp")
    command.upgrade(cfg, "0026_staff_totp_mfa")
    command.upgrade(cfg, "head")  # later migrations may follow 0026
    command.check(cfg)
    command.downgrade(cfg, "0025_citizen_email_otp")


def test_officer_and_admin_require_email_otp_every_login_and_totp_is_disabled(mfa_env: dict) -> None:
    client: TestClient = mfa_env["client"]
    sf = mfa_env["sf"]

    # 1. Verified citizen logs in directly with password only (OTP is registration-only).
    cit_login = client.post(
        "/api/v1/auth/login",
        json={"email": "citizen@mfa.test", "password": "CitizenPass!123"},
    )
    assert cit_login.status_code == 200
    assert "access_token" in cit_login.json()
    client.cookies.clear()

    # 2. Old TOTP enrollment routes are disabled (410 Gone).
    assert client.post("/api/v1/auth/mfa/enroll/start").status_code == 410
    assert client.post("/api/v1/auth/mfa/enroll/confirm").status_code == 410

    # 3. Officer login returns Email OTP challenge with NO tokens and NO cookies.
    off_login = client.post(
        "/api/v1/auth/login",
        json={"email": "officer@mfa.test", "password": "OfficerPass!123"},
    )
    assert off_login.status_code == 200, off_login.text
    off_body = off_login.json()
    assert off_body["mfa_required"] is True
    assert off_body["mfa_method"] == "email_otp"
    assert off_body["mfa_enrollment_required"] is False
    assert off_body["masked_email"] == "of***@mfa.test"
    assert "access_token" not in off_body
    assert len(client.cookies) == 0

    first_otp = get_last_mock_otp_for_test("officer@mfa.test")
    assert first_otp is not None and len(first_otp) == 6

    # 4. Resend enforces 60s cooldown.
    resend_blocked = client.post(
        "/api/v1/auth/mfa/resend",
        json={"mfa_challenge_token": off_body["mfa_challenge_token"]},
    )
    assert resend_blocked.status_code == 429

    # 5. After cooldown expires, resend invalidates the old OTP and sends a fresh one.
    with sf() as db:
        latest_otp = db.scalar(
            select(EmailVerificationOtp)
            .where(EmailVerificationOtp.user_id == mfa_env["ids"]["officer@mfa.test"])
            .order_by(EmailVerificationOtp.created_at.desc())
        )
        latest_otp.resend_available_at = utc_now() - timedelta(seconds=5)
        db.commit()

    resend_ok = client.post(
        "/api/v1/auth/mfa/resend",
        json={"mfa_challenge_token": off_body["mfa_challenge_token"]},
    )
    assert resend_ok.status_code == 200, resend_ok.text
    second_otp = get_last_mock_otp_for_test("officer@mfa.test")
    assert second_otp is not None
    if second_otp != first_otp:
        assert (
            client.post(
                "/api/v1/auth/mfa/verify",
                json={"mfa_challenge_token": off_body["mfa_challenge_token"], "otp_code": first_otp},
            ).status_code
            == 400
        )

    # 6. Verify succeeds and issues tokens/cookies; challenge is single-use.
    verified = client.post(
        "/api/v1/auth/mfa/verify",
        json={"mfa_challenge_token": off_body["mfa_challenge_token"], "otp_code": second_otp},
    )
    assert verified.status_code == 200, verified.text
    assert "access_token" in verified.json()
    assert verified.json()["user"]["role"] == "OFFICER"

    replay_challenge = client.post(
        "/api/v1/auth/mfa/verify",
        json={"mfa_challenge_token": off_body["mfa_challenge_token"], "otp_code": second_otp},
    )
    assert replay_challenge.status_code == 401
    client.cookies.clear()

    # 7. Next Officer login MUST require a brand new Email OTP again.
    off_login_2 = client.post(
        "/api/v1/auth/login",
        json={"email": "officer@mfa.test", "password": "OfficerPass!123"},
    )
    assert off_login_2.status_code == 200
    assert off_login_2.json()["mfa_required"] is True
    assert "access_token" not in off_login_2.json()
    assert len(client.cookies) == 0

    # 8. Admin login also requires Email OTP every time.
    adm_login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@mfa.test", "password": "AdminStrong!123"},
    )
    assert adm_login.status_code == 200
    assert adm_login.json()["mfa_required"] is True
    assert adm_login.json()["mfa_method"] == "email_otp"
    assert "access_token" not in adm_login.json()
    adm_otp = get_last_mock_otp_for_test("admin@mfa.test")
    adm_verify = client.post(
        "/api/v1/auth/mfa/verify",
        json={"mfa_challenge_token": adm_login.json()["mfa_challenge_token"], "otp_code": adm_otp},
    )
    assert adm_verify.status_code == 200
    assert adm_verify.json()["user"]["role"] == "ADMIN"

    # 9. Audit logs never contain raw OTP codes.
    with sf() as db:
        actions = list(db.scalars(select(AuditLog.action)).all())
        assert "MFA_CHALLENGE_CREATED" in actions
        assert "MFA_VERIFIED" in actions
        assert "EMAIL_OTP_SENT" in actions
        for row in db.scalars(select(AuditLog)).all():
            assert first_otp not in (row.summary or "")
            assert second_otp not in (row.summary or "")
            assert adm_otp not in (row.summary or "")


def test_expired_challenge_attempt_limit_production_fail_closed_and_admin_reset(
    mfa_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    client: TestClient = mfa_env["client"]
    sf = mfa_env["sf"]

    # 1. Production fails closed even if MFA_ENFORCE_FOR_STAFF=false.
    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "mfa_enforce_for_staff", False)
    prod_login = client.post(
        "/api/v1/auth/login",
        json={"email": "officer@mfa.test", "password": "OfficerPass!123"},
    )
    assert prod_login.status_code == 200
    assert prod_login.json()["mfa_required"] is True
    assert "access_token" not in prod_login.json()
    ch_prod = prod_login.json()["mfa_challenge_token"]
    monkeypatch.setattr(settings, "app_env", "development")
    monkeypatch.setattr(settings, "mfa_enforce_for_staff", True)

    # 2. Expired challenge is rejected with 401.
    with sf() as db:
        ch_row = db.scalar(select(MfaLoginChallenge).order_by(MfaLoginChallenge.created_at.desc()))
        ch_row.expires_at = utc_now() - timedelta(seconds=5)
        db.commit()
    assert (
        client.post(
            "/api/v1/auth/mfa/verify",
            json={"mfa_challenge_token": ch_prod, "otp_code": "123456"},
        ).status_code
        == 401
    )

    # 3. Max wrong attempts invalidates challenge with 429.
    login_attempts = client.post(
        "/api/v1/auth/login",
        json={"email": "officer@mfa.test", "password": "OfficerPass!123"},
    )
    tok = login_attempts.json()["mfa_challenge_token"]
    real_otp = get_last_mock_otp_for_test("officer@mfa.test")
    wrong = "000000" if real_otp != "000000" else "999999"
    for idx in range(4):
        assert (
            client.post(
                "/api/v1/auth/mfa/verify",
                json={"mfa_challenge_token": tok, "otp_code": wrong},
            ).status_code
            == 400
        ), f"attempt {idx + 1}"
    assert (
        client.post(
            "/api/v1/auth/mfa/verify",
            json={"mfa_challenge_token": tok, "otp_code": wrong},
        ).status_code
        == 429
    )

    # 4. Admin can reset staff MFA state & revoke sessions with PROTECTED audit.
    adm_login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@mfa.test", "password": "AdminStrong!123"},
    )
    adm_otp = get_last_mock_otp_for_test("admin@mfa.test")
    adm_verify = client.post(
        "/api/v1/auth/mfa/verify",
        json={"mfa_challenge_token": adm_login.json()["mfa_challenge_token"], "otp_code": adm_otp},
    )
    adm_token = adm_verify.json()["access_token"]
    client.cookies.clear()

    reset_resp = client.post(
        f"/api/v1/admin/users/{mfa_env['ids']['officer@mfa.test']}/mfa/reset",
        headers={"Authorization": f"Bearer {adm_token}"},
    )
    assert reset_resp.status_code == 200
    assert reset_resp.json()["mfa_enabled"] is False
    with sf() as db:
        aud = db.scalar(select(AuditLog).where(AuditLog.action == "MFA_RESET"))
        assert aud is not None
        assert aud.retention_class == "PROTECTED"

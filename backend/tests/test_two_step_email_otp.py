"""Isolated tests for Two-Step Auth Phase 2: Citizen Email OTP verification via Resend/mock."""

from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select, text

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
from app.models.user import User, UserRole
from app.services import email_otp_service
from app.services.email_otp_service import (
    clear_mock_sent_emails_for_test,
    get_last_mock_otp_for_test,
)

TEST_JWT_SECRET = "phase2-email-otp-test-secret-key-at-least-32-chars"


def _make_alembic_config(db_url: str) -> Config:
    backend_dir = ROOT_DIR / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture()
def otp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict, None, None]:
    db_file = tmp_path / "phase2_email_otp.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    monkeypatch.setattr(settings, "grs_db_mode", "sqlite")
    monkeypatch.setattr(settings, "sqlite_db_path", db_file)
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "jwt_secret_key", TEST_JWT_SECRET)
    monkeypatch.setattr(settings, "email_provider", "mock")
    monkeypatch.setattr(settings, "email_otp_resend_cooldown_seconds", 60)
    monkeypatch.setattr(settings, "email_otp_expiry_minutes", 5)
    monkeypatch.setattr(settings, "email_otp_max_attempts", 5)
    monkeypatch.setattr(settings, "email_otp_rate_limit_max_attempts", 10)
    monkeypatch.setattr(settings, "email_otp_ip_rate_limit_max_attempts", 30)
    clear_mock_sent_emails_for_test()
    reset_rate_limiters()

    command.upgrade(_make_alembic_config(db_url), "head")
    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    with sf() as db:
        ingest_datasets(db, ROOT_DIR / "data" / "synthetic")
        db.commit()

    def _override_db() -> Generator:
        with sf() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        with TestClient(app) as client:
            yield {"client": client, "sf": sf, "db_url": db_url}
    finally:
        app.dependency_overrides.clear()
        clear_mock_sent_emails_for_test()
        reset_rate_limiters()
        engine.dispose()


def _register(client: TestClient, email: str, password: str = "CitizenPass!123") -> dict:
    r = client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": "OTP Citizen", "password": password},
    )
    assert r.status_code == 201, r.text
    return r.json()


def _login(client: TestClient, email: str, password: str = "CitizenPass!123") -> str:
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def test_migration_0025_backfills_existing_users_and_downgrades(tmp_path: Path) -> None:
    db_file = tmp_path / "mig_0025.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = _make_alembic_config(db_url)

    command.upgrade(cfg, "0024_merge_ext1_ext3_heads")
    eng = create_db_engine(db_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO users (user_id, email, full_name, password_hash, role, can_handle_sensitive, is_active, token_version) "
                "VALUES (:uid, :email, 'Legacy Citizen', :pw, 'CITIZEN', 0, 1, 1)"
            ),
            {"uid": str(uuid.uuid4()), "email": "legacy@test.local", "pw": hash_password("StrongPass!123")},
        )
    eng.dispose()

    command.upgrade(cfg, "0025_citizen_email_otp")
    eng = create_db_engine(db_url)
    with eng.connect() as conn:
        verified = conn.execute(
            text("SELECT email_verified FROM users WHERE email = 'legacy@test.local'")
        ).scalar_one()
        assert bool(verified) is True
    eng.dispose()

    command.downgrade(cfg, "0024_merge_ext1_ext3_heads")


def test_unverified_citizen_blocked_then_verified_can_submit_grievance(otp_env: dict) -> None:
    client: TestClient = otp_env["client"]
    sf = otp_env["sf"]
    email = "newcitizen@test.local"

    reg = _register(client, email)
    assert reg["email_verified"] is False
    otp = get_last_mock_otp_for_test(email)
    assert otp is not None and len(otp) == 6 and otp.isdigit()
    # Never expose OTP in API response or database plaintext
    assert otp not in str(reg)
    with sf() as db:
        row = db.scalar(select(EmailVerificationOtp))
        assert row is not None and row.otp_hash != otp
        audits = list(db.scalars(select(AuditLog).where(AuditLog.action == "EMAIL_OTP_SENT")).all())
        assert len(audits) == 1
        assert otp not in audits[0].summary
        assert otp not in str(audits[0].metadata_json)

    tok = _login(client, email)
    grievance_payload = {
        "category_id": "C008",
        "title": "Garbage overflow in test area",
        "complaint_text": "Overflowing waste bin near Ardhapur Town market.",
        "input_language": "en",
        "broad_location_taluka": "Ardhapur",
        "broad_location_locality": "Ardhapur Town",
        "confirm_submission": True,
    }
    hdr = {"Authorization": f"Bearer {tok}", "Idempotency-Key": f"otp-gate-{uuid.uuid4().hex}"}

    # Unverified citizen MUST be blocked from submitting grievances or creating drafts (403)
    assert client.post("/api/v1/grievances", json=grievance_payload, headers=hdr).status_code == 403
    assert (
        client.post(
            "/api/v1/intake/drafts",
            json={"message_text": "Water leak near bus stand"},
            headers={"Authorization": f"Bearer {tok}"},
        ).status_code
        == 403
    )

    # Verify with valid 6-digit OTP
    vr = client.post("/api/v1/auth/verify-email", json={"email": email, "otp": otp})
    assert vr.status_code == 200, vr.text
    assert vr.json()["email_verified"] is True

    # Now grievance submission succeeds (201)
    ok_res = client.post("/api/v1/grievances", json=grievance_payload, headers=hdr)
    assert ok_res.status_code == 201, ok_res.text

    with sf() as db:
        assert db.scalar(select(AuditLog).where(AuditLog.action == "EMAIL_VERIFIED")) is not None


def test_wrong_attempts_limit_expiry_cooldown_and_invalidation(otp_env: dict) -> None:
    client: TestClient = otp_env["client"]
    sf = otp_env["sf"]
    email = "limits@test.local"
    _register(client, email)
    first_otp = get_last_mock_otp_for_test(email)
    assert first_otp is not None
    wrong_otp = "000000" if first_otp != "000000" else "999999"

    # Immediate resend violates 60s cooldown -> 429
    r_cool = client.post("/api/v1/auth/resend-verification-otp", json={"email": email})
    assert r_cool.status_code == 429
    assert "Retry-After" in r_cool.headers

    # 4 wrong attempts -> 400; 5th wrong attempt -> 429 and OTP invalidated
    for _ in range(4):
        assert client.post("/api/v1/auth/verify-email", json={"email": email, "otp": wrong_otp}).status_code == 400
    assert client.post("/api/v1/auth/verify-email", json={"email": email, "otp": wrong_otp}).status_code == 429
    # Even the correct old code now fails because max attempts invalidated it
    assert client.post("/api/v1/auth/verify-email", json={"email": email, "otp": first_otp}).status_code == 400

    # Push resend cooldown into past -> resend succeeds and issues a new code
    with sf() as db:
        row = db.scalar(select(EmailVerificationOtp))
        row.resend_available_at = utc_now() - timedelta(seconds=5)
        db.commit()
    r_new = client.post("/api/v1/auth/resend-verification-otp", json={"email": email})
    assert r_new.status_code == 200
    second_otp = get_last_mock_otp_for_test(email)
    assert second_otp is not None

    # Expire the second OTP -> rejected with 400
    with sf() as db:
        active = db.scalar(
            select(EmailVerificationOtp)
            .where(EmailVerificationOtp.invalidated_at.is_(None))
            .order_by(EmailVerificationOtp.created_at.desc())
        )
        active.expires_at = utc_now() - timedelta(seconds=5)
        db.commit()
    assert client.post("/api/v1/auth/verify-email", json={"email": email, "otp": second_otp}).status_code == 400


def test_resend_invalidates_previous_otp(otp_env: dict) -> None:
    client: TestClient = otp_env["client"]
    sf = otp_env["sf"]
    email = "invalidate@test.local"
    _register(client, email)
    old_otp = get_last_mock_otp_for_test(email)

    with sf() as db:
        row = db.scalar(select(EmailVerificationOtp))
        row.resend_available_at = utc_now() - timedelta(seconds=5)
        db.commit()

    assert client.post("/api/v1/auth/resend-verification-otp", json={"email": email}).status_code == 200
    new_otp = get_last_mock_otp_for_test(email)
    if new_otp != old_otp:
        assert client.post("/api/v1/auth/verify-email", json={"email": email, "otp": old_otp}).status_code == 400
    assert client.post("/api/v1/auth/verify-email", json={"email": email, "otp": new_otp}).status_code == 200


def test_resend_provider_http_call_and_missing_key_503(
    otp_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    client: TestClient = otp_env["client"]
    monkeypatch.setattr(settings, "email_provider", "resend")
    monkeypatch.setattr(settings, "resend_api_key", None)

    r_missing = client.post(
        "/api/v1/auth/register",
        json={"email": "nokey@test.local", "full_name": "No Key", "password": "CitizenPass!123"},
    )
    assert r_missing.status_code == 503

    captured: list[dict] = []

    def _fake_post(url: str, *, headers: dict, json: dict, timeout: float):
        captured.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return httpx.Response(200, json={"id": "email_123"})

    monkeypatch.setattr(settings, "resend_api_key", "re_test_dummy_key")
    monkeypatch.setattr(email_otp_service.httpx, "post", _fake_post)

    r_ok = client.post(
        "/api/v1/auth/register",
        json={"email": "resendok@test.local", "full_name": "Resend OK", "password": "CitizenPass!123"},
    )
    assert r_ok.status_code == 201
    assert len(captured) == 1
    assert captured[0]["headers"]["Authorization"] == "Bearer re_test_dummy_key"
    assert captured[0]["json"]["to"] == ["resendok@test.local"]


def test_email_otp_rate_limiting_returns_429(otp_env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    client: TestClient = otp_env["client"]
    monkeypatch.setattr(settings, "email_otp_rate_limit_max_attempts", 2)
    reset_rate_limiters()
    _register(client, "rl@test.local")

    assert client.post("/api/v1/auth/verify-email", json={"email": "rl@test.local", "otp": "123456"}).status_code == 400
    assert client.post("/api/v1/auth/verify-email", json={"email": "rl@test.local", "otp": "123456"}).status_code == 400
    assert client.post("/api/v1/auth/verify-email", json={"email": "rl@test.local", "otp": "123456"}).status_code == 429


def test_smtp_provider_delivers_to_any_recipient_and_clears_cooldown_on_failure(
    otp_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    client: TestClient = otp_env["client"]
    monkeypatch.setattr(settings, "email_provider", "smtp")
    monkeypatch.setattr(settings, "smtp_username", "sender@gmail.com")
    monkeypatch.setattr(settings, "smtp_password", "abcd efgh ijkl mnop")
    monkeypatch.setattr(settings, "smtp_from_email", "HackFusion <sender@gmail.com>")

    sent_messages: list = []

    class _FakeSmtp:
        def __init__(self, host, port, timeout=15):
            assert host == settings.smtp_host
            assert port == settings.smtp_port

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self):
            pass

        def login(self, user, pw):
            assert user == "sender@gmail.com"
            assert pw == "abcd efgh ijkl mnop"

        def send_message(self, msg):
            sent_messages.append(msg)

    monkeypatch.setattr(email_otp_service.smtplib, "SMTP", _FakeSmtp)
    for addr in ("anyone1@example.org", "officer.d002@college.edu"):
        r = client.post(
            "/api/v1/auth/register",
            json={"email": addr, "full_name": "Any Citizen", "password": "CitizenPass!123"},
        )
        assert r.status_code == 201, r.text
    assert [m["To"] for m in sent_messages] == ["anyone1@example.org", "officer.d002@college.edu"]

    # If SMTP fails, OTP row is invalidated so resend is not blocked by cooldown.
    class _BrokenSmtp(_FakeSmtp):
        def send_message(self, msg):
            raise OSError("network down")

    monkeypatch.setattr(email_otp_service.smtplib, "SMTP", _BrokenSmtp)
    r_fail = client.post(
        "/api/v1/auth/register",
        json={"email": "retry@example.org", "full_name": "Retry User", "password": "CitizenPass!123"},
    )
    assert r_fail.status_code == 503
    monkeypatch.setattr(email_otp_service.smtplib, "SMTP", _FakeSmtp)
    r_resend = client.post(
        "/api/v1/auth/resend-verification-otp",
        json={"email": "retry@example.org"},
    )
    assert r_resend.status_code == 200, r_resend.text

"""Citizen email OTP generation, HMAC hashing, Resend delivery, and verification service.

Hard security invariants:
1. OTPs are 6 digits generated with Python's cryptographic `secrets` module.
2. Only salted HMAC-SHA256 digests are persisted — NEVER plaintext OTPs.
3. OTPs are NEVER printed to logs, written to audit_logs, or returned in API responses.
4. Issuing a new OTP invalidates all previous active OTPs for that user.
5. Resends enforce a 60-second cooldown and max 5 wrong attempts per OTP.
"""

from collections import deque
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import hashlib
import hmac
import logging
import math
import secrets
import smtplib
from typing import Literal
import uuid

from fastapi import HTTPException, status
import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import require_jwt_secret_key, settings
from app.db.session import sqlite_write_ctx
from app.db.types import utc_now
from app.models.audit_log import AuditActorType, AuditOutcome, AuditResourceType
from app.models.email_otp import EmailVerificationOtp
from app.models.user import User, UserRole
from app.schemas.audit import AuditMetadataBase, register_audit_event_schema
from app.services.audit_service import add_success_audit, build_audit_log_entry

_EMAIL_OTP_SENT_ACTION = "EMAIL_OTP_SENT"
_EMAIL_VERIFIED_ACTION = "EMAIL_VERIFIED"
_EMAIL_OTP_FAILED_ACTION = "EMAIL_OTP_FAILED"
_SCHEMAS_REGISTERED = False
logger = logging.getLogger("hackfusion.email_otp")

# Bounded in-memory capture strictly for EMAIL_PROVIDER=mock (never exposed via APIs).
_MOCK_SENT_EMAILS: deque[dict[str, str]] = deque(maxlen=100)


class _EmailOtpEventMetadata(AuditMetadataBase):
    """Strict non-PII metadata for email OTP verification security events."""

    otp_id: str | None = None
    provider: Literal["smtp", "resend", "mock"] | None = None
    outcome_reason: Literal[
        "sent",
        "verified",
        "already_verified",
        "invalid_code",
        "expired",
        "max_attempts",
        "missing_otp",
    ]


def _ensure_email_otp_audit_schemas() -> None:
    global _SCHEMAS_REGISTERED
    if _SCHEMAS_REGISTERED:
        return
    register_audit_event_schema(
        _EMAIL_OTP_SENT_ACTION,
        _EmailOtpEventMetadata,
        summary_builder=lambda meta, _outcome: (
            f"Citizen email verification OTP issued (provider={meta.provider or 'unknown'})."
        ),
    )
    register_audit_event_schema(
        _EMAIL_VERIFIED_ACTION,
        _EmailOtpEventMetadata,
        summary_builder=lambda meta, _outcome: (
            f"Citizen email verification succeeded ({meta.outcome_reason})."
        ),
    )
    register_audit_event_schema(
        _EMAIL_OTP_FAILED_ACTION,
        _EmailOtpEventMetadata,
        summary_builder=lambda meta, _outcome: (
            f"Citizen email verification failed ({meta.outcome_reason})."
        ),
    )
    _SCHEMAS_REGISTERED = True


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _compute_otp_hash(*, otp_id: str, user_id: str, otp_code: str) -> str:
    secret = require_jwt_secret_key().encode("utf-8")
    message = f"email-otp:{otp_id}:{user_id}:{otp_code}".encode("utf-8")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def _add_failure_audit_in_tx(
    db: Session,
    *,
    user_id: str,
    otp_id: str | None,
    reason: Literal["invalid_code", "expired", "max_attempts", "missing_otp"],
) -> None:
    entry = build_audit_log_entry(
        action=_EMAIL_OTP_FAILED_ACTION,
        actor_type=AuditActorType.CITIZEN,
        actor_user_id=user_id,
        resource_type=AuditResourceType.AUTH,
        resource_id=user_id,
        outcome=AuditOutcome.FAILURE,
        metadata={"otp_id": otp_id, "outcome_reason": reason},
    )
    db.add(entry)


def mask_email_address(email: str) -> str:
    """Mask an email address for safe display (e.g. `sh***@gmail.com`)."""
    cleaned = email.strip().lower()
    if "@" not in cleaned:
        return "***"
    local, domain = cleaned.split("@", 1)
    if len(local) <= 2:
        masked_local = local[0] + "***"
    else:
        masked_local = local[:2] + "***"
    return f"{masked_local}@{domain}"


def _deliver_email_otp(
    *,
    to_email: str,
    otp_code: str,
    expiry_minutes: int,
    purpose: Literal["registration", "official_login"] = "registration",
) -> str:
    provider = (settings.email_provider or "mock").strip().lower()
    if purpose == "official_login":
        subject = "Your Apli Takrar (आपली तक्रार) Official Login OTP"
        heading = "Official Portal Sign-In Code"
        intro = "Use the 6-digit one-time code below to complete your Apli Takrar (आपली तक्रार) official login:"
        ignore_note = "If you did not try to sign in, change your password immediately and contact an administrator."
    else:
        subject = "Verify your Apli Takrar (आपली तक्रार) citizen account"
        heading = "Verify your email address"
        intro = "Use the 6-digit code below to complete your Apli Takrar (आपली तक्रार) citizen registration:"
        ignore_note = "If you did not create an account, you can safely ignore this email."

    text_body = (
        f"Your Apli Takrar (आपली तक्रार) verification code is: {otp_code}\n\n"
        f"This code expires in {expiry_minutes} minutes. {ignore_note}"
    )
    html_body = (
        "<div style=\"font-family:system-ui,-apple-system,sans-serif;max-width:480px;margin:0 auto;padding:24px;\">"
        f"<h2 style=\"margin:0 0 12px;color:#0f2942;\">{heading}</h2>"
        f"<p style=\"color:#334155;font-size:14px;\">{intro}</p>"
        f"<div style=\"font-size:32px;font-weight:700;letter-spacing:8px;padding:16px;text-align:center;"
        f"background:#f1f5f9;border-radius:10px;color:#0f2942;margin:16px 0;\">{otp_code}</div>"
        f"<p style=\"color:#64748b;font-size:12px;\">This code expires in {expiry_minutes} minutes. Never share it with anyone.</p>"
        f"<p style=\"color:#94a3b8;font-size:11px;\">{ignore_note}</p>"
        "</div>"
    )

    if provider == "mock":
        if settings.app_env.strip().lower() == "development":
            # Local convenience only: nothing is emailed in mock mode, so show the code to the developer.
            logger.warning("MOCK EMAIL (development only) to %s: %s code is %s", to_email, purpose, otp_code)
        _MOCK_SENT_EMAILS.append(
            {
                "to": to_email,
                "otp_code": otp_code,
                "subject": subject,
                "purpose": purpose,
                "created_at": utc_now().isoformat(),
            }
        )
        return "mock"

    if provider == "smtp":
        username = (settings.smtp_username or "").strip()
        password = (settings.smtp_password or "").strip()
        from_email = (settings.smtp_from_email or username).strip()
        if not username or not password or not from_email:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="SMTP email service is not configured (set SMTP_USERNAME and SMTP_PASSWORD).",
            )
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = from_email
        msg["To"] = to_email
        msg.set_content(text_body)
        msg.add_alternative(html_body, subtype="html")
        try:
            with smtplib.SMTP(settings.smtp_host, int(settings.smtp_port), timeout=15) as server:
                if settings.smtp_use_tls:
                    server.starttls()
                server.login(username, password)
                server.send_message(msg)
        except Exception as exc:
            logger.warning("SMTP OTP delivery failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Unable to send verification email via SMTP. Check SMTP credentials and try again.",
            ) from exc
        return "smtp"

    if provider == "resend":
        if not settings.resend_api_key or not settings.resend_api_key.strip():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Email verification service is not configured (missing RESEND_API_KEY).",
            )
        try:
            resp = httpx.post(
                settings.resend_api_url,
                headers={
                    "Authorization": f"Bearer {settings.resend_api_key.strip()}",
                    "Content-Type": "application/json",
                },
                json={
                    "from": settings.resend_from_email,
                    "to": [to_email],
                    "subject": subject,
                    "text": text_body,
                    "html": html_body,
                },
                timeout=10.0,
            )
        except httpx.HTTPError as exc:
            logger.warning("Resend OTP request failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Unable to reach email verification provider. Please try resending shortly.",
            ) from exc
        if resp.status_code >= 400:
            err_snippet = (resp.text or "")[:300]
            logger.warning("Resend rejected OTP send (status=%s): %s", resp.status_code, err_snippet)
            detail = "Email verification provider rejected the request. Please try resending shortly."
            if (
                settings.app_env.strip().lower() != "production"
                and resp.status_code == 403
                and "only send testing emails" in err_snippet.lower()
            ):
                detail = (
                    "Resend sandbox restriction: onboarding@resend.dev can only send to your "
                    "Resend account email. Switch EMAIL_PROVIDER=smtp (e.g. Gmail App Password) "
                    "or verify a custom domain in Resend to email all accounts."
                )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=detail,
            )
        return "resend"

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Unsupported email provider configuration.",
    )


def clear_mock_sent_emails_for_test() -> None:
    """Clear captured mock emails between automated tests."""
    _MOCK_SENT_EMAILS.clear()


def get_last_mock_otp_for_test(email: str) -> str | None:
    """Read the newest captured mock OTP strictly for automated tests (never call from APIs)."""
    normalized = email.strip().lower()
    for entry in reversed(_MOCK_SENT_EMAILS):
        if entry["to"].strip().lower() == normalized:
            return entry["otp_code"]
    return None


def issue_citizen_email_otp(
    db: Session,
    *,
    user: User,
    enforce_cooldown: bool = True,
    purpose: Literal["registration", "official_login"] = "registration",
) -> int:
    """Generate a hashed 6-digit OTP, invalidate prior active codes, and deliver via email."""
    _ensure_email_otp_audit_schemas()
    now = utc_now()
    cooldown_seconds = int(settings.email_otp_resend_cooldown_seconds)
    expiry_minutes = int(settings.email_otp_expiry_minutes)
    max_attempts = int(settings.email_otp_max_attempts)

    if enforce_cooldown:
        latest = db.scalar(
            select(EmailVerificationOtp)
            .where(
                EmailVerificationOtp.user_id == user.user_id,
                EmailVerificationOtp.invalidated_at.is_(None),
            )
            .order_by(EmailVerificationOtp.created_at.desc())
            .limit(1)
        )
        if latest is not None:
            resend_at = _ensure_utc(latest.resend_available_at)
            if resend_at > now:
                wait_seconds = max(1, math.ceil((resend_at - now).total_seconds()))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"Please wait {wait_seconds} seconds before requesting a new code.",
                    headers={"Retry-After": str(wait_seconds)},
                )

    otp_code = f"{secrets.randbelow(1_000_000):06d}"
    otp_id = str(uuid.uuid4())
    otp_hash = _compute_otp_hash(otp_id=otp_id, user_id=user.user_id, otp_code=otp_code)
    provider = (settings.email_provider or "mock").strip().lower()

    with sqlite_write_ctx(db):
        # Invalidate every prior active OTP before issuing the new one.
        db.execute(
            update(EmailVerificationOtp)
            .where(
                EmailVerificationOtp.user_id == user.user_id,
                EmailVerificationOtp.consumed_at.is_(None),
                EmailVerificationOtp.invalidated_at.is_(None),
            )
            .values(invalidated_at=now)
        )
        db.add(
            EmailVerificationOtp(
                otp_id=otp_id,
                user_id=user.user_id,
                otp_hash=otp_hash,
                expires_at=now + timedelta(minutes=expiry_minutes),
                resend_available_at=now + timedelta(seconds=cooldown_seconds),
                attempts=0,
                max_attempts=max_attempts,
                created_at=now,
            )
        )
        add_success_audit(
            db,
            action=_EMAIL_OTP_SENT_ACTION,
            actor_type=AuditActorType.SYSTEM,
            actor_user_id=None,
            resource_type=AuditResourceType.AUTH,
            resource_id=user.user_id,
            metadata={
                "otp_id": otp_id,
                "provider": provider if provider in {"smtp", "resend", "mock"} else None,
                "outcome_reason": "sent",
            },
        )
        db.commit()

    # Deliver outside DB write lock so network latency never stalls SQLite/PostgreSQL.
    try:
        _deliver_email_otp(
            to_email=user.email,
            otp_code=otp_code,
            expiry_minutes=expiry_minutes,
            purpose=purpose,
        )
    except HTTPException:
        # Clear failed OTP so the user is not trapped behind a cooldown after a delivery error.
        with sqlite_write_ctx(db):
            db.execute(
                update(EmailVerificationOtp)
                .where(EmailVerificationOtp.otp_id == otp_id)
                .values(invalidated_at=utc_now(), resend_available_at=utc_now())
            )
            db.commit()
        raise
    return cooldown_seconds


issue_email_otp = issue_citizen_email_otp


def verify_email_otp_code_in_tx(
    db: Session,
    *,
    user: User,
    otp_code: str,
) -> tuple[bool, Literal["verified", "invalid_code", "expired", "max_attempts", "missing_otp"], str | None, int]:
    """Validate and consume the user's latest active EmailVerificationOtp inside caller's TX.

    Returns `(ok, reason, otp_id, remaining_attempts)`.
    """
    now = utc_now()
    otp_row = db.scalar(
        select(EmailVerificationOtp)
        .where(
            EmailVerificationOtp.user_id == user.user_id,
            EmailVerificationOtp.consumed_at.is_(None),
            EmailVerificationOtp.invalidated_at.is_(None),
        )
        .order_by(EmailVerificationOtp.created_at.desc())
        .limit(1)
    )
    if otp_row is None:
        return False, "missing_otp", None, 0

    if _ensure_utc(otp_row.expires_at) <= now:
        otp_row.invalidated_at = now
        return False, "expired", otp_row.otp_id, 0

    if otp_row.attempts >= otp_row.max_attempts:
        otp_row.invalidated_at = now
        return False, "max_attempts", otp_row.otp_id, 0

    expected_hash = _compute_otp_hash(
        otp_id=otp_row.otp_id,
        user_id=user.user_id,
        otp_code=otp_code.strip(),
    )
    if not hmac.compare_digest(otp_row.otp_hash, expected_hash):
        otp_row.attempts += 1
        hit_max = otp_row.attempts >= otp_row.max_attempts
        if hit_max:
            otp_row.invalidated_at = now
        remaining = max(0, otp_row.max_attempts - otp_row.attempts)
        return False, ("max_attempts" if hit_max else "invalid_code"), otp_row.otp_id, remaining

    otp_row.consumed_at = now
    return True, "verified", otp_row.otp_id, max(0, otp_row.max_attempts - otp_row.attempts)


def verify_citizen_email_otp(db: Session, *, email: str, otp_code: str) -> User:
    """Validate a citizen's 6-digit email verification code atomically."""
    _ensure_email_otp_audit_schemas()
    normalized = email.strip().lower()
    user = db.scalar(select(User).where(User.email == normalized))
    if user is None or user.role != UserRole.CITIZEN.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired verification code.",
        )

    if user.email_verified:
        return user

    now = utc_now()
    with sqlite_write_ctx(db):
        ok, reason, otp_id, remaining = verify_email_otp_code_in_tx(
            db, user=user, otp_code=otp_code
        )
        if not ok:
            _add_failure_audit_in_tx(db, user_id=user.user_id, otp_id=otp_id, reason=reason)
            db.commit()
            if reason == "missing_otp":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="No active verification code found. Please request a new code.",
                )
            if reason == "expired":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Verification code has expired. Please request a new code.",
                )
            if reason == "max_attempts":
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many incorrect attempts. Please request a new verification code.",
                )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Incorrect verification code. {remaining} attempt(s) remaining.",
            )

        user.email_verified = True
        user.email_verified_at = now
        add_success_audit(
            db,
            action=_EMAIL_VERIFIED_ACTION,
            actor_type=AuditActorType.CITIZEN,
            actor_user_id=user.user_id,
            resource_type=AuditResourceType.AUTH,
            resource_id=user.user_id,
            metadata={"otp_id": otp_id, "outcome_reason": "verified"},
        )
        db.commit()
        db.refresh(user)
        return user

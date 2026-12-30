"""Mandatory Officer/Admin TOTP enrollment, challenge, replay protection, and backup codes.

Hard security invariants:
1. OFFICER and ADMIN logins ALWAYS require MFA in production (fail-closed).
2. No access token, refresh token, or HttpOnly cookie is issued until TOTP/backup succeeds.
3. TOTP secrets are encrypted at rest using Fernet (AES-128-CBC + HMAC-SHA256).
4. MFA challenges are opaque random tokens stored hashed, expire in 2-5 min, and are single-use.
5. Replayed TOTP codes within the same/earlier 30s time step are rejected via `mfa_last_used_step`.
6. Backup codes are single-use and stored as salted HMAC-SHA256 hashes (never plaintext).
"""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import io
import secrets
from typing import Literal
import uuid

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, status
import pyotp
import qrcode
import qrcode.image.svg
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.config import require_jwt_secret_key, settings
from app.core.security import create_access_token
from app.db.session import sqlite_write_ctx
from app.db.types import utc_now
from app.models.audit_log import AuditActorType, AuditOutcome, AuditResourceType
from app.models.mfa import MfaLoginChallenge, UserMfaBackupCode
from app.models.user import User, UserRole
from app.schemas.audit import AuditMetadataBase, register_audit_event_schema
from app.services.audit_service import add_success_audit, build_audit_log_entry
from app.services.email_otp_service import (
    issue_email_otp,
    mask_email_address,
    verify_email_otp_code_in_tx,
)

_STAFF_ROLES = frozenset({UserRole.OFFICER.value, UserRole.ADMIN.value})
_BACKUP_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no ambiguous 0/O/1/I
_TOTP_STEP_SECONDS = 30

_MFA_CHALLENGE_ACTION = "MFA_CHALLENGE_CREATED"
_MFA_ENROLLED_ACTION = "MFA_ENROLLED"
_MFA_VERIFIED_ACTION = "MFA_VERIFIED"
_MFA_FAILED_ACTION = "MFA_FAILED"
_MFA_BACKUP_USED_ACTION = "MFA_BACKUP_CODE_USED"
_MFA_RESET_ACTION = "MFA_RESET"
_SCHEMAS_REGISTERED = False


class _MfaEventMetadata(AuditMetadataBase):
    """Strict non-PII metadata for Officer/Admin TOTP security audit events."""

    challenge_id: str | None = None
    target_role: Literal["OFFICER", "ADMIN"] | None = None
    purpose: Literal["VERIFY", "ENROLL"] | None = None
    outcome_reason: Literal[
        "challenge_issued",
        "enrolled",
        "verified",
        "backup_code_used",
        "invalid_code",
        "replayed_code",
        "expired_challenge",
        "max_attempts",
        "reset_by_admin",
    ]


def _ensure_mfa_audit_schemas() -> None:
    global _SCHEMAS_REGISTERED
    if _SCHEMAS_REGISTERED:
        return
    register_audit_event_schema(
        _MFA_CHALLENGE_ACTION,
        _MfaEventMetadata,
        summary_builder=lambda m, _o: f"MFA login challenge created (purpose={m.purpose or 'none'}).",
    )
    register_audit_event_schema(
        _MFA_ENROLLED_ACTION,
        _MfaEventMetadata,
        summary_builder=lambda m, _o: f"Staff MFA enrolled (role={m.target_role or 'staff'}).",
    )
    register_audit_event_schema(
        _MFA_VERIFIED_ACTION,
        _MfaEventMetadata,
        summary_builder=lambda m, _o: f"Staff Email OTP MFA verified ({m.outcome_reason}).",
    )
    register_audit_event_schema(
        _MFA_FAILED_ACTION,
        _MfaEventMetadata,
        summary_builder=lambda m, _o: f"Staff Email OTP MFA verification failed ({m.outcome_reason}).",
    )
    register_audit_event_schema(
        _MFA_BACKUP_USED_ACTION,
        _MfaEventMetadata,
        summary_builder=lambda m, _o: "Staff single-use MFA backup recovery code consumed.",
    )
    register_audit_event_schema(
        _MFA_RESET_ACTION,
        _MfaEventMetadata,
        summary_builder=lambda m, _o: f"Admin reset staff MFA state (role={m.target_role or 'staff'}).",
    )
    _SCHEMAS_REGISTERED = True


def is_mfa_required_for_user(user: User) -> bool:
    """Mandatory for OFFICER and ADMIN; fail-closed in production."""
    if user.role not in _STAFF_ROLES:
        return False
    env = (settings.app_env or "").strip().lower()
    if env == "production":
        return True
    return bool(settings.mfa_enforce_for_staff)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _get_fernet() -> Fernet:
    raw_key = (settings.mfa_encryption_key or "").strip()
    if raw_key:
        try:
            return Fernet(raw_key.encode("utf-8"))
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="MFA encryption key configuration is invalid.",
            ) from exc
    env = (settings.app_env or "").strip().lower()
    if env == "production":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="MFA_ENCRYPTION_KEY must be configured in production.",
        )
    # Deterministic dev-only derivation from JWT_SECRET_KEY so local runs work seamlessly.
    derived = base64.urlsafe_b64encode(
        hashlib.sha256(f"hf-mfa-fernet:{require_jwt_secret_key()}".encode("utf-8")).digest()
    )
    return Fernet(derived)


def _encrypt_secret(secret_base32: str) -> str:
    return _get_fernet().encrypt(secret_base32.encode("utf-8")).decode("utf-8")


def _decrypt_secret(ciphertext: str) -> str:
    try:
        return _get_fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Stored MFA secret could not be decrypted. Contact an administrator to reset MFA.",
        ) from exc


def _hash_challenge_token(raw_token: str) -> str:
    return hashlib.sha256(f"mfa-challenge:{raw_token}".encode("utf-8")).hexdigest()


def _normalize_backup_code(code: str) -> str:
    return code.strip().upper().replace("-", "").replace(" ", "")


def _hash_backup_code(*, code_id: str, user_id: str, normalized_code: str) -> str:
    key = require_jwt_secret_key().encode("utf-8")
    return hmac.new(
        key,
        f"mfa-backup:{code_id}:{user_id}:{normalized_code}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _generate_backup_codes(count: int) -> list[str]:
    codes: list[str] = []
    for _ in range(count):
        raw = "".join(secrets.choice(_BACKUP_ALPHABET) for _ in range(8))
        codes.append(f"{raw[:4]}-{raw[4:]}")
    return codes


def _build_qr_svg_data_uri(provisioning_uri: str) -> str:
    img = qrcode.make(provisioning_uri, image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def _verify_totp_with_replay_step(
    *, secret_base32: str, totp_code: str, last_used_step: int | None
) -> tuple[bool, int | None, bool]:
    """Return `(valid, matched_step, is_replay)` allowing +/- 1 time step (30s drift)."""
    cleaned = totp_code.strip()
    if not cleaned.isdigit() or len(cleaned) != 6:
        return False, None, False
    totp = pyotp.TOTP(secret_base32, interval=_TOTP_STEP_SECONDS)
    now_ts = utc_now().timestamp()
    current_step = int(now_ts // _TOTP_STEP_SECONDS)
    for offset in (0, -1, 1):
        candidate_step = current_step + offset
        expected = totp.at(candidate_step * _TOTP_STEP_SECONDS)
        if hmac.compare_digest(expected, cleaned):
            if last_used_step is not None and candidate_step <= last_used_step:
                return False, candidate_step, True
            return True, candidate_step, False
    return False, None, False


def _audit_mfa_failure(
    db: Session,
    *,
    user: User,
    challenge_id: str | None,
    reason: Literal["invalid_code", "replayed_code", "expired_challenge", "max_attempts"],
) -> None:
    db.add(
        build_audit_log_entry(
            action=_MFA_FAILED_ACTION,
            actor_type=AuditActorType(user.role),
            actor_user_id=user.user_id,
            resource_type=AuditResourceType.AUTH,
            resource_id=user.user_id,
            outcome=AuditOutcome.FAILURE,
            metadata={
                "challenge_id": challenge_id,
                "target_role": user.role,
                "outcome_reason": reason,
            },
        )
    )


def create_mfa_login_challenge(db: Session, *, user: User) -> tuple[str, bool, int, str, int]:
    """Create a single-use login challenge and email a fresh 6-digit OTP on every staff login.

    Returns `(raw_token, enrollment_required=False, expires_in, masked_email, resend_cooldown_seconds)`.
    """
    _ensure_mfa_audit_schemas()
    now = utc_now()
    ttl_seconds = int(settings.mfa_challenge_expire_minutes) * 60
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_challenge_token(raw_token)
    challenge_id = str(uuid.uuid4())

    with sqlite_write_ctx(db):
        # Invalidate any prior unconsumed MFA challenges for this user.
        db.execute(
            update(MfaLoginChallenge)
            .where(
                MfaLoginChallenge.user_id == user.user_id,
                MfaLoginChallenge.consumed_at.is_(None),
                MfaLoginChallenge.invalidated_at.is_(None),
            )
            .values(invalidated_at=now)
        )
        db.add(
            MfaLoginChallenge(
                challenge_id=challenge_id,
                user_id=user.user_id,
                token_hash=token_hash,
                purpose="VERIFY",
                attempts=0,
                max_attempts=int(settings.mfa_max_attempts),
                expires_at=now + timedelta(seconds=ttl_seconds),
                created_at=now,
            )
        )
        add_success_audit(
            db,
            action=_MFA_CHALLENGE_ACTION,
            actor_type=AuditActorType(user.role),
            actor_user_id=user.user_id,
            resource_type=AuditResourceType.AUTH,
            resource_id=user.user_id,
            metadata={
                "challenge_id": challenge_id,
                "target_role": user.role,
                "purpose": "VERIFY",
                "outcome_reason": "challenge_issued",
            },
        )
        db.commit()

    # Send fresh 6-digit Email OTP outside the challenge write lock.
    try:
        cooldown_seconds = issue_email_otp(
            db,
            user=user,
            enforce_cooldown=False,
            purpose="official_login",
        )
    except HTTPException:
        # Invalidate the challenge so no unusable token stays active after email delivery fails.
        with sqlite_write_ctx(db):
            db.execute(
                update(MfaLoginChallenge)
                .where(MfaLoginChallenge.challenge_id == challenge_id)
                .values(invalidated_at=utc_now())
            )
            db.commit()
        raise

    return raw_token, False, ttl_seconds, mask_email_address(user.email), cooldown_seconds


def resend_mfa_email_otp(db: Session, *, raw_challenge_token: str) -> tuple[int, str]:
    """Invalidate the prior login OTP and email a new 6-digit code for an active challenge."""
    _ensure_mfa_audit_schemas()
    _challenge, user = _load_active_challenge(
        db, raw_challenge_token=raw_challenge_token, expected_purpose="VERIFY"
    )
    cooldown_seconds = issue_email_otp(
        db,
        user=user,
        enforce_cooldown=True,
        purpose="official_login",
    )
    return cooldown_seconds, mask_email_address(user.email)


def _load_active_challenge(
    db: Session, *, raw_challenge_token: str, expected_purpose: str | None = None
) -> tuple[MfaLoginChallenge, User]:
    token_hash = _hash_challenge_token(raw_challenge_token.strip())
    challenge = db.scalar(
        select(MfaLoginChallenge).where(MfaLoginChallenge.token_hash == token_hash)
    )
    if challenge is None or challenge.consumed_at is not None or challenge.invalidated_at is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired MFA challenge. Please sign in again.",
        )
    user = db.get(User, challenge.user_id)
    if user is None or not user.is_active or user.role not in _STAFF_ROLES:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is no longer eligible for MFA verification.",
        )
    now = utc_now()
    if _ensure_utc(challenge.expires_at) <= now:
        with sqlite_write_ctx(db):
            challenge.invalidated_at = now
            _audit_mfa_failure(db, user=user, challenge_id=challenge.challenge_id, reason="expired_challenge")
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="MFA challenge expired. Please sign in again.",
        )
    if challenge.attempts >= challenge.max_attempts:
        with sqlite_write_ctx(db):
            challenge.invalidated_at = now
            _audit_mfa_failure(db, user=user, challenge_id=challenge.challenge_id, reason="max_attempts")
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed MFA attempts. Please sign in again.",
        )
    if expected_purpose is not None and challenge.purpose != expected_purpose:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="MFA challenge does not match this step.",
        )
    return challenge, user


def start_totp_enrollment(db: Session, *, raw_challenge_token: str) -> dict:
    """Generate a pending encrypted TOTP secret & QR code SVG for mandatory first-time setup."""
    _ensure_mfa_audit_schemas()
    challenge, user = _load_active_challenge(
        db, raw_challenge_token=raw_challenge_token, expected_purpose="ENROLL"
    )
    if challenge.pending_secret_encrypted:
        secret_base32 = _decrypt_secret(challenge.pending_secret_encrypted)
    else:
        secret_base32 = pyotp.random_base32()
        with sqlite_write_ctx(db):
            challenge.pending_secret_encrypted = _encrypt_secret(secret_base32)
            db.commit()

    totp = pyotp.TOTP(secret_base32, interval=_TOTP_STEP_SECONDS)
    provisioning_uri = totp.provisioning_uri(
        name=user.email,
        issuer_name=settings.mfa_issuer_name,
    )
    return {
        "provisioning_uri": provisioning_uri,
        "manual_entry_key": secret_base32,
        "qr_svg_data_uri": _build_qr_svg_data_uri(provisioning_uri),
        "issuer": settings.mfa_issuer_name,
        "account_name": user.email,
    }


def _issue_session_tokens(db: Session, *, user: User) -> tuple[str, int]:
    now = utc_now()
    user.last_login_at = now
    access_token, expires_in = create_access_token(
        user_id=user.user_id,
        role=user.role,
        token_version=user.token_version,
        secret_key=require_jwt_secret_key(),
        algorithm=settings.jwt_algorithm,
        expires_minutes=settings.access_token_expire_minutes,
    )
    return access_token, expires_in


def confirm_totp_enrollment(
    db: Session, *, raw_challenge_token: str, totp_code: str
) -> tuple[User, str, int, list[str]]:
    """Confirm first-time TOTP setup, issue single-use backup codes, and complete login."""
    _ensure_mfa_audit_schemas()
    challenge, user = _load_active_challenge(
        db, raw_challenge_token=raw_challenge_token, expected_purpose="ENROLL"
    )
    if not challenge.pending_secret_encrypted:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Start authenticator setup first to generate a QR code.",
        )
    secret_base32 = _decrypt_secret(challenge.pending_secret_encrypted)
    valid, matched_step, _ = _verify_totp_with_replay_step(
        secret_base32=secret_base32, totp_code=totp_code, last_used_step=None
    )

    with sqlite_write_ctx(db):
        if not valid or matched_step is None:
            challenge.attempts += 1
            hit_max = challenge.attempts >= challenge.max_attempts
            if hit_max:
                challenge.invalidated_at = utc_now()
            _audit_mfa_failure(
                db,
                user=user,
                challenge_id=challenge.challenge_id,
                reason="max_attempts" if hit_max else "invalid_code",
            )
            db.commit()
            raise HTTPException(
                status_code=(
                    status.HTTP_429_TOO_MANY_REQUESTS if hit_max else status.HTTP_400_BAD_REQUEST
                ),
                detail=(
                    "Too many failed attempts. Please sign in again."
                    if hit_max
                    else "Invalid 6-digit authenticator code. Please try again."
                ),
            )

        now = utc_now()
        user.mfa_enabled = True
        user.mfa_secret_encrypted = challenge.pending_secret_encrypted
        user.mfa_last_used_step = matched_step
        user.mfa_enrolled_at = now
        challenge.consumed_at = now
        challenge.pending_secret_encrypted = None

        # Replace any old backup codes and persist freshly hashed single-use recovery codes.
        db.execute(delete(UserMfaBackupCode).where(UserMfaBackupCode.user_id == user.user_id))
        plaintext_backup_codes = _generate_backup_codes(int(settings.mfa_backup_code_count))
        for code in plaintext_backup_codes:
            code_id = str(uuid.uuid4())
            db.add(
                UserMfaBackupCode(
                    code_id=code_id,
                    user_id=user.user_id,
                    code_hash=_hash_backup_code(
                        code_id=code_id,
                        user_id=user.user_id,
                        normalized_code=_normalize_backup_code(code),
                    ),
                    created_at=now,
                )
            )

        access_token, expires_in = _issue_session_tokens(db, user=user)
        add_success_audit(
            db,
            action=_MFA_ENROLLED_ACTION,
            actor_type=AuditActorType(user.role),
            actor_user_id=user.user_id,
            resource_type=AuditResourceType.AUTH,
            resource_id=user.user_id,
            policy_sensitive=True,
            metadata={
                "challenge_id": challenge.challenge_id,
                "target_role": user.role,
                "purpose": "ENROLL",
                "outcome_reason": "enrolled",
            },
        )
        db.commit()
        db.refresh(user)
    return user, access_token, expires_in, plaintext_backup_codes


def verify_mfa_challenge(
    db: Session,
    *,
    raw_challenge_token: str,
    otp_code: str | None = None,
    totp_code: str | None = None,
    backup_code: str | None = None,
) -> tuple[User, str, int, bool]:
    """Verify the 6-digit Email OTP issued for an active OFFICER/ADMIN login challenge."""
    _ensure_mfa_audit_schemas()
    challenge, user = _load_active_challenge(
        db, raw_challenge_token=raw_challenge_token, expected_purpose="VERIFY"
    )
    code = (otp_code or totp_code or "").strip()
    if not code or not code.isdigit() or len(code) != 6:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Enter the 6-digit verification code sent to your email.",
        )

    now = utc_now()
    with sqlite_write_ctx(db):
        ok, reason, _otp_id, remaining = verify_email_otp_code_in_tx(
            db, user=user, otp_code=code
        )
        if not ok:
            challenge.attempts += 1
            hit_max = reason == "max_attempts" or challenge.attempts >= challenge.max_attempts
            if hit_max:
                challenge.invalidated_at = now
            audit_reason: Literal["invalid_code", "expired_challenge", "max_attempts"] = (
                "max_attempts"
                if hit_max
                else "expired_challenge"
                if reason == "expired"
                else "invalid_code"
            )
            _audit_mfa_failure(
                db,
                user=user,
                challenge_id=challenge.challenge_id,
                reason=audit_reason,
            )
            db.commit()
            if hit_max:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many failed verification attempts. Please sign in again.",
                )
            if reason == "expired":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Verification code has expired. Click Resend code to get a new one.",
                )
            if reason == "missing_otp":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="No active verification code found. Click Resend code to get a new one.",
                )
            remaining_challenge = max(0, challenge.max_attempts - challenge.attempts)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Incorrect verification code. "
                    f"{min(remaining, remaining_challenge)} attempt(s) remaining."
                ),
            )

        challenge.consumed_at = now
        access_token, expires_in = _issue_session_tokens(db, user=user)
        add_success_audit(
            db,
            action=_MFA_VERIFIED_ACTION,
            actor_type=AuditActorType(user.role),
            actor_user_id=user.user_id,
            resource_type=AuditResourceType.AUTH,
            resource_id=user.user_id,
            metadata={
                "challenge_id": challenge.challenge_id,
                "target_role": user.role,
                "purpose": "VERIFY",
                "outcome_reason": "verified",
            },
        )
        db.commit()
        db.refresh(user)
    return user, access_token, expires_in, False


def admin_reset_user_mfa(db: Session, *, acting_admin: User, target_user_id: str) -> User:
    """Reset a staff account's TOTP setup, revoke all sessions, and write a PROTECTED audit."""
    _ensure_mfa_audit_schemas()
    target = db.get(User, target_user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
    if target.role not in _STAFF_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only OFFICER and ADMIN accounts use TOTP MFA.",
        )
    now = utc_now()
    with sqlite_write_ctx(db):
        target.mfa_enabled = False
        target.mfa_secret_encrypted = None
        target.mfa_last_used_step = None
        target.mfa_enrolled_at = None
        target.token_version += 1
        db.execute(delete(UserMfaBackupCode).where(UserMfaBackupCode.user_id == target.user_id))
        db.execute(
            update(MfaLoginChallenge)
            .where(
                MfaLoginChallenge.user_id == target.user_id,
                MfaLoginChallenge.consumed_at.is_(None),
                MfaLoginChallenge.invalidated_at.is_(None),
            )
            .values(invalidated_at=now)
        )
        add_success_audit(
            db,
            action=_MFA_RESET_ACTION,
            actor_type=AuditActorType.ADMIN,
            actor_user_id=acting_admin.user_id,
            resource_type=AuditResourceType.USER,
            resource_id=target.user_id,
            policy_sensitive=True,
            metadata={
                "target_role": target.role,
                "outcome_reason": "reset_by_admin",
            },
        )
        db.commit()
        db.refresh(target)
    return target

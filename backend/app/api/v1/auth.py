"""Authentication endpoints for citizen registration, JWT login, current user, and password change."""

from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from app.services.email_otp_service import (
    issue_citizen_email_otp,
    verify_citizen_email_otp,
)
from app.services.mfa_service import (
    create_mfa_login_challenge,
    is_mfa_required_for_user,
    resend_mfa_email_otp,
    verify_mfa_challenge,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import extract_raw_token, get_current_user, get_db
from app.config import require_jwt_secret_key, settings
from app.core.security import TokenValidationError, decode_access_token
from app.core.rate_limit import (
    RateLimitExceededError,
    enforce_email_otp_rate_limit,
    enforce_login_rate_limit,
    enforce_mfa_rate_limit,
    enforce_register_rate_limit,
)
from app.models.audit_log import (
    AuditAction,
    AuditActorType,
    AuditOutcome,
    AuditResourceType,
)
from app.models.user import User
from app.schemas.auth import (
    ChangePasswordRequest,
    ChangePasswordResponse,
    CitizenRegisterRequest,
    EmailOtpActionResponse,
    LoginRequest,
    MfaChallengeRequest,
    MfaEnrollConfirmRequest,
    MfaEnrollConfirmResponse,
    MfaEnrollStartResponse,
    MfaLoginChallengeResponse,
    MfaVerifyRequest,
    MfaVerifyResponse,
    ResendEmailOtpRequest,
    TokenResponse,
    UserPublicResponse,
    VerifyEmailRequest,
)
from app.services.audit_service import record_security_audit_event
from app.services.auth_service import (
    authenticate_user,
    change_user_password,
    issue_refresh_token,
    register_citizen,
    revoke_refresh_token_by_raw,
    revoke_refresh_tokens_for_user,
    rotate_refresh_token,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _set_auth_cookies(
    response: Response,
    *,
    access_token: str,
    access_expires_in: int,
    refresh_token: str,
) -> None:
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=access_token,
        max_age=access_expires_in,
        httponly=True,
        samesite=settings.auth_cookie_samesite,
        secure=settings.effective_auth_cookie_secure,
        path="/",
    )
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=refresh_token,
        max_age=settings.refresh_token_expire_days * 86400,
        httponly=True,
        samesite=settings.auth_cookie_samesite,
        secure=settings.effective_auth_cookie_secure,
        path="/api/v1/auth",
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(
        key=settings.auth_cookie_name,
        path="/",
        samesite=settings.auth_cookie_samesite,
        secure=settings.effective_auth_cookie_secure,
    )
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        path="/api/v1/auth",
        samesite=settings.auth_cookie_samesite,
        secure=settings.effective_auth_cookie_secure,
    )


def _enforce_refresh_csrf_origin(request: Request) -> None:
    allowed = {origin.rstrip("/") for origin in settings.cors_origins if origin}
    origin = request.headers.get("origin")
    if origin:
        if origin.rstrip("/") not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Untrusted request origin.",
            )
        return
    referer = request.headers.get("referer")
    if referer:
        parsed = urlparse(referer)
        referer_origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
        if referer_origin not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Untrusted request origin.",
            )
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Missing request origin.",
    )


@router.post(
    "/register",
    response_model=UserPublicResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_citizen_endpoint(
    request: Request,
    payload: CitizenRegisterRequest,
    db: Session = Depends(get_db),
) -> UserPublicResponse:
    """Register a new CITIZEN account; elevated roles cannot be requested here."""
    try:
        enforce_register_rate_limit(request)
    except RateLimitExceededError as exc:
        if exc.should_audit_block:
            record_security_audit_event(
                db,
                action=AuditAction.AUTH_CITIZEN_REGISTERED,
                actor_type=AuditActorType.ANONYMOUS,
                actor_user_id=None,
                resource_type=AuditResourceType.AUTH,
                resource_id=None,
                outcome=AuditOutcome.DENIED,
                metadata={"outcome_reason": "rate_limited"},
            )
        raise
    user = register_citizen(db, payload)
    issue_citizen_email_otp(db, user=user, enforce_cooldown=False)
    return UserPublicResponse.model_validate(user)


@router.post("/verify-email", response_model=EmailOtpActionResponse)
def verify_email_endpoint(
    request: Request,
    payload: VerifyEmailRequest,
    db: Session = Depends(get_db),
) -> EmailOtpActionResponse:
    """Verify a newly registered citizen's email address with a 6-digit OTP."""
    enforce_email_otp_rate_limit(request, payload.email)
    verify_citizen_email_otp(db, email=payload.email, otp_code=payload.otp)
    return EmailOtpActionResponse(
        status="email_verified",
        message="Email verified successfully. You can now submit grievances.",
        email_verified=True,
    )


@router.post("/resend-verification-otp", response_model=EmailOtpActionResponse)
def resend_verification_otp_endpoint(
    request: Request,
    payload: ResendEmailOtpRequest,
    db: Session = Depends(get_db),
) -> EmailOtpActionResponse:
    """Invalidate previous OTP and issue a fresh 6-digit verification code (60s cooldown)."""
    enforce_email_otp_rate_limit(request, payload.email)
    user = db.scalar(select(User).where(User.email == payload.email))
    cooldown = int(settings.email_otp_resend_cooldown_seconds)
    # Use a generic success message to avoid leaking whether an email exists.
    if user is None or user.role != "CITIZEN" or user.email_verified:
        return EmailOtpActionResponse(
            status="otp_sent",
            message="If an unverified citizen account exists for this email, a new code has been sent.",
            resend_cooldown_seconds=cooldown,
            email_verified=bool(user and user.email_verified),
        )
    wait_seconds = issue_citizen_email_otp(db, user=user, enforce_cooldown=True)
    return EmailOtpActionResponse(
        status="otp_sent",
        message="A new 6-digit verification code has been sent to your email.",
        resend_cooldown_seconds=wait_seconds,
        email_verified=False,
    )


@router.post("/login", response_model=TokenResponse | MfaLoginChallengeResponse)
def login_endpoint(
    request: Request,
    response: Response,
    payload: LoginRequest,
    db: Session = Depends(get_db),
) -> TokenResponse | MfaLoginChallengeResponse:
    """Authenticate credentials; OFFICER/ADMIN receive an MFA challenge instead of session cookies."""
    try:
        enforce_login_rate_limit(request, payload.email)
    except RateLimitExceededError as exc:
        if exc.should_audit_block:
            record_security_audit_event(
                db,
                action=AuditAction.AUTH_LOGIN,
                actor_type=AuditActorType.ANONYMOUS,
                actor_user_id=None,
                resource_type=AuditResourceType.AUTH,
                resource_id=None,
                outcome=AuditOutcome.DENIED,
                metadata={"outcome_reason": "rate_limited"},
            )
        raise
    user, access_token, expires_in = authenticate_user(
        db,
        email=payload.email,
        password=payload.password,
    )
    if is_mfa_required_for_user(user):
        # Strictly DO NOT issue access tokens, refresh tokens, or cookies before Email OTP succeeds.
        raw_challenge, enrollment_required, challenge_ttl, masked_email, cooldown = (
            create_mfa_login_challenge(db, user=user)
        )
        return MfaLoginChallengeResponse(
            mfa_required=True,
            mfa_method="email_otp",
            mfa_enrollment_required=enrollment_required,
            mfa_challenge_token=raw_challenge,
            challenge_expires_in=challenge_ttl,
            resend_cooldown_seconds=cooldown,
            masked_email=masked_email,
            role=user.role,
        )
    refresh_token = issue_refresh_token(db, user_id=user.user_id)
    _set_auth_cookies(
        response,
        access_token=access_token,
        access_expires_in=expires_in,
        refresh_token=refresh_token,
    )
    return TokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=UserPublicResponse.model_validate(user),
    )


@router.post("/mfa/resend", response_model=EmailOtpActionResponse)
def mfa_resend_otp_endpoint(
    request: Request,
    payload: MfaChallengeRequest,
    db: Session = Depends(get_db),
) -> EmailOtpActionResponse:
    """Invalidate the prior login OTP and email a fresh 6-digit code for an active staff challenge."""
    enforce_mfa_rate_limit(request, payload.mfa_challenge_token)
    cooldown_seconds, masked_email = resend_mfa_email_otp(
        db,
        raw_challenge_token=payload.mfa_challenge_token,
    )
    return EmailOtpActionResponse(
        status="otp_sent",
        message=f"A new 6-digit login code has been sent to {masked_email}.",
        resend_cooldown_seconds=cooldown_seconds,
        email_verified=False,
    )


@router.post("/mfa/enroll/start", response_model=MfaEnrollStartResponse)
def mfa_enroll_start_endpoint() -> MfaEnrollStartResponse:
    """Deprecated: TOTP enrollment is disabled in favor of Email OTP on every official login."""
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="Authenticator app (TOTP) enrollment is disabled. Officials verify via Email OTP on every login.",
    )


@router.post("/mfa/enroll/confirm", response_model=MfaEnrollConfirmResponse)
def mfa_enroll_confirm_endpoint() -> MfaEnrollConfirmResponse:
    """Deprecated: TOTP enrollment is disabled in favor of Email OTP on every official login."""
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="Authenticator app (TOTP) enrollment is disabled. Officials verify via Email OTP on every login.",
    )


@router.post("/mfa/verify", response_model=MfaVerifyResponse)
def mfa_verify_endpoint(
    request: Request,
    response: Response,
    payload: MfaVerifyRequest,
    db: Session = Depends(get_db),
) -> MfaVerifyResponse:
    """Verify an Officer/Admin login Email OTP challenge and only then issue session cookies."""
    enforce_mfa_rate_limit(request, payload.mfa_challenge_token)
    user, access_token, expires_in, used_backup = verify_mfa_challenge(
        db,
        raw_challenge_token=payload.mfa_challenge_token,
        otp_code=payload.otp_code,
        totp_code=payload.totp_code,
        backup_code=payload.backup_code,
    )
    refresh_token = issue_refresh_token(db, user_id=user.user_id)
    _set_auth_cookies(
        response,
        access_token=access_token,
        access_expires_in=expires_in,
        refresh_token=refresh_token,
    )
    return MfaVerifyResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=UserPublicResponse.model_validate(user),
        used_backup_code=used_backup,
    )


@router.post("/refresh", response_model=TokenResponse)
def refresh_token_endpoint(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Rotate HttpOnly refresh cookie and issue a fresh short-lived access token."""
    _enforce_refresh_csrf_origin(request)
    raw_refresh = request.cookies.get(settings.refresh_cookie_name)
    if not raw_refresh:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token missing.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user, access_token, expires_in, new_refresh = rotate_refresh_token(
        db,
        raw_refresh_token=raw_refresh,
    )
    _set_auth_cookies(
        response,
        access_token=access_token,
        access_expires_in=expires_in,
        refresh_token=new_refresh,
    )
    return TokenResponse(
        access_token=access_token,
        expires_in=expires_in,
        user=UserPublicResponse.model_validate(user),
    )


_optional_bearer = HTTPBearer(auto_error=False)


@router.post("/logout")
def logout_endpoint(
    request: Request,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(_optional_bearer),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Invalidate active session server-side (token_version bump) and clear HttpOnly cookie."""
    raw_token = extract_raw_token(request, credentials)
    if raw_token:
        try:
            payload = decode_access_token(
                raw_token,
                secret_key=require_jwt_secret_key(),
                algorithm=settings.jwt_algorithm,
            )
            user = db.get(User, payload["sub"])
            if user is not None and user.token_version == payload.get("tv"):
                user.token_version += 1
                db.commit()
                revoke_refresh_tokens_for_user(db, user_id=user.user_id)
        except (TokenValidationError, RuntimeError):
            pass

    raw_refresh = request.cookies.get(settings.refresh_cookie_name)
    if raw_refresh:
        revoke_refresh_token_by_raw(db, raw_refresh_token=raw_refresh)

    _clear_auth_cookies(response)
    return {"status": "logged_out"}


@router.get("/me", response_model=UserPublicResponse)
def read_current_user_endpoint(
    current_user: User = Depends(get_current_user),
) -> UserPublicResponse:
    """Return the authenticated user's live database profile."""
    return UserPublicResponse.model_validate(current_user)


@router.post("/change-password", response_model=ChangePasswordResponse)
def change_password_endpoint(
    payload: ChangePasswordRequest,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ChangePasswordResponse:
    """Rotate the authenticated user's password and invalidate all prior tokens."""
    change_user_password(
        db,
        user=current_user,
        current_password=payload.current_password,
        new_password=payload.new_password,
    )
    _clear_auth_cookies(response)
    return ChangePasswordResponse()

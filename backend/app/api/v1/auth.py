"""Authentication endpoints for citizen registration, JWT login, current user, and password change."""

import logging
import traceback
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import extract_raw_token, get_current_user, get_db
from app.config import require_jwt_secret_key, settings
from app.core.correlation import get_correlation_id
from app.core.security import Argon2ConcurrencyExceededError, TokenValidationError, decode_access_token
from app.core.rate_limit import (
    RateLimitExceededError,
    enforce_login_rate_limit,
    enforce_register_rate_limit,
)
from app.core.security import TokenValidationError, decode_access_token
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
    LoginRequest,
    MfaChallengeRequest,
    MfaEnrollConfirmResponse,
    MfaEnrollStartResponse,
    MfaLoginChallengeResponse,
    MfaVerifyRequest,
    MfaVerifyResponse,
    ResendEmailOtpRequest,
    TokenResponse,
    UserPublicResponse,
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
from app.services.email_otp_service import (
    issue_citizen_email_otp,
    verify_citizen_email_otp,
)
from app.services.mfa_service import (
    resend_mfa_email_otp,
    verify_mfa_challenge,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
logger = logging.getLogger("hackfusion.auth")


def _format_sanitized_traceback(exc: BaseException) -> str:
    """Format frame locations only (file:line in function) without exception messages or locals."""
    frames = traceback.extract_tb(exc.__traceback__)
    return " -> ".join(
        f"{frame.filename}:{frame.lineno} in {frame.name}"
        for frame in frames
    )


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
    return UserPublicResponse.model_validate(user)


@router.post("/login", response_model=TokenResponse)
def login_endpoint(
    request: Request,
    response: Response,
    payload: LoginRequest,
    db: Session = Depends(get_db),
) -> TokenResponse:
    """Authenticate email and password for Citizen, Officer, and Admin accounts."""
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
    try:
        user, access_token, expires_in = authenticate_user(
            db,
            email=payload.email,
            password=payload.password,
        )
        refresh_token = issue_refresh_token(db, user_id=user.user_id)
    except (HTTPException, Argon2ConcurrencyExceededError):
        raise
    except Exception as exc:
        cid = get_correlation_id()
        logger.error(
            "Unexpected login failure: correlation_id=%s exc_type=%s trace=%s",
            cid,
            type(exc).__name__,
            _format_sanitized_traceback(exc),
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "detail": "Authentication service temporarily unavailable.",
                "correlation_id": cid,
            },
        )
    user, access_token, expires_in = authenticate_user(
        db,
        email=payload.email,
        password=payload.password,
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

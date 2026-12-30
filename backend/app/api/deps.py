"""FastAPI dependencies for DB sessions, live JWT user validation, and RBAC."""

from collections.abc import Callable, Generator
import threading

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import require_jwt_secret_key, settings
from app.core.security import TokenValidationError, decode_access_token
from app.db.session import create_db_engine, create_session_factory, require_database_url
from app.models.audit_log import (
    AuditAction,
    AuditActorType,
    AuditOutcome,
    AuditResourceType,
)
from app.models.user import User, UserRole
from app.schemas.audit import APPROVED_AUDIT_ROUTE_NAMES
from app.services.audit_service import record_security_audit_event

_bearer_scheme = HTTPBearer(auto_error=False)
_engine_cache_lock = threading.Lock()
_engine_cache: dict[str, tuple[Engine, sessionmaker[Session]]] = {}


def _get_session_factory() -> sessionmaker[Session]:
    """Lazily initialize and cache the SQLAlchemy session factory per database URL."""
    db_url = require_database_url()
    with _engine_cache_lock:
        cached = _engine_cache.get(db_url)
        if cached is None:
            engine = create_db_engine(db_url)
            factory = create_session_factory(engine)
            _engine_cache[db_url] = (engine, factory)
            return factory
        return cached[1]


def dispose_cached_engines() -> None:
    """Dispose all cached SQLAlchemy engines safely on application shutdown."""
    with _engine_cache_lock:
        entries = list(_engine_cache.values())
        _engine_cache.clear()
    for engine, _ in entries:
        engine.dispose()


def get_db() -> Generator[Session, None, None]:
    """Yield a database session and guarantee cleanup after the request."""
    session_factory = _get_session_factory()
    with session_factory() as session:
        yield session


def _unauthorized_exception() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _extract_approved_route_name(request: Request) -> str | None:
    route = request.scope.get("route")
    route_name = getattr(route, "name", None)
    if isinstance(route_name, str) and route_name in APPROVED_AUDIT_ROUTE_NAMES:
        return route_name
    return None


def extract_raw_token(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = None,
) -> str | None:
    """Extract JWT from Authorization Bearer header first, then HttpOnly session cookie."""
    if credentials is not None and credentials.scheme.lower() == "bearer":
        return credentials.credentials
    cookie_token = request.cookies.get(settings.auth_cookie_name)
    if cookie_token and cookie_token.strip():
        return cookie_token.strip()
    return None


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """Validate JWT signature/expiry and verify live DB user activation, role, and token_version."""
    # Missing bearer headers/cookies are intentionally excluded from audit_logs to prevent unauth DB flooding.
    raw_token = extract_raw_token(request, credentials)
    if not raw_token:
        raise _unauthorized_exception()

    try:
        secret_key = require_jwt_secret_key()
        payload = decode_access_token(
            raw_token,
            secret_key=secret_key,
            algorithm=settings.jwt_algorithm,
        )
    except (TokenValidationError, RuntimeError) as exc:
        # Unverified/malformed/expired anonymous tokens are excluded to prevent unauth DB flooding.
        raise _unauthorized_exception() from exc

    user = db.get(User, payload["sub"])
    rejection_reason: str | None = None
    if user is None:
        rejection_reason = "invalid_token"
    elif not user.is_active:
        rejection_reason = "inactive_user"
    elif user.token_version != payload["tv"]:
        rejection_reason = "stale_token_version"
    elif user.role != payload["role"]:
        rejection_reason = "role_mismatch"

    if rejection_reason is not None:
        route_name = _extract_approved_route_name(request)
        if route_name is not None:
            actor_type = (
                AuditActorType(user.role) if user is not None else AuditActorType.ANONYMOUS
            )
            actor_user_id = user.user_id if user is not None else None
            record_security_audit_event(
                db,
                action=AuditAction.AUTH_TOKEN_REJECTED,
                actor_type=actor_type,
                actor_user_id=actor_user_id,
                resource_type=AuditResourceType.AUTH,
                resource_id=actor_user_id,
                outcome=AuditOutcome.DENIED,
                metadata={
                    "reason_code": rejection_reason,
                    "route_name": route_name,
                },
            )
        raise _unauthorized_exception()

    return user


def require_roles(*allowed_roles: UserRole) -> Callable[..., User]:
    """Build a server-side dependency restricting access to the specified DB roles."""
    allowed_values = {role.value for role in allowed_roles}

    def _role_guard(
        request: Request,
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        if current_user.role not in allowed_values:
            route_name = _extract_approved_route_name(request)
            if route_name is not None:
                record_security_audit_event(
                    db,
                    action=AuditAction.RBAC_ACCESS_DENIED,
                    actor_type=AuditActorType(current_user.role),
                    actor_user_id=current_user.user_id,
                    resource_type=AuditResourceType.AUTH,
                    resource_id=None,
                    outcome=AuditOutcome.DENIED,
                    metadata={
                        "required_roles": sorted(allowed_values),
                        "actual_role": current_user.role,
                        "route_name": route_name,
                    },
                )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to perform this action.",
            )
        return current_user

    return _role_guard


def require_verified_citizen(
    current_citizen: User = Depends(require_roles(UserRole.CITIZEN)),
) -> User:
    """Block unverified CITIZEN accounts from creating drafts or submitting grievances."""
    if not current_citizen.email_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Please verify your email address before submitting grievances.",
        )
    return current_citizen

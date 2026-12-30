"""Authentication, password rotation, Admin bootstrap, and user-management services."""

from datetime import timedelta, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import require_jwt_secret_key, settings
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    run_dummy_password_verify,
    verify_password,
)
from app.models.refresh_token import RefreshToken
from app.db.session import sqlite_write_ctx, sqlite_write_lock
from app.db.types import utc_now
from app.models.audit_log import (
    AuditAction,
    AuditActorType,
    AuditOutcome,
    AuditResourceType,
)
from app.models.department import DepartmentDirectory
from app.models.grievance import Grievance, GrievanceStatus
from app.models.grievance_assignment import (
    AssignmentEndedReason,
    GrievanceAssignment,
)
from app.models.grievance_status_history import (
    GrievanceStatusHistory,
    HistoryActorType,
)
from app.models.user import User, UserRole
from app.schemas.auth import (
    AdminCreateUserRequest,
    AdminUpdateUserRequest,
    CitizenRegisterRequest,
    normalize_email,
    validate_non_blank_text,
)
from app.services.audit_service import (
    add_success_audit,
    record_business_failure_audit,
)

ADMIN_MIN_PASSWORD_LENGTH = 12

# Alias kept for internal compatibility; points to the canonical single-process SQLite lock.
_sqlite_admin_update_lock = sqlite_write_lock


def _end_read_transaction_before_hashing(db: Session) -> None:
    """Close any clean read-only transaction before acquiring an Argon2 slot."""
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()


def _ensure_department_exists(db: Session, department_id: str) -> None:
    department = db.get(DepartmentDirectory, department_id)
    if department is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unknown department_id '{department_id}'.",
        )


def _validate_role_department_shape(
    *,
    role: UserRole,
    department_id: str | None,
    can_handle_sensitive: bool,
) -> None:
    """Pure-Python structural validation for role, department_id, and clearance."""
    if role == UserRole.OFFICER:
        if not department_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="OFFICER accounts require a valid department_id.",
            )
        return

    if department_id is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{role.value} accounts must not specify a department_id.",
        )
    if can_handle_sensitive:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"{role.value} accounts cannot hold officer sensitive clearance.",
        )


def _validate_role_department_and_clearance(
    db: Session,
    *,
    role: UserRole,
    department_id: str | None,
    can_handle_sensitive: bool,
) -> None:
    _validate_role_department_shape(
        role=role,
        department_id=department_id,
        can_handle_sensitive=can_handle_sensitive,
    )
    if role == UserRole.OFFICER and department_id is not None:
        _ensure_department_exists(db, department_id)


def _validate_admin_password_strength(password: str) -> None:
    if not password.strip() or len(password) < ADMIN_MIN_PASSWORD_LENGTH or len(password) > 128:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"ADMIN passwords must be between {ADMIN_MIN_PASSWORD_LENGTH} and 128 characters.",
        )


def _commit_new_user(
    db: Session,
    user: User,
    *,
    success_action: AuditAction,
    actor_type: AuditActorType | None,
    actor_user_id: str | None,
    success_metadata: dict[str, Any],
    failure_actor_type: AuditActorType,
    failure_actor_user_id: str | None,
    failure_metadata: dict[str, Any],
) -> User:
    """Persist a new user + atomic SUCCESS audit; record duplicate-email 409 after rollback."""
    try:
        with sqlite_write_ctx(db):
            db.add(user)
            db.flush()
            resolved_actor_type = actor_type or AuditActorType(user.role)
            resolved_actor_id = (
                user.user_id
                if actor_type is None
                and resolved_actor_type
                in (AuditActorType.CITIZEN, AuditActorType.OFFICER, AuditActorType.ADMIN)
                else actor_user_id
            )
            add_success_audit(
                db,
                action=success_action,
                actor_type=resolved_actor_type,
                actor_user_id=resolved_actor_id,
                resource_type=AuditResourceType.USER,
                resource_id=user.user_id,
                metadata=success_metadata,
            )
            db.commit()
    except IntegrityError as exc:
        db.rollback()
        record_business_failure_audit(
            db,
            action=success_action,
            actor_type=failure_actor_type,
            actor_user_id=failure_actor_user_id,
            resource_type=AuditResourceType.USER,
            resource_id=None,
            outcome=AuditOutcome.FAILURE,
            metadata=failure_metadata,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email address is already registered.",
        ) from exc
    db.refresh(user)
    return user


def register_citizen(db: Session, payload: CitizenRegisterRequest) -> User:
    """Create an active CITIZEN account; hashes outside DB transactions."""
    _end_read_transaction_before_hashing(db)
    password_hash = hash_password(payload.password)

    existing = db.scalar(select(User).where(User.email == payload.email))
    if existing is not None:
        record_business_failure_audit(
            db,
            action=AuditAction.AUTH_CITIZEN_REGISTERED,
            actor_type=AuditActorType.ANONYMOUS,
            actor_user_id=None,
            resource_type=AuditResourceType.USER,
            resource_id=None,
            outcome=AuditOutcome.FAILURE,
            metadata={"role": "CITIZEN", "outcome_reason": "duplicate_email"},
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email address is already registered.",
        )

    user = User(
        email=payload.email,
        full_name=payload.full_name,
        password_hash=password_hash,
        role=UserRole.CITIZEN.value,
        department_id=None,
        can_handle_sensitive=False,
        is_active=True,
        email_verified=False,
        token_version=1,
    )
    return _commit_new_user(
        db,
        user,
        success_action=AuditAction.AUTH_CITIZEN_REGISTERED,
        actor_type=None,
        actor_user_id=None,
        success_metadata={"role": "CITIZEN", "outcome_reason": "registered"},
        failure_actor_type=AuditActorType.ANONYMOUS,
        failure_actor_user_id=None,
        failure_metadata={"role": "CITIZEN", "outcome_reason": "duplicate_email"},
    )


def authenticate_user(db: Session, *, email: str, password: str) -> tuple[User, str, int]:
    """Authenticate credentials against live DB state without holding a DB tx open during Argon2."""
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        _end_read_transaction_before_hashing(db)
        run_dummy_password_verify(password)
        record_business_failure_audit(
            db,
            action=AuditAction.AUTH_LOGIN,
            actor_type=AuditActorType.ANONYMOUS,
            actor_user_id=None,
            resource_type=AuditResourceType.AUTH,
            resource_id=None,
            outcome=AuditOutcome.FAILURE,
            metadata={"outcome_reason": "invalid_credentials"},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id = user.user_id
    user_role = user.role
    stored_hash = user.password_hash
    stored_is_active = user.is_active
    _end_read_transaction_before_hashing(db)

    password_ok = verify_password(password, stored_hash)
    if not password_ok or not stored_is_active:
        failure_reason = "invalid_credentials" if not password_ok else "inactive_account"
        record_business_failure_audit(
            db,
            action=AuditAction.AUTH_LOGIN,
            actor_type=AuditActorType(user_role),
            actor_user_id=user_id,
            resource_type=AuditResourceType.USER,
            resource_id=user_id,
            outcome=AuditOutcome.FAILURE,
            metadata={"outcome_reason": failure_reason},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    recheck_failure_reason: str | None = None
    with sqlite_write_ctx(db):
        live_user = db.scalar(
            select(User)
            .where(User.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if live_user is None:
            recheck_failure_reason = "invalid_credentials"
            db.rollback()
        elif not live_user.is_active:
            recheck_failure_reason = "inactive_account"
            db.rollback()
        else:
            secret_key = require_jwt_secret_key()
            token, expires_in = create_access_token(
                user_id=live_user.user_id,
                role=live_user.role,
                token_version=live_user.token_version,
                secret_key=secret_key,
                algorithm=settings.jwt_algorithm,
                expires_minutes=settings.access_token_expire_minutes,
            )
            live_user.last_login_at = utc_now()
            add_success_audit(
                db,
                action=AuditAction.AUTH_LOGIN,
                actor_type=AuditActorType(live_user.role),
                actor_user_id=live_user.user_id,
                resource_type=AuditResourceType.USER,
                resource_id=live_user.user_id,
                metadata={
                    "outcome_reason": "authenticated",
                    "token_version": live_user.token_version,
                },
            )
            db.commit()
            db.refresh(live_user)
            return live_user, token, expires_in

    record_business_failure_audit(
        db,
        action=AuditAction.AUTH_LOGIN,
        actor_type=(
            AuditActorType.ANONYMOUS
            if recheck_failure_reason == "invalid_credentials"
            else AuditActorType(user_role)
        ),
        actor_user_id=None if recheck_failure_reason == "invalid_credentials" else user_id,
        resource_type=AuditResourceType.AUTH
        if recheck_failure_reason == "invalid_credentials"
        else AuditResourceType.USER,
        resource_id=None if recheck_failure_reason == "invalid_credentials" else user_id,
        outcome=AuditOutcome.FAILURE,
        metadata={"outcome_reason": recheck_failure_reason},
    )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid email or password.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def change_user_password(
    db: Session,
    *,
    user: User,
    current_password: str,
    new_password: str,
) -> None:
    """Verify current password, rotate Argon2id hash, and atomically increment token_version."""
    user_id = user.user_id
    user_role = user.role
    stored_hash = user.password_hash

    if current_password == new_password:
        record_business_failure_audit(
            db,
            action=AuditAction.AUTH_PASSWORD_CHANGED,
            actor_type=AuditActorType(user_role),
            actor_user_id=user_id,
            resource_type=AuditResourceType.USER,
            resource_id=user_id,
            outcome=AuditOutcome.FAILURE,
            metadata={"outcome_reason": "same_password_rejected"},
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="New password must differ from current password.",
        )

    if user_role == UserRole.ADMIN.value and len(new_password) < ADMIN_MIN_PASSWORD_LENGTH:
        _validate_admin_password_strength(new_password)

    # End the read transaction opened by get_current_user before waiting on Argon2.
    _end_read_transaction_before_hashing(db)

    if not verify_password(current_password, stored_hash):
        record_business_failure_audit(
            db,
            action=AuditAction.AUTH_PASSWORD_CHANGED,
            actor_type=AuditActorType(user_role),
            actor_user_id=user_id,
            resource_type=AuditResourceType.USER,
            resource_id=user_id,
            outcome=AuditOutcome.DENIED,
            metadata={"outcome_reason": "invalid_current_password"},
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Current password is incorrect.",
        )

    new_password_hash = hash_password(new_password)

    inactive_detected = False
    with sqlite_write_ctx(db):
        locked_user = db.scalar(
            select(User)
            .where(User.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked_user is None or not locked_user.is_active:
            inactive_detected = locked_user is not None
            db.rollback()
        else:
            locked_user.password_hash = new_password_hash
            locked_user.token_version = User.token_version + 1
            now = utc_now()
            db.execute(
                update(RefreshToken)
                .where(
                    RefreshToken.user_id == locked_user.user_id,
                    RefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            db.flush()
            add_success_audit(
                db,
                action=AuditAction.AUTH_PASSWORD_CHANGED,
                actor_type=AuditActorType(locked_user.role),
                actor_user_id=locked_user.user_id,
                resource_type=AuditResourceType.USER,
                resource_id=locked_user.user_id,
                metadata={
                    "outcome_reason": "rotated",
                    "new_token_version": locked_user.token_version,
                },
            )
            db.commit()
            db.refresh(locked_user)
            return

    record_business_failure_audit(
        db,
        action=AuditAction.AUTH_PASSWORD_CHANGED,
        actor_type=AuditActorType(user_role) if inactive_detected else AuditActorType.ANONYMOUS,
        actor_user_id=user_id if inactive_detected else None,
        resource_type=AuditResourceType.USER if inactive_detected else AuditResourceType.AUTH,
        resource_id=user_id if inactive_detected else None,
        outcome=AuditOutcome.DENIED,
        metadata={"outcome_reason": "inactive_account"},
    )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials.",
    )


def admin_create_user(
    db: Session,
    payload: AdminCreateUserRequest,
    *,
    acting_admin: User | None = None,
) -> User:
    """Provision an OFFICER, ADMIN, or CITIZEN account by an authenticated ADMIN."""
    actor_type = AuditActorType.ADMIN if acting_admin is not None else AuditActorType.SYSTEM
    actor_id = acting_admin.user_id if acting_admin is not None else None

    def _audit_admin_create_fail(reason: str) -> None:
        safe_dept_id = (
            None
            if reason in ("invalid_department", "invalid_role_shape")
            else payload.department_id
        )
        record_business_failure_audit(
            db,
            action=AuditAction.ADMIN_USER_CREATED,
            actor_type=actor_type,
            actor_user_id=actor_id,
            resource_type=AuditResourceType.USER,
            resource_id=None,
            outcome=AuditOutcome.FAILURE,
            metadata={
                "target_role": payload.role.value,
                "department_id": safe_dept_id,
                "can_handle_sensitive": payload.can_handle_sensitive,
                "outcome_reason": reason,
            },
        )

    try:
        _validate_role_department_shape(
            role=payload.role,
            department_id=payload.department_id,
            can_handle_sensitive=payload.can_handle_sensitive,
        )
    except HTTPException:
        _audit_admin_create_fail("invalid_role_shape")
        raise

    if payload.role == UserRole.ADMIN:
        try:
            _validate_admin_password_strength(payload.password)
        except HTTPException:
            _audit_admin_create_fail("weak_admin_password")
            raise

    _end_read_transaction_before_hashing(db)
    password_hash = hash_password(payload.password)

    if payload.role == UserRole.OFFICER and payload.department_id is not None:
        try:
            _ensure_department_exists(db, payload.department_id)
        except HTTPException:
            _audit_admin_create_fail("invalid_department")
            raise

    existing = db.scalar(select(User).where(User.email == payload.email))
    if existing is not None:
        _audit_admin_create_fail("duplicate_email")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email address is already registered.",
        )

    user = User(
        email=payload.email,
        full_name=payload.full_name,
        password_hash=password_hash,
        role=payload.role.value,
        department_id=payload.department_id,
        can_handle_sensitive=payload.can_handle_sensitive,
        is_active=True,
        token_version=1,
    )
    base_meta = {
        "target_role": payload.role.value,
        "department_id": payload.department_id,
        "can_handle_sensitive": payload.can_handle_sensitive,
    }
    return _commit_new_user(
        db,
        user,
        success_action=AuditAction.ADMIN_USER_CREATED,
        actor_type=actor_type,
        actor_user_id=actor_id,
        success_metadata={**base_meta, "outcome_reason": "created"},
        failure_actor_type=actor_type,
        failure_actor_user_id=actor_id,
        failure_metadata={**base_meta, "outcome_reason": "duplicate_email"},
    )


def admin_list_users(
    db: Session,
    *,
    role: UserRole | None = None,
    department_id: str | None = None,
    is_active: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[User], int]:
    """List user accounts with optional filters and bounded pagination."""
    filters = []
    if role is not None:
        filters.append(User.role == role.value)
    if department_id is not None:
        filters.append(User.department_id == department_id)
    if is_active is not None:
        filters.append(User.is_active == is_active)

    count_stmt = select(func.count(User.user_id)).where(*filters)
    total = int(db.scalar(count_stmt) or 0)

    items_stmt = (
        select(User)
        .where(*filters)
        .order_by(User.created_at.desc(), User.email.asc())
        .limit(limit)
        .offset(offset)
    )
    items = list(db.scalars(items_stmt).all())
    return items, total


def admin_update_user(
    db: Session,
    *,
    acting_admin: User,
    target_user_id: str,
    payload: AdminUpdateUserRequest,
) -> User:
    """Update user attributes safely with Admin-pool serialization and atomic audit + revocation."""
    fields_set = payload.model_fields_set
    acting_admin_id = acting_admin.user_id
    if not fields_set:
        record_business_failure_audit(
            db,
            action=AuditAction.ADMIN_USER_UPDATED,
            actor_type=AuditActorType.ADMIN,
            actor_user_id=acting_admin_id,
            resource_type=AuditResourceType.USER,
            resource_id=target_user_id,
            outcome=AuditOutcome.FAILURE,
            metadata={
                "changed_fields": [],
                "security_state_changed": False,
                "revoked_assignment_count": 0,
                "revocation_reason": None,
                "outcome_reason": "missing_fields",
            },
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="At least one updatable field must be provided.",
        )

    expected_tv = acting_admin.token_version
    failure_audit: dict[str, Any] | None = None
    db_error_audit: dict[str, Any] | None = None
    try:
        with sqlite_write_ctx(db):
            # Discard any clean read snapshot from get_current_user so SQLite/PG sees fresh committed state.
            if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
                db.rollback()

            # Peek target role to avoid locking all active ADMIN rows when updating OFFICER/CITIZEN accounts.
            # Non-ADMIN accounts cannot be promoted to ADMIN via PATCH, so role cannot escalate concurrently.
            target_role_peek = db.scalar(
                select(User.role).where(User.user_id == target_user_id)
            )
            if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
                db.rollback()

            if target_role_peek == UserRole.ADMIN.value:
                user_lock_predicate = (
                    (User.user_id == acting_admin_id)
                    | (User.user_id == target_user_id)
                    | ((User.role == UserRole.ADMIN.value) & (User.is_active.is_(True)))
                )
            else:
                user_lock_predicate = User.user_id.in_(
                    sorted({acting_admin_id, target_user_id})
                )

            locked_users = list(
                db.scalars(
                    select(User)
                    .where(user_lock_predicate)
                    .order_by(User.user_id.asc())
                    .with_for_update()
                    .execution_options(populate_existing=True)
                ).all()
            )

            acting_obj = next((u for u in locked_users if u.user_id == acting_admin_id), None)
            acting_still_active = (
                acting_obj is not None
                and acting_obj.role == UserRole.ADMIN.value
                and acting_obj.is_active
                and acting_obj.token_version == expected_tv
            )
            if not acting_still_active:
                reason_code = (
                    "invalid_token"
                    if acting_obj is None
                    else (
                        "inactive_user"
                        if not acting_obj.is_active
                        else (
                            "role_mismatch"
                            if acting_obj.role != UserRole.ADMIN.value
                            else "stale_token_version"
                        )
                    )
                )
                failure_audit = {
                    "action": AuditAction.AUTH_TOKEN_REJECTED,
                    "actor_type": (
                        AuditActorType(acting_obj.role)
                        if acting_obj is not None
                        else AuditActorType.ANONYMOUS
                    ),
                    "actor_user_id": acting_admin_id if acting_obj is not None else None,
                    "resource_type": AuditResourceType.AUTH,
                    "resource_id": acting_admin_id if acting_obj is not None else None,
                    "outcome": AuditOutcome.DENIED,
                    "metadata": {
                        "reason_code": reason_code,
                        "route_name": "update_user_as_admin",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Could not validate credentials.",
                    headers={"WWW-Authenticate": "Bearer"},
                )

            target = next((u for u in locked_users if u.user_id == target_user_id), None)
            if target is None:
                failure_audit = {
                    "action": AuditAction.ADMIN_USER_UPDATED,
                    "actor_type": AuditActorType.ADMIN,
                    "actor_user_id": acting_admin_id,
                    "resource_type": AuditResourceType.USER,
                    "resource_id": target_user_id,
                    "outcome": AuditOutcome.FAILURE,
                    "metadata": {
                        "changed_fields": [],
                        "security_state_changed": False,
                        "revoked_assignment_count": 0,
                        "revocation_reason": None,
                        "outcome_reason": "target_not_found",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="User not found.",
                )

            next_role = (
                payload.role
                if "role" in fields_set and payload.role is not None
                else UserRole(target.role)
            )
            next_department_id = (
                payload.department_id if "department_id" in fields_set else target.department_id
            )
            next_clearance = (
                bool(payload.can_handle_sensitive)
                if "can_handle_sensitive" in fields_set and payload.can_handle_sensitive is not None
                else target.can_handle_sensitive
            )
            next_active = (
                bool(payload.is_active)
                if "is_active" in fields_set and payload.is_active is not None
                else target.is_active
            )
            next_full_name = (
                payload.full_name
                if "full_name" in fields_set and payload.full_name is not None
                else target.full_name
            )

            changed_fields: list[str] = []
            if next_full_name != target.full_name:
                changed_fields.append("full_name")
            if next_role.value != target.role:
                changed_fields.append("role")
            if next_department_id != target.department_id:
                changed_fields.append("department_id")
            if next_clearance != target.can_handle_sensitive:
                changed_fields.append("can_handle_sensitive")
            if next_active != target.is_active:
                changed_fields.append("is_active")

            if target.role != UserRole.ADMIN.value and next_role == UserRole.ADMIN:
                failure_audit = {
                    "action": AuditAction.ADMIN_USER_UPDATED,
                    "actor_type": AuditActorType.ADMIN,
                    "actor_user_id": acting_admin_id,
                    "resource_type": AuditResourceType.USER,
                    "resource_id": target_user_id,
                    "outcome": AuditOutcome.DENIED,
                    "metadata": {
                        "changed_fields": changed_fields,
                        "security_state_changed": True,
                        "revoked_assignment_count": 0,
                        "revocation_reason": None,
                        "outcome_reason": "promotion_blocked",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=(
                        "Promoting existing accounts to ADMIN via PATCH is disabled until forced "
                        "password rotation is implemented. Provision ADMIN accounts via CLI or "
                        "POST /api/v1/admin/users."
                    ),
                )

            if target.user_id == acting_admin_id:
                if not next_active or next_role != UserRole.ADMIN:
                    failure_audit = {
                        "action": AuditAction.ADMIN_USER_UPDATED,
                        "actor_type": AuditActorType.ADMIN,
                        "actor_user_id": acting_admin_id,
                        "resource_type": AuditResourceType.USER,
                        "resource_id": target_user_id,
                        "outcome": AuditOutcome.DENIED,
                        "metadata": {
                            "changed_fields": changed_fields,
                            "security_state_changed": True,
                            "revoked_assignment_count": 0,
                            "revocation_reason": None,
                            "outcome_reason": "self_lockout_blocked",
                        },
                    }
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "Administrators cannot deactivate their own account."
                            if not next_active
                            else "Administrators cannot downgrade their own role."
                        ),
                    )

            if (
                target.role == UserRole.ADMIN.value
                and target.is_active
                and (next_role != UserRole.ADMIN or not next_active)
            ):
                active_admin_count = int(
                    db.scalar(
                        select(func.count(User.user_id)).where(
                            User.role == UserRole.ADMIN.value,
                            User.is_active.is_(True),
                        )
                    )
                    or 0
                )
                if active_admin_count <= 1:
                    failure_audit = {
                        "action": AuditAction.ADMIN_USER_UPDATED,
                        "actor_type": AuditActorType.ADMIN,
                        "actor_user_id": acting_admin_id,
                        "resource_type": AuditResourceType.USER,
                        "resource_id": target_user_id,
                        "outcome": AuditOutcome.DENIED,
                        "metadata": {
                            "changed_fields": changed_fields,
                            "security_state_changed": True,
                            "revoked_assignment_count": 0,
                            "revocation_reason": None,
                            "outcome_reason": "last_admin_blocked",
                        },
                    }
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Cannot deactivate or demote the last active administrator.",
                    )

            try:
                _validate_role_department_and_clearance(
                    db,
                    role=next_role,
                    department_id=next_department_id,
                    can_handle_sensitive=next_clearance,
                )
            except HTTPException as exc:
                err_reason = (
                    "invalid_department"
                    if "Unknown department_id" in str(exc.detail)
                    else "invalid_role_shape"
                )
                failure_audit = {
                    "action": AuditAction.ADMIN_USER_UPDATED,
                    "actor_type": AuditActorType.ADMIN,
                    "actor_user_id": acting_admin_id,
                    "resource_type": AuditResourceType.USER,
                    "resource_id": target_user_id,
                    "outcome": AuditOutcome.FAILURE,
                    "metadata": {
                        "changed_fields": changed_fields,
                        "security_state_changed": True,
                        "revoked_assignment_count": 0,
                        "revocation_reason": None,
                        "outcome_reason": err_reason,
                    },
                }
                db.rollback()
                raise

            security_state_changed = (
                next_role.value != target.role
                or next_department_id != target.department_id
                or next_clearance != target.can_handle_sensitive
                or next_active != target.is_active
            )
            target_id_str = target.user_id

            revoked_count = 0
            applied_revocation_reason: str | None = None
            db_error_audit = {
                "action": AuditAction.ADMIN_USER_UPDATED,
                "actor_type": AuditActorType.ADMIN,
                "actor_user_id": acting_admin_id,
                "resource_type": AuditResourceType.USER,
                "resource_id": target_id_str,
                "outcome": AuditOutcome.FAILURE,
                "metadata": {
                    "changed_fields": list(changed_fields),
                    "security_state_changed": security_state_changed,
                    "revoked_assignment_count": 0,
                    "revocation_reason": None,
                    "outcome_reason": "db_error",
                },
            }

            # Atomic officer lifecycle revocation hook following global lock order:
            # users (already locked above) -> grievances -> grievance_assignments.
            if target.role == UserRole.OFFICER.value:
                full_revocation = (
                    (not next_active)
                    or (next_role != UserRole.OFFICER)
                    or (next_department_id != target.department_id)
                )
                clearance_revoked = bool(target.can_handle_sensitive) and (not next_clearance)
                if full_revocation or clearance_revoked:
                    candidate_gids = list(
                        db.scalars(
                            select(GrievanceAssignment.grievance_id)
                            .where(
                                GrievanceAssignment.officer_user_id == target.user_id,
                                GrievanceAssignment.is_active.is_(True),
                            )
                            .distinct()
                        ).all()
                    )
                    if candidate_gids:
                        locked_grievances = {
                            g.grievance_id: g
                            for g in db.scalars(
                                select(Grievance)
                                .where(Grievance.grievance_id.in_(candidate_gids))
                                .order_by(Grievance.grievance_id.asc())
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            ).all()
                        }
                        locked_assignments = list(
                            db.scalars(
                                select(GrievanceAssignment)
                                .where(
                                    GrievanceAssignment.grievance_id.in_(candidate_gids),
                                    GrievanceAssignment.officer_user_id == target.user_id,
                                    GrievanceAssignment.is_active.is_(True),
                                )
                                .order_by(GrievanceAssignment.assignment_id.asc())
                                .with_for_update()
                                .execution_options(populate_existing=True)
                            ).all()
                        )
                        if not next_active:
                            revocation_reason = AssignmentEndedReason.OFFICER_DEACTIVATED.value
                        elif next_role != UserRole.OFFICER:
                            revocation_reason = AssignmentEndedReason.OFFICER_DEMOTED.value
                        elif next_department_id != target.department_id:
                            revocation_reason = AssignmentEndedReason.OFFICER_DEPT_CHANGED.value
                        else:
                            revocation_reason = AssignmentEndedReason.CLEARANCE_REVOKED.value

                        revoked_at = utc_now()
                        for assignment in locked_assignments:
                            grievance = locked_grievances.get(assignment.grievance_id)
                            if grievance is None:
                                continue
                            is_protected = bool(
                                grievance.policy_sensitive or grievance.policy_identity_hiding
                            )
                            if not (full_revocation or (clearance_revoked and is_protected)):
                                continue

                            assignment.is_active = False
                            assignment.ended_at = revoked_at
                            assignment.ended_by_user_id = acting_admin_id
                            assignment.ended_reason = revocation_reason
                            revoked_count += 1
                            applied_revocation_reason = revocation_reason

                            previous_status = grievance.status
                            new_status = previous_status
                            if previous_status in (
                                GrievanceStatus.ASSIGNED.value,
                                GrievanceStatus.IN_PROGRESS.value,
                            ):
                                new_status = GrievanceStatus.UNDER_HUMAN_REVIEW.value
                                grievance.status = new_status
                                grievance.updated_at = revoked_at
                                db.add(
                                    GrievanceStatusHistory(
                                        grievance_id=grievance.grievance_id,
                                        from_status=previous_status,
                                        to_status=new_status,
                                        actor_type=HistoryActorType.ADMIN.value,
                                        actor_user_id=acting_admin_id,
                                        citizen_summary=(
                                            "Your grievance has been returned for supervisor review "
                                            "and officer reassignment."
                                        ),
                                        internal_note=(
                                            f"Officer assignment terminated automatically due to "
                                            f"{revocation_reason.lower()}."
                                        ),
                                        outcome_summary=None,
                                        outcome_actor=None,
                                        outcome_at=None,
                                        created_at=revoked_at,
                                    )
                                )

                            add_success_audit(
                                db,
                                action=AuditAction.GRIEVANCE_ASSIGNMENT_REVOKED,
                                actor_type=AuditActorType.ADMIN,
                                actor_user_id=acting_admin_id,
                                resource_type=AuditResourceType.GRIEVANCE,
                                resource_id=grievance.grievance_id,
                                policy_sensitive=grievance.policy_sensitive,
                                policy_identity_hiding=grievance.policy_identity_hiding,
                                has_grievance=True,
                                created_at=revoked_at,
                                metadata={
                                    "assignment_id": assignment.assignment_id,
                                    "officer_user_id": target.user_id,
                                    "ended_reason": revocation_reason,
                                    "from_status": previous_status,
                                    "to_status": new_status,
                                },
                            )

            target.full_name = next_full_name
            target.role = next_role.value
            target.department_id = next_department_id
            target.can_handle_sensitive = next_clearance
            target.is_active = next_active
            if any(
                f in fields_set
                for f in ("is_available", "jurisdiction_area", "skills_json", "is_designated_duty_officer")
            ):
                from app.models.autonomous_routing import OfficerRoutingProfile

                prof = db.get(OfficerRoutingProfile, target.user_id)
                if prof is None:
                    prof = OfficerRoutingProfile(user_id=target.user_id)
                    db.add(prof)
                if "is_available" in fields_set and payload.is_available is not None:
                    prof.is_available = payload.is_available
                if "jurisdiction_area" in fields_set:
                    prof.jurisdiction_area = (
                        payload.jurisdiction_area.strip() if payload.jurisdiction_area else None
                    )
                if "skills_json" in fields_set and payload.skills_json is not None:
                    prof.skills_json = [s.strip().lower() for s in payload.skills_json if s.strip()]
                if (
                    "is_designated_duty_officer" in fields_set
                    and payload.is_designated_duty_officer is not None
                ):
                    prof.is_designated_duty_officer = payload.is_designated_duty_officer
            if security_state_changed:
                target.token_version = User.token_version + 1

            add_success_audit(
                db,
                action=AuditAction.ADMIN_USER_UPDATED,
                actor_type=AuditActorType.ADMIN,
                actor_user_id=acting_admin_id,
                resource_type=AuditResourceType.USER,
                resource_id=target.user_id,
                metadata={
                    "changed_fields": changed_fields,
                    "security_state_changed": security_state_changed,
                    "revoked_assignment_count": revoked_count,
                    "revocation_reason": applied_revocation_reason,
                    "outcome_reason": (
                        "updated_with_revocation" if revoked_count > 0 else "updated"
                    ),
                },
            )
            db_error_audit = {
                "action": AuditAction.ADMIN_USER_UPDATED,
                "actor_type": AuditActorType.ADMIN,
                "actor_user_id": acting_admin_id,
                "resource_type": AuditResourceType.USER,
                "resource_id": target_id_str,
                "outcome": AuditOutcome.FAILURE,
                "metadata": {
                    "changed_fields": list(changed_fields),
                    "security_state_changed": security_state_changed,
                    "revoked_assignment_count": revoked_count,
                    "revocation_reason": applied_revocation_reason,
                    "outcome_reason": "db_error",
                },
            }
            try:
                db.flush()
                db.commit()
            except IntegrityError:
                db.rollback()
                raise
            db.refresh(target)
            return target
    except HTTPException:
        if failure_audit is not None:
            record_business_failure_audit(db, **failure_audit)
        raise
    except IntegrityError:
        db.rollback()
        if db_error_audit is not None:
            record_business_failure_audit(db, **db_error_audit)
        raise


def bootstrap_admin_user(
    db: Session,
    *,
    email: str,
    full_name: str,
    password: str,
    allow_additional_admin: bool = False,
) -> User:
    """Provision an initial ADMIN via CLI without predictable defaults or silent overwrites."""
    try:
        normalized_email = normalize_email(email)
        cleaned_name = validate_non_blank_text(full_name, "full_name")
        if len(cleaned_name) < 2 or len(cleaned_name) > 255:
            raise ValueError("full_name must be between 2 and 255 characters.")
        if (
            not password.strip()
            or len(password) < ADMIN_MIN_PASSWORD_LENGTH
            or len(password) > 128
        ):
            raise ValueError(
                f"Admin bootstrap password must be between {ADMIN_MIN_PASSWORD_LENGTH} and 128 characters."
            )
    except ValueError:
        record_business_failure_audit(
            db,
            action=AuditAction.ADMIN_BOOTSTRAP_CREATED,
            actor_type=AuditActorType.SYSTEM,
            actor_user_id=None,
            resource_type=AuditResourceType.USER,
            resource_id=None,
            outcome=AuditOutcome.FAILURE,
            metadata={
                "target_role": UserRole.ADMIN.value,
                "allow_additional_admin": allow_additional_admin,
                "outcome_reason": "validation_failed",
            },
        )
        raise

    _end_read_transaction_before_hashing(db)
    password_hash = hash_password(password)

    existing_admin_count = int(
        db.scalar(select(func.count(User.user_id)).where(User.role == UserRole.ADMIN.value)) or 0
    )
    if existing_admin_count > 0 and not allow_additional_admin:
        record_business_failure_audit(
            db,
            action=AuditAction.ADMIN_BOOTSTRAP_CREATED,
            actor_type=AuditActorType.SYSTEM,
            actor_user_id=None,
            resource_type=AuditResourceType.USER,
            resource_id=None,
            outcome=AuditOutcome.DENIED,
            metadata={
                "target_role": UserRole.ADMIN.value,
                "allow_additional_admin": allow_additional_admin,
                "outcome_reason": "admin_exists_rejected",
            },
        )
        raise RuntimeError(
            "An ADMIN account already exists. Pass --allow-additional-admin to provision another ADMIN."
        )

    existing_email = db.scalar(select(User).where(User.email == normalized_email))
    if existing_email is not None:
        record_business_failure_audit(
            db,
            action=AuditAction.ADMIN_BOOTSTRAP_CREATED,
            actor_type=AuditActorType.SYSTEM,
            actor_user_id=None,
            resource_type=AuditResourceType.USER,
            resource_id=None,
            outcome=AuditOutcome.FAILURE,
            metadata={
                "target_role": UserRole.ADMIN.value,
                "allow_additional_admin": allow_additional_admin,
                "outcome_reason": "duplicate_email",
            },
        )
        raise RuntimeError(f"A user with email '{normalized_email}' already exists.")

    admin = User(
        email=normalized_email,
        full_name=cleaned_name,
        password_hash=password_hash,
        role=UserRole.ADMIN.value,
        department_id=None,
        can_handle_sensitive=False,
        is_active=True,
        token_version=1,
    )
    with sqlite_write_ctx(db):
        db.add(admin)
        db.flush()
        add_success_audit(
            db,
            action=AuditAction.ADMIN_BOOTSTRAP_CREATED,
            actor_type=AuditActorType.SYSTEM,
            actor_user_id=None,
            resource_type=AuditResourceType.USER,
            resource_id=admin.user_id,
            metadata={
                "target_role": UserRole.ADMIN.value,
                "allow_additional_admin": allow_additional_admin,
                "outcome_reason": "provisioned",
            },
        )
        db.commit()
    db.refresh(admin)
    return admin


def issue_refresh_token(db: Session, *, user_id: str) -> str:
    """Persist a new hashed opaque refresh token for the authenticated user."""
    raw_token = generate_refresh_token()
    now = utc_now()
    row = RefreshToken(
        user_id=user_id,
        token_hash=hash_refresh_token(raw_token),
        expires_at=now + timedelta(days=settings.refresh_token_expire_days),
        created_at=now,
    )
    with sqlite_write_ctx(db):
        db.add(row)
        db.commit()
    return raw_token


def rotate_refresh_token(
    db: Session,
    *,
    raw_refresh_token: str,
) -> tuple[User, str, int, str]:
    """Validate, rotate, and detect reuse on an opaque refresh token."""
    token_hash = hash_refresh_token(raw_refresh_token)
    now = utc_now()
    failure_detail: str | None = None

    with sqlite_write_ctx(db):
        row = db.scalar(
            select(RefreshToken)
            .where(RefreshToken.token_hash == token_hash)
            .with_for_update()
        )
        if row is None:
            failure_detail = "Invalid or expired refresh token."
        elif row.revoked_at is not None:
            # Token reuse detected: revoke all active refresh tokens for this user.
            db.execute(
                update(RefreshToken)
                .where(
                    RefreshToken.user_id == row.user_id,
                    RefreshToken.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            db.commit()
            failure_detail = "Refresh token reuse detected. Please sign in again."
        else:
            expires_at = (
                row.expires_at.replace(tzinfo=timezone.utc)
                if row.expires_at.tzinfo is None
                else row.expires_at
            )
            if expires_at <= now:
                row.revoked_at = now
                db.commit()
                failure_detail = "Refresh token expired. Please sign in again."
            else:
                user = db.scalar(
                    select(User)
                    .where(User.user_id == row.user_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if user is None or not user.is_active:
                    row.revoked_at = now
                    db.commit()
                    failure_detail = "Account is inactive or unavailable."
                else:
                    new_raw = generate_refresh_token()
                    new_row = RefreshToken(
                        user_id=user.user_id,
                        token_hash=hash_refresh_token(new_raw),
                        expires_at=now + timedelta(days=settings.refresh_token_expire_days),
                        created_at=now,
                    )
                    db.add(new_row)
                    db.flush()
                    row.revoked_at = now
                    row.replaced_by_token_id = new_row.token_id
                    access_token, expires_in = create_access_token(
                        user_id=user.user_id,
                        role=user.role,
                        token_version=user.token_version,
                        secret_key=require_jwt_secret_key(),
                        algorithm=settings.jwt_algorithm,
                        expires_minutes=settings.access_token_expire_minutes,
                    )
                    db.commit()
                    db.refresh(user)
                    return user, access_token, expires_in, new_raw

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=failure_detail or "Invalid or expired refresh token.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def revoke_refresh_tokens_for_user(db: Session, *, user_id: str) -> None:
    """Revoke all active refresh tokens belonging to a user."""
    now = utc_now()
    with sqlite_write_ctx(db):
        db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        db.commit()


def revoke_refresh_token_by_raw(db: Session, *, raw_refresh_token: str) -> None:
    """Revoke a single refresh token identified by its raw cookie value."""
    token_hash = hash_refresh_token(raw_refresh_token)
    now = utc_now()
    with sqlite_write_ctx(db):
        db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.token_hash == token_hash,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        db.commit()

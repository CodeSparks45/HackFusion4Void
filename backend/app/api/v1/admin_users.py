"""Admin-only user and officer management endpoints for Increment 1 RBAC."""

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_roles
from app.models.user import User, UserRole
from app.schemas.auth import (
    AdminCreateUserRequest,
    AdminUpdateUserRequest,
    AdminUserListResponse,
    UserPublicResponse,
)
from app.services.auth_service import (
    admin_create_user,
    admin_list_users,
    admin_update_user,
    revoke_refresh_tokens_for_user,
)
from app.services.mfa_service import admin_reset_user_mfa

router = APIRouter(prefix="/api/v1/admin/users", tags=["admin-users"])


@router.post(
    "",
    response_model=UserPublicResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_user_as_admin(
    payload: AdminCreateUserRequest,
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> UserPublicResponse:
    """Provision an OFFICER, ADMIN, or CITIZEN account (ADMIN only)."""
    created = admin_create_user(db, payload, acting_admin=acting_admin)
    return UserPublicResponse.model_validate(created)


@router.get("", response_model=AdminUserListResponse)
def list_users_as_admin(
    role: UserRole | None = Query(default=None),
    department_id: str | None = Query(default=None, max_length=32),
    is_active: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> AdminUserListResponse:
    """List system user accounts with optional filters and pagination (ADMIN only)."""
    items, total = admin_list_users(
        db,
        role=role,
        department_id=department_id,
        is_active=is_active,
        limit=limit,
        offset=offset,
    )
    return AdminUserListResponse(
        items=[UserPublicResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.patch("/{user_id}", response_model=UserPublicResponse)
def update_user_as_admin(
    user_id: str,
    payload: AdminUpdateUserRequest,
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> UserPublicResponse:
    """Update role, department, sensitive clearance, activation, or name (ADMIN only)."""
    updated = admin_update_user(
        db,
        acting_admin=acting_admin,
        target_user_id=user_id,
        payload=payload,
    )
    return UserPublicResponse.model_validate(updated)


@router.post("/{user_id}/mfa/reset", response_model=UserPublicResponse)
def reset_user_mfa_as_admin(
    user_id: str,
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> UserPublicResponse:
    """Reset a staff user's TOTP enrollment and revoke active sessions (ADMIN only)."""
    target = admin_reset_user_mfa(db, acting_admin=acting_admin, target_user_id=user_id)
    revoke_refresh_tokens_for_user(db, user_id=target.user_id)
    return UserPublicResponse.model_validate(target)

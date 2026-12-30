"""ORM model for system users across CITIZEN, OFFICER, and ADMIN roles."""

from datetime import datetime
from enum import Enum
import uuid

import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import UTCDateTime, utc_now


class UserRole(str, Enum):
    """Authorized system roles enforced by database constraints and RBAC."""

    CITIZEN = "CITIZEN"
    OFFICER = "OFFICER"
    ADMIN = "ADMIN"


class OfficerLevel(str, Enum):
    """Seniority of an officer inside the escalation chain (duty -> supervisor -> senior)."""

    DUTY = "duty"
    SUPERVISOR = "supervisor"
    SENIOR = "senior"


class User(Base):
    """Authenticated user account with role, clearance, and token invalidation version."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        CheckConstraint("role IN ('CITIZEN', 'OFFICER', 'ADMIN')", name="valid_role"),
        CheckConstraint("token_version >= 1", name="token_version_positive"),
        CheckConstraint(
            "(role = 'OFFICER' AND department_id IS NOT NULL) "
            "OR (role IN ('CITIZEN', 'ADMIN') AND department_id IS NULL)",
            name="officer_dept_consistency",
        ),
        CheckConstraint(
            "(role = 'OFFICER') OR (can_handle_sensitive IS FALSE)",
            name="sensitive_officer_only",
        ),
        CheckConstraint(
            "officer_level IS NULL OR officer_level IN ('duty', 'supervisor', 'senior')",
            name="valid_officer_level",
        ),
        CheckConstraint(
            "(role = 'OFFICER') OR (officer_level IS NULL)",
            name="officer_level_officer_only",
        ),
    )

    user_id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    department_id: Mapped[str | None] = mapped_column(
        String(32),
        ForeignKey(
            "department_directory.department_id",
            name="fk_users_department",
            ondelete="RESTRICT",
        ),
        nullable=True,
        index=True,
    )
    officer_level: Mapped[str | None] = mapped_column(String(16), nullable=True)
    can_handle_sensitive: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.false(),
        default=False,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.true(),
        default=True,
        index=True,
    )
    email_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.false(),
        default=True,
    )
    email_verified_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        nullable=True,
    )
    mfa_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.false(),
        default=False,
    )
    mfa_secret_encrypted: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
    )
    mfa_last_used_step: Mapped[int | None] = mapped_column(
        sa.BigInteger,
        nullable=True,
    )
    mfa_enrolled_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        nullable=True,
    )
    token_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("1"),
        default=1,
    )
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=func.now(),
        default=utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=func.now(),
        default=utc_now,
        onupdate=utc_now,
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        nullable=True,
    )

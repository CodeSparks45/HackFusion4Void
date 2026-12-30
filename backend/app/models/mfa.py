"""ORM models for Officer/Admin mandatory TOTP challenges and hashed backup codes."""

from datetime import datetime
import uuid

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import UTCDateTime, utc_now


class MfaLoginChallenge(Base):
    """Short-lived, single-use challenge issued between password and TOTP verification."""

    __tablename__ = "mfa_login_challenges"
    __table_args__ = (
        CheckConstraint("purpose IN ('VERIFY', 'ENROLL')", name="valid_mfa_challenge_purpose"),
        CheckConstraint("attempts >= 0", name="mfa_challenge_attempts_non_negative"),
        CheckConstraint("max_attempts >= 1", name="mfa_challenge_max_attempts_positive"),
        CheckConstraint("attempts <= max_attempts", name="mfa_challenge_attempts_within_max"),
        Index("ix_mfa_challenge_user_created", "user_id", "created_at"),
    )

    challenge_id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.user_id", name="fk_mfa_challenges_user", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    purpose: Mapped[str] = mapped_column(String(16), nullable=False)
    pending_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("0"),
        default=0,
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("5"),
        default=5,
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    invalidated_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
        default=utc_now,
    )


class UserMfaBackupCode(Base):
    """Single-use, salted HMAC-SHA256 hashed recovery code for Officer/Admin TOTP."""

    __tablename__ = "user_mfa_backup_codes"

    code_id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.user_id", name="fk_mfa_backup_codes_user", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    code_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
        default=utc_now,
    )

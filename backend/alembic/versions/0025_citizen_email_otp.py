"""Add citizen email verification fields and hashed OTP table (Two-Step Auth Phase 2).

Revision ID: 0025_citizen_email_otp
Revises: 0024_merge_ext1_ext3_heads
Create Date: 2026-12-30 10:05:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0025_citizen_email_otp"
down_revision: Union[str, Sequence[str], None] = "0024_merge_ext1_ext3_heads"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(
            sa.Column(
                "email_verified",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch_op.add_column(
            sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True)
        )

    # Preserve access for pre-existing seeded/demo accounts created before Phase 2.
    op.execute(sa.text("UPDATE users SET email_verified = TRUE"))

    op.create_table(
        "email_verification_otps",
        sa.Column("otp_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("otp_hash", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resend_available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("5")),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint("attempts >= 0", name="email_otp_attempts_non_negative"),
        sa.CheckConstraint("max_attempts >= 1", name="email_otp_max_attempts_positive"),
        sa.CheckConstraint("attempts <= max_attempts", name="email_otp_attempts_within_max"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
            name="fk_email_verification_otps_user",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("otp_id"),
    )
    op.create_index(
        "ix_email_verification_otps_user_id",
        "email_verification_otps",
        ["user_id"],
        unique=False,
    )
    op.create_index(
        "ix_email_otp_user_created",
        "email_verification_otps",
        ["user_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_email_otp_user_created", table_name="email_verification_otps")
    op.drop_index("ix_email_verification_otps_user_id", table_name="email_verification_otps")
    op.drop_table("email_verification_otps")
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("email_verified_at")
        batch_op.drop_column("email_verified")

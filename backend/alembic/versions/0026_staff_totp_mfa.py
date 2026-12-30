"""Add Officer/Admin mandatory TOTP MFA columns, challenges, and backup codes (Phase 3).

Revision ID: 0026_staff_totp_mfa
Revises: 0025_citizen_email_otp
Create Date: 2026-12-30 10:20:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0026_staff_totp_mfa"
down_revision: Union[str, Sequence[str], None] = "0025_citizen_email_otp"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.add_column(
            sa.Column(
                "mfa_enabled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch_op.add_column(sa.Column("mfa_secret_encrypted", sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column("mfa_last_used_step", sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column("mfa_enrolled_at", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "mfa_login_challenges",
        sa.Column("challenge_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("pending_secret_encrypted", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("5")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint("purpose IN ('VERIFY', 'ENROLL')", name="valid_mfa_challenge_purpose"),
        sa.CheckConstraint("attempts >= 0", name="mfa_challenge_attempts_non_negative"),
        sa.CheckConstraint("max_attempts >= 1", name="mfa_challenge_max_attempts_positive"),
        sa.CheckConstraint("attempts <= max_attempts", name="mfa_challenge_attempts_within_max"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
            name="fk_mfa_challenges_user",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("challenge_id"),
        sa.UniqueConstraint("token_hash", name="uq_mfa_login_challenges_token_hash"),
    )
    op.create_index("ix_mfa_login_challenges_user_id", "mfa_login_challenges", ["user_id"], unique=False)
    op.create_index("ix_mfa_challenge_user_created", "mfa_login_challenges", ["user_id", "created_at"], unique=False)

    op.create_table(
        "user_mfa_backup_codes",
        sa.Column("code_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("code_hash", sa.String(length=128), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.user_id"],
            name="fk_mfa_backup_codes_user",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("code_id"),
    )
    op.create_index("ix_user_mfa_backup_codes_user_id", "user_mfa_backup_codes", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_user_mfa_backup_codes_user_id", table_name="user_mfa_backup_codes")
    op.drop_table("user_mfa_backup_codes")
    op.drop_index("ix_mfa_challenge_user_created", table_name="mfa_login_challenges")
    op.drop_index("ix_mfa_login_challenges_user_id", table_name="mfa_login_challenges")
    op.drop_table("mfa_login_challenges")
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("mfa_enrolled_at")
        batch_op.drop_column("mfa_last_used_step")
        batch_op.drop_column("mfa_secret_encrypted")
        batch_op.drop_column("mfa_enabled")

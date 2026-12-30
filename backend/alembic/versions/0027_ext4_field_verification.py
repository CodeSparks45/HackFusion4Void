"""Extension 4: field verification of repairs and evidence fingerprints."""

from collections.abc import Sequence

from alembic import context, op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0027_ext4_field_verification"
down_revision: str | Sequence[str] | None = "0026_staff_totp_mfa"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    # Skip tables that already exist, so a development database that was upgraded by an earlier
    # build of this branch can move forward instead of failing.
    # (Offline SQL generation has no database to look at, so it creates both.)
    existing = set() if context.is_offline_mode() else set(sa.inspect(op.get_bind()).get_table_names())
    if "evidence_fingerprints" not in existing:
        _create_evidence_fingerprints()
    if "repair_verifications" not in existing:
        _create_repair_verifications()


def _create_evidence_fingerprints() -> None:
    op.create_table(
        "evidence_fingerprints",
        sa.Column("evidence_id", sa.String(length=36), nullable=False),
        sa.Column("dhash", sa.String(length=16), nullable=False),
        sa.Column("window_hashes", _JSON, nullable=False),
        sa.Column("is_flat", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["evidence_id"], ["grievance_evidence.evidence_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("evidence_id"),
    )
    op.create_index("ix_evidence_fingerprints_dhash", "evidence_fingerprints", ["dhash"])


def _create_repair_verifications() -> None:
    op.create_table(
        "repair_verifications",
        sa.Column("verification_id", sa.String(length=36), nullable=False),
        sa.Column("grievance_id", sa.String(length=36), nullable=False),
        sa.Column("before_evidence_id", sa.String(length=36), nullable=True),
        sa.Column("after_evidence_id", sa.String(length=36), nullable=False),
        sa.Column("created_by_user_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("change_summary", sa.Text(), nullable=True),
        sa.Column("checks_json", _JSON, nullable=False),
        sa.Column("model_name", sa.String(length=64), nullable=True),
        sa.Column("review_decision", sa.String(length=24), nullable=True),
        sa.Column("reviewed_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('CONSISTENT', 'NEEDS_MORE_EVIDENCE', 'NEEDS_REVIEW')",
            name="repair_verification_status_valid",
        ),
        sa.CheckConstraint(
            "review_decision IS NULL OR review_decision IN ('ACCEPTED', 'MORE_EVIDENCE_REQUESTED')",
            name="repair_verification_review_valid",
        ),
        sa.ForeignKeyConstraint(["grievance_id"], ["grievances.grievance_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["before_evidence_id"], ["grievance_evidence.evidence_id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["after_evidence_id"], ["grievance_evidence.evidence_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.user_id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.user_id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("verification_id"),
    )
    op.create_index(
        "ix_repair_verifications_grievance_created", "repair_verifications", ["grievance_id", "created_at"]
    )
    op.create_index("ix_repair_verifications_status", "repair_verifications", ["status"])


def downgrade() -> None:
    op.drop_index("ix_repair_verifications_status", table_name="repair_verifications")
    op.drop_index("ix_repair_verifications_grievance_created", table_name="repair_verifications")
    op.drop_table("repair_verifications")
    op.drop_index("ix_evidence_fingerprints_dhash", table_name="evidence_fingerprints")
    op.drop_table("evidence_fingerprints")

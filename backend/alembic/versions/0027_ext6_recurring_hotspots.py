"""Add Extension 06 preventive inspection proposals and outcomes tables.

Revision ID: 0027_ext6_recurring_hotspots
Revises: 0026_staff_totp_mfa
Create Date: 2026-12-30 18:25:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0027_ext6_recurring_hotspots"
down_revision: Union[str, Sequence[str], None] = "0026_staff_totp_mfa"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _json_type() -> sa.types.TypeEngine:
    return sa.JSON().with_variant(JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "preventive_inspection_proposals",
        sa.Column("proposal_id", sa.String(length=36), nullable=False),
        sa.Column("hotspot_id", sa.String(length=128), nullable=False),
        sa.Column("taluka", sa.String(length=128), nullable=False),
        sa.Column("locality", sa.String(length=128), nullable=False),
        sa.Column("pattern_type", sa.String(length=40), nullable=False),
        sa.Column("severity_score", sa.Float(), nullable=False),
        sa.Column("confidence_band", sa.String(length=16), nullable=False),
        sa.Column("hypothesis", sa.Text(), nullable=False),
        sa.Column("alternative_causes_json", _json_type(), nullable=False),
        sa.Column("recommended_action", sa.Text(), nullable=False),
        sa.Column("target_departments_json", _json_type(), nullable=False),
        sa.Column("evidence_snapshot_json", _json_type(), nullable=False),
        sa.Column("uncertainty_notes_json", _json_type(), nullable=False),
        sa.Column("missing_information_json", _json_type(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=24),
            nullable=False,
            server_default=sa.text("'PROPOSED'"),
        ),
        sa.Column(
            "version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column(
            "proposed_by_actor",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'AI_SYSTEM'"),
        ),
        sa.Column("revised_scope_json", _json_type(), nullable=True),
        sa.Column("reviewed_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('PROPOSED', 'APPROVED', 'REJECTED', 'MODIFIED')",
            name="valid_hotspot_proposal_status",
        ),
        sa.CheckConstraint(
            "confidence_band IN ('LOW', 'MEDIUM', 'HIGH')",
            name="valid_hotspot_proposal_confidence",
        ),
        sa.CheckConstraint(
            "severity_score >= 0 AND severity_score <= 100",
            name="valid_hotspot_proposal_severity",
        ),
        sa.CheckConstraint("version >= 1", name="valid_hotspot_proposal_version"),
        sa.ForeignKeyConstraint(
            ["reviewed_by_user_id"],
            ["users.user_id"],
            name="fk_hotspot_proposals_reviewer",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("proposal_id"),
        sa.UniqueConstraint("idempotency_key", name="uq_preventive_inspection_proposals_idempotency_key"),
    )
    op.create_index(
        "ix_preventive_inspection_proposals_hotspot_id",
        "preventive_inspection_proposals",
        ["hotspot_id"],
        unique=False,
    )
    op.create_index(
        "ix_hotspot_proposals_locality",
        "preventive_inspection_proposals",
        ["taluka", "locality"],
        unique=False,
    )
    op.create_index(
        "ix_hotspot_proposals_status_created",
        "preventive_inspection_proposals",
        ["status", "created_at"],
        unique=False,
    )

    op.create_table(
        "preventive_inspection_outcomes",
        sa.Column("outcome_id", sa.String(length=36), nullable=False),
        sa.Column("proposal_id", sa.String(length=36), nullable=False),
        sa.Column("findings", sa.Text(), nullable=False),
        sa.Column("asset_id", sa.String(length=128), nullable=True),
        sa.Column(
            "repair_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("repair_recommendations", sa.Text(), nullable=True),
        sa.Column(
            "completion_status",
            sa.String(length=24),
            nullable=False,
            server_default=sa.text("'COMPLETED'"),
        ),
        sa.Column("recorded_by_user_id", sa.String(length=36), nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "completion_status IN ('SCHEDULED', 'IN_PROGRESS', 'COMPLETED', 'NO_FAULT_FOUND')",
            name="valid_hotspot_outcome_status",
        ),
        sa.ForeignKeyConstraint(
            ["proposal_id"],
            ["preventive_inspection_proposals.proposal_id"],
            name="fk_hotspot_outcomes_proposal",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["recorded_by_user_id"],
            ["users.user_id"],
            name="fk_hotspot_outcomes_recorder",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("outcome_id"),
    )
    op.create_index(
        "ix_preventive_inspection_outcomes_proposal_id",
        "preventive_inspection_outcomes",
        ["proposal_id"],
        unique=False,
    )
    op.create_index(
        "ix_preventive_inspection_outcomes_asset_id",
        "preventive_inspection_outcomes",
        ["asset_id"],
        unique=False,
    )
    op.create_index(
        "ix_hotspot_outcomes_proposal_recorded",
        "preventive_inspection_outcomes",
        ["proposal_id", "recorded_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_hotspot_outcomes_proposal_recorded", table_name="preventive_inspection_outcomes")
    op.drop_index("ix_preventive_inspection_outcomes_asset_id", table_name="preventive_inspection_outcomes")
    op.drop_index("ix_preventive_inspection_outcomes_proposal_id", table_name="preventive_inspection_outcomes")
    op.drop_table("preventive_inspection_outcomes")
    op.drop_index("ix_hotspot_proposals_status_created", table_name="preventive_inspection_proposals")
    op.drop_index("ix_hotspot_proposals_locality", table_name="preventive_inspection_proposals")
    op.drop_index("ix_preventive_inspection_proposals_hotspot_id", table_name="preventive_inspection_proposals")
    op.drop_table("preventive_inspection_proposals")

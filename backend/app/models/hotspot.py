"""ORM models for Extension 06: Preventive Inspection Proposals & Inspection Outcomes."""

from datetime import datetime
import uuid

import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import UTCDateTime, utc_now


def _json_type() -> sa.types.TypeEngine:
    return sa.JSON().with_variant(JSONB(), "postgresql")


class PreventiveInspectionProposal(Base):
    """Approval-gated preventive inspection proposal linked to a frozen hotspot evidence snapshot."""

    __tablename__ = "preventive_inspection_proposals"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_preventive_inspection_proposals_idempotency_key"),
        CheckConstraint(
            "status IN ('PROPOSED', 'APPROVED', 'REJECTED', 'MODIFIED')",
            name="valid_hotspot_proposal_status",
        ),
        CheckConstraint(
            "confidence_band IN ('LOW', 'MEDIUM', 'HIGH')",
            name="valid_hotspot_proposal_confidence",
        ),
        CheckConstraint(
            "severity_score >= 0 AND severity_score <= 100",
            name="valid_hotspot_proposal_severity",
        ),
        CheckConstraint("version >= 1", name="valid_hotspot_proposal_version"),
        Index("ix_hotspot_proposals_locality", "taluka", "locality"),
        Index("ix_hotspot_proposals_status_created", "status", "created_at"),
    )

    proposal_id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    hotspot_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    taluka: Mapped[str] = mapped_column(String(128), nullable=False)
    locality: Mapped[str] = mapped_column(String(128), nullable=False)
    pattern_type: Mapped[str] = mapped_column(String(40), nullable=False)
    severity_score: Mapped[float] = mapped_column(Float, nullable=False)
    confidence_band: Mapped[str] = mapped_column(String(16), nullable=False)
    hypothesis: Mapped[str] = mapped_column(Text, nullable=False)
    alternative_causes_json: Mapped[list] = mapped_column(_json_type(), nullable=False, default=list)
    recommended_action: Mapped[str] = mapped_column(Text, nullable=False)
    target_departments_json: Mapped[list] = mapped_column(_json_type(), nullable=False, default=list)
    evidence_snapshot_json: Mapped[dict] = mapped_column(_json_type(), nullable=False, default=dict)
    uncertainty_notes_json: Mapped[list] = mapped_column(_json_type(), nullable=False, default=list)
    missing_information_json: Mapped[list] = mapped_column(_json_type(), nullable=False, default=list)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default=sa.text("'PROPOSED'"),
        default="PROPOSED",
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=sa.text("1"),
        default=1,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    proposed_by_actor: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=sa.text("'AI_SYSTEM'"),
        default="AI_SYSTEM",
    )
    revised_scope_json: Mapped[dict | None] = mapped_column(_json_type(), nullable=True)
    reviewed_by_user_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("users.user_id", name="fk_hotspot_proposals_reviewer", ondelete="SET NULL"),
        nullable=True,
    )
    review_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
        default=utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
        default=utc_now,
        onupdate=utc_now,
    )


class PreventiveInspectionOutcome(Base):
    """Field inspection outcome & repair verification record linked to an approved proposal."""

    __tablename__ = "preventive_inspection_outcomes"
    __table_args__ = (
        CheckConstraint(
            "completion_status IN ('SCHEDULED', 'IN_PROGRESS', 'COMPLETED', 'NO_FAULT_FOUND')",
            name="valid_hotspot_outcome_status",
        ),
        Index("ix_hotspot_outcomes_proposal_recorded", "proposal_id", "recorded_at"),
    )

    outcome_id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid.uuid4()),
    )
    proposal_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey(
            "preventive_inspection_proposals.proposal_id",
            name="fk_hotspot_outcomes_proposal",
            ondelete="CASCADE",
        ),
        nullable=False,
        index=True,
    )
    findings: Mapped[str] = mapped_column(Text, nullable=False)
    asset_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    repair_verified: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=sa.false(),
        default=False,
    )
    repair_recommendations: Mapped[str | None] = mapped_column(Text, nullable=True)
    completion_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        server_default=sa.text("'COMPLETED'"),
        default="COMPLETED",
    )
    recorded_by_user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users.user_id", name="fk_hotspot_outcomes_recorder", ondelete="RESTRICT"),
        nullable=False,
    )
    recorded_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
        default=utc_now,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
        default=utc_now,
        onupdate=utc_now,
    )

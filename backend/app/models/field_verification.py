"""ORM models for Extension 4: field verification of repairs and anti-spoofing evidence checks."""

from datetime import datetime
import uuid

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import UTCDateTime, utc_now

VERIFICATION_STATUSES = ("CONSISTENT", "NEEDS_MORE_EVIDENCE", "NEEDS_REVIEW")
REVIEW_DECISIONS = ("ACCEPTED", "MORE_EVIDENCE_REQUESTED")

_JSON = JSON().with_variant(JSONB(), "postgresql")


class EvidenceFingerprint(Base):
    """Perceptual fingerprint of one stored evidence image, used to spot reused or cropped photos."""

    __tablename__ = "evidence_fingerprints"

    evidence_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("grievance_evidence.evidence_id", ondelete="CASCADE"),
        primary_key=True,
    )
    dhash: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    window_hashes: Mapped[list] = mapped_column(_JSON, nullable=False, default=list)
    is_flat: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, server_default=func.now(), default=utc_now
    )


class RepairVerification(Base):
    """One field-verification run: an officer's AFTER photo checked against the complaint and BEFORE photo."""

    __tablename__ = "repair_verifications"
    __table_args__ = (
        CheckConstraint(
            "status IN ('CONSISTENT', 'NEEDS_MORE_EVIDENCE', 'NEEDS_REVIEW')",
            name="repair_verification_status_valid",
        ),
        CheckConstraint(
            "review_decision IS NULL OR review_decision IN ('ACCEPTED', 'MORE_EVIDENCE_REQUESTED')",
            name="repair_verification_review_valid",
        ),
        Index("ix_repair_verifications_grievance_created", "grievance_id", "created_at"),
        Index("ix_repair_verifications_status", "status"),
    )

    verification_id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    grievance_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("grievances.grievance_id", ondelete="RESTRICT"), nullable=False
    )
    before_evidence_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("grievance_evidence.evidence_id", ondelete="SET NULL"), nullable=True
    )
    after_evidence_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("grievance_evidence.evidence_id", ondelete="RESTRICT"), nullable=False
    )
    created_by_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    change_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    checks_json: Mapped[list] = mapped_column(_JSON, nullable=False, default=list)
    model_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    review_decision: Mapped[str | None] = mapped_column(String(24), nullable=True)
    reviewed_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.user_id", ondelete="RESTRICT"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    review_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(), nullable=False, server_default=func.now(), default=utc_now
    )

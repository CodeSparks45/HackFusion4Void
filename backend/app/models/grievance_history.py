"""ORM model for mock_grievance_history.csv (800 synthetic historical grievances)."""

from datetime import date, datetime

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.knowledge import EmbeddingVectorType


class MockGrievanceHistory(Base):
    """Synthetic historical grievance corpus preserving all 20 source CSV columns."""

    __tablename__ = "mock_grievance_history"
    __table_args__ = (
        CheckConstraint("sla_days > 0", name="sla_days_positive"),
    )

    grievance_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    complaint_text: Mapped[str] = mapped_column(Text, nullable=False)
    category_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey(
            "grievance_category_master.category_id",
            name="fk_history_category",
            ondelete="RESTRICT",
        ),
        nullable=False,
        index=True,
    )
    category: Mapped[str] = mapped_column(String(128), nullable=False)
    subcategory: Mapped[str] = mapped_column(String(255), nullable=False)
    department_id: Mapped[str] = mapped_column(
        String(32),
        ForeignKey(
            "department_directory.department_id",
            name="fk_history_department",
            ondelete="RESTRICT",
        ),
        nullable=False,
        index=True,
    )
    broad_location_taluka: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    broad_location_locality: Mapped[str] = mapped_column(String(128), nullable=False)
    submission_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    resolution_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    resolution_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    citizen_feedback: Mapped[str] = mapped_column(String(128), nullable=False)
    priority: Mapped[str] = mapped_column(String(32), nullable=False)
    sla_days: Mapped[int] = mapped_column(Integer, nullable=False)
    sensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, index=True)
    identity_hiding: Mapped[bool] = mapped_column(Boolean, nullable=False)
    resolution_actor: Mapped[str] = mapped_column(String(64), nullable=False)
    ai_auto_closed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    data_origin: Mapped[str] = mapped_column(String(64), nullable=False)
    # Semantic case memory. Sensitive and identity-hiding rows are never embedded, so their text
    # is never sent to an embedding provider; they stay keyword-searchable only.
    embedding: Mapped[list[float] | None] = mapped_column(EmbeddingVectorType(768), nullable=True)
    embedding_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    embedded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

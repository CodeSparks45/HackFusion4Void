"""Pydantic v2 schemas for Phase 4.16 Officer Workspace endpoints."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.officer_workspace import OfficerNoteType


class OfficerDashboardMetricsResponse(BaseModel):
    """Authoritative backend-computed workload & SLA metrics scoped to one Officer."""

    model_config = ConfigDict(extra="forbid")

    officer_user_id: str
    officer_email: str
    department_id: str | None
    assigned_total: int
    open_count: int
    in_progress_count: int
    overdue_count: int
    due_within_24h_count: int
    due_1_to_3_days_count: int
    later_count: int
    resolved_count: int
    disputed_count: int
    priority_distribution: dict[str, int]
    capacity_status: str = "Not configured"


class AcknowledgeGrievanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=500)


class OfficerAcknowledgmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    grievance_id: str
    officer_user_id: str
    note: str | None
    acknowledged_at: datetime


class CreateOfficerCaseNoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note_type: OfficerNoteType = OfficerNoteType.INTERNAL_NOTE
    content: str = Field(min_length=3, max_length=4000)

    @field_validator("content")
    @classmethod
    def _strip_content(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Note content must be at least 3 characters.")
        return cleaned


class OfficerCaseNoteResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    note_id: str
    grievance_id: str
    officer_user_id: str
    note_type: str
    content: str
    created_at: datetime
    author_role: str | None = None
    author_name: str | None = None
    author_email: str | None = None


class OfficerCaseNoteListResponse(BaseModel):
    items: list[OfficerCaseNoteResponse]
    total: int


class SeniorReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=5, max_length=2000)


class AdminCaseMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note_type: OfficerNoteType = OfficerNoteType.CLARIFICATION_REQUEST
    content: str = Field(min_length=3, max_length=4000)


class AdminResolveGrievanceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resolution_summary: str = Field(min_length=5, max_length=3000)
    citizen_summary: str | None = Field(default=None, max_length=1000)
    internal_note: str | None = Field(default=None, max_length=2000)


class GrievanceEvidenceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    evidence_id: str
    grievance_id: str
    uploaded_by_user_id: str
    original_filename: str
    content_type: str
    size_bytes: int
    sha256: str
    description: str | None
    created_at: datetime


class GrievanceEvidenceListResponse(BaseModel):
    items: list[GrievanceEvidenceResponse]
    total: int


class OfficerPinListResponse(BaseModel):
    grievance_ids: list[str]


class HandoverItem(BaseModel):
    grievance_id: str
    title: str
    department_id: str
    category: str
    priority: str
    status: str
    sla_due_at: datetime
    is_overdue: bool
    acknowledged: bool
    latest_note_excerpt: str | None = None


class OfficerHandoverReportResponse(BaseModel):
    officer_user_id: str
    officer_email: str
    department_id: str | None
    generated_at: datetime
    pending_count: int
    overdue_count: int
    items: list[HandoverItem]


class OfficerAiSummaryModelOutput(BaseModel):
    """Strict structured output from LLMGateway for Officer grievance summarization."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    concise_summary: str = Field(min_length=10, max_length=800)
    main_issue: str = Field(min_length=5, max_length=300)
    important_facts: list[str] = Field(default_factory=list, max_length=6)
    requested_action: str = Field(min_length=5, max_length=300)
    missing_information: list[str] = Field(default_factory=list, max_length=5)


class OfficerAiSummaryResponse(BaseModel):
    grievance_id: str
    ai_generated: bool = True
    available: bool
    provider: str | None = None
    model_name: str | None = None
    concise_summary: str
    main_issue: str
    important_facts: list[str]
    requested_action: str
    missing_information: list[str]
    error_note: str | None = None

"""Schemas for Extension 4 repair verification."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class VerificationCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check: str
    label: str
    outcome: Literal["MATCH", "SUSPICIOUS", "UNCERTAIN"]
    detail: str
    blocking: bool = False


class RepairVerificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    after_evidence_id: str | None = Field(default=None, min_length=1, max_length=36)
    before_evidence_id: str | None = Field(default=None, min_length=1, max_length=36)


class RepairVerificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    verification_id: str
    grievance_id: str
    before_evidence_id: str | None
    after_evidence_id: str
    status: Literal["CONSISTENT", "NEEDS_MORE_EVIDENCE", "NEEDS_REVIEW"]
    summary: str
    change_summary: str | None
    checks: list[VerificationCheck]
    ai_model: str | None = None
    review_decision: Literal["ACCEPTED", "MORE_EVIDENCE_REQUESTED"] | None = None
    review_note: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime
    holds_resolution: bool
    hold_reason: str | None = None
    disclaimer: str = (
        "This is an automated comparison. It cannot prove that a repair happened, and it never rejects a complaint."
    )


class RepairReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["ACCEPTED", "MORE_EVIDENCE_REQUESTED"]
    note: str = Field(min_length=5, max_length=500)


class RepairVerificationListResponse(BaseModel):
    items: list[RepairVerificationResponse]

"""Extension 7 routes: one timeline per case, and the missed-deadline check."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_roles
from app.config import settings
from app.models.grievance import Grievance
from app.models.user import User, UserRole
from app.services.action_webhook_service import (
    _check_grievance_access,
    _raise_access_denied,
    _SlaAccessDeniedError,
)
from app.services.escalation_sweep_service import build_case_timeline, sweep_missed_deadlines

router = APIRouter(prefix="/api/v1", tags=["escalation-timeline"])


class TimelineEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    at: datetime
    kind: str
    title: str
    detail: str | None = None


class CaseTimelineResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grievance_id: str
    status: str
    created_at: datetime
    age_hours: float
    original_due_at: datetime
    current_level: int
    current_level_label: str
    current_deadline_at: datetime
    is_overdue: bool
    needs_human_intervention: bool
    deadlines: list[datetime]
    events: list[TimelineEvent]


class SweepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of: datetime | None = None


class SweepResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of: datetime
    checked: int
    escalated: list[dict]
    flagged_for_human: list[str]
    already_flagged: int
    errors: int
    simulated_clock: bool


@router.get("/officer/grievances/{grievance_id}/escalation-timeline", response_model=CaseTimelineResponse)
def case_timeline_endpoint(
    grievance_id: str = Path(..., min_length=36, max_length=36),
    current_user: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> dict:
    """Status changes, owners, escalations and notifications for one case, oldest first."""
    grievance = db.get(Grievance, grievance_id)
    if grievance is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found.")
    try:
        _check_grievance_access(user=current_user, grievance=grievance)
    except _SlaAccessDeniedError as exc:
        _raise_access_denied(db, user=current_user, exc=exc)
    return build_case_timeline(db, grievance_id)


@router.post("/admin/escalations/sweep", response_model=SweepResponse)
def sweep_endpoint(
    payload: SweepRequest,
    _admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> dict:
    """Escalate every open case whose deadline has passed. Each deadline is handled once.

    `as_of` (a simulated clock) is accepted only when ALLOW_SIMULATED_CLOCK is on.
    """
    if payload.as_of is not None and not settings.allow_simulated_clock:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The simulated clock is turned off. Set ALLOW_SIMULATED_CLOCK=true for demos.",
        )
    result = sweep_missed_deadlines(db, now_utc=payload.as_of)
    return {
        "as_of": result.as_of,
        "checked": result.checked,
        "escalated": result.escalated,
        "flagged_for_human": result.flagged_for_human,
        "already_flagged": result.already_flagged,
        "errors": result.errors,
        "simulated_clock": payload.as_of is not None,
    }

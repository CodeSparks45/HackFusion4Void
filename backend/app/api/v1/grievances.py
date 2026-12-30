"""Citizen-only grievance submission and read endpoints for Phase 3 Increment 3."""

from fastapi import APIRouter, Depends, Header, Path, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_roles, require_verified_citizen
from app.models.grievance import GrievanceStatus
from app.models.user import User, UserRole
from app.schemas.grievance import (
    CitizenFollowUpRequest,
    CitizenFollowUpResponse,
    GrievanceCitizenResponse,
    GrievanceCreateRequest,
    GrievanceListResponse,
)
from app.services.policy_followup_service import (
    build_citizen_policy_state_dto,
    build_citizen_sla_summary_dto,
    submit_citizen_followup_answers,
)
from app.schemas.lifecycle import (
    CitizenConfirmResolutionRequest,
    CitizenDisputeRequest,
    CitizenHistoryListResponse,
    to_citizen_history_entry,
)
from app.services.grievance_service import (
    build_citizen_linked_tasks_dto,
    get_citizen_grievance,
    list_citizen_grievances,
    submit_grievance,
)
from app.services.lifecycle_service import (
    citizen_confirm_resolution,
    citizen_dispute_grievance,
    get_citizen_grievance_history,
)

router = APIRouter(prefix="/api/v1/grievances", tags=["grievances"])


@router.post(
    "",
    response_model=GrievanceCitizenResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        200: {
            "model": GrievanceCitizenResponse,
            "description": "Idempotent replay of an existing grievance submission.",
        },
        409: {
            "description": "Idempotency-Key reused with a different request payload.",
        },
    },
)
def submit_grievance_endpoint(
    response: Response,
    payload: GrievanceCreateRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_citizen: User = Depends(require_verified_citizen),
    db: Session = Depends(get_db),
) -> GrievanceCitizenResponse:
    """Create a confirmed citizen grievance idempotently with an immutable policy snapshot."""
    grievance, is_replay = submit_grievance(
        db,
        citizen=current_citizen,
        idempotency_key=idempotency_key,
        payload=payload,
    )
    if is_replay:
        response.status_code = status.HTTP_200_OK
        response.headers["X-Idempotent-Replay"] = "true"
    dto = GrievanceCitizenResponse.model_validate(grievance)
    dto.policy_state = build_citizen_policy_state_dto(db, grievance.grievance_id)
    dto.sla = build_citizen_sla_summary_dto(db, grievance)
    dto.linked_tasks = build_citizen_linked_tasks_dto(db, grievance.grievance_id)
    return dto


@router.get("", response_model=GrievanceListResponse)
def list_citizen_grievances_endpoint(
    status_filter: GrievanceStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_citizen: User = Depends(require_roles(UserRole.CITIZEN)),
    db: Session = Depends(get_db),
) -> GrievanceListResponse:
    """List grievances submitted by the authenticated citizen only."""
    items, total = list_citizen_grievances(
        db,
        citizen_user_id=current_citizen.user_id,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )
    enriched = []
    for item in items:
        dto = GrievanceCitizenResponse.model_validate(item)
        dto.policy_state = build_citizen_policy_state_dto(db, item.grievance_id)
        dto.sla = build_citizen_sla_summary_dto(db, item)
        dto.linked_tasks = build_citizen_linked_tasks_dto(db, item.grievance_id)
        enriched.append(dto)
    return GrievanceListResponse(
        items=enriched,
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{grievance_id}", response_model=GrievanceCitizenResponse)
def get_citizen_grievance_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_citizen: User = Depends(require_roles(UserRole.CITIZEN)),
    db: Session = Depends(get_db),
) -> GrievanceCitizenResponse:
    """Retrieve a single grievance belonging strictly to the authenticated citizen."""
    grievance = get_citizen_grievance(
        db,
        citizen_user_id=current_citizen.user_id,
        grievance_id=grievance_id,
    )
    dto = GrievanceCitizenResponse.model_validate(grievance)
    dto.policy_state = build_citizen_policy_state_dto(db, grievance.grievance_id)
    dto.sla = build_citizen_sla_summary_dto(db, grievance)
    dto.linked_tasks = build_citizen_linked_tasks_dto(db, grievance.grievance_id)
    return dto


@router.get("/{grievance_id}/history", response_model=CitizenHistoryListResponse)
def get_citizen_grievance_history_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_citizen: User = Depends(require_roles(UserRole.CITIZEN)),
    db: Session = Depends(get_db),
) -> CitizenHistoryListResponse:
    """Retrieve citizen-safe status history (without internal notes or staff IDs)."""
    grievance, history = get_citizen_grievance_history(
        db,
        citizen_user_id=current_citizen.user_id,
        grievance_id=grievance_id,
    )
    return CitizenHistoryListResponse(
        grievance_id=grievance.grievance_id,
        items=[to_citizen_history_entry(item) for item in history],
        total=len(history),
    )


@router.post("/{grievance_id}/confirm-resolution", response_model=GrievanceCitizenResponse)
def confirm_grievance_resolution_endpoint(
    payload: CitizenConfirmResolutionRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_citizen: User = Depends(require_roles(UserRole.CITIZEN)),
    db: Session = Depends(get_db),
) -> GrievanceCitizenResponse:
    """Confirm satisfactory resolution on a RESOLVED grievance, transitioning it to CLOSED."""
    grievance = citizen_confirm_resolution(
        db,
        citizen=current_citizen,
        grievance_id=grievance_id,
        payload=payload,
    )
    return GrievanceCitizenResponse.model_validate(grievance)


@router.post("/{grievance_id}/dispute", response_model=GrievanceCitizenResponse)
def dispute_grievance_endpoint(
    payload: CitizenDisputeRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_citizen: User = Depends(require_roles(UserRole.CITIZEN)),
    db: Session = Depends(get_db),
) -> GrievanceCitizenResponse:
    """Dispute a RESOLVED or REJECTED grievance owned by the authenticated citizen."""
    grievance = citizen_dispute_grievance(
        db,
        citizen=current_citizen,
        grievance_id=grievance_id,
        payload=payload,
    )
    return GrievanceCitizenResponse.model_validate(grievance)


@router.post("/{grievance_id}/follow-up", response_model=CitizenFollowUpResponse)
def submit_citizen_followup_endpoint(
    response: Response,
    payload: CitizenFollowUpRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_citizen: User = Depends(require_roles(UserRole.CITIZEN)),
    db: Session = Depends(get_db),
) -> CitizenFollowUpResponse:
    """Submit missing required field answers for an open grievance under its stored policy."""
    result = submit_citizen_followup_answers(
        db,
        citizen=current_citizen,
        grievance_id=grievance_id,
        answers_json=payload.answers_json,
        idempotency_key=idempotency_key,
    )
    if result.idempotent_replay:
        response.headers["X-Idempotent-Replay"] = "true"
    return result

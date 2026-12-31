"""Admin-only grievance operational queue, assignment, and dispute adjudication endpoints."""

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.ai import LLMGateway
from app.api.deps import get_db, require_roles
from app.models.grievance import GrievanceStatus
from app.models.user import User, UserRole
from app.schemas.lifecycle import (
    AdminAdjudicateRequest,
    AdminAssignGrievanceRequest,
    AdminGrievanceDetailResponse,
    AdminGrievanceListResponse,
    build_admin_detail_response,
    build_admin_list_item,
)
from app.schemas.triage import (
    TriageRecommendationListResponse,
    TriageRecommendationResponse,
    TriageReviewRequest,
)
from app.schemas.officer_workspace import (
    AdminCaseMessageRequest,
    AdminResolveGrievanceRequest,
    OfficerCaseNoteListResponse,
    OfficerCaseNoteResponse,
)
from app.services.notification_service import (
    admin_resolve_grievance,
    create_admin_case_message,
    list_admin_case_notes,
)
from app.services.lifecycle_service import (
    admin_adjudicate_grievance,
    admin_assign_grievance,
    get_admin_grievance_detail,
    list_admin_grievances,
)
from app.services.triage_service import (
    get_triage_llm_gateway,
    list_grievance_triage_recommendations,
    review_triage_recommendation,
    run_grievance_triage,
    to_triage_response,
)

router = APIRouter(prefix="/api/v1/admin/grievances", tags=["admin-grievances"])


@router.get("", response_model=AdminGrievanceListResponse)
def list_admin_grievances_endpoint(
    status_filter: GrievanceStatus | None = Query(default=None, alias="status"),
    department_id: str | None = Query(default=None, max_length=64),
    category_id: str | None = Query(default=None, max_length=64),
    policy_sensitive: bool | None = Query(default=None),
    unassigned_only: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> AdminGrievanceListResponse:
    """List operational grievances without complaint_text and with identity masking."""
    items, total = list_admin_grievances(
        db,
        status_filter=status_filter,
        department_id=department_id,
        category_id=category_id,
        policy_sensitive=policy_sensitive,
        unassigned_only=unassigned_only,
        limit=limit,
        offset=offset,
    )
    return AdminGrievanceListResponse(
        items=[build_admin_list_item(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{grievance_id}", response_model=AdminGrievanceDetailResponse)
def get_admin_grievance_detail_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> AdminGrievanceDetailResponse:
    """Retrieve operational detail DTO with fail-closed audit when protected."""
    return get_admin_grievance_detail(
        db,
        acting_admin=acting_admin,
        grievance_id=grievance_id,
    )


@router.post("/{grievance_id}/assign", response_model=AdminGrievanceDetailResponse)
def admin_assign_grievance_endpoint(
    payload: AdminAssignGrievanceRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> AdminGrievanceDetailResponse:
    """Assign or reassign an eligible department officer to a grievance."""
    grievance, assignments, history = admin_assign_grievance(
        db,
        acting_admin=acting_admin,
        grievance_id=grievance_id,
        payload=payload,
    )
    return build_admin_detail_response(
        grievance=grievance,
        assignments=assignments,
        history=history,
    )


@router.get("/{grievance_id}/notes", response_model=OfficerCaseNoteListResponse)
def list_admin_case_notes_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    _acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> OfficerCaseNoteListResponse:
    """Return full Officer <-> Admin coordination note thread for a grievance."""
    items = list_admin_case_notes(db, grievance_id=grievance_id)
    return OfficerCaseNoteListResponse(
        items=[OfficerCaseNoteResponse.model_validate(i) for i in items],
        total=len(items),
    )


@router.post(
    "/{grievance_id}/notes",
    response_model=OfficerCaseNoteResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_admin_case_note_endpoint(
    payload: AdminCaseMessageRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> OfficerCaseNoteResponse:
    """Send Admin instruction or reply to the assigned officer on a grievance."""
    note = create_admin_case_message(
        db,
        acting_admin=acting_admin,
        grievance_id=grievance_id,
        content=payload.content,
        note_type=payload.note_type,
    )
    return OfficerCaseNoteResponse.model_validate(note)


@router.post("/{grievance_id}/resolve", response_model=AdminGrievanceDetailResponse)
def admin_resolve_grievance_endpoint(
    payload: AdminResolveGrievanceRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> AdminGrievanceDetailResponse:
    """Allow Admin supervisor to directly resolve an active, escalated, or disputed grievance."""
    grievance, assignments, history = admin_resolve_grievance(
        db,
        acting_admin=acting_admin,
        grievance_id=grievance_id,
        resolution_summary=payload.resolution_summary,
        citizen_summary=payload.citizen_summary,
        internal_note=payload.internal_note,
    )
    return build_admin_detail_response(
        grievance=grievance,
        assignments=assignments,
        history=history,
    )


@router.post(
    "/{grievance_id}/triage",
    response_model=TriageRecommendationResponse,
    status_code=status.HTTP_201_CREATED,
)
def triage_grievance_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
    llm_gateway: LLMGateway = Depends(get_triage_llm_gateway),
) -> TriageRecommendationResponse:
    """Generate and persist an explainable, policy-guarded AI triage recommendation."""
    rec = run_grievance_triage(
        db,
        acting_admin=acting_admin,
        grievance_id=grievance_id,
        llm_gateway=llm_gateway,
    )
    return to_triage_response(rec)


@router.get(
    "/{grievance_id}/triage",
    response_model=TriageRecommendationListResponse,
)
def list_grievance_triage_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    _acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> TriageRecommendationListResponse:
    """List persisted triage recommendations for a grievance newest-first."""
    items = list_grievance_triage_recommendations(db, grievance_id=grievance_id)
    return TriageRecommendationListResponse(
        items=[to_triage_response(item) for item in items],
        total=len(items),
    )


@router.post(
    "/{grievance_id}/triage/{triage_id}/review",
    response_model=TriageRecommendationResponse,
)
def review_grievance_triage_endpoint(
    payload: TriageReviewRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    triage_id: str = Path(..., min_length=1, max_length=64),
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> TriageRecommendationResponse:
    """Human Admin accepts, modifies, or rejects a persisted triage recommendation."""
    rec = review_triage_recommendation(
        db,
        acting_admin=acting_admin,
        grievance_id=grievance_id,
        triage_id=triage_id,
        payload=payload,
    )
    return to_triage_response(rec)


@router.post("/{grievance_id}/adjudicate", response_model=AdminGrievanceDetailResponse)
def admin_adjudicate_grievance_endpoint(
    payload: AdminAdjudicateRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> AdminGrievanceDetailResponse:
    """Execute Admin REOPEN, CLOSE, or REJECT adjudication."""
    grievance, assignments, history = admin_adjudicate_grievance(
        db,
        acting_admin=acting_admin,
        grievance_id=grievance_id,
        payload=payload,
    )
    return build_admin_detail_response(
        grievance=grievance,
        assignments=assignments,
        history=history,
    )


@router.post(
    "/{grievance_id}/triage",
    response_model=TriageRecommendationResponse,
    status_code=status.HTTP_201_CREATED,
)
def triage_grievance_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
    llm_gateway: LLMGateway = Depends(get_triage_llm_gateway),
) -> TriageRecommendationResponse:
    """Generate and persist an explainable, policy-guarded AI triage recommendation."""
    rec = run_grievance_triage(
        db,
        acting_admin=acting_admin,
        grievance_id=grievance_id,
        llm_gateway=llm_gateway,
    )
    return to_triage_response(rec)


@router.get(
    "/{grievance_id}/triage",
    response_model=TriageRecommendationListResponse,
)
def list_grievance_triage_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    _acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> TriageRecommendationListResponse:
    """List persisted triage recommendations for a grievance newest-first."""
    items = list_grievance_triage_recommendations(db, grievance_id=grievance_id)
    return TriageRecommendationListResponse(
        items=[to_triage_response(item) for item in items],
        total=len(items),
    )


@router.post(
    "/{grievance_id}/triage/{triage_id}/review",
    response_model=TriageRecommendationResponse,
)
def review_grievance_triage_endpoint(
    payload: TriageReviewRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    triage_id: str = Path(..., min_length=1, max_length=64),
    acting_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> TriageRecommendationResponse:
    """Human Admin accepts, modifies, or rejects a persisted triage recommendation."""
    rec = review_triage_recommendation(
        db,
        acting_admin=acting_admin,
        grievance_id=grievance_id,
        triage_id=triage_id,
        payload=payload,
    )
    return to_triage_response(rec)

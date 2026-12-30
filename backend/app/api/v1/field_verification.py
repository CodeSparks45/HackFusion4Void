"""Extension 4 API: check an officer's repair evidence and let senior officers review doubtful cases."""

from fastapi import APIRouter, Depends, Path
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_roles
from app.models.field_verification import RepairVerification
from app.models.user import User, UserRole
from app.schemas.field_verification import (
    RepairReviewRequest,
    RepairVerificationListResponse,
    RepairVerificationRequest,
    RepairVerificationResponse,
)
from app.services.field_verification_service import (
    get_latest_verification,
    list_pending_reviews,
    resolution_hold_reason,
    review_verification,
    run_repair_verification,
)

router = APIRouter(prefix="/api/v1/officer", tags=["field-verification"])


def _to_response(db: Session, row: RepairVerification) -> RepairVerificationResponse:
    hold = resolution_hold_reason(db, grievance_id=row.grievance_id)
    latest = get_latest_verification(db, row.grievance_id)
    is_latest = latest is not None and latest.verification_id == row.verification_id
    return RepairVerificationResponse(
        verification_id=row.verification_id,
        grievance_id=row.grievance_id,
        before_evidence_id=row.before_evidence_id,
        after_evidence_id=row.after_evidence_id,
        status=row.status,
        summary=row.summary,
        change_summary=row.change_summary,
        checks=row.checks_json or [],
        ai_model=row.model_name,
        review_decision=row.review_decision,
        review_note=row.review_note,
        reviewed_at=row.reviewed_at,
        created_at=row.created_at,
        holds_resolution=bool(hold) and is_latest,
        hold_reason=hold if is_latest else None,
    )


@router.post(
    "/grievances/{grievance_id}/repair-verification",
    response_model=RepairVerificationResponse,
    status_code=201,
)
def run_repair_verification_endpoint(
    payload: RepairVerificationRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> RepairVerificationResponse:
    """Compare the AFTER photo with the complaint, BEFORE photo, location and time."""
    row = run_repair_verification(
        db,
        officer=current_officer,
        grievance_id=grievance_id,
        after_evidence_id=payload.after_evidence_id,
        before_evidence_id=payload.before_evidence_id,
    )
    return _to_response(db, row)


@router.get(
    "/grievances/{grievance_id}/repair-verification",
    response_model=RepairVerificationResponse | None,
)
def latest_repair_verification_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> RepairVerificationResponse | None:
    from app.services.officer_workspace_service import _require_officer_grievance_access

    _require_officer_grievance_access(db, officer=current_officer, grievance_id=grievance_id)
    row = get_latest_verification(db, grievance_id)
    return _to_response(db, row) if row else None


@router.get("/repair-reviews", response_model=RepairVerificationListResponse)
def pending_repair_reviews_endpoint(
    current_user: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> RepairVerificationListResponse:
    """Senior officers: doubtful repair evidence waiting for a human decision."""
    rows = list_pending_reviews(db, reviewer=current_user)
    return RepairVerificationListResponse(items=[_to_response(db, r) for r in rows])


@router.post(
    "/repair-verifications/{verification_id}/review",
    response_model=RepairVerificationResponse,
)
def review_repair_verification_endpoint(
    payload: RepairReviewRequest,
    verification_id: str = Path(..., min_length=1, max_length=36),
    current_user: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> RepairVerificationResponse:
    row = review_verification(
        db,
        reviewer=current_user,
        verification_id=verification_id,
        decision=payload.decision,
        note=payload.note,
    )
    return _to_response(db, row)

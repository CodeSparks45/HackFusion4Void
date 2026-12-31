"""Officer-only assigned grievance queue, detail, and lifecycle transition endpoints."""

from fastapi import APIRouter, Depends, File, Form, Path, Query, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_roles
from app.models.grievance import GrievanceStatus
from app.models.user import User, UserRole
from app.schemas.lifecycle import (
    OfficerGrievanceDetailResponse,
    OfficerGrievanceListItem,
    OfficerGrievanceListResponse,
    OfficerTransitionRequest,
    build_officer_detail_response,
)
from app.schemas.officer_workspace import (
    AcknowledgeGrievanceRequest,
    CreateOfficerCaseNoteRequest,
    GrievanceEvidenceListResponse,
    GrievanceEvidenceResponse,
    OfficerAcknowledgmentResponse,
    OfficerAiSummaryResponse,
    OfficerCaseNoteListResponse,
    OfficerCaseNoteResponse,
    OfficerDashboardMetricsResponse,
    OfficerHandoverReportResponse,
    OfficerPinListResponse,
    SeniorReviewRequest,
)
from app.services.field_verification_service import enforce_resolution_hold
from app.services.lifecycle_service import (
    get_officer_assigned_grievance_detail,
    list_officer_assigned_grievances,
    officer_transition_grievance,
)
from app.services.officer_workspace_service import (
    acknowledge_grievance,
    add_officer_pin,
    create_case_note,
    get_evidence_download_info,
    get_grievance_acknowledgment,
    get_officer_dashboard,
    get_officer_handover_report,
    list_case_notes,
    list_grievance_evidence,
    list_officer_pins,
    remove_officer_pin,
    summarize_grievance_for_officer,
    upload_grievance_evidence,
)

from app.schemas.lifecycle import OfficerTransitionAction

router = APIRouter(prefix="/api/v1/officer", tags=["officer-grievances"])


@router.get("/dashboard", response_model=OfficerDashboardMetricsResponse)
def officer_dashboard_endpoint(
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerDashboardMetricsResponse:
    """Return authoritative workload & SLA metrics scoped to the authenticated officer."""
    return get_officer_dashboard(db, officer=current_officer)


@router.get("/handover", response_model=OfficerHandoverReportResponse)
def officer_handover_endpoint(
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerHandoverReportResponse:
    """Return backend-authoritative shift handover report scoped to the authenticated officer."""
    return get_officer_handover_report(db, officer=current_officer)


@router.get("/pins", response_model=OfficerPinListResponse)
def list_officer_pins_endpoint(
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerPinListResponse:
    return OfficerPinListResponse(grievance_ids=list_officer_pins(db, officer=current_officer))


@router.post("/pins/{grievance_id}", response_model=OfficerPinListResponse)
def pin_grievance_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerPinListResponse:
    return OfficerPinListResponse(
        grievance_ids=add_officer_pin(db, officer=current_officer, grievance_id=grievance_id)
    )


@router.delete("/pins/{grievance_id}", response_model=OfficerPinListResponse)
def unpin_grievance_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerPinListResponse:
    return OfficerPinListResponse(
        grievance_ids=remove_officer_pin(db, officer=current_officer, grievance_id=grievance_id)
    )


@router.get("/grievances", response_model=OfficerGrievanceListResponse)
def list_officer_grievances_endpoint(
    status_filter: GrievanceStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerGrievanceListResponse:
    """List active grievances assigned to the authenticated officer (no complaint_text)."""
    items, total = list_officer_assigned_grievances(
        db,
        officer=current_officer,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )
    return OfficerGrievanceListResponse(
        items=[OfficerGrievanceListItem.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/grievances/{grievance_id}", response_model=OfficerGrievanceDetailResponse)
def get_officer_grievance_detail_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerGrievanceDetailResponse:
    """Retrieve one assigned grievance detail DTO with fail-closed audit when protected."""
    return get_officer_assigned_grievance_detail(
        db,
        officer=current_officer,
        grievance_id=grievance_id,
    )


@router.post("/grievances/{grievance_id}/transition", response_model=OfficerGrievanceDetailResponse)
def officer_transition_grievance_endpoint(
    payload: OfficerTransitionRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerGrievanceDetailResponse:
    """Transition an assigned grievance to IN_PROGRESS or RESOLVED."""
    if payload.target_status == OfficerTransitionAction.RESOLVED:
        enforce_resolution_hold(db, officer=current_officer, grievance_id=grievance_id)
    grievance, active_assignment, history = officer_transition_grievance(
        db,
        officer=current_officer,
        grievance_id=grievance_id,
        payload=payload,
    )
    return build_officer_detail_response(
        grievance=grievance,
        active_assignment=active_assignment,
        history=history,
    )


@router.get("/grievances/{grievance_id}/acknowledge", response_model=OfficerAcknowledgmentResponse | None)
def get_acknowledge_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerAcknowledgmentResponse | None:
    ack = get_grievance_acknowledgment(db, officer=current_officer, grievance_id=grievance_id)
    return OfficerAcknowledgmentResponse.model_validate(ack) if ack else None


@router.post(
    "/grievances/{grievance_id}/acknowledge",
    response_model=OfficerAcknowledgmentResponse,
    status_code=status.HTTP_201_CREATED,
)
def acknowledge_grievance_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    payload: AcknowledgeGrievanceRequest | None = None,
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerAcknowledgmentResponse:
    ack = acknowledge_grievance(
        db,
        officer=current_officer,
        grievance_id=grievance_id,
        payload=payload or AcknowledgeGrievanceRequest(),
    )
    return OfficerAcknowledgmentResponse.model_validate(ack)


@router.get("/grievances/{grievance_id}/notes", response_model=OfficerCaseNoteListResponse)
def list_case_notes_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerCaseNoteListResponse:
    items = list_case_notes(db, officer=current_officer, grievance_id=grievance_id)
    return OfficerCaseNoteListResponse(
        items=[OfficerCaseNoteResponse.model_validate(i) for i in items],
        total=len(items),
    )


@router.post(
    "/grievances/{grievance_id}/notes",
    response_model=OfficerCaseNoteResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_case_note_endpoint(
    payload: CreateOfficerCaseNoteRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerCaseNoteResponse:
    from app.services.notification_service import enrich_case_notes

    note = create_case_note(db, officer=current_officer, grievance_id=grievance_id, payload=payload)
    return OfficerCaseNoteResponse.model_validate(enrich_case_notes(db, [note])[0])


@router.post(
    "/grievances/{grievance_id}/request-senior-review",
    response_model=OfficerCaseNoteResponse,
    status_code=status.HTTP_201_CREATED,
)
def request_senior_review_endpoint(
    payload: SeniorReviewRequest,
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerCaseNoteResponse:
    """Explicitly request Admin / Senior Officer review on an assigned grievance."""
    from app.services.notification_service import request_officer_senior_review

    note = request_officer_senior_review(
        db,
        officer=current_officer,
        grievance_id=grievance_id,
        reason=payload.reason,
    )
    return OfficerCaseNoteResponse.model_validate(note)


@router.get("/grievances/{grievance_id}/evidence", response_model=GrievanceEvidenceListResponse)
def list_evidence_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> GrievanceEvidenceListResponse:
    items = list_grievance_evidence(db, officer=current_officer, grievance_id=grievance_id)
    return GrievanceEvidenceListResponse(
        items=[GrievanceEvidenceResponse.model_validate(i) for i in items],
        total=len(items),
    )


@router.post(
    "/grievances/{grievance_id}/evidence",
    response_model=GrievanceEvidenceResponse,
    status_code=status.HTTP_201_CREATED,
)
def upload_evidence_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    file: UploadFile = File(...),
    description: str | None = Form(default=None),
    evidence_stage: str | None = Form(default=None),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> GrievanceEvidenceResponse:
    rec = upload_grievance_evidence(
        db,
        officer=current_officer,
        grievance_id=grievance_id,
        file=file,
        description=description,
        evidence_stage=evidence_stage,
    )
    return GrievanceEvidenceResponse.model_validate(rec)


@router.get("/grievances/{grievance_id}/evidence/{evidence_id}/download")
def download_evidence_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    evidence_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
):
    target, record = get_evidence_download_info(
        db,
        officer=current_officer,
        grievance_id=grievance_id,
        evidence_id=evidence_id,
    )
    return FileResponse(
        path=target,
        media_type=record.content_type,
        filename=record.original_filename,
    )


@router.post("/grievances/{grievance_id}/ai-summary", response_model=OfficerAiSummaryResponse)
def officer_ai_summary_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_officer: User = Depends(require_roles(UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> OfficerAiSummaryResponse:
    return summarize_grievance_for_officer(db, officer=current_officer, grievance_id=grievance_id)

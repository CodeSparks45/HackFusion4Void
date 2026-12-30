"""API router for Extension 06: Recurring Hotspots, Root Causes & Preventive Inspections."""

from datetime import date

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_roles
from app.models.user import User, UserRole
from app.schemas.hotspot import (
    GenerateProposalsRequest,
    GenerateProposalsResponse,
    HotspotAnalysisResponse,
    HotspotClusterItem,
    HotspotCompareResponse,
    HotspotEvidenceResponse,
    HotspotTimelineResponse,
    InspectionOutcomeResponse,
    InspectionProposalResponse,
    PatternType,
    ProposalStatus,
    RecordInspectionOutcomeRequest,
    ReviewProposalRequest,
)
from app.services.hotspot_service import (
    generate_inspection_proposals,
    get_hotspot_demo_comparison,
    get_hotspot_detail,
    get_hotspot_evidence,
    get_hotspot_timeline,
    get_hotspots_analysis,
    list_inspection_proposals,
    record_inspection_outcome,
    review_inspection_proposal,
)

router = APIRouter(prefix="/api/v1/hotspots", tags=["recurring-hotspots"])


@router.get("/analysis", response_model=HotspotAnalysisResponse)
def hotspot_analysis_endpoint(
    taluka: str | None = Query(default=None, max_length=128),
    department_id: str | None = Query(default=None, max_length=32),
    pattern_type: PatternType | None = Query(default=None),
    include_synthetic: bool = Query(default=True),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    viewer: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> HotspotAnalysisResponse:
    return get_hotspots_analysis(
        db,
        viewer=viewer,
        taluka=taluka,
        department_id=department_id,
        pattern_type=pattern_type,
        include_synthetic=include_synthetic,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
    )


@router.get("/compare", response_model=HotspotCompareResponse)
def hotspot_compare_endpoint(
    viewer: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> HotspotCompareResponse:
    return get_hotspot_demo_comparison(db, viewer=viewer)


@router.get("/proposals", response_model=list[InspectionProposalResponse])
def list_hotspot_proposals_endpoint(
    status_filter: ProposalStatus | None = Query(default=None, alias="status"),
    viewer: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> list[InspectionProposalResponse]:
    return list_inspection_proposals(db, viewer=viewer, status_filter=status_filter)


@router.post("/proposals/generate", response_model=GenerateProposalsResponse)
def generate_hotspot_proposals_endpoint(
    payload: GenerateProposalsRequest,
    viewer: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> GenerateProposalsResponse:
    created, existing, proposals = generate_inspection_proposals(
        db,
        viewer=viewer,
        hotspot_id=payload.hotspot_id,
        include_synthetic=payload.include_synthetic_history,
        max_proposals=payload.max_proposals,
    )
    return GenerateProposalsResponse(
        created_count=created,
        existing_count=existing,
        proposals=proposals,
    )


@router.post("/proposals/{proposal_id}/review", response_model=InspectionProposalResponse)
def review_hotspot_proposal_endpoint(
    payload: ReviewProposalRequest,
    proposal_id: str = Path(..., min_length=1, max_length=64),
    viewer: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> InspectionProposalResponse:
    return review_inspection_proposal(
        db,
        viewer=viewer,
        proposal_id=proposal_id,
        decision=payload.decision,
        expected_version=payload.expected_version,
        review_comment=payload.review_comment,
        revised_scope=payload.revised_scope,
    )


@router.post(
    "/inspections/{proposal_id}/outcome",
    response_model=InspectionOutcomeResponse,
    status_code=status.HTTP_201_CREATED,
)
def record_inspection_outcome_endpoint(
    payload: RecordInspectionOutcomeRequest,
    proposal_id: str = Path(..., min_length=1, max_length=64),
    viewer: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> InspectionOutcomeResponse:
    return record_inspection_outcome(
        db,
        viewer=viewer,
        proposal_id=proposal_id,
        findings=payload.findings,
        asset_id=payload.asset_id,
        repair_verified=payload.repair_verified,
        repair_recommendations=payload.repair_recommendations,
        completion_status=payload.completion_status,
    )


@router.get("/{hotspot_id}", response_model=HotspotClusterItem)
def get_hotspot_detail_endpoint(
    hotspot_id: str = Path(..., min_length=1, max_length=128),
    include_synthetic: bool = Query(default=True),
    viewer: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> HotspotClusterItem:
    return get_hotspot_detail(db, viewer=viewer, hotspot_id=hotspot_id, include_synthetic=include_synthetic)


@router.get("/{hotspot_id}/timeline", response_model=HotspotTimelineResponse)
def get_hotspot_timeline_endpoint(
    hotspot_id: str = Path(..., min_length=1, max_length=128),
    include_synthetic: bool = Query(default=True),
    viewer: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> HotspotTimelineResponse:
    return get_hotspot_timeline(db, viewer=viewer, hotspot_id=hotspot_id, include_synthetic=include_synthetic)


@router.get("/{hotspot_id}/evidence", response_model=HotspotEvidenceResponse)
def get_hotspot_evidence_endpoint(
    hotspot_id: str = Path(..., min_length=1, max_length=128),
    include_synthetic: bool = Query(default=True),
    viewer: User = Depends(require_roles(UserRole.OFFICER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> HotspotEvidenceResponse:
    return get_hotspot_evidence(db, viewer=viewer, hotspot_id=hotspot_id, include_synthetic=include_synthetic)

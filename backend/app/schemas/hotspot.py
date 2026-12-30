"""Pydantic schemas for Extension 06: Recurring Hotspots & Possible Root Causes."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

PatternType = Literal[
    "RECURRING_HOTSPOT",
    "CROSS_CATEGORY_HOTSPOT",
    "SINGLE_INCIDENT_BURST",
    "ONGOING_UNRESOLVED",
    "UNCERTAIN_GROUPING",
]
ConfidenceBand = Literal["LOW", "MEDIUM", "HIGH"]
TrendDirection = Literal["INCREASING", "STABLE", "DECREASING", "INSUFFICIENT_DATA"]
DataSourceKind = Literal["LIVE", "SYNTHETIC_DEMO"]
ProposalStatus = Literal["PROPOSED", "APPROVED", "REJECTED", "MODIFIED"]
ReviewDecision = Literal["APPROVE", "REJECT", "MODIFY"]
OutcomeStatus = Literal["SCHEDULED", "IN_PROGRESS", "COMPLETED", "NO_FAULT_FOUND"]


class HotspotEvidenceCase(BaseModel):
    case_id: str
    source: DataSourceKind
    source_label: str
    taluka: str
    locality: str
    category_id: str
    category: str
    department_id: str
    department_name: str
    submission_date: str
    resolution_date: str | None = None
    status: str
    resolution_verification: Literal["REPAIR_VERIFIED", "ADMINISTRATIVELY_RESOLVED", "UNRESOLVED"]
    priority: str
    episode_number: int
    grouping_reason: str
    gap_days_after_prior_resolution: int | None = None
    has_gps: bool = False
    location_granularity: Literal["GPS_POINT", "LOCALITY_ONLY"]
    asset_id: str | None = None
    asset_evidence: Literal["IDENTIFIED", "UNAVAILABLE"]
    redacted: bool = False
    summary_snippet: str | None = None


class HotspotTimelineEntry(BaseModel):
    episode_number: int
    episode_start_date: str
    episode_end_date: str
    report_count: int
    grouping_confidence: Literal["CONFIRMED_DUPLICATE_GROUP", "HIGH", "UNCERTAIN", "SINGLE"]
    category_id: str
    category: str
    department_id: str
    department_name: str
    latest_resolution_date: str | None = None
    repair_verified: bool = False
    gap_days_from_previous_episode: int | None = None
    gap_days_after_previous_resolution: int | None = None
    sources: list[DataSourceKind]
    case_ids: list[str]
    note: str


class HotspotHypothesis(BaseModel):
    rule_id: str
    possible_root_cause: str
    supporting_evidence: list[str]
    alternative_explanations: list[str]
    missing_information: list[str]
    recommended_inspection_scope: str


class HotspotSeverityBreakdown(BaseModel):
    distinct_episodes_points: float
    repair_cycles_points: float
    cross_category_points: float
    recurrence_interval_points: float
    criticality_points: float
    note: str


class HotspotClusterItem(BaseModel):
    hotspot_id: str
    taluka: str
    locality: str
    domain_key: str = "GENERAL"
    domain_label: str = "General"
    pattern_type: PatternType
    pattern_label: str
    why_classified: str
    is_recurring: bool
    total_reports: int
    distinct_episodes: int
    uncertain_pairs_count: int
    post_repair_recurrences: int
    verified_repairs_count: int
    admin_resolved_unverified_count: int
    departments: list[str]
    department_names: list[str]
    categories: list[str]
    data_sources: list[DataSourceKind]
    has_synthetic_demo_data: bool
    severity_score: float
    severity_breakdown: HotspotSeverityBreakdown
    confidence_band: ConfidenceBand
    trend: TrendDirection
    first_seen_date: str
    last_seen_date: str
    asset_evidence_status: Literal["PARTIAL", "IDENTIFIED", "UNAVAILABLE"]
    location_uncertainty_present: bool
    hypothesis: HotspotHypothesis
    uncertainty_notes: list[str]
    advisory_disclaimer: str
    timeline: list[HotspotTimelineEntry]
    cited_cases: list[HotspotEvidenceCase]


class HotspotAnalysisResponse(BaseModel):
    total: int
    limit: int
    offset: int
    summary: dict[str, int]
    synthetic_notice: str
    items: list[HotspotClusterItem]


class HotspotCompareResponse(BaseModel):
    single_incident_example: HotspotClusterItem
    recurring_hotspot_example: HotspotClusterItem
    comparison_explanation: list[str]
    is_synthetic_demo_comparison: bool


class HotspotTimelineResponse(BaseModel):
    hotspot_id: str
    taluka: str
    locality: str
    pattern_type: PatternType
    trend: TrendDirection
    timeline: list[HotspotTimelineEntry]


class HotspotEvidenceResponse(BaseModel):
    hotspot_id: str
    taluka: str
    locality: str
    has_synthetic_demo_data: bool
    asset_evidence_status: Literal["PARTIAL", "IDENTIFIED", "UNAVAILABLE"]
    uncertainty_notes: list[str]
    evidence: list[HotspotEvidenceCase]


class InspectionOutcomeResponse(BaseModel):
    outcome_id: str
    proposal_id: str
    findings: str
    asset_id: str | None = None
    repair_verified: bool
    repair_recommendations: str | None = None
    completion_status: OutcomeStatus
    recorded_by_user_id: str
    recorded_at: datetime


class InspectionProposalResponse(BaseModel):
    proposal_id: str
    hotspot_id: str
    taluka: str
    locality: str
    pattern_type: str
    severity_score: float
    confidence_band: ConfidenceBand
    hypothesis: str
    alternative_causes: list[str]
    recommended_action: str
    target_departments: list[str]
    evidence_snapshot: dict
    uncertainty_notes: list[str]
    missing_information: list[str]
    status: ProposalStatus
    version: int
    proposed_by_actor: str
    revised_scope: dict | None = None
    reviewed_by_user_id: str | None = None
    review_comment: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime
    outcomes: list[InspectionOutcomeResponse] = Field(default_factory=list)


class GenerateProposalsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hotspot_id: str | None = Field(default=None, max_length=128)
    include_synthetic_history: bool = True
    max_proposals: int = Field(default=10, ge=1, le=50)


class GenerateProposalsResponse(BaseModel):
    created_count: int
    existing_count: int
    proposals: list[InspectionProposalResponse]


class ReviewProposalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: ReviewDecision
    expected_version: int = Field(ge=1)
    review_comment: str = Field(min_length=3, max_length=1000)
    revised_scope: dict | None = None

    @field_validator("review_comment")
    @classmethod
    def _clean_comment(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("review_comment must be at least 3 characters.")
        return cleaned


class RecordInspectionOutcomeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    findings: str = Field(min_length=5, max_length=2000)
    asset_id: str | None = Field(default=None, max_length=128)
    repair_verified: bool = False
    repair_recommendations: str | None = Field(default=None, max_length=1000)
    completion_status: OutcomeStatus = "COMPLETED"

    @field_validator("findings")
    @classmethod
    def _clean_findings(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 5:
            raise ValueError("findings must be at least 5 characters.")
        return cleaned

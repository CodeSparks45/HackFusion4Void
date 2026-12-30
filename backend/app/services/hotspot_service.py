"""Extension 06: Deterministic Recurring Hotspots, Root-Cause Hypotheses & Inspection Governance.

Hard guarantees:
1. Separates single-incident bursts from recurring post-repair episodes without blind time merging.
2. Reuses confirmed DuplicateGroup links, keyword overlap, GPS distance, and asset IDs when available.
3. Labels synthetic/mock history records (`SYNTHETIC_DEMO`) separately from live grievances (`LIVE`).
4. Distinguishes administrative closure from physically verified repair (lowers confidence if unverified).
5. Uses deterministic rule-based scoring and root-cause hypotheses — zero LLM-invented case IDs.
6. Protects sensitive/identity-hiding cases from unauthorized officers.
7. Freezes evidence snapshots on proposals and enforces optimistic locking on concurrent reviews.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import math
import re
from typing import Any, Literal
import unicodedata
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.duplicate_detection import extract_keywords
from app.db.session import sqlite_write_ctx
from app.db.types import utc_now
from app.models.audit_log import AuditActorType, AuditOutcome, AuditResourceType
from app.models.department import DepartmentDirectory
from app.models.duplicate import DuplicateGroup, DuplicateGroupMember
from app.models.grievance import Grievance
from app.models.grievance_history import MockGrievanceHistory
from app.models.hotspot import PreventiveInspectionOutcome, PreventiveInspectionProposal
from app.models.user import User, UserRole
from app.schemas.audit import AuditMetadataBase, register_audit_event_schema
from app.schemas.hotspot import (
    DataSourceKind,
    HotspotAnalysisResponse,
    HotspotClusterItem,
    HotspotCompareResponse,
    HotspotEvidenceCase,
    HotspotEvidenceResponse,
    HotspotHypothesis,
    HotspotSeverityBreakdown,
    HotspotTimelineEntry,
    HotspotTimelineResponse,
    InspectionOutcomeResponse,
    InspectionProposalResponse,
    OutcomeStatus,
    PatternType,
    ReviewDecision,
)
from app.services.audit_service import add_success_audit

_BURST_MAX_DAYS = 14
_UNCERTAIN_MAX_DAYS = 30
_MIN_RECURRENCE_GAP_DAYS = 30
_GPS_SAME_INCIDENT_METERS = 250.0
_KEYWORD_SAME_INCIDENT_THRESHOLD = 0.40
_KEYWORD_UNCERTAIN_THRESHOLD = 0.15

_ADVISORY_DISCLAIMER = (
    "Advisory hypothesis only — physical inspection and verified repair records are required "
    "to establish any root cause. No legal liability or fault is determined by this analysis."
)
_SYNTHETIC_NOTICE = (
    "Records tagged SYNTHETIC_DEMO come from mock_grievance_history (demonstration data, not "
    "verified government records). Live citizen complaints are tagged LIVE."
)

_WATER_CATEGORIES = frozenset({"C003", "C004", "C005"})
_ROAD_CATEGORIES = frozenset({"C001", "C002", "C006"})
_DRAINAGE_SANITATION_CATEGORIES = frozenset({"C007", "C008", "C009"})
_ELECTRIC_CATEGORIES = frozenset({"C010", "C011", "C012"})
_HEALTH_CATEGORIES = frozenset({"C013", "C014"})

_HOTSPOT_PROPOSAL_CREATED = "HOTSPOT_PROPOSAL_CREATED"
_HOTSPOT_PROPOSAL_REVIEWED = "HOTSPOT_PROPOSAL_REVIEWED"
_HOTSPOT_OUTCOME_RECORDED = "HOTSPOT_INSPECTION_OUTCOME_RECORDED"
_SCHEMAS_REGISTERED = False


class _HotspotAuditMetadata(AuditMetadataBase):
    proposal_id: str | None = None
    hotspot_id: str | None = None
    decision: Literal["APPROVE", "REJECT", "MODIFY"] | None = None
    outcome_status: Literal["SCHEDULED", "IN_PROGRESS", "COMPLETED", "NO_FAULT_FOUND"] | None = None
    repair_verified: bool | None = None
    severity_band: Literal["LOW", "MEDIUM", "HIGH"] | None = None
    new_version: int | None = None


def _ensure_hotspot_audit_schemas() -> None:
    global _SCHEMAS_REGISTERED
    if _SCHEMAS_REGISTERED:
        return
    register_audit_event_schema(
        _HOTSPOT_PROPOSAL_CREATED,
        _HotspotAuditMetadata,
        summary_builder=lambda m, _o: (
            f"Preventive inspection proposal created for hotspot {m.hotspot_id or 'unknown'}."
        ),
    )
    register_audit_event_schema(
        _HOTSPOT_PROPOSAL_REVIEWED,
        _HotspotAuditMetadata,
        summary_builder=lambda m, _o: (
            f"Preventive inspection proposal reviewed (decision={m.decision or 'unknown'}, v={m.new_version or 1})."
        ),
    )
    register_audit_event_schema(
        _HOTSPOT_OUTCOME_RECORDED,
        _HotspotAuditMetadata,
        summary_builder=lambda m, _o: (
            f"Inspection outcome recorded (status={m.outcome_status or 'unknown'}, "
            f"repair_verified={bool(m.repair_verified)})."
        ),
    )
    _SCHEMAS_REGISTERED = True


@dataclass(frozen=True)
class _CaseRecord:
    case_id: str
    source: DataSourceKind
    taluka: str
    locality: str
    category_id: str
    category: str
    department_id: str
    department_name: str
    submission_date: date
    resolution_date: date | None
    status: str
    priority: str
    sensitive: bool
    identity_hiding: bool
    title: str
    text: str
    keywords: frozenset[str]
    latitude: float | None
    longitude: float | None
    asset_id: str | None
    duplicate_group_id: str | None
    repair_verified: bool


def _norm_key(value: str | None) -> str:
    if not value:
        return "unspecified"
    cleaned = re.sub(r"\s+", " ", unicodedata.normalize("NFC", value)).strip().lower()
    return cleaned or "unspecified"


def _infrastructure_domain(category_id: str) -> tuple[str, str]:
    """Group ONLY genuinely related infrastructure categories together (never unrelated depts)."""
    if category_id in _WATER_CATEGORIES or category_id in _ROAD_CATEGORIES:
        return "WATER_ROADS", "Water & Roads"
    if category_id in _DRAINAGE_SANITATION_CATEGORIES or category_id in _HEALTH_CATEGORIES:
        return "DRAINAGE_HEALTH", "Drainage & Health"
    if category_id in _ELECTRIC_CATEGORIES:
        return "ELECTRICAL", "Electricity & Lighting"
    return f"CAT_{category_id}", category_id


def _make_hotspot_id(taluka: str, locality: str, domain_key: str = "GENERAL") -> str:
    raw = f"{_norm_key(taluka)}|{_norm_key(locality)}|{domain_key.lower()}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10]
    slug = re.sub(r"[^a-z0-9]+", "-", _norm_key(f"{taluka}-{locality}-{domain_key}")).strip("-")[:36]
    return f"hs-{slug}-{digest}"


def _parse_date(val: Any) -> date | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def _haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def _can_see_sensitive(user: User) -> bool:
    if user.role == UserRole.ADMIN.value:
        return True
    return bool(user.can_handle_sensitive)


def _is_same_locality_group_candidate(cat_a: str, cat_b: str) -> bool:
    """Only group cases in the exact same category (cross-category links happen at root-cause stage)."""
    return cat_a == cat_b


def _classify_pair(a: _CaseRecord, b: _CaseRecord) -> tuple[Literal["SAME_INCIDENT", "UNCERTAIN", "SEPARATE"], str]:
    """Smarter incident separation: NEVER blindly merge cases solely by time window."""
    if a.duplicate_group_id and a.duplicate_group_id == b.duplicate_group_id:
        return "SAME_INCIDENT", f"Confirmed DuplicateGroup link ({a.duplicate_group_id[:8]})."

    # Different explicitly identified physical assets are NEVER the same incident!
    if a.asset_id and b.asset_id and _norm_key(a.asset_id) != _norm_key(b.asset_id):
        return "SEPARATE", f"Distinct physical assets ({a.asset_id} vs {b.asset_id})."

    if not _is_same_locality_group_candidate(a.category_id, b.category_id):
        return "SEPARATE", f"Different categories ({a.category_id} vs {b.category_id})."

    older, newer = (a, b) if a.submission_date <= b.submission_date else (b, a)
    days_apart = abs((newer.submission_date - older.submission_date).days)

    # Report filed AFTER an earlier case was resolved is a NEW post-repair incident, not a duplicate!
    if older.resolution_date is not None and newer.submission_date > older.resolution_date:
        gap = (newer.submission_date - older.resolution_date).days
        return (
            "SEPARATE",
            f"Submitted {gap}d after prior administrative resolution ({older.resolution_date.isoformat()}).",
        )

    # If both have GPS coordinates, far-apart coordinates are ALWAYS separate physical incidents.
    if (
        a.latitude is not None
        and a.longitude is not None
        and b.latitude is not None
        and b.longitude is not None
    ):
        dist_m = _haversine_meters(a.latitude, a.longitude, b.latitude, b.longitude)
        if dist_m > _GPS_SAME_INCIDENT_METERS:
            return "SEPARATE", f"GPS points are {int(dist_m)}m apart (> {int(_GPS_SAME_INCIDENT_METERS)}m)."

    kw_sim = _jaccard(a.keywords, b.keywords)
    if days_apart <= _BURST_MAX_DAYS:
        if kw_sim >= _KEYWORD_SAME_INCIDENT_THRESHOLD:
            return (
                "SAME_INCIDENT",
                f"Same category, {days_apart}d apart, strong description overlap ({kw_sim:.2f}).",
            )
        if kw_sim >= _KEYWORD_UNCERTAIN_THRESHOLD:
            return (
                "UNCERTAIN",
                f"Same category within {days_apart}d but moderate/low description overlap ({kw_sim:.2f}); left separate for review.",
            )
        return (
            "SEPARATE",
            f"Only {days_apart}d apart, but distinct description context (overlap={kw_sim:.2f}); not merged blindly.",
        )

    if days_apart <= _UNCERTAIN_MAX_DAYS and kw_sim >= _KEYWORD_SAME_INCIDENT_THRESHOLD:
        return (
            "UNCERTAIN",
            f"Similar context {days_apart}d apart (14–30d grey zone); flagged for officer review instead of auto-merging.",
        )

    return "SEPARATE", f"Separated by {days_apart} days."


def _build_episodes(records: list[_CaseRecord]) -> tuple[list[list[_CaseRecord]], list[str], int]:
    """Partition records into incident episodes using union-find strictly on SAME_INCIDENT edges."""
    ordered = sorted(records, key=lambda r: (r.submission_date, r.case_id))
    n = len(ordered)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[rx] = ry

    reasons: dict[str, str] = {}
    uncertain_pairs = 0
    for i in range(n):
        for j in range(i + 1, n):
            verdict, reason = _classify_pair(ordered[i], ordered[j])
            if verdict == "SAME_INCIDENT":
                union(i, j)
                reasons[ordered[j].case_id] = reason
            elif verdict == "UNCERTAIN":
                uncertain_pairs += 1
                reasons.setdefault(ordered[j].case_id, reason)
            else:
                reasons.setdefault(ordered[j].case_id, reason)

    groups: dict[int, list[_CaseRecord]] = {}
    for idx, rec in enumerate(ordered):
        groups.setdefault(find(idx), []).append(rec)

    episodes = sorted(groups.values(), key=lambda ep: (ep[0].submission_date, ep[0].case_id))
    case_reasons = [reasons.get(r.case_id, "Initial incident in locality timeline.") for r in ordered]
    return episodes, case_reasons, uncertain_pairs


def _compute_trend(episodes: list[list[_CaseRecord]]) -> Literal["INCREASING", "STABLE", "DECREASING", "INSUFFICIENT_DATA"]:
    if len(episodes) < 3:
        return "INSUFFICIENT_DATA"
    start = episodes[0][0].submission_date
    end = episodes[-1][-1].submission_date
    span = (end - start).days
    if span < 60:
        return "INSUFFICIENT_DATA"
    mid = start.toordinal() + span // 2
    first_half = sum(1 for ep in episodes if ep[0].submission_date.toordinal() < mid)
    second_half = len(episodes) - first_half
    if second_half > first_half:
        return "INCREASING"
    if second_half < first_half:
        return "DECREASING"
    return "STABLE"


def _build_hypothesis(
    *,
    taluka: str,
    locality: str,
    categories: set[str],
    episodes: list[list[_CaseRecord]],
    verified_repairs: int,
    admin_unverified: int,
    asset_status: str,
    location_uncertainty: bool,
    has_synthetic: bool,
) -> HotspotHypothesis:
    has_water = bool(categories & _WATER_CATEGORIES)
    has_road = bool(categories & _ROAD_CATEGORIES)
    has_drain = bool(categories & _DRAINAGE_SANITATION_CATEGORIES)
    has_health = bool(categories & _HEALTH_CATEGORIES)
    has_elec = bool(categories & _ELECTRIC_CATEGORIES)

    ep_count = len(episodes)
    missing: list[str] = []
    if asset_status == "UNAVAILABLE":
        missing.append("Physical infrastructure asset IDs (e.g., pipeline/transformer/road-segment IDs) are unavailable.")
    if location_uncertainty:
        missing.append("Exact GPS coordinates are missing for one or more cited records (locality-level matching only).")
    if admin_unverified > 0 and verified_repairs == 0:
        missing.append("No physically verified repair completion records exist; prior closures are administrative only.")
    if has_synthetic:
        missing.append("Includes synthetic demonstration history (mock_grievance_history), not verified field logs.")

    if has_water and has_road and ep_count >= 2:
        return HotspotHypothesis(
            rule_id="RULE_WATER_ROAD_SUBSURFACE",
            possible_root_cause=(
                "Possible damaged underground water pipeline or sub-base erosion affecting both "
                "water supply and road surface stability."
            ),
            supporting_evidence=[
                f"{ep_count} distinct incident episodes across related Water Supply and Roads categories in {taluka} · {locality}.",
                f"{admin_unverified} prior administrative resolution(s) and {verified_repairs} verified repair(s) precede later reports.",
            ],
            alternative_explanations=[
                "Monsoon rainfall or drainage overflow may independently damage roads during the same period.",
                "Heavy vehicle traffic or unrelated construction cuts could explain road damage separately from water leaks.",
                "Cases within the same locality may involve different pipelines or street segments.",
            ],
            missing_information=missing + ["Underground pipe pressure test / GIS utility map correlation."],
            recommended_inspection_scope=(
                f"Joint Water Supply (D002) and Public Works (D001) field inspection in {taluka} · {locality} "
                "to verify whether leaks and road depressions share an underground asset."
            ),
        )

    if has_drain and has_health and ep_count >= 2:
        return HotspotHypothesis(
            rule_id="RULE_DRAINAGE_HEALTH_RISK",
            possible_root_cause=(
                "Possible persistent drainage blockage or sanitation lapse contributing to recurring public health concerns."
            ),
            supporting_evidence=[
                f"{ep_count} distinct episodes span Sanitation/Drainage and Public Health categories in {taluka} · {locality}.",
            ],
            alternative_explanations=[
                "Seasonal vector-borne illnesses can spike independently of local drainage conditions.",
                "Separate households/streets in the same locality may be experiencing unrelated issues.",
            ],
            missing_information=missing + ["Drainage desilting logs and municipal water-quality sample results."],
            recommended_inspection_scope=(
                f"Joint Sanitation (D003) and Public Health (D004) preventive audit across {taluka} · {locality}."
            ),
        )

    if has_elec and ep_count >= 2:
        return HotspotHypothesis(
            rule_id="RULE_ELECTRICAL_FEEDER_WEAR",
            possible_root_cause="Possible recurring feeder/transformer fault or aging overhead wiring in this locality.",
            supporting_evidence=[
                f"{ep_count} distinct electricity-related episodes recorded in {taluka} · {locality}.",
            ],
            alternative_explanations=[
                "Storm/wind events or peak seasonal load may cause isolated outages unrelated to permanent asset failure.",
                "Complaints may belong to different transformers or street lighting circuits.",
            ],
            missing_information=missing + ["Transformer/feeder outage logs and load-balancing report."],
            recommended_inspection_scope=(
                f"Preventive feeder and safety inspection by Electricity Distribution (D005) in {taluka} · {locality}."
            ),
        )

    return HotspotHypothesis(
        rule_id="RULE_REPEAT_LOCALITY_ISSUE",
        possible_root_cause=(
            "Possible recurring localized infrastructure wear, incomplete temporary repair, or chronic service bottleneck."
        ),
        supporting_evidence=[
            f"{ep_count} distinct incident episodes observed in {taluka} · {locality}.",
            f"{admin_unverified} administrative closure(s) without verified physical repair evidence.",
        ],
        alternative_explanations=[
            "Independent failures across different assets within the broad locality.",
            "External factors (weather, construction, or seasonal demand spikes).",
        ],
        missing_information=missing + ["On-site engineer verification notes."],
        recommended_inspection_scope=(
            f"Preventive field inspection in {taluka} · {locality} to verify prior repair quality and asset condition."
        ),
    )


def _compute_severity_score(
    *,
    episodes: list[list[_CaseRecord]],
    post_repair_recurrences: int,
    unique_categories: set[str],
    records: list[_CaseRecord],
) -> tuple[float, HotspotSeverityBreakdown]:
    """Transparent deterministic 0–100 prioritization score (NOT a failure probability)."""
    ep_pts = min(30.0, len(episodes) * 7.5)
    repair_pts = min(20.0, post_repair_recurrences * 10.0)
    cross_pts = min(20.0, max(0, len(unique_categories) - 1) * 10.0)

    interval_pts = 0.0
    if len(episodes) >= 2:
        gaps = [
            max(0, (episodes[i][0].submission_date - episodes[i - 1][0].submission_date).days)
            for i in range(1, len(episodes))
        ]
        avg_gap = sum(gaps) / len(gaps)
        if avg_gap <= 60:
            interval_pts = 15.0
        elif avg_gap <= 120:
            interval_pts = 10.0
        elif avg_gap <= 240:
            interval_pts = 5.0

    high_crit = sum(1 for r in records if r.priority in ("HIGH", "CRITICAL"))
    has_safety = any(r.sensitive or r.category_id in _ELECTRIC_CATEGORIES for r in records)
    crit_pts = min(15.0, high_crit * 3.0 + (5.0 if has_safety else 0.0))

    total = round(min(100.0, ep_pts + repair_pts + cross_pts + interval_pts + crit_pts), 1)
    breakdown = HotspotSeverityBreakdown(
        distinct_episodes_points=round(ep_pts, 1),
        repair_cycles_points=round(repair_pts, 1),
        cross_category_points=round(cross_pts, 1),
        recurrence_interval_points=round(interval_pts, 1),
        criticality_points=round(crit_pts, 1),
        note="Transparent rule-based prioritization score (0–100). Not a statistically validated probability of failure.",
    )
    return total, breakdown


def _load_all_records(
    db: Session,
    *,
    include_synthetic: bool = True,
    date_from: date | None = None,
    date_to: date | None = None,
) -> tuple[list[_CaseRecord], dict[str, str]]:
    depts = {d.department_id: d.department_name for d in db.scalars(select(DepartmentDirectory)).all()}

    dup_membership: dict[str, str] = {}
    for m in db.scalars(select(DuplicateGroupMember)).all():
        dup_membership[m.grievance_id] = m.group_id

    # Map verified asset IDs / repair verification from recorded inspection outcomes back onto cited cases.
    verified_case_assets: dict[str, tuple[str | None, bool]] = {}
    outcomes = list(db.scalars(select(PreventiveInspectionOutcome)).all())
    if outcomes:
        proposals_by_id = {
            p.proposal_id: p
            for p in db.scalars(
                select(PreventiveInspectionProposal).where(
                    PreventiveInspectionProposal.proposal_id.in_([o.proposal_id for o in outcomes])
                )
            ).all()
        }
        for out in outcomes:
            prop = proposals_by_id.get(out.proposal_id)
            if not prop:
                continue
            cited = (prop.evidence_snapshot_json or {}).get("cited_case_ids", [])
            for cid in cited:
                prev = verified_case_assets.get(cid, (None, False))
                verified_case_assets[cid] = (out.asset_id or prev[0], prev[1] or bool(out.repair_verified))

    records: list[_CaseRecord] = []

    for g in db.scalars(select(Grievance)).all():
        sub_dt = _parse_date(g.created_at) or date.today()
        if date_from and sub_dt < date_from:
            continue
        if date_to and sub_dt > date_to:
            continue
        res_dt = _parse_date(g.resolved_at) or _parse_date(g.closed_at)
        asset_id, outcome_verified = verified_case_assets.get(g.grievance_id, (None, False))
        records.append(
            _CaseRecord(
                case_id=g.grievance_id,
                source="LIVE",
                taluka=(g.broad_location_taluka or "Unspecified Taluka").strip(),
                locality=(g.broad_location_locality or "General Area").strip(),
                category_id=g.category_id,
                category=g.policy_category or g.category_id,
                department_id=g.department_id,
                department_name=depts.get(g.department_id, g.policy_department_name or g.department_id),
                submission_date=sub_dt,
                resolution_date=res_dt,
                status=g.status,
                priority=g.priority,
                sensitive=bool(g.policy_sensitive),
                identity_hiding=bool(g.policy_identity_hiding),
                title=g.title,
                text=g.complaint_text,
                keywords=extract_keywords(g.title, g.complaint_text),
                latitude=g.latitude,
                longitude=g.longitude,
                asset_id=asset_id,
                duplicate_group_id=dup_membership.get(g.grievance_id),
                repair_verified=outcome_verified,
            )
        )

    if include_synthetic:
        for h in db.scalars(select(MockGrievanceHistory)).all():
            sub_dt = _parse_date(h.submission_date)
            if not sub_dt:
                continue
            if date_from and sub_dt < date_from:
                continue
            if date_to and sub_dt > date_to:
                continue
            res_dt = _parse_date(h.resolution_date)
            asset_id, outcome_verified = verified_case_assets.get(h.grievance_id, (None, False))
            records.append(
                _CaseRecord(
                    case_id=h.grievance_id,
                    source="SYNTHETIC_DEMO",
                    taluka=(h.broad_location_taluka or "Unspecified Taluka").strip(),
                    locality=(h.broad_location_locality or "General Area").strip(),
                    category_id=h.category_id,
                    category=h.category,
                    department_id=h.department_id,
                    department_name=depts.get(h.department_id, h.department_id),
                    submission_date=sub_dt,
                    resolution_date=res_dt,
                    status=h.status,
                    priority=(h.priority or "MEDIUM").upper(),
                    sensitive=bool(h.sensitive),
                    identity_hiding=bool(h.identity_hiding),
                    title=h.subcategory or h.category,
                    text=h.complaint_text,
                    keywords=extract_keywords(h.subcategory, h.complaint_text),
                    latitude=None,
                    longitude=None,
                    asset_id=asset_id,
                    duplicate_group_id=None,
                    repair_verified=outcome_verified,
                )
            )

    return records, depts


def _analyze_locality_cluster(
    *,
    taluka: str,
    locality: str,
    records: list[_CaseRecord],
    viewer: User,
    domain_key: str | None = None,
    domain_label: str | None = None,
) -> HotspotClusterItem:
    if domain_key is None or domain_label is None:
        inferred_key, inferred_label = _infrastructure_domain(records[0].category_id)
        domain_key = domain_key or inferred_key
        domain_label = domain_label or (
            records[0].category if inferred_key.startswith("CAT_") else inferred_label
        )
    episodes, _case_reasons, uncertain_pairs = _build_episodes(records)
    can_sensitive = _can_see_sensitive(viewer)

    # Map case_id -> (episode_number, gap_days_after_prior_res, grouping_reason)
    case_ep_num: dict[str, int] = {}
    case_gap_after_res: dict[str, int | None] = {}
    case_group_reason: dict[str, str] = {}
    timeline_entries: list[HotspotTimelineEntry] = []

    post_repair_recurrences = 0
    prior_res_date: date | None = None
    prior_ep_start: date | None = None
    for idx, ep in enumerate(episodes, 1):
        ep_start = ep[0].submission_date
        ep_end = ep[-1].submission_date
        res_dates = [r.resolution_date for r in ep if r.resolution_date is not None]
        ep_latest_res = max(res_dates) if res_dates else None
        ep_verified = any(r.repair_verified for r in ep)
        gap_from_prev_ep = (ep_start - prior_ep_start).days if prior_ep_start is not None else None
        gap_after_prev_res = (
            (ep_start - prior_res_date).days
            if prior_res_date is not None and ep_start > prior_res_date
            else None
        )
        if gap_after_prev_res is not None and gap_after_prev_res >= 1:
            post_repair_recurrences += 1

        has_dup_link = any(r.duplicate_group_id for r in ep) and len(ep) > 1
        if len(ep) == 1:
            grp_conf: Literal["CONFIRMED_DUPLICATE_GROUP", "HIGH", "UNCERTAIN", "SINGLE"] = "SINGLE"
            grp_note = "Single standalone report."
        elif has_dup_link:
            grp_conf = "CONFIRMED_DUPLICATE_GROUP"
            grp_note = f"{len(ep)} reports collapsed via confirmed DuplicateGroup link."
        else:
            grp_conf = "HIGH"
            grp_note = f"{len(ep)} reports grouped as 1 incident (same category, <=14d, strong keyword overlap)."

        for r in ep:
            case_ep_num[r.case_id] = idx
            case_gap_after_res[r.case_id] = gap_after_prev_res
            case_group_reason[r.case_id] = grp_note

        visible_case_ids = [
            "REDACTED-SENSITIVE" if ((r.sensitive or r.identity_hiding) and not can_sensitive) else r.case_id
            for r in ep
        ]
        timeline_entries.append(
            HotspotTimelineEntry(
                episode_number=idx,
                episode_start_date=ep_start.isoformat(),
                episode_end_date=ep_end.isoformat(),
                report_count=len(ep),
                grouping_confidence=grp_conf,
                category_id=ep[0].category_id,
                category=ep[0].category,
                department_id=ep[0].department_id,
                department_name=ep[0].department_name,
                latest_resolution_date=ep_latest_res.isoformat() if ep_latest_res else None,
                repair_verified=ep_verified,
                gap_days_from_previous_episode=gap_from_prev_ep,
                gap_days_after_previous_resolution=gap_after_prev_res,
                sources=sorted({r.source for r in ep}),
                case_ids=visible_case_ids,
                note=grp_note,
            )
        )
        prior_ep_start = ep_start
        if ep_latest_res is not None:
            prior_res_date = max(prior_res_date, ep_latest_res) if prior_res_date else ep_latest_res

    categories = {r.category_id for r in records}
    depts = sorted({r.department_id for r in records})
    dept_names = sorted({r.department_name for r in records})
    sources: list[DataSourceKind] = sorted({r.source for r in records})
    has_synthetic = "SYNTHETIC_DEMO" in sources

    verified_repairs = sum(1 for r in records if r.repair_verified)
    admin_unverified = sum(1 for r in records if r.resolution_date is not None and not r.repair_verified)
    has_any_gps = any(r.latitude is not None and r.longitude is not None for r in records)
    all_have_gps = all(r.latitude is not None and r.longitude is not None for r in records)
    location_uncertainty = not all_have_gps

    assets_present = sum(1 for r in records if r.asset_id)
    if assets_present == 0:
        asset_status: Literal["PARTIAL", "IDENTIFIED", "UNAVAILABLE"] = "UNAVAILABLE"
    elif assets_present == len(records):
        asset_status = "IDENTIFIED"
    else:
        asset_status = "PARTIAL"

    # Pattern classification (strictly separates single-incident bursts from recurring problems!)
    total_span_days = (records[-1].submission_date - records[0].submission_date).days
    distinct_episodes = len(episodes)
    has_long_gap = any(
        (episodes[i][0].submission_date - episodes[i - 1][0].submission_date).days >= _MIN_RECURRENCE_GAP_DAYS
        for i in range(1, len(episodes))
    )

    if distinct_episodes >= 2 and (post_repair_recurrences >= 1 or has_long_gap):
        is_recurring = True
        if len(categories) >= 2 and (
            (categories & _WATER_CATEGORIES and categories & _ROAD_CATEGORIES)
            or (categories & _DRAINAGE_SANITATION_CATEGORIES and categories & _HEALTH_CATEGORIES)
        ):
            pattern_type: PatternType = "CROSS_CATEGORY_HOTSPOT"
            pattern_label = "Cross-Category Recurring Hotspot"
            why = (
                f"{distinct_episodes} separate episodes across related categories over {total_span_days} days "
                f"({post_repair_recurrences} returned after prior resolution)."
            )
        else:
            pattern_type = "RECURRING_HOTSPOT"
            pattern_label = "Recurring Problem Hotspot"
            why = (
                f"{distinct_episodes} separate episodes across {total_span_days} days "
                f"({post_repair_recurrences} occurred after prior administrative closure)."
            )
    elif uncertain_pairs > 0 and distinct_episodes >= 2:
        is_recurring = False
        pattern_type = "UNCERTAIN_GROUPING"
        pattern_label = "Uncertain Grouping (Review Needed)"
        why = (
            f"{len(records)} reports fall inside a close window with ambiguous overlap ({uncertain_pairs} uncertain pair(s)); "
            "neither auto-merged nor flagged as recurring yet."
        )
    elif len(records) >= 2 and distinct_episodes == 1:
        is_recurring = False
        pattern_type = "SINGLE_INCIDENT_BURST"
        pattern_label = "Single-Incident Burst (Not Recurring)"
        why = (
            f"{len(records)} reports describe 1 single incident episode within {total_span_days} day(s) "
            "with no prior repair cycle. Do NOT escalate as a recurring infrastructure defect."
        )
    else:
        is_recurring = False
        pattern_type = "ONGOING_UNRESOLVED"
        pattern_label = "Ongoing / Isolated Cases"
        why = "No verified multi-month or post-repair recurrence pattern established yet."

    severity, severity_breakdown = _compute_severity_score(
        episodes=episodes,
        post_repair_recurrences=post_repair_recurrences,
        unique_categories=categories,
        records=records,
    )

    # Confidence band — explicitly downgraded when repair verification, GPS, or asset IDs are missing!
    if is_recurring and distinct_episodes >= 4 and verified_repairs >= 1 and asset_status == "IDENTIFIED":
        confidence: Literal["LOW", "MEDIUM", "HIGH"] = "HIGH"
    elif is_recurring and (distinct_episodes >= 3 or post_repair_recurrences >= 2):
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    uncertainty_notes: list[str] = []
    if admin_unverified > 0 and verified_repairs == 0:
        uncertainty_notes.append(
            "Prior cases are administratively resolved only — physical repair verification is missing (confidence lowered)."
        )
    if asset_status == "UNAVAILABLE":
        uncertainty_notes.append(
            "No physical asset IDs are recorded — complaints in the same locality may involve different pipes/assets."
        )
    if not has_any_gps:
        uncertainty_notes.append(
            "Location uncertainty: locality-level only (no GPS coordinates available for distance matching)."
        )
    elif location_uncertainty:
        uncertainty_notes.append(
            "Partial GPS coverage: some cited cases lack exact coordinates."
        )
    if has_synthetic:
        uncertainty_notes.append(
            "Includes SYNTHETIC_DEMO records from mock_grievance_history (demonstration data, not verified real-world logs)."
        )
    if uncertain_pairs > 0:
        uncertainty_notes.append(
            f"{uncertain_pairs} complaint pair(s) were left separate due to ambiguous time/description overlap."
        )

    hypothesis = _build_hypothesis(
        taluka=taluka,
        locality=locality,
        categories=categories,
        episodes=episodes,
        verified_repairs=verified_repairs,
        admin_unverified=admin_unverified,
        asset_status=asset_status,
        location_uncertainty=location_uncertainty,
        has_synthetic=has_synthetic,
    )

    cited_cases: list[HotspotEvidenceCase] = []
    for r in sorted(records, key=lambda x: (x.submission_date, x.case_id)):
        is_redacted = (r.sensitive or r.identity_hiding) and not can_sensitive
        ver_status: Literal["REPAIR_VERIFIED", "ADMINISTRATIVELY_RESOLVED", "UNRESOLVED"] = (
            "REPAIR_VERIFIED"
            if r.repair_verified
            else "ADMINISTRATIVELY_RESOLVED"
            if r.resolution_date is not None
            else "UNRESOLVED"
        )
        cited_cases.append(
            HotspotEvidenceCase(
                case_id="REDACTED-SENSITIVE" if is_redacted else r.case_id,
                source=r.source,
                source_label="Synthetic Demo History (Mock)" if r.source == "SYNTHETIC_DEMO" else "Live Citizen Grievance",
                taluka=r.taluka,
                locality=r.locality,
                category_id=r.category_id,
                category=r.category,
                department_id=r.department_id,
                department_name=r.department_name,
                submission_date=r.submission_date.isoformat(),
                resolution_date=r.resolution_date.isoformat() if r.resolution_date else None,
                status=r.status,
                resolution_verification=ver_status,
                priority=r.priority,
                episode_number=case_ep_num.get(r.case_id, 1),
                grouping_reason=case_group_reason.get(r.case_id, "Standalone report."),
                gap_days_after_prior_resolution=case_gap_after_res.get(r.case_id),
                has_gps=r.latitude is not None and r.longitude is not None,
                location_granularity="GPS_POINT" if (r.latitude is not None and r.longitude is not None) else "LOCALITY_ONLY",
                asset_id=None if is_redacted else r.asset_id,
                asset_evidence="IDENTIFIED" if r.asset_id else "UNAVAILABLE",
                redacted=is_redacted,
                summary_snippet=None if is_redacted else (r.title[:160] if r.title else None),
            )
        )

    return HotspotClusterItem(
        hotspot_id=_make_hotspot_id(taluka, locality, domain_key),
        taluka=taluka,
        locality=locality,
        domain_key=domain_key,
        domain_label=domain_label,
        pattern_type=pattern_type,
        pattern_label=pattern_label,
        why_classified=why,
        is_recurring=is_recurring,
        total_reports=len(records),
        distinct_episodes=distinct_episodes,
        uncertain_pairs_count=uncertain_pairs,
        post_repair_recurrences=post_repair_recurrences,
        verified_repairs_count=verified_repairs,
        admin_resolved_unverified_count=admin_unverified,
        departments=depts,
        department_names=dept_names,
        categories=sorted(categories),
        data_sources=sources,
        has_synthetic_demo_data=has_synthetic,
        severity_score=severity,
        severity_breakdown=severity_breakdown,
        confidence_band=confidence,
        trend=_compute_trend(episodes),
        first_seen_date=records[0].submission_date.isoformat(),
        last_seen_date=records[-1].submission_date.isoformat(),
        asset_evidence_status=asset_status,
        location_uncertainty_present=location_uncertainty,
        hypothesis=hypothesis,
        uncertainty_notes=uncertainty_notes,
        advisory_disclaimer=_ADVISORY_DISCLAIMER,
        timeline=timeline_entries,
        cited_cases=cited_cases,
    )


def _compute_all_hotspots(
    db: Session,
    *,
    viewer: User,
    include_synthetic: bool = True,
    date_from: date | None = None,
    date_to: date | None = None,
) -> list[HotspotClusterItem]:
    records, _depts = _load_all_records(
        db,
        include_synthetic=include_synthetic,
        date_from=date_from,
        date_to=date_to,
    )
    by_loc_domain: dict[tuple[str, str, str], list[_CaseRecord]] = {}
    domain_labels: dict[tuple[str, str, str], str] = {}
    for r in records:
        dkey, dlabel = _infrastructure_domain(r.category_id)
        key = (_norm_key(r.taluka), _norm_key(r.locality), dkey)
        by_loc_domain.setdefault(key, []).append(r)
        domain_labels.setdefault(key, r.category if dkey.startswith("CAT_") else dlabel)

    items: list[HotspotClusterItem] = []
    for key, loc_records in by_loc_domain.items():
        # Skip pure singletons to keep analysis focused on multi-report patterns.
        if len(loc_records) < 2:
            continue
        loc_records.sort(key=lambda x: (x.submission_date, x.case_id))
        item = _analyze_locality_cluster(
            taluka=loc_records[0].taluka,
            locality=loc_records[0].locality,
            records=loc_records,
            viewer=viewer,
            domain_key=key[2],
            domain_label=domain_labels[key],
        )
        # Department-scope OFFICER views cleanly.
        if viewer.role == UserRole.OFFICER.value and viewer.department_id:
            if viewer.department_id not in item.departments:
                continue
        items.append(item)

    items.sort(
        key=lambda x: (
            0 if x.is_recurring else 1,
            -x.severity_score,
            -x.distinct_episodes,
            x.taluka,
            x.locality,
        )
    )
    return items


def get_hotspots_analysis(
    db: Session,
    *,
    viewer: User,
    taluka: str | None = None,
    department_id: str | None = None,
    pattern_type: PatternType | None = None,
    include_synthetic: bool = True,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 25,
    offset: int = 0,
) -> HotspotAnalysisResponse:
    all_items = _compute_all_hotspots(
        db,
        viewer=viewer,
        include_synthetic=include_synthetic,
        date_from=date_from,
        date_to=date_to,
    )
    filtered = all_items
    if taluka:
        tnorm = _norm_key(taluka)
        filtered = [i for i in filtered if _norm_key(i.taluka) == tnorm]
    if department_id:
        filtered = [i for i in filtered if department_id in i.departments]
    if pattern_type:
        filtered = [i for i in filtered if i.pattern_type == pattern_type]

    summary = {
        "total_clusters": len(all_items),
        "recurring_hotspots": sum(1 for i in all_items if i.pattern_type == "RECURRING_HOTSPOT"),
        "cross_category_hotspots": sum(1 for i in all_items if i.pattern_type == "CROSS_CATEGORY_HOTSPOT"),
        "single_incident_bursts": sum(1 for i in all_items if i.pattern_type == "SINGLE_INCIDENT_BURST"),
        "uncertain_groupings": sum(1 for i in all_items if i.pattern_type == "UNCERTAIN_GROUPING"),
    }
    return HotspotAnalysisResponse(
        total=len(filtered),
        limit=limit,
        offset=offset,
        summary=summary,
        synthetic_notice=_SYNTHETIC_NOTICE,
        items=filtered[offset : offset + limit],
    )


def get_hotspot_detail(
    db: Session,
    *,
    viewer: User,
    hotspot_id: str,
    include_synthetic: bool = True,
) -> HotspotClusterItem:
    items = _compute_all_hotspots(db, viewer=viewer, include_synthetic=include_synthetic)
    for item in items:
        if item.hotspot_id == hotspot_id:
            return item
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hotspot not found or outside your department scope.")


def get_hotspot_timeline(
    db: Session, *, viewer: User, hotspot_id: str, include_synthetic: bool = True
) -> HotspotTimelineResponse:
    item = get_hotspot_detail(db, viewer=viewer, hotspot_id=hotspot_id, include_synthetic=include_synthetic)
    return HotspotTimelineResponse(
        hotspot_id=item.hotspot_id,
        taluka=item.taluka,
        locality=item.locality,
        pattern_type=item.pattern_type,
        trend=item.trend,
        timeline=item.timeline,
    )


def get_hotspot_evidence(
    db: Session, *, viewer: User, hotspot_id: str, include_synthetic: bool = True
) -> HotspotEvidenceResponse:
    item = get_hotspot_detail(db, viewer=viewer, hotspot_id=hotspot_id, include_synthetic=include_synthetic)
    return HotspotEvidenceResponse(
        hotspot_id=item.hotspot_id,
        taluka=item.taluka,
        locality=item.locality,
        has_synthetic_demo_data=item.has_synthetic_demo_data,
        asset_evidence_status=item.asset_evidence_status,
        uncertainty_notes=item.uncertainty_notes,
        evidence=item.cited_cases,
    )


def get_hotspot_demo_comparison(db: Session, *, viewer: User) -> HotspotCompareResponse:
    """DEMO CHECK: Side-by-side comparison of 1 leak reported several times vs separate leaks months apart."""
    items = _compute_all_hotspots(db, viewer=viewer, include_synthetic=True)
    burst = next((i for i in items if i.pattern_type == "SINGLE_INCIDENT_BURST"), None)
    recurring = next((i for i in items if i.pattern_type == "CROSS_CATEGORY_HOTSPOT"), None) or next(
        (i for i in items if i.is_recurring), None
    )

    used_demo_fallback = False
    if burst is None:
        used_demo_fallback = True
        demo_burst_records = [
            _CaseRecord(
                case_id=f"DEMO-BURST-0{idx}",
                source="SYNTHETIC_DEMO",
                taluka="Nanded",
                locality="Vazirabad (Demo Burst)",
                category_id="C003",
                category="Water Supply",
                department_id="D002",
                department_name="Water Supply Department",
                submission_date=date(2026, 12, 20 + (idx // 2)),
                resolution_date=None,
                status="ASSIGNED",
                priority="HIGH",
                sensitive=False,
                identity_hiding=False,
                title="Major pipeline leak near Vazirabad Chowk",
                text="Major water pipeline leak flooding road near Vazirabad Chowk",
                keywords=extract_keywords("Major pipeline leak", "Major water pipeline leak flooding road near Vazirabad Chowk"),
                latitude=19.1610,
                longitude=77.3110,
                asset_id=None,
                duplicate_group_id="demo-grp-001",
                repair_verified=False,
            )
            for idx in range(1, 5)
        ]
        burst = _analyze_locality_cluster(
            taluka="Nanded",
            locality="Vazirabad (Demo Burst)",
            records=demo_burst_records,
            viewer=viewer,
        )

    if recurring is None:
        used_demo_fallback = True
        demo_rec_records = [
            _CaseRecord(
                case_id="DEMO-REC-01",
                source="SYNTHETIC_DEMO",
                taluka="Biloli",
                locality="Kuntur (Demo Recurring)",
                category_id="C003",
                category="Water Supply",
                department_id="D002",
                department_name="Water Supply Department",
                submission_date=date(2025, 1, 14),
                resolution_date=date(2025, 1, 19),
                status="Resolved",
                priority="HIGH",
                sensitive=False,
                identity_hiding=False,
                title="Pipeline leak near main market",
                text="Water pipe leakage reported near main market road",
                keywords=extract_keywords("Pipeline leak", "Water pipe leakage reported near main market road"),
                latitude=None,
                longitude=None,
                asset_id=None,
                duplicate_group_id=None,
                repair_verified=False,
            ),
            _CaseRecord(
                case_id="DEMO-REC-02",
                source="SYNTHETIC_DEMO",
                taluka="Biloli",
                locality="Kuntur (Demo Recurring)",
                category_id="C003",
                category="Water Supply",
                department_id="D002",
                department_name="Water Supply Department",
                submission_date=date(2025, 6, 10),
                resolution_date=date(2025, 6, 15),
                status="Resolved",
                priority="HIGH",
                sensitive=False,
                identity_hiding=False,
                title="Pipe burst again near main market",
                text="Water supply pipe burst again flooding market lane",
                keywords=extract_keywords("Pipe burst", "Water supply pipe burst again flooding market lane"),
                latitude=None,
                longitude=None,
                asset_id=None,
                duplicate_group_id=None,
                repair_verified=False,
            ),
            _CaseRecord(
                case_id="DEMO-REC-03",
                source="SYNTHETIC_DEMO",
                taluka="Biloli",
                locality="Kuntur (Demo Recurring)",
                category_id="C001",
                category="Roads and Infrastructure",
                department_id="D001",
                department_name="Public Works Department",
                submission_date=date(2025, 10, 27),
                resolution_date=None,
                status="In Progress",
                priority="HIGH",
                sensitive=False,
                identity_hiding=False,
                title="Road caving in at market lane",
                text="Road damage and potholes forming repeatedly near market water line",
                keywords=extract_keywords("Road damage", "Road damage and potholes forming repeatedly near market water line"),
                latitude=None,
                longitude=None,
                asset_id=None,
                duplicate_group_id=None,
                repair_verified=False,
            ),
        ]
        recurring = _analyze_locality_cluster(
            taluka="Biloli",
            locality="Kuntur (Demo Recurring)",
            records=demo_rec_records,
            viewer=viewer,
        )

    return HotspotCompareResponse(
        single_incident_example=burst,
        recurring_hotspot_example=recurring,
        comparison_explanation=[
            f"Left ({burst.pattern_label}): {burst.total_reports} reports collapse into {burst.distinct_episodes} single episode within a short window with 0 prior repair cycles → NOT recurring.",
            f"Right ({recurring.pattern_label}): {recurring.total_reports} reports span {recurring.distinct_episodes} separate episodes over time with {recurring.post_repair_recurrences} returning after prior administrative resolutions → suggests a recurring problem requiring preventive inspection.",
            "Rule-based engine distinguishes volume spikes (duplicates of one event) from persistent post-repair failures.",
        ],
        is_synthetic_demo_comparison=used_demo_fallback or recurring.has_synthetic_demo_data or burst.has_synthetic_demo_data,
    )


def _serialize_proposal(db: Session, prop: PreventiveInspectionProposal) -> InspectionProposalResponse:
    outcomes = list(
        db.scalars(
            select(PreventiveInspectionOutcome)
            .where(PreventiveInspectionOutcome.proposal_id == prop.proposal_id)
            .order_by(PreventiveInspectionOutcome.recorded_at.desc())
        ).all()
    )
    return InspectionProposalResponse(
        proposal_id=prop.proposal_id,
        hotspot_id=prop.hotspot_id,
        taluka=prop.taluka,
        locality=prop.locality,
        pattern_type=prop.pattern_type,
        severity_score=prop.severity_score,
        confidence_band=prop.confidence_band,
        hypothesis=prop.hypothesis,
        alternative_causes=list(prop.alternative_causes_json or []),
        recommended_action=prop.recommended_action,
        target_departments=list(prop.target_departments_json or []),
        evidence_snapshot=dict(prop.evidence_snapshot_json or {}),
        uncertainty_notes=list(prop.uncertainty_notes_json or []),
        missing_information=list(prop.missing_information_json or []),
        status=prop.status,
        version=prop.version,
        proposed_by_actor=prop.proposed_by_actor,
        revised_scope=prop.revised_scope_json,
        reviewed_by_user_id=prop.reviewed_by_user_id,
        review_comment=prop.review_comment,
        reviewed_at=prop.reviewed_at,
        created_at=prop.created_at,
        outcomes=[
            InspectionOutcomeResponse(
                outcome_id=o.outcome_id,
                proposal_id=o.proposal_id,
                findings=o.findings,
                asset_id=o.asset_id,
                repair_verified=bool(o.repair_verified),
                repair_recommendations=o.repair_recommendations,
                completion_status=o.completion_status,
                recorded_by_user_id=o.recorded_by_user_id,
                recorded_at=o.recorded_at,
            )
            for o in outcomes
        ],
    )


def _snapshot_idempotency_key(hotspot: HotspotClusterItem) -> str:
    ids = sorted(c.case_id for c in hotspot.cited_cases)
    payload = json.dumps({"hid": hotspot.hotspot_id, "ids": ids, "pt": hotspot.pattern_type}, sort_keys=True)
    return "hsprop-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:48]


def generate_inspection_proposals(
    db: Session,
    *,
    viewer: User,
    hotspot_id: str | None = None,
    include_synthetic: bool = True,
    max_proposals: int = 10,
) -> tuple[int, int, list[InspectionProposalResponse]]:
    """Idempotently create preventive inspection proposals for recurring hotspots with frozen evidence snapshots."""
    _ensure_hotspot_audit_schemas()
    items = _compute_all_hotspots(db, viewer=viewer, include_synthetic=include_synthetic)
    targets = [i for i in items if i.is_recurring]
    if hotspot_id:
        targets = [i for i in targets if i.hotspot_id == hotspot_id]
    targets = targets[:max_proposals]

    created_count = 0
    existing_count = 0
    result_rows: list[PreventiveInspectionProposal] = []

    for hs in targets:
        idem = _snapshot_idempotency_key(hs)
        existing = db.scalar(
            select(PreventiveInspectionProposal).where(PreventiveInspectionProposal.idempotency_key == idem)
        )
        if existing is not None:
            existing_count += 1
            result_rows.append(existing)
            continue

        snapshot = {
            "captured_at": utc_now().isoformat(),
            "cited_case_ids": [c.case_id for c in hs.cited_cases],
            "distinct_episodes": hs.distinct_episodes,
            "total_reports": hs.total_reports,
            "post_repair_recurrences": hs.post_repair_recurrences,
            "data_sources": hs.data_sources,
            "has_synthetic_demo_data": hs.has_synthetic_demo_data,
            "asset_evidence_status": hs.asset_evidence_status,
            "location_uncertainty_present": hs.location_uncertainty_present,
            "severity_breakdown": hs.severity_breakdown.model_dump(),
            "timeline": [t.model_dump() for t in hs.timeline],
            "cited_cases": [c.model_dump() for c in hs.cited_cases],
        }
        prop = PreventiveInspectionProposal(
            proposal_id=str(uuid.uuid4()),
            hotspot_id=hs.hotspot_id,
            taluka=hs.taluka,
            locality=hs.locality,
            pattern_type=hs.pattern_type,
            severity_score=hs.severity_score,
            confidence_band=hs.confidence_band,
            hypothesis=hs.hypothesis.possible_root_cause,
            alternative_causes_json=hs.hypothesis.alternative_explanations,
            recommended_action=hs.hypothesis.recommended_inspection_scope,
            target_departments_json=hs.departments,
            evidence_snapshot_json=snapshot,
            uncertainty_notes_json=hs.uncertainty_notes,
            missing_information_json=hs.hypothesis.missing_information,
            status="PROPOSED",
            version=1,
            idempotency_key=idem,
            proposed_by_actor="AI_SYSTEM",
        )
        try:
            with sqlite_write_ctx(db):
                db.add(prop)
                add_success_audit(
                    db,
                    action=_HOTSPOT_PROPOSAL_CREATED,
                    actor_type=AuditActorType.SYSTEM,
                    actor_user_id=None,
                    resource_type=AuditResourceType.WORKFLOW,
                    resource_id=prop.proposal_id,
                    metadata={
                        "proposal_id": prop.proposal_id,
                        "hotspot_id": prop.hotspot_id,
                        "severity_band": prop.confidence_band,
                    },
                )
                db.commit()
                db.refresh(prop)
            created_count += 1
            result_rows.append(prop)
        except IntegrityError:
            db.rollback()
            existing = db.scalar(
                select(PreventiveInspectionProposal).where(PreventiveInspectionProposal.idempotency_key == idem)
            )
            if existing is not None:
                existing_count += 1
                result_rows.append(existing)

    return created_count, existing_count, [_serialize_proposal(db, p) for p in result_rows]


def list_inspection_proposals(
    db: Session,
    *,
    viewer: User,
    status_filter: str | None = None,
) -> list[InspectionProposalResponse]:
    stmt = select(PreventiveInspectionProposal).order_by(PreventiveInspectionProposal.created_at.desc())
    if status_filter:
        stmt = stmt.where(PreventiveInspectionProposal.status == status_filter)
    rows = list(db.scalars(stmt).all())
    if viewer.role == UserRole.OFFICER.value and viewer.department_id:
        rows = [r for r in rows if viewer.department_id in (r.target_departments_json or [])]
    return [_serialize_proposal(db, r) for r in rows]


def _check_proposal_access(viewer: User, prop: PreventiveInspectionProposal) -> None:
    if viewer.role == UserRole.OFFICER.value and viewer.department_id:
        if viewer.department_id not in (prop.target_departments_json or []):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This proposal does not involve your assigned department.",
            )


def review_inspection_proposal(
    db: Session,
    *,
    viewer: User,
    proposal_id: str,
    decision: ReviewDecision,
    expected_version: int,
    review_comment: str,
    revised_scope: dict | None = None,
) -> InspectionProposalResponse:
    """Optimistic-locked Officer/Admin review (APPROVE / REJECT / MODIFY) with immutable audit."""
    _ensure_hotspot_audit_schemas()
    prop = db.get(PreventiveInspectionProposal, proposal_id)
    if prop is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Inspection proposal not found.")
    _check_proposal_access(viewer, prop)

    if prop.status in ("APPROVED", "REJECTED"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Proposal already finalized as {prop.status}.",
        )
    if prop.version != expected_version:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Concurrent modification detected (stale version). Refresh and try again.",
        )

    status_map = {"APPROVE": "APPROVED", "REJECT": "REJECTED", "MODIFY": "MODIFIED"}
    new_status = status_map[decision]
    now = utc_now()

    with sqlite_write_ctx(db):
        updated = db.execute(
            update(PreventiveInspectionProposal)
            .where(
                PreventiveInspectionProposal.proposal_id == proposal_id,
                PreventiveInspectionProposal.version == expected_version,
            )
            .values(
                status=new_status,
                version=expected_version + 1,
                review_comment=review_comment.strip(),
                revised_scope_json=(revised_scope if decision == "MODIFY" else prop.revised_scope_json),
                reviewed_by_user_id=viewer.user_id,
                reviewed_at=now,
                updated_at=now,
            )
        )
        if updated.rowcount != 1:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Concurrent review conflict detected. Refresh and try again.",
            )
        add_success_audit(
            db,
            action=_HOTSPOT_PROPOSAL_REVIEWED,
            actor_type=AuditActorType(viewer.role),
            actor_user_id=viewer.user_id,
            resource_type=AuditResourceType.WORKFLOW,
            resource_id=proposal_id,
            metadata={
                "proposal_id": proposal_id,
                "hotspot_id": prop.hotspot_id,
                "decision": decision,
                "new_version": expected_version + 1,
            },
        )
        db.commit()
    db.refresh(prop)
    return _serialize_proposal(db, prop)


def record_inspection_outcome(
    db: Session,
    *,
    viewer: User,
    proposal_id: str,
    findings: str,
    asset_id: str | None = None,
    repair_verified: bool = False,
    repair_recommendations: str | None = None,
    completion_status: OutcomeStatus = "COMPLETED",
) -> InspectionOutcomeResponse:
    """Record field inspection outcome & optional verified repair/asset ID strictly on APPROVED proposals."""
    _ensure_hotspot_audit_schemas()
    prop = db.get(PreventiveInspectionProposal, proposal_id)
    if prop is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Inspection proposal not found.")
    _check_proposal_access(viewer, prop)
    if prop.status != "APPROVED":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Inspection outcomes can only be recorded after a proposal is APPROVED.",
        )

    outcome = PreventiveInspectionOutcome(
        outcome_id=str(uuid.uuid4()),
        proposal_id=proposal_id,
        findings=findings.strip(),
        asset_id=(asset_id.strip() if asset_id and asset_id.strip() else None),
        repair_verified=bool(repair_verified),
        repair_recommendations=(repair_recommendations.strip() if repair_recommendations else None),
        completion_status=completion_status,
        recorded_by_user_id=viewer.user_id,
    )
    with sqlite_write_ctx(db):
        db.add(outcome)
        add_success_audit(
            db,
            action=_HOTSPOT_OUTCOME_RECORDED,
            actor_type=AuditActorType(viewer.role),
            actor_user_id=viewer.user_id,
            resource_type=AuditResourceType.WORKFLOW,
            resource_id=proposal_id,
            metadata={
                "proposal_id": proposal_id,
                "hotspot_id": prop.hotspot_id,
                "outcome_status": completion_status,
                "repair_verified": bool(repair_verified),
            },
        )
        db.commit()
        db.refresh(outcome)

    return InspectionOutcomeResponse(
        outcome_id=outcome.outcome_id,
        proposal_id=outcome.proposal_id,
        findings=outcome.findings,
        asset_id=outcome.asset_id,
        repair_verified=bool(outcome.repair_verified),
        repair_recommendations=outcome.repair_recommendations,
        completion_status=outcome.completion_status,
        recorded_by_user_id=outcome.recorded_by_user_id,
        recorded_at=outcome.recorded_at,
    )

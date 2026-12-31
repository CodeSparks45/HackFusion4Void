"""Extension 4: field verification of repairs with anti-spoofing evidence checks.

An officer reports a repair with an AFTER photo. This service compares it with the original complaint,
the BEFORE photo and any location or time data, then lists what matched, what looks suspicious and what
is uncertain. It never rejects a case and never proves a repair on its own:

* missing or unclear evidence means "ask for more evidence", not "cheating";
* anything suspicious is held for a senior officer, who decides;
* a result of CONSISTENT only says nothing contradicted the officer's report.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from io import BytesIO
import logging
import math
from typing import Any, Callable

from fastapi import HTTPException, status
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.image_analysis import sanitize_evidence_image
from app.ai.image_authenticity import ImageAuthenticityResult, detect_image_authenticity
from app.ai.repair_scene_compare import (
    GeminiSceneComparisonProvider,
    SceneComparison,
    SceneComparisonProvider,
)
from app.config import settings
from app.core.correlation import get_correlation_id
from app.db.types import utc_now
from app.models.audit_log import AuditActorType, AuditAgentName, AuditOutcome, AuditResourceType
from app.models.field_verification import EvidenceFingerprint, RepairVerification
from app.models.grievance import Grievance
from app.models.officer_workspace import GrievanceEvidence
from app.models.user import User, UserRole
from app.schemas.audit import AuditMetadataBase, register_audit_event_schema
from app.services.audit_service import add_success_audit, record_business_failure_audit
from app.services.evidence_policy_validator import parse_evidence_stage
from app.services.image_fingerprint import (
    Fingerprint,
    compare_fingerprints,
    fingerprint_image,
    from_hex,
    hex64,
)
from app.services.officer_workspace_service import EVIDENCE_STORAGE_DIR, _require_officer_grievance_access

logger = logging.getLogger(__name__)

# Distances in metres between the photo's GPS and the complaint's location.
LOCATION_MATCH_M = 150.0
LOCATION_FAR_M = 500.0
# A photo taken this long before it was uploaded is not "fresh".
PHOTO_MAX_AGE = timedelta(hours=72)
PHOTO_CLOCK_SKEW = timedelta(hours=1)
# EXIF times carry no zone unless OffsetTimeOriginal is present; the deployment region is India (UTC+05:30).
DEFAULT_UTC_OFFSET = timedelta(hours=5, minutes=30)
MAX_REUSE_CANDIDATES = 400

OUTCOME_MATCH = "MATCH"
OUTCOME_SUSPICIOUS = "SUSPICIOUS"
OUTCOME_UNCERTAIN = "UNCERTAIN"

STATUS_CONSISTENT = "CONSISTENT"
STATUS_MORE_EVIDENCE = "NEEDS_MORE_EVIDENCE"
STATUS_REVIEW = "NEEDS_REVIEW"

DECISION_ACCEPTED = "ACCEPTED"
DECISION_MORE_EVIDENCE = "MORE_EVIDENCE_REQUESTED"

_VERIFY_ACTION = "REPAIR_VERIFICATION_RUN"
_REVIEW_ACTION = "REPAIR_VERIFICATION_REVIEWED"
_BLOCK_ACTION = "REPAIR_CLOSE_BLOCKED"
_AI_COMPARE_ACTION = "REPAIR_AI_COMPARISON"


class _VerifyMetadata(AuditMetadataBase):
    status: str
    suspicious_count: int
    uncertain_count: int
    ai_comparison_used: bool
    outcome_reason: str


class _ReviewMetadata(AuditMetadataBase):
    decision: str
    previous_status: str
    outcome_reason: str


class _AiCompareMetadata(AuditMetadataBase):
    confidence: float | None = None
    same_place: str
    repair_visible: str
    outcome_reason: str


class _BlockMetadata(AuditMetadataBase):
    verification_status: str
    outcome_reason: str


_SCHEMAS_READY = False


def _ensure_audit_schemas() -> None:
    global _SCHEMAS_READY
    if _SCHEMAS_READY:
        return
    register_audit_event_schema(
        _VERIFY_ACTION,
        _VerifyMetadata,
        summary_builder=lambda m, _o: f"Repair evidence checked: {m.status} ({m.suspicious_count} suspicious).",
    )
    register_audit_event_schema(
        _REVIEW_ACTION,
        _ReviewMetadata,
        summary_builder=lambda m, _o: f"Senior review of repair evidence: {m.decision}.",
    )
    register_audit_event_schema(
        _AI_COMPARE_ACTION,
        _AiCompareMetadata,
        summary_builder=lambda m, _o: f"AI compared before and after photos (place={m.same_place}, repair={m.repair_visible}).",
    )
    register_audit_event_schema(
        _BLOCK_ACTION,
        _BlockMetadata,
        summary_builder=lambda m, _o: f"Resolution held for evidence review ({m.verification_status}).",
    )
    _SCHEMAS_READY = True


# --------------------------------------------------------------------------- photo metadata


@dataclass(frozen=True)
class PhotoMeta:
    latitude: float | None = None
    longitude: float | None = None
    taken_at: datetime | None = None
    has_exif: bool = False
    editing_software: str | None = None


def _to_float(value: Any) -> float:
    return float(value)


def _dms_to_degrees(dms: Any, ref: Any) -> float | None:
    try:
        deg, minutes, seconds = (_to_float(x) for x in dms)
    except (TypeError, ValueError):
        return None
    value = deg + minutes / 60.0 + seconds / 3600.0
    ref_text = ref.decode() if isinstance(ref, bytes) else str(ref or "")
    if ref_text.upper() in {"S", "W"}:
        value = -value
    return value


def _parse_exif_time(raw: Any, offset_raw: Any) -> datetime | None:
    if not raw:
        return None
    text = raw.decode(errors="ignore") if isinstance(raw, bytes) else str(raw)
    try:
        naive = datetime.strptime(text.strip()[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    offset = DEFAULT_UTC_OFFSET
    if offset_raw:
        off_text = (offset_raw.decode(errors="ignore") if isinstance(offset_raw, bytes) else str(offset_raw)).strip()
        try:
            sign = -1 if off_text.startswith("-") else 1
            hours, minutes = off_text.lstrip("+-").split(":")
            offset = sign * timedelta(hours=int(hours), minutes=int(minutes))
        except ValueError:
            pass
    return (naive - offset).replace(tzinfo=timezone.utc)


def extract_photo_metadata(data: bytes) -> PhotoMeta:
    """Read GPS, capture time and editing software from the original bytes (never raises)."""
    try:
        with Image.open(BytesIO(data)) as img:
            exif = img.getexif()
            if not exif or len(exif) == 0:
                return PhotoMeta()
            exif_ifd = exif.get_ifd(0x8769)
            gps_ifd = exif.get_ifd(0x8825)
            lat = lon = None
            if gps_ifd and 2 in gps_ifd and 4 in gps_ifd:
                lat = _dms_to_degrees(gps_ifd.get(2), gps_ifd.get(1))
                lon = _dms_to_degrees(gps_ifd.get(4), gps_ifd.get(3))
                if lat is not None and lon is not None and not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    lat = lon = None
            taken = _parse_exif_time(
                exif_ifd.get(36867) or exif_ifd.get(36868) or exif.get(306), exif_ifd.get(36880)
            )
            software = str(exif.get(305) or "").strip() or None
            return PhotoMeta(latitude=lat, longitude=lon, taken_at=taken, has_exif=True, editing_software=software)
    except Exception:
        return PhotoMeta()


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


# --------------------------------------------------------------------------- check results


@dataclass
class CheckResult:
    check: str
    label: str
    outcome: str
    detail: str
    blocking: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "label": self.label,
            "outcome": self.outcome,
            "detail": self.detail,
            "blocking": self.blocking,
        }


@dataclass
class VerificationResult:
    status: str
    summary: str
    change_summary: str | None
    checks: list[CheckResult] = field(default_factory=list)
    model_name: str | None = None
    comparison: SceneComparison | None = None


def _check_location(grievance: Grievance, after: PhotoMeta, before: PhotoMeta | None) -> list[CheckResult]:
    results: list[CheckResult] = []
    if after.latitude is None or after.longitude is None:
        results.append(
            CheckResult(
                "LOCATION",
                "Location",
                OUTCOME_UNCERTAIN,
                "The after photo has no GPS data, so its place cannot be checked. Ask for a photo taken with "
                "location turned on. A missing location does not mean anything is wrong.",
                blocking=True,
            )
        )
    elif grievance.latitude is None or grievance.longitude is None:
        results.append(
            CheckResult(
                "LOCATION",
                "Location",
                OUTCOME_UNCERTAIN,
                "The complaint was filed with a typed address and no map position, so the photo's location "
                "cannot be compared with it.",
                blocking=True,
            )
        )
    else:
        dist = haversine_m(grievance.latitude, grievance.longitude, after.latitude, after.longitude)
        if dist <= LOCATION_MATCH_M:
            results.append(
                CheckResult("LOCATION", "Location", OUTCOME_MATCH, f"The photo was taken about {round(dist)} m from the reported spot.")
            )
        elif dist <= LOCATION_FAR_M:
            results.append(
                CheckResult(
                    "LOCATION",
                    "Location",
                    OUTCOME_UNCERTAIN,
                    f"The photo was taken about {round(dist)} m from the reported spot. That can be GPS drift, "
                    "so confirm the exact place.",
                    blocking=True,
                )
            )
        else:
            km = dist / 1000
            far = f"{km:.1f} km" if km >= 1 else f"{round(dist)} m"
            results.append(
                CheckResult(
                    "LOCATION",
                    "Location",
                    OUTCOME_SUSPICIOUS,
                    f"The photo's GPS is about {far} from the reported spot. It may show a different place.",
                )
            )
    if before and before.latitude is not None and after.latitude is not None and after.longitude is not None:
        gap = haversine_m(before.latitude, before.longitude, after.latitude, after.longitude)
        if gap > LOCATION_FAR_M:
            results.append(
                CheckResult(
                    "BEFORE_AFTER_PLACE",
                    "Same place as before photo",
                    OUTCOME_SUSPICIOUS,
                    f"The before and after photos were taken about {round(gap)} m apart.",
                )
            )
    return results


def _check_time(grievance: Grievance, after: PhotoMeta, now: datetime) -> CheckResult:
    if after.taken_at is None:
        return CheckResult(
            "TIME",
            "Time taken",
            OUTCOME_UNCERTAIN,
            "The after photo has no capture time. Ask for the original file. A missing time does not mean "
            "anything is wrong.",
            blocking=True,
        )
    taken = after.taken_at
    created = grievance.created_at
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if taken > now + PHOTO_CLOCK_SKEW:
        return CheckResult("TIME", "Time taken", OUTCOME_SUSPICIOUS, "The photo's capture time is in the future.")
    if created is not None and taken < created - PHOTO_CLOCK_SKEW:
        return CheckResult(
            "TIME",
            "Time taken",
            OUTCOME_SUSPICIOUS,
            "The photo was taken before the complaint was filed, so it cannot show a repair of this complaint.",
        )
    if now - taken > PHOTO_MAX_AGE:
        days = (now - taken).days
        return CheckResult(
            "TIME",
            "Time taken",
            OUTCOME_UNCERTAIN,
            f"The photo was taken about {days} days before it was uploaded. Ask for a recent photo.",
            blocking=True,
        )
    return CheckResult("TIME", "Time taken", OUTCOME_MATCH, "The photo was taken after the complaint and recently.")


def _load_file(evidence: GrievanceEvidence) -> bytes | None:
    path = (EVIDENCE_STORAGE_DIR / evidence.storage_key).resolve()
    try:
        if not path.is_relative_to(EVIDENCE_STORAGE_DIR.resolve()):
            return None
        return path.read_bytes()
    except OSError:
        return None


def ensure_fingerprint(db: Session, evidence: GrievanceEvidence) -> Fingerprint | None:
    row = db.get(EvidenceFingerprint, evidence.evidence_id)
    if row is not None:
        return Fingerprint(
            dhash=from_hex(row.dhash),
            mirrored=from_hex(row.dhash),
            windows=tuple(from_hex(h) for h in row.window_hashes),
            is_flat=bool(row.is_flat),
        )
    data = _load_file(evidence)
    if data is None:
        return None
    try:
        fp = fingerprint_image(data)
    except ValueError:
        return None
    db.add(
        EvidenceFingerprint(
            evidence_id=evidence.evidence_id,
            dhash=hex64(fp.dhash),
            window_hashes=[hex64(w) for w in fp.windows],
            is_flat=1 if fp.is_flat else 0,
        )
    )
    db.flush()
    return fp


def _check_reuse(
    db: Session,
    *,
    grievance: Grievance,
    after_evidence: GrievanceEvidence,
    after_data: bytes,
    before_evidence: GrievanceEvidence | None,
) -> CheckResult:
    try:
        subject = fingerprint_image(after_data)
    except ValueError:
        return CheckResult(
            "REUSE", "Reused photo", OUTCOME_UNCERTAIN, "The after photo could not be read for comparison.", blocking=True
        )
    if subject.is_flat:
        return CheckResult(
            "REUSE",
            "Reused photo",
            OUTCOME_UNCERTAIN,
            "The after photo is too plain to compare with earlier photos. Ask for a clearer one.",
            blocking=True,
        )

    findings: list[str] = []
    suspicious = False

    same_hash = db.scalars(
        select(GrievanceEvidence).where(
            GrievanceEvidence.sha256 == after_evidence.sha256,
            GrievanceEvidence.evidence_id != after_evidence.evidence_id,
        )
    ).all()
    for other in same_hash:
        suspicious = True
        where = "this complaint" if other.grievance_id == grievance.grievance_id else "another complaint"
        findings.append(f"The exact same file was already uploaded for {where}.")

    candidates = list(
        db.scalars(
            select(GrievanceEvidence)
            .where(GrievanceEvidence.evidence_id != after_evidence.evidence_id)
            .order_by(GrievanceEvidence.created_at.desc())
            .limit(MAX_REUSE_CANDIDATES)
        ).all()
    )
    seen_groups: set[str] = set()
    for other in candidates:
        if other.sha256 == after_evidence.sha256:
            continue
        fp = ensure_fingerprint(db, other)
        if fp is None:
            continue
        match = compare_fingerprints(subject, fp)
        if match is None:
            continue
        same_case = other.grievance_id == grievance.grievance_id
        is_before = before_evidence is not None and other.evidence_id == before_evidence.evidence_id
        key = f"{same_case}:{match.kind}:{is_before}"
        if key in seen_groups:
            continue
        seen_groups.add(key)
        suspicious = True
        if is_before and match.kind == "NEAR_DUPLICATE":
            findings.append("The after photo is almost the same picture as the before photo, so no change is visible.")
        elif is_before:
            findings.append("The after photo looks like a cropped part of the before photo (or the other way round).")
        elif match.kind == "NEAR_DUPLICATE":
            findings.append(
                "The after photo is nearly identical to a photo already stored "
                + ("for this complaint." if same_case else "for another complaint.")
            )
        else:
            findings.append(
                "The after photo looks like a cropped copy of a photo already stored "
                + ("for this complaint." if same_case else "for another complaint.")
            )
    db.flush()
    if suspicious:
        return CheckResult("REUSE", "Reused photo", OUTCOME_SUSPICIOUS, " ".join(findings[:3]))
    return CheckResult(
        "REUSE",
        "Reused photo",
        OUTCOME_MATCH,
        f"No identical, resized or cropped copy was found among {len(candidates)} stored photos.",
    )


def _check_authenticity(
    after_data: bytes, authenticity_fn: Callable[..., ImageAuthenticityResult] | None
) -> CheckResult:
    try:
        mime, sanitized = sanitize_evidence_image(filename="after.jpg", claimed_content_type=None, data=after_data)
        fn = authenticity_fn or detect_image_authenticity
        result = fn(original_data=after_data, sanitized_data=sanitized, mime_type=mime)
    except HTTPException:
        return CheckResult(
            "AUTHENTICITY", "Real, unedited photo", OUTCOME_UNCERTAIN, "The after photo could not be analysed.", blocking=True
        )
    except Exception:
        logger.exception("authenticity check failed safely")
        return CheckResult(
            "AUTHENTICITY", "Real, unedited photo", OUTCOME_UNCERTAIN, "The photo check was not available.", blocking=False
        )
    if result.classification == "LIKELY_AI_GENERATED" and result.ai_confidence >= 0.7:
        return CheckResult(
            "AUTHENTICITY",
            "Real, unedited photo",
            OUTCOME_SUSPICIOUS,
            "The after photo looks AI-generated or edited. This is a probability, not proof.",
        )
    if "METADATA_INCONSISTENCY" in (result.reason_codes or []):
        return CheckResult(
            "AUTHENTICITY",
            "Real, unedited photo",
            OUTCOME_UNCERTAIN,
            "The photo carries editing-software tags without camera tags. Ask for the original camera file.",
            blocking=True,
        )
    return CheckResult(
        "AUTHENTICITY",
        "Real, unedited photo",
        OUTCOME_MATCH,
        "No clear sign of AI generation or editing. This check is probabilistic.",
    )


def _check_scene(comparison: SceneComparison, has_before: bool) -> tuple[CheckResult, str | None]:
    if not comparison.available:
        return (
            CheckResult(
                "SCENE",
                "Before and after comparison",
                OUTCOME_UNCERTAIN,
                (comparison.note or "Automatic comparison was not available.")
                + " Compare the photos by eye before closing.",
            ),
            None,
        )
    change = comparison.change_summary
    if comparison.same_place == "DIFFERENT":
        return (
            CheckResult(
                "SCENE",
                "Before and after comparison",
                OUTCOME_SUSPICIOUS,
                "The photos appear to show different places. " + (change or ""),
            ),
            change,
        )
    if comparison.repair_visible == "YES" and comparison.same_place == "SAME":
        return (
            CheckResult(
                "SCENE",
                "Before and after comparison",
                OUTCOME_MATCH,
                "The photos appear to show the same place with a visible repair. "
                + (change or "")
                + " This is an AI description, not proof.",
            ),
            change,
        )
    reason = "No visible repair was found." if comparison.repair_visible == "NO" else "The photos do not clearly show a repair."
    return (
        CheckResult(
            "SCENE",
            "Before and after comparison",
            OUTCOME_UNCERTAIN,
            reason + (" " + change if change else "") + (" Ask for a clearer photo." if has_before else " There is no before photo to compare."),
            blocking=True,
        ),
        change,
    )


def _decide_status(checks: list[CheckResult]) -> str:
    if any(c.outcome == OUTCOME_SUSPICIOUS for c in checks):
        return STATUS_REVIEW
    if any(c.outcome == OUTCOME_UNCERTAIN and c.blocking for c in checks):
        return STATUS_MORE_EVIDENCE
    return STATUS_CONSISTENT


def _build_summary(status_value: str, checks: list[CheckResult]) -> str:
    matched = [c.label for c in checks if c.outcome == OUTCOME_MATCH]
    suspicious = [c.label for c in checks if c.outcome == OUTCOME_SUSPICIOUS]
    uncertain = [c.label for c in checks if c.outcome == OUTCOME_UNCERTAIN]
    parts = []
    if matched:
        parts.append("Matched: " + ", ".join(matched) + ".")
    if suspicious:
        parts.append("Looks suspicious: " + ", ".join(suspicious) + ".")
    if uncertain:
        parts.append("Uncertain: " + ", ".join(uncertain) + ".")
    head = {
        STATUS_CONSISTENT: "Nothing contradicts the repair report. An officer still confirms it.",
        STATUS_MORE_EVIDENCE: "More evidence is needed before this can be closed.",
        STATUS_REVIEW: "Held for senior review. Nothing is rejected automatically.",
    }[status_value]
    return " ".join([head, *parts])


# --------------------------------------------------------------------------- evidence picking


def _evidence_rows(db: Session, grievance_id: str) -> list[GrievanceEvidence]:
    return list(
        db.scalars(
            select(GrievanceEvidence)
            .where(GrievanceEvidence.grievance_id == grievance_id)
            .order_by(GrievanceEvidence.created_at.desc())
        ).all()
    )


def _pick_evidence(
    rows: list[GrievanceEvidence],
    *,
    grievance: Grievance,
    after_id: str | None,
    before_id: str | None,
) -> tuple[GrievanceEvidence | None, GrievanceEvidence | None]:
    by_id = {r.evidence_id: r for r in rows}
    after = by_id.get(after_id) if after_id else None
    if after_id and after is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="After photo not found on this complaint.")
    if after is None:
        after = next((r for r in rows if parse_evidence_stage(r.description) == "AFTER"), None)
    before = by_id.get(before_id) if before_id else None
    if before_id and before is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Before photo not found on this complaint.")
    if before is None:
        before = next((r for r in rows if parse_evidence_stage(r.description) == "BEFORE"), None)
    if before is None:
        before = next(
            (r for r in rows if r.uploaded_by_user_id == grievance.citizen_user_id and (after is None or r.evidence_id != after.evidence_id)),
            None,
        )
    return after, before


# --------------------------------------------------------------------------- public API


def evaluate_repair_evidence(
    db: Session,
    *,
    grievance: Grievance,
    after_evidence: GrievanceEvidence,
    before_evidence: GrievanceEvidence | None,
    scene_provider: SceneComparisonProvider | None = None,
    authenticity_fn: Callable[..., ImageAuthenticityResult] | None = None,
    now: datetime | None = None,
) -> VerificationResult:
    """Pure evaluation (no audit, no commit). Used by the officer endpoint and by tests."""
    now = now or utc_now()
    after_data = _load_file(after_evidence)
    if after_data is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="The after photo file is missing on the server.")
    before_data = _load_file(before_evidence) if before_evidence else None

    after_meta = extract_photo_metadata(after_data)
    before_meta = extract_photo_metadata(before_data) if before_data else None

    checks: list[CheckResult] = []
    checks.extend(_check_location(grievance, after_meta, before_meta))
    checks.append(_check_time(grievance, after_meta, now))
    if before_evidence is None:
        checks.append(
            CheckResult(
                "BEFORE_PHOTO",
                "Before photo",
                OUTCOME_UNCERTAIN,
                "There is no before photo on this complaint to compare with. Upload one marked BEFORE.",
                blocking=True,
            )
        )
    checks.append(
        _check_reuse(db, grievance=grievance, after_evidence=after_evidence, after_data=after_data, before_evidence=before_evidence)
    )
    checks.append(_check_authenticity(after_data, authenticity_fn))

    provider = scene_provider or GeminiSceneComparisonProvider()
    complaint = f"{grievance.title}. {grievance.complaint_text}"
    try:
        comparison = provider.compare(
            complaint_text=complaint,
            before=(before_data, before_evidence.content_type) if before_evidence and before_data else None,
            after=(after_data, after_evidence.content_type),
        )
    except Exception:
        logger.exception("scene comparison failed safely")
        comparison = SceneComparison(available=False, note="Automatic comparison was not available.")
    scene_check, change_summary = _check_scene(comparison, has_before=before_evidence is not None)
    checks.append(scene_check)

    status_value = _decide_status(checks)
    return VerificationResult(
        status=status_value,
        summary=_build_summary(status_value, checks),
        change_summary=change_summary,
        checks=checks,
        model_name=comparison.model_name,
        comparison=comparison,
    )


def run_repair_verification(
    db: Session,
    *,
    officer: User,
    grievance_id: str,
    after_evidence_id: str | None = None,
    before_evidence_id: str | None = None,
    scene_provider: SceneComparisonProvider | None = None,
    authenticity_fn: Callable[..., ImageAuthenticityResult] | None = None,
) -> RepairVerification:
    _ensure_audit_schemas()
    grievance, _assignment = _require_officer_grievance_access(db, officer=officer, grievance_id=grievance_id)
    rows = _evidence_rows(db, grievance_id)
    after, before = _pick_evidence(rows, grievance=grievance, after_id=after_evidence_id, before_id=before_evidence_id)
    if after is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Upload an after photo (evidence stage AFTER) before checking the repair.",
        )
    if after.uploaded_by_user_id != officer.user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Check a photo you uploaded as the after photo.")
    if before is not None and before.evidence_id == after.evidence_id:
        before = None

    result = evaluate_repair_evidence(
        db,
        grievance=grievance,
        after_evidence=after,
        before_evidence=before,
        scene_provider=scene_provider,
        authenticity_fn=authenticity_fn,
    )
    record = RepairVerification(
        grievance_id=grievance_id,
        before_evidence_id=before.evidence_id if before else None,
        after_evidence_id=after.evidence_id,
        created_by_user_id=officer.user_id,
        status=result.status,
        summary=result.summary,
        change_summary=result.change_summary,
        checks_json=[c.as_dict() for c in result.checks],
        model_name=result.model_name,
    )
    db.add(record)
    db.flush()
    if record.status != STATUS_CONSISTENT:
        from app.services.notification_service import emit_notification

        emit_notification(
            db,
            recipient_user_id=None,
            recipient_role=UserRole.ADMIN.value,
            grievance_id=grievance_id,
            notification_type="REPAIR_SENIOR_REVIEW_NEEDED",
            title=f"Senior Repair Review Needed: {grievance_id[:8]}",
            message=(
                f"{officer.full_name} submitted repair proof flagged {record.status}: "
                f"{record.summary[:350]}"
            ),
            metadata={
                "verification_id": record.verification_id,
                "status": record.status,
                "officer_user_id": officer.user_id,
                "officer_name": officer.full_name,
                "requires_action": True,
            },
        )
    add_success_audit(
        db,
        action=_VERIFY_ACTION,
        actor_type=AuditActorType.OFFICER,
        actor_user_id=officer.user_id,
        resource_type=AuditResourceType.GRIEVANCE,
        resource_id=grievance_id,
        correlation_id=get_correlation_id(),
        metadata=_VerifyMetadata(
            status=result.status,
            suspicious_count=sum(1 for c in result.checks if c.outcome == OUTCOME_SUSPICIOUS),
            uncertain_count=sum(1 for c in result.checks if c.outcome == OUTCOME_UNCERTAIN),
            ai_comparison_used=result.model_name is not None,
            outcome_reason="verification_recorded",
        ),
    )
    if result.comparison is not None and result.comparison.available and result.model_name:
        try:
            add_success_audit(
                db,
                action=_AI_COMPARE_ACTION,
                actor_type=AuditActorType.AI_SYSTEM,
                actor_user_id=None,
                resource_type=AuditResourceType.GRIEVANCE,
                resource_id=grievance_id,
                correlation_id=get_correlation_id(),
                metadata=_AiCompareMetadata(
                    confidence=result.comparison.confidence,
                    same_place=result.comparison.same_place,
                    repair_visible=result.comparison.repair_visible,
                    outcome_reason="ai_comparison_recorded",
                ),
                agent_name=AuditAgentName.CLASSIFICATION_AGENT.value,
                model_name=result.model_name,
            )
        except ValueError:
            logger.warning("AI comparison audit skipped: model name is not on the approved audit list.")
    db.commit()
    db.refresh(record)
    return record


def get_latest_verification(db: Session, grievance_id: str) -> RepairVerification | None:
    return db.scalar(
        select(RepairVerification)
        .where(RepairVerification.grievance_id == grievance_id)
        .order_by(RepairVerification.created_at.desc(), RepairVerification.verification_id.desc())
        .limit(1)
    )


def _is_senior(user: User) -> bool:
    if user.role == UserRole.ADMIN.value:
        return True
    return user.role == UserRole.OFFICER.value and user.officer_level == "senior"


def list_pending_reviews(db: Session, *, reviewer: User) -> list[RepairVerification]:
    if not _is_senior(reviewer):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only senior officers can review repair evidence.")
    rows = db.scalars(
        select(RepairVerification)
        .where(RepairVerification.status != STATUS_CONSISTENT, RepairVerification.review_decision.is_(None))
        .order_by(RepairVerification.created_at.desc())
        .limit(200)
    ).all()
    latest: dict[str, RepairVerification] = {}
    for row in rows:
        newest = get_latest_verification(db, row.grievance_id)
        if newest is not None and newest.verification_id == row.verification_id:
            latest[row.grievance_id] = row
    return list(latest.values())


def review_verification(
    db: Session,
    *,
    reviewer: User,
    verification_id: str,
    decision: str,
    note: str,
) -> RepairVerification:
    _ensure_audit_schemas()
    if not _is_senior(reviewer):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only senior officers can review repair evidence.")
    if decision not in {DECISION_ACCEPTED, DECISION_MORE_EVIDENCE}:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Unknown review decision.")
    cleaned = (note or "").strip()
    if len(cleaned) < 5:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Add a short reason (at least 5 characters).")
    record = db.get(RepairVerification, verification_id)
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Verification not found.")
    if record.created_by_user_id == reviewer.user_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="A different senior officer must review this evidence.")
    if record.review_decision is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This evidence was already reviewed.")
    previous = record.status
    record.review_decision = decision
    record.reviewed_by_user_id = reviewer.user_id
    record.reviewed_at = utc_now()
    record.review_note = cleaned[:500]
    from app.services.notification_service import emit_notification

    emit_notification(
        db,
        recipient_user_id=record.created_by_user_id,
        recipient_role=UserRole.OFFICER.value,
        grievance_id=record.grievance_id,
        notification_type="REPAIR_REVIEW_DECISION",
        title=f"Repair Proof Reviewed ({decision}): {record.grievance_id[:8]}",
        message=f"{reviewer.full_name} marked repair proof {decision}: {cleaned[:350]}",
        metadata={
            "verification_id": record.verification_id,
            "decision": decision,
            "reviewer_name": reviewer.full_name,
            "reviewer_role": reviewer.role,
        },
    )
    add_success_audit(
        db,
        action=_REVIEW_ACTION,
        actor_type=AuditActorType.OFFICER,
        actor_user_id=reviewer.user_id,
        resource_type=AuditResourceType.GRIEVANCE,
        resource_id=record.grievance_id,
        correlation_id=get_correlation_id(),
        metadata=_ReviewMetadata(decision=decision, previous_status=previous, outcome_reason="reviewed"),
    )
    db.commit()
    db.refresh(record)
    return record


def resolution_hold_reason(db: Session, *, grievance_id: str) -> str | None:
    """Why this complaint may not be marked RESOLVED yet, or None when nothing holds it."""
    latest = get_latest_verification(db, grievance_id)
    if latest is None:
        if settings.field_verification_required:
            return "Check the repair evidence first: upload a before and an after photo, then press Check repair."
        return None
    if latest.status == STATUS_CONSISTENT:
        return None
    if latest.review_decision == DECISION_ACCEPTED:
        return None
    if latest.review_decision == DECISION_MORE_EVIDENCE:
        return "A senior officer asked for more evidence. Upload a new after photo and check the repair again."
    if latest.status == STATUS_REVIEW:
        return "The repair evidence is held for senior review. A senior officer must review it before this can be resolved."
    return "More evidence is needed. Upload a clearer after photo and check the repair again."


def enforce_resolution_hold(db: Session, *, officer: User, grievance_id: str) -> None:
    _ensure_audit_schemas()
    reason = resolution_hold_reason(db, grievance_id=grievance_id)
    if reason is None:
        return
    latest = get_latest_verification(db, grievance_id)
    record_business_failure_audit(
        db,
        action=_BLOCK_ACTION,
        actor_type=AuditActorType.OFFICER,
        actor_user_id=officer.user_id,
        resource_type=AuditResourceType.GRIEVANCE,
        resource_id=grievance_id,
        outcome=AuditOutcome.DENIED,
        correlation_id=get_correlation_id(),
        metadata=_BlockMetadata(
            verification_status=latest.status if latest else "UNKNOWN", outcome_reason="held_for_evidence_review"
        ),
    )
    raise HTTPException(status.HTTP_409_CONFLICT, detail=reason)

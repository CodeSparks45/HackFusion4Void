"""Citizen grievance submission, policy snapshot, and idempotency service."""

from datetime import timedelta
import hashlib
import hmac
import json
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.session import sqlite_write_ctx
from app.db.types import utc_now
from app.models.audit_log import (
    AuditAction,
    AuditActorType,
    AuditOutcome,
    AuditResourceType,
)
from app.models.autonomous_routing import CrossDepartmentTask
from app.models.department import DepartmentDirectory
from app.models.grievance import Grievance, GrievanceStatus
from app.models.grievance_status_history import (
    GrievanceStatusHistory,
    HistoryActorType,
)
from app.models.policy_version import GrievancePolicyState, PolicyCategory
from app.models.user import User
from app.schemas.grievance import (
    CitizenLinkedTaskSummary,
    GrievanceCreateRequest,
    SecondaryIssueInput,
)
from app.services.active_policy_resolver import (
    ActivePolicyNotFoundError,
    EffectiveCategoryResolution,
    PolicyCategoryResolutionError,
    get_active_policy_version,
    resolve_effective_policy_for_category,
)
from app.services.audit_service import add_success_audit, record_business_failure_audit
from app.services.category_policy import (
    CategoryNotFoundError,
    CategoryPolicy,
    get_category_policy,
)
from app.services.policy_field_validator import validate_answers_against_active_policy

MAX_IDEMPOTENCY_KEY_LENGTH = 128
MAX_GRIEVANCE_ID_LENGTH = 36


class DeferredGrievanceFailure(Exception):
    """Internal failure carrying an HTTPException and optional post-rollback audit metadata."""

    def __init__(
        self,
        *,
        http_exc: HTTPException,
        audit_kwargs: dict[str, Any] | None = None,
    ) -> None:
        self.http_exc = http_exc
        self.audit_kwargs = audit_kwargs
        super().__init__(http_exc.detail)


def normalize_idempotency_key(raw_key: str | None) -> str:
    """Validate and trim the required Idempotency-Key header."""
    if raw_key is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Idempotency-Key header is required.",
        )
    cleaned = raw_key.strip()
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Idempotency-Key header must not be blank.",
        )
    if len(cleaned) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Idempotency-Key header must not exceed {MAX_IDEMPOTENCY_KEY_LENGTH} characters.",
        )
    return cleaned


def normalize_grievance_id(raw_id: str) -> str:
    """Trim surrounding whitespace and validate grievance_id length bounds."""
    cleaned = raw_id.strip()
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="grievance_id must not be blank.",
        )
    if len(cleaned) > MAX_GRIEVANCE_ID_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"grievance_id must not exceed {MAX_GRIEVANCE_ID_LENGTH} characters.",
        )
    return cleaned


def compute_grievance_request_hash(payload: GrievanceCreateRequest) -> str:
    """Compute a deterministic SHA-256 hex digest over normalized submission fields."""
    canonical = {
        "category_id": payload.category_id,
        "title": payload.title,
        "complaint_text": payload.complaint_text,
        "input_language": payload.input_language.value,
        "broad_location_taluka": payload.broad_location_taluka,
        "broad_location_locality": payload.broad_location_locality,
        "confirm_submission": payload.confirm_submission,
    }
    if payload.answers_json:
        canonical["answers_json"] = payload.answers_json
    if payload.location_source is not None:
        canonical["location_source"] = payload.location_source.value
    if payload.latitude is not None:
        canonical["latitude"] = payload.latitude
    if payload.longitude is not None:
        canonical["longitude"] = payload.longitude
    if payload.location_accuracy_m is not None:
        canonical["location_accuracy_m"] = payload.location_accuracy_m
    if payload.location_address is not None:
        canonical["location_address"] = payload.location_address
    if payload.reverse_geocoded_address is not None:
        canonical["reverse_geocoded_address"] = payload.reverse_geocoded_address
    if payload.additional_issues:
        canonical["additional_issues"] = [
            {
                "category_id": item.category_id,
                "title": item.title,
                "priority": item.priority,
            }
            for item in payload.additional_issues
        ]
    encoded = json.dumps(
        canonical,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _find_by_citizen_idempotency_key(
    db: Session,
    *,
    citizen_user_id: str,
    idempotency_key: str,
) -> Grievance | None:
    return db.scalar(
        select(Grievance).where(
            Grievance.citizen_user_id == citizen_user_id,
            Grievance.idempotency_key == idempotency_key,
        )
    )


def _resolve_idempotency_collision(
    db: Session,
    existing: Grievance,
    *,
    citizen_user_id: str,
    request_hash: str,
) -> tuple[Grievance, bool]:
    if hmac.compare_digest(existing.idempotency_request_hash, request_hash):
        return existing, True
    record_business_failure_audit(
        db,
        action=AuditAction.GRIEVANCE_IDEMPOTENCY_CONFLICT,
        actor_type=AuditActorType.CITIZEN,
        actor_user_id=citizen_user_id,
        resource_type=AuditResourceType.GRIEVANCE,
        resource_id=None,
        outcome=AuditOutcome.DENIED,
        metadata={"outcome_reason": "payload_mismatch_409"},
    )
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Idempotency key already used with a different request payload.",
    )


def _confirmation_required_failure(
    *,
    citizen_id: str,
    input_language: str,
) -> DeferredGrievanceFailure:
    return DeferredGrievanceFailure(
        http_exc=HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Explicit citizen confirmation (confirm_submission=true) is required.",
        ),
        audit_kwargs={
            "action": AuditAction.GRIEVANCE_SUBMITTED,
            "actor_type": AuditActorType.CITIZEN,
            "actor_user_id": citizen_id,
            "resource_type": AuditResourceType.GRIEVANCE,
            "resource_id": None,
            "outcome": AuditOutcome.FAILURE,
            "metadata": {
                "input_language": input_language,
                "outcome_reason": "confirmation_required",
            },
        },
    )


def _idempotency_conflict_failure(citizen_id: str) -> DeferredGrievanceFailure:
    return DeferredGrievanceFailure(
        http_exc=HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency key already used with a different request payload.",
        ),
        audit_kwargs={
            "action": AuditAction.GRIEVANCE_IDEMPOTENCY_CONFLICT,
            "actor_type": AuditActorType.CITIZEN,
            "actor_user_id": citizen_id,
            "resource_type": AuditResourceType.GRIEVANCE,
            "resource_id": None,
            "outcome": AuditOutcome.DENIED,
            "metadata": {"outcome_reason": "payload_mismatch_409"},
        },
    )


def record_grievance_integrity_failure_audit(
    db: Session,
    *,
    citizen_id: str,
    input_language: str,
    policy: CategoryPolicy | None,
) -> None:
    """Persist an isolated FAILURE audit after an unexpected IntegrityError rollback."""
    record_business_failure_audit(
        db,
        action=AuditAction.GRIEVANCE_SUBMITTED,
        actor_type=AuditActorType.CITIZEN,
        actor_user_id=citizen_id,
        resource_type=AuditResourceType.GRIEVANCE,
        resource_id=None,
        outcome=AuditOutcome.FAILURE,
        policy_sensitive=policy.sensitive if policy is not None else None,
        policy_identity_hiding=policy.identity_hiding if policy is not None else None,
        has_grievance=False,
        metadata={
            "category_id": policy.category_id if policy is not None else None,
            "department_id": policy.responsible_department_id if policy is not None else None,
            "input_language": input_language,
            "outcome_reason": "integrity_error",
        },
    )


def stage_grievance_submission_in_tx(
    db: Session,
    *,
    citizen: User,
    cleaned_key: str,
    payload: GrievanceCreateRequest,
    request_hash: str | None = None,
    policy_capture: list[CategoryPolicy] | None = None,
) -> tuple[Grievance, bool, CategoryPolicy | None]:
    """Validate idempotency & policy, flush grievance + history + audit in an open TX.

    Callers manage locking, commit, and rollback; ``DeferredGrievanceFailure`` must be handled
    after rolling back and exiting ``sqlite_write_ctx``.
    """
    citizen_id = citizen.user_id
    if payload.confirm_submission is not True:
        raise _confirmation_required_failure(
            citizen_id=citizen_id,
            input_language=payload.input_language.value,
        )

    resolved_hash = (
        request_hash if request_hash is not None else compute_grievance_request_hash(payload)
    )

    # Check citizen-scoped idempotency BEFORE fetching current Category Master policy
    # so retries remain stable even if Category Master changes after submission.
    existing = _find_by_citizen_idempotency_key(
        db,
        citizen_user_id=citizen_id,
        idempotency_key=cleaned_key,
    )
    if existing is not None:
        if hmac.compare_digest(existing.idempotency_request_hash, resolved_hash):
            return existing, True, None
        raise _idempotency_conflict_failure(citizen_id)

    effective_resolution: EffectiveCategoryResolution | None = None
    normalized_answers: dict[str, Any] = {}

    try:
        active_ver = get_active_policy_version(db)
    except ActivePolicyNotFoundError as exc:
        raise DeferredGrievanceFailure(
            http_exc=HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="No active policy snapshot is configured.",
            ),
            audit_kwargs={
                "action": AuditAction.GRIEVANCE_SUBMITTED,
                "actor_type": AuditActorType.CITIZEN,
                "actor_user_id": citizen_id,
                "resource_type": AuditResourceType.GRIEVANCE,
                "resource_id": None,
                "outcome": AuditOutcome.FAILURE,
                "metadata": {
                    "input_language": payload.input_language.value,
                    "outcome_reason": "missing_active_policy",
                },
            },
        ) from exc

    has_policy_categories = (
        db.scalar(
            select(PolicyCategory.id)
            .where(PolicyCategory.policy_version_id == active_ver.version_id)
            .limit(1)
        )
        is not None
    )

    if has_policy_categories:
        try:
            effective_resolution = resolve_effective_policy_for_category(
                db,
                category_id=payload.category_id,
                taluka=payload.broad_location_taluka,
                version=active_ver,
            )
        except PolicyCategoryResolutionError as exc:
            raise DeferredGrievanceFailure(
                http_exc=HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"Unknown category_id '{payload.category_id}'.",
                ),
                audit_kwargs={
                    "action": AuditAction.GRIEVANCE_SUBMITTED,
                    "actor_type": AuditActorType.CITIZEN,
                    "actor_user_id": citizen_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": None,
                    "outcome": AuditOutcome.FAILURE,
                    "metadata": {
                        "input_language": payload.input_language.value,
                        "outcome_reason": "unknown_category",
                    },
                },
            ) from exc

        field_validation = validate_answers_against_active_policy(
            db,
            version=active_ver,
            resolution=effective_resolution,
            raw_answers=payload.answers_json,
        )
        if not field_validation.valid:
            raise DeferredGrievanceFailure(
                http_exc=HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail={
                        "message": "Dynamic policy field validation failed.",
                        "policy_version": active_ver.version_code,
                        "missing_fields": field_validation.missing_fields,
                        "field_errors": [
                            {
                                "field_id": err.field_id,
                                "prompt": err.prompt,
                                "error_code": err.error_code,
                                "message": err.message,
                            }
                            for err in field_validation.errors
                        ],
                    },
                ),
                audit_kwargs={
                    "action": AuditAction.GRIEVANCE_SUBMITTED,
                    "actor_type": AuditActorType.CITIZEN,
                    "actor_user_id": citizen_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": None,
                    "outcome": AuditOutcome.FAILURE,
                    "metadata": {
                        "category_id": effective_resolution.category_id,
                        "department_id": effective_resolution.department_id,
                        "input_language": payload.input_language.value,
                        "outcome_reason": "policy_field_validation_failed",
                    },
                },
            )
        normalized_answers = field_validation.normalized_answers
        routing_mode = (
            "HUMAN_REVIEW_REQUIRED"
            if effective_resolution.requires_human_review
            else "STANDARD_ELIGIBLE"
        )
        policy = CategoryPolicy(
            category_id=effective_resolution.category_id,
            category=effective_resolution.category,
            subcategory=effective_resolution.subcategory,
            responsible_department_id=effective_resolution.department_id,
            responsible_department=effective_resolution.department_name,
            default_assignee=effective_resolution.default_assignee,
            sla_days=effective_resolution.sla_days,
            sensitive=effective_resolution.sensitive,
            identity_hiding=effective_resolution.identity_hiding,
            default_priority=effective_resolution.default_priority,
            auto_resolution_allowed=effective_resolution.auto_resolution_allowed,
            policy_note=f"Policy {active_ver.version_code}",
            requires_human_review=effective_resolution.requires_human_review,
            auto_close_allowed=effective_resolution.auto_close_allowed,
            routing_mode=routing_mode,
        )
    else:
        try:
            policy = get_category_policy(db, payload.category_id)
        except CategoryNotFoundError as exc:
            raise DeferredGrievanceFailure(
                http_exc=HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"Unknown category_id '{payload.category_id}'.",
                ),
                audit_kwargs={
                    "action": AuditAction.GRIEVANCE_SUBMITTED,
                    "actor_type": AuditActorType.CITIZEN,
                    "actor_user_id": citizen_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": None,
                    "outcome": AuditOutcome.FAILURE,
                    "metadata": {
                        "input_language": payload.input_language.value,
                        "outcome_reason": "unknown_category",
                    },
                },
            ) from exc

    if policy_capture is not None:
        policy_capture.append(policy)

    initial_status = (
        GrievanceStatus.UNDER_HUMAN_REVIEW
        if policy.requires_human_review
        else GrievanceStatus.SUBMITTED
    )
    submitted_at = utc_now()
    sla_due_at = submitted_at + timedelta(days=policy.sla_days)

    grievance = Grievance(
        citizen_user_id=citizen_id,
        title=payload.title,
        complaint_text=payload.complaint_text,
        input_language=payload.input_language.value,
        broad_location_taluka=payload.broad_location_taluka,
        broad_location_locality=payload.broad_location_locality,
        location_source=payload.location_source.value if payload.location_source else None,
        latitude=payload.latitude,
        longitude=payload.longitude,
        location_accuracy_m=payload.location_accuracy_m,
        location_address=payload.location_address,
        reverse_geocoded_address=payload.reverse_geocoded_address,
        citizen_confirmed=payload.confirm_submission,
        category_id=policy.category_id,
        department_id=policy.responsible_department_id,
        policy_category=policy.category,
        policy_subcategory=policy.subcategory,
        policy_department_id=policy.responsible_department_id,
        policy_department_name=policy.responsible_department,
        policy_sla_days=policy.sla_days,
        policy_sensitive=policy.sensitive,
        policy_identity_hiding=policy.identity_hiding,
        policy_default_priority=policy.default_priority,
        policy_auto_resolution_allowed=policy.auto_resolution_allowed,
        policy_requires_human_review=policy.requires_human_review,
        policy_auto_close_allowed=policy.auto_close_allowed,
        policy_routing_mode=policy.routing_mode,
        policy_note=policy.policy_note,
        status=initial_status.value,
        priority=policy.default_priority,
        resolution_actor=None,
        ai_auto_closed=False,
        resolution_summary=None,
        reopened_count=0,
        created_at=submitted_at,
        sla_due_at=sla_due_at,
        updated_at=submitted_at,
        resolved_at=None,
        closed_at=None,
        idempotency_key=cleaned_key,
        idempotency_request_hash=resolved_hash,
    )

    db.add(grievance)
    db.flush()
    if effective_resolution is not None:
        db.add(
            GrievancePolicyState(
                grievance_id=grievance.grievance_id,
                effective_policy_version_id=effective_resolution.version_id,
                effective_policy_version_code=effective_resolution.version_code,
                effective_department_id=effective_resolution.department_id,
                effective_sla_days=effective_resolution.sla_days,
                effective_sla_due_at=sla_due_at,
                effective_requires_human_review=effective_resolution.requires_human_review,
                effective_evidence_mode=effective_resolution.evidence_mode,
                effective_escalation_hours=effective_resolution.escalation_hours,
                missing_required_fields_json=[],
                answers_json=normalized_answers,
                reconciled_at=submitted_at,
                updated_at=submitted_at,
            )
        )
    initial_summary = (
        "Grievance submitted and routed for human review."
        if initial_status == GrievanceStatus.UNDER_HUMAN_REVIEW
        else "Grievance submitted and confirmed by citizen."
    )
    db.add(
        GrievanceStatusHistory(
            grievance_id=grievance.grievance_id,
            from_status=None,
            to_status=initial_status.value,
            actor_type=HistoryActorType.CITIZEN.value,
            actor_user_id=citizen_id,
            citizen_summary=initial_summary,
            internal_note=None,
            outcome_summary=None,
            outcome_actor=None,
            outcome_at=None,
            created_at=submitted_at,
        )
    )
    add_success_audit(
        db,
        action=AuditAction.GRIEVANCE_SUBMITTED,
        actor_type=AuditActorType.CITIZEN,
        actor_user_id=citizen_id,
        resource_type=AuditResourceType.GRIEVANCE,
        resource_id=grievance.grievance_id,
        policy_sensitive=policy.sensitive,
        policy_identity_hiding=policy.identity_hiding,
        has_grievance=True,
        created_at=submitted_at,
        metadata={
            "category_id": policy.category_id,
            "department_id": policy.responsible_department_id,
            "initial_status": initial_status.value,
            "policy_sensitive": policy.sensitive,
            "policy_identity_hiding": policy.identity_hiding,
            "policy_requires_human_review": policy.requires_human_review,
            "policy_routing_mode": policy.routing_mode,
            "input_language": payload.input_language.value,
            "outcome_reason": "created",
        },
    )
    return grievance, False, policy


def resolve_secondary_issues_in_tx(
    db: Session,
    *,
    additional_issues: list[SecondaryIssueInput],
) -> list[dict[str, Any]]:
    """Validate and resolve citizen-confirmed secondary issues against active DB categories."""
    resolved: list[dict[str, Any]] = []
    for item in additional_issues:
        try:
            eff = resolve_effective_policy_for_category(db, category_id=item.category_id)
        except PolicyCategoryResolutionError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid secondary issue category '{item.category_id}': {exc}",
            ) from exc
        resolved.append(
            {
                "category_id": eff.category_id,
                "department_id": eff.department_id,
                "title": item.title.strip()[:200],
                "summary": f"{item.title.strip()} ({eff.category}: {eff.subcategory})",
                "sla_days": eff.sla_days,
            }
        )
    return resolved


def build_citizen_linked_tasks_dto(
    db: Session,
    grievance_id: str,
) -> list[CitizenLinkedTaskSummary]:
    """Return citizen-safe summaries of linked CrossDepartmentTask records (no officer PII)."""
    rows = list(
        db.scalars(
            select(CrossDepartmentTask)
            .where(CrossDepartmentTask.grievance_id == grievance_id)
            .order_by(CrossDepartmentTask.created_at.asc(), CrossDepartmentTask.subtask_id.asc())
        ).all()
    )
    if not rows:
        return []
    dept_ids = {r.current_department_id or r.secondary_department_id for r in rows}
    dept_names = {
        d.department_id: d.department_name
        for d in db.scalars(
            select(DepartmentDirectory).where(DepartmentDirectory.department_id.in_(dept_ids))
        ).all()
    }
    return [
        CitizenLinkedTaskSummary(
            subtask_id=r.subtask_id,
            category_id=r.secondary_category_id,
            department_id=r.current_department_id or r.secondary_department_id,
            department_name=dept_names.get(
                r.current_department_id or r.secondary_department_id,
                r.current_department_id or r.secondary_department_id,
            ),
            title=r.title or r.issue_summary[:120],
            status=r.status,
            due_at=r.due_at,
        )
        for r in rows
    ]


def submit_grievance(
    db: Session,
    *,
    citizen: User,
    idempotency_key: str | None,
    payload: GrievanceCreateRequest,
) -> tuple[Grievance, bool]:
    """Create a citizen grievance with idempotency-first ordering, policy snapshot, and audit.

    Returns ``(grievance, is_replay)``.
    """
    citizen_id = citizen.user_id
    if payload.confirm_submission is not True:
        failure = _confirmation_required_failure(
            citizen_id=citizen_id,
            input_language=payload.input_language.value,
        )
        assert failure.audit_kwargs is not None
        record_business_failure_audit(db, **failure.audit_kwargs)
        raise failure.http_exc

    cleaned_key = normalize_idempotency_key(idempotency_key)
    request_hash = compute_grievance_request_hash(payload)
    captured_policy: list[CategoryPolicy] = []

    try:
        with sqlite_write_ctx(db):
            grievance, is_replay, _ = stage_grievance_submission_in_tx(
                db,
                citizen=citizen,
                cleaned_key=cleaned_key,
                payload=payload,
                request_hash=request_hash,
                policy_capture=captured_policy,
            )
            if is_replay:
                return grievance, True
            resolved_secondary = resolve_secondary_issues_in_tx(
                db,
                additional_issues=payload.additional_issues,
            )
            from app.config import settings

            if settings.auto_assignment_on_submit:
                from app.services.autonomous_routing_service import run_autonomous_routing_for_grievance

                run_autonomous_routing_for_grievance(
                    db,
                    grievance=grievance,
                    confirmed_secondary_issues=resolved_secondary,
                )
            elif resolved_secondary:
                from app.services.autonomous_routing_service import create_secondary_cross_department_tasks

                create_secondary_cross_department_tasks(
                    db,
                    grievance=grievance,
                    primary_department_id=grievance.department_id,
                    secondary_issues=resolved_secondary,
                    assign_officers=False,
                )
            db.commit()
    except DeferredGrievanceFailure as exc:
        db.rollback()
        if exc.audit_kwargs is not None:
            record_business_failure_audit(db, **exc.audit_kwargs)
        raise exc.http_exc from None
    except IntegrityError as exc:
        db.rollback()
        raced = _find_by_citizen_idempotency_key(
            db,
            citizen_user_id=citizen_id,
            idempotency_key=cleaned_key,
        )
        if raced is not None:
            return _resolve_idempotency_collision(
                db,
                raced,
                citizen_user_id=citizen_id,
                request_hash=request_hash,
            )
        record_grievance_integrity_failure_audit(
            db,
            citizen_id=citizen_id,
            input_language=payload.input_language.value,
            policy=captured_policy[0] if captured_policy else None,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Grievance submission violated a database integrity constraint.",
        ) from exc

    db.refresh(grievance)
    return grievance, False


def list_citizen_grievances(
    db: Session,
    *,
    citizen_user_id: str,
    status_filter: GrievanceStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Grievance], int]:
    """List grievances belonging strictly to the authenticated citizen."""
    filters = [Grievance.citizen_user_id == citizen_user_id]
    if status_filter is not None:
        filters.append(Grievance.status == status_filter.value)

    total = int(
        db.scalar(select(func.count(Grievance.grievance_id)).where(*filters)) or 0
    )
    items = list(
        db.scalars(
            select(Grievance)
            .where(*filters)
            .order_by(Grievance.created_at.desc(), Grievance.grievance_id.asc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total


def get_citizen_grievance(
    db: Session,
    *,
    citizen_user_id: str,
    grievance_id: str,
) -> Grievance:
    """Fetch a single grievance owned by the authenticated citizen, else raise 404."""
    cleaned_id = normalize_grievance_id(grievance_id)
    grievance = db.scalar(
        select(Grievance).where(
            Grievance.grievance_id == cleaned_id,
            Grievance.citizen_user_id == citizen_user_id,
        )
    )
    if grievance is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Grievance not found.",
        )
    return grievance

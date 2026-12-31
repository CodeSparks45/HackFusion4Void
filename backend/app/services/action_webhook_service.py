"""Service layer for Phase 4.6 deterministic SLA alerts and persistent mock escalation.

All webhook dispatches are strictly simulated (no external HTTP requests, no
real government integrations, no citizen PII, and no mutation of grievance state).
"""

from datetime import datetime
import logging

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.sla_audit import (
    SLA_ACCESS_DENIED_ACTION,
    SLA_ESCALATION_DISPATCHED_ACTION,
    SlaAccessDeniedMetadata,
    SlaEscalationDispatchedMetadata,
    ensure_sla_audit_schemas_registered,
)
from app.ai.sla_engine import (
    SLA_RISK_SEVERITY_ORDER,
    SlaRiskLevel,
    calculate_grievance_sla_status,
)
from app.core.correlation import get_correlation_id
from app.db.types import utc_now
from app.models.audit_log import AuditActorType, AuditOutcome, AuditResourceType
from app.models.department import DepartmentDirectory
from app.models.grievance import Grievance, GrievanceStatus
from app.models.sla_escalation import (
    SlaDispatchOutcome,
    SlaEscalation,
    SlaEscalationActionType,
    SlaEscalationStatus,
)
from app.models.user import User, UserRole
from app.schemas.sla import (
    SlaAlertItemResponse,
    SlaAlertListResponse,
    SlaEscalationResponse,
)
from app.services.audit_service import add_success_audit, record_business_failure_audit
from app.services.lifecycle_service import _lock_ctx

logger = logging.getLogger(__name__)

# Active lifecycle states eligible for SLA monitoring and mock escalation.
ACTIVE_SLA_STATUSES: frozenset[str] = frozenset(
    {
        GrievanceStatus.SUBMITTED.value,
        GrievanceStatus.UNDER_HUMAN_REVIEW.value,
        GrievanceStatus.ASSIGNED.value,
        GrievanceStatus.IN_PROGRESS.value,
        GrievanceStatus.DISPUTED.value,
        GrievanceStatus.REOPENED.value,
    }
)


class _SlaAccessDeniedError(Exception):
    """Internal sentinel allowing lock exit & rollback before persisting denial audits."""

    def __init__(self, *, department_id: str | None, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.department_id = department_id
        self.reason = reason
        self.detail = detail


def _actor_type(user: User) -> AuditActorType:
    return AuditActorType.ADMIN if user.role == UserRole.ADMIN.value else AuditActorType.OFFICER


def _is_protected(grievance: Grievance) -> bool:
    return bool(grievance.policy_sensitive or grievance.policy_identity_hiding)


def _check_grievance_access(*, user: User, grievance: Grievance) -> None:
    if user.role == UserRole.ADMIN.value:
        return
    if grievance.department_id != user.department_id:
        raise _SlaAccessDeniedError(
            department_id=grievance.department_id,
            reason="cross_department_denied",
            detail="Officers cannot access SLA actions for another department's grievance.",
        )
    if _is_protected(grievance) and not user.can_handle_sensitive:
        raise _SlaAccessDeniedError(
            department_id=grievance.department_id,
            reason="sensitive_clearance_required",
            detail="Sensitive grievance clearance is required for this grievance.",
        )


def _raise_access_denied(
    db: Session,
    *,
    user: User,
    exc: _SlaAccessDeniedError,
) -> None:
    """Roll back and record denial audit strictly outside any SQLite write lock."""
    ensure_sla_audit_schemas_registered()
    db.rollback()
    record_business_failure_audit(
        db,
        action=SLA_ACCESS_DENIED_ACTION,
        actor_type=_actor_type(user),
        actor_user_id=user.user_id,
        resource_type=AuditResourceType.GRIEVANCE,
        resource_id=None,
        outcome=AuditOutcome.DENIED,
        correlation_id=get_correlation_id(),
        metadata=SlaAccessDeniedMetadata(
            actor_role=user.role,
            department_id=exc.department_id,
            outcome_reason=exc.reason,  # type: ignore[arg-type]
        ),
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=exc.detail,
    ) from exc


def list_sla_alerts(
    db: Session,
    *,
    user: User,
    department_id: str | None = None,
    min_risk: SlaRiskLevel | None = None,
    now_utc: datetime | None = None,
) -> SlaAlertListResponse:
    """Return active RBAC-scoped SLA alerts sorted most-severe-first without mutating state."""
    if (
        user.role == UserRole.OFFICER.value
        and department_id is not None
        and department_id != user.department_id
    ):
        _raise_access_denied(
            db,
            user=user,
            exc=_SlaAccessDeniedError(
                department_id=department_id,
                reason="cross_department_denied",
                detail="Officers cannot query SLA alerts for another department.",
            ),
        )

    stmt = select(Grievance).where(Grievance.status.in_(sorted(ACTIVE_SLA_STATUSES)))
    if user.role == UserRole.OFFICER.value:
        stmt = stmt.where(Grievance.department_id == user.department_id)
        if not user.can_handle_sensitive:
            stmt = stmt.where(
                Grievance.policy_sensitive.is_(False),
                Grievance.policy_identity_hiding.is_(False),
            )
    elif department_id is not None:
        stmt = stmt.where(Grievance.department_id == department_id)

    grievances = list(db.scalars(stmt).all())
    current_utc = now_utc or utc_now()

    active_esc_ids: set[str] = set()
    if grievances:
        gids = [g.grievance_id for g in grievances]
        active_esc_ids = set(
            db.scalars(
                select(SlaEscalation.grievance_id).where(
                    SlaEscalation.grievance_id.in_(gids),
                    SlaEscalation.action_type == SlaEscalationActionType.SLA_ESCALATION.value,
                    SlaEscalation.status == SlaEscalationStatus.ACTIVE.value,
                )
            ).all()
        )

    items: list[SlaAlertItemResponse] = []
    skipped_invalid = 0
    risk_counts: dict[str, int] = {lvl.value: 0 for lvl in SlaRiskLevel}

    for g in grievances:
        try:
            assessment = calculate_grievance_sla_status(
                db,
                g,
                now_utc=current_utc,
            )
        except ValueError:
            skipped_invalid += 1
            logger.warning(
                "sla_alert_skipped_invalid_record grievance_id=%s department_id=%s",
                g.grievance_id,
                g.department_id,
            )
            continue

        risk_counts[assessment.risk_level.value] = (
            risk_counts.get(assessment.risk_level.value, 0) + 1
        )
        if (
            min_risk is not None
            and SLA_RISK_SEVERITY_ORDER[assessment.risk_level] < SLA_RISK_SEVERITY_ORDER[min_risk]
        ):
            continue

        items.append(
            SlaAlertItemResponse(
                grievance_id=g.grievance_id,
                title=g.title,
                category_id=g.category_id,
                department_id=g.department_id,
                status=g.status,
                priority=g.priority,
                broad_location_taluka=g.broad_location_taluka,
                policy_sensitive=g.policy_sensitive,
                policy_identity_hiding=g.policy_identity_hiding,
                created_at=g.created_at,
                sla_due_at=g.sla_due_at,
                elapsed_hours=assessment.elapsed_hours,
                remaining_hours=assessment.remaining_hours,
                utilization_ratio=assessment.utilization_ratio,
                risk_level=assessment.risk_level,
                recommended_action=assessment.recommended_action,
                has_active_escalation=(g.grievance_id in active_esc_ids),
            )
        )

    # Sort deterministically: most severe risk first, then highest utilization, then oldest due date.
    items.sort(
        key=lambda item: (
            -SLA_RISK_SEVERITY_ORDER[item.risk_level],
            -item.utilization_ratio,
            item.sla_due_at,
            item.grievance_id,
        )
    )
    return SlaAlertListResponse(
        items=items,
        total=len(items),
        skipped_invalid_records=skipped_invalid,
        risk_counts=risk_counts,
    )


def dispatch_mock_sla_escalation(
    db: Session,
    *,
    user: User,
    grievance_id: str,
    now_utc: datetime | None = None,
) -> SlaEscalationResponse:
    """Persist and audit a simulated mock SLA escalation without modifying grievance lifecycle."""
    ensure_sla_audit_schemas_registered()
    correlation_id = get_correlation_id()
    current_utc = now_utc or utc_now()
    denied_exc: _SlaAccessDeniedError | None = None

    with _lock_ctx(db):
        try:
            grievance = db.scalar(
                select(Grievance)
                .where(Grievance.grievance_id == grievance_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if grievance is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Grievance '{grievance_id}' not found.",
                )
            _check_grievance_access(user=user, grievance=grievance)
        except _SlaAccessDeniedError as exc:
            denied_exc = exc
        else:
            if grievance.status not in ACTIVE_SLA_STATUSES:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"Grievance in status '{grievance.status}' is not eligible "
                        "for SLA escalation."
                    ),
                )

            try:
                assessment = calculate_grievance_sla_status(
                    db,
                    grievance,
                    now_utc=current_utc,
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=f"Cannot compute SLA status for escalation: {exc}",
                ) from exc

            existing = db.scalar(
                select(SlaEscalation).where(
                    SlaEscalation.grievance_id == grievance.grievance_id,
                    SlaEscalation.action_type == SlaEscalationActionType.SLA_ESCALATION.value,
                    SlaEscalation.status == SlaEscalationStatus.ACTIVE.value,
                )
            )
            if existing is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An active SLA escalation already exists for this grievance.",
                )

            dept = db.get(DepartmentDirectory, grievance.department_id)
            mock_webhook_id = (
                dept.mock_webhook_id if dept is not None else f"mock-wh-{grievance.department_id}"
            )

            escalation = SlaEscalation(
                grievance_id=grievance.grievance_id,
                department_id=grievance.department_id,
                action_type=SlaEscalationActionType.SLA_ESCALATION.value,
                status=SlaEscalationStatus.ACTIVE.value,
                risk_level=assessment.risk_level.value,
                mock_webhook_id=mock_webhook_id,
                is_mock_dispatch=True,
                dispatch_outcome=SlaDispatchOutcome.MOCK_DISPATCHED.value,
                triggered_by_user_id=user.user_id,
                created_at=current_utc,
            )
            db.add(escalation)
            db.flush()

            if assessment.remaining_hours < 0.0:
                from app.services.escalation_timer_service import (
                    EscalationTriggerType,
                    advance_escalation_level,
                )

                advance_escalation_level(
                    db,
                    grievance_id=grievance.grievance_id,
                    trigger_type=EscalationTriggerType.SLA_MISSED,
                    trigger_id=f"sla-missed:{escalation.escalation_id}",
                    actor_user_id=None,
                    actor_type=AuditActorType.SYSTEM,
                    now_utc=current_utc,
                    commit=False,
                )

            from app.services.notification_service import emit_notification

            emit_notification(
                db,
                recipient_user_id=None,
                recipient_role=UserRole.ADMIN.value,
                grievance_id=grievance.grievance_id,
                notification_type="MANUAL_ESCALATION_ALERT",
                title=f"Escalation Triggered: {grievance.grievance_id[:8]} ({assessment.risk_level.value})",
                message=(
                    f"{user.full_name} ({user.role}) escalated grievance in {grievance.department_id} "
                    f"(risk={assessment.risk_level.value})."
                ),
                metadata={
                    "escalation_id": escalation.escalation_id,
                    "department_id": grievance.department_id,
                    "risk_level": assessment.risk_level.value,
                    "triggered_by": user.full_name,
                    "requires_action": True,
                },
            )

            add_success_audit(
                db,
                action=SLA_ESCALATION_DISPATCHED_ACTION,
                actor_type=_actor_type(user),
                actor_user_id=user.user_id,
                resource_type=AuditResourceType.GRIEVANCE,
                resource_id=grievance.grievance_id,
                correlation_id=correlation_id,
                policy_sensitive=grievance.policy_sensitive,
                policy_identity_hiding=grievance.policy_identity_hiding,
                metadata=SlaEscalationDispatchedMetadata(
                    escalation_id=escalation.escalation_id,
                    grievance_id=grievance.grievance_id,
                    department_id=grievance.department_id,
                    risk_level=assessment.risk_level.value,  # type: ignore[arg-type]
                    mock_webhook_id=mock_webhook_id,
                    is_mock_dispatch=True,
                    dispatch_outcome="MOCK_DISPATCHED",
                    outcome_reason="mock_dispatched",
                ),
            )
            try:
                db.commit()
            except IntegrityError as exc:
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An active SLA escalation already exists for this grievance.",
                ) from exc

            db.refresh(escalation)
            logger.info(
                "mock_sla_escalation_dispatched escalation_id=%s grievance_id=%s dept=%s "
                "risk=%s mock_webhook_id=%s",
                escalation.escalation_id,
                escalation.grievance_id,
                escalation.department_id,
                escalation.risk_level,
                escalation.mock_webhook_id,
            )
            return SlaEscalationResponse(
                escalation_id=escalation.escalation_id,
                grievance_id=escalation.grievance_id,
                department_id=escalation.department_id,
                action_type=SlaEscalationActionType(escalation.action_type),
                status=SlaEscalationStatus(escalation.status),
                risk_level=SlaRiskLevel(escalation.risk_level),
                mock_webhook_id=escalation.mock_webhook_id,
                is_mock_dispatch=True,
                dispatch_outcome=SlaDispatchOutcome(escalation.dispatch_outcome),
                triggered_by_user_id=escalation.triggered_by_user_id,
                grievance_status_unchanged=True,
                created_at=escalation.created_at,
            )

    assert denied_exc is not None
    _raise_access_denied(db, user=user, exc=denied_exc)
    raise AssertionError("unreachable")  # pragma: no cover

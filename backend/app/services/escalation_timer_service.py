"""Deterministic V4 escalation timer engine (Extension 1 Phase 8).

Implements the exact rules from HackFusion 4.0 Extensions 1 README / V4 fixtures:
- `escalation_hours` format: "<supervisor_hours>|<senior_hours>" (positive integers).
- Official default for earlier versions (V1-V3 / legacy): "24|12".
- Ladder: DUTY_OFFICER (0) -> SUPERVISOR (1) -> SENIOR_OFFICER (2).
- On a DISPUTE or SLA_MISSED trigger, advance one level and start a new timer from the
  evaluation timestamp without resetting grievance.created_at or erasing earlier deadlines.
- If already at SENIOR_OFFICER (level 2) and deadline is missed, flag for human intervention.
- Each (grievance_id, trigger_type, trigger_id) trigger is processed at most once.
- Reads strictly from the grievance's stored GrievancePolicyState (never global ACTIVE policy).
- Zero new migrations: persists advancement history in append-only grievance_policy_reconciliations.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import hashlib
import re

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import sqlite_write_ctx
from app.db.types import utc_now
from app.models.audit_log import AuditActorType, AuditResourceType
from app.models.autonomous_routing import SystemNotification
from app.models.grievance import Grievance, GrievanceStatus
from app.models.grievance_assignment import (
    AssignmentActorType,
    AssignmentEndedReason,
    GrievanceAssignment,
)
from app.models.policy_version import GrievancePolicyReconciliation, GrievancePolicyState
from app.models.user import OfficerLevel, User, UserRole
from app.schemas.audit import AuditMetadataBase, register_audit_event_schema
from app.services.audit_service import add_success_audit

DEFAULT_ESCALATION_HOURS = "24|12"
_ESCALATION_HOURS_RE = re.compile(r"^(\d+)\|(\d+)$")
_ESCALATION_AUDIT_ACTION = "SLA_ESCALATION_ADVANCED"

_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        GrievanceStatus.RESOLVED.value,
        GrievanceStatus.CLOSED.value,
        GrievanceStatus.REJECTED.value,
    }
)


class EscalationLevel(int, Enum):
    DUTY_OFFICER = 0
    SUPERVISOR = 1
    SENIOR_OFFICER = 2


class EscalationTriggerType(str, Enum):
    DISPUTE = "DISPUTE"
    SLA_MISSED = "SLA_MISSED"


_LEVEL_LABELS: dict[int, str] = {
    EscalationLevel.DUTY_OFFICER.value: "DUTY_OFFICER",
    EscalationLevel.SUPERVISOR.value: "SUPERVISOR",
    EscalationLevel.SENIOR_OFFICER.value: "SENIOR_OFFICER",
}


@dataclass(frozen=True)
class EscalationWindows:
    supervisor_hours: int
    senior_hours: int
    raw: str
    is_default: bool


@dataclass(frozen=True)
class EscalationTimerStatus:
    grievance_id: str
    policy_version_code: str | None
    is_legacy_default: bool
    windows: EscalationWindows
    current_level: int
    current_level_label: str
    current_deadline_at: datetime
    is_overdue: bool
    needs_human_intervention: bool
    is_terminal: bool
    deadline_history: list[datetime]


@dataclass(frozen=True)
class EscalationAdvanceResult:
    grievance_id: str
    advanced: bool
    duplicate_skipped: bool
    flagged_human_intervention: bool
    from_level: int
    to_level: int
    previous_deadline_at: datetime
    new_deadline_at: datetime
    trigger_type: str
    trigger_key: str
    policy_version_code: str | None
    windows: EscalationWindows
    assigned_officer_user_id: str | None = None
    notification_id: str | None = None


class _EscalationAuditMetadata(AuditMetadataBase):
    """Privacy-safe metadata for escalation timer transitions."""

    policy_version: str | None = None
    from_level: int
    to_level: int
    trigger_type: str
    supervisor_hours: int
    senior_hours: int
    needs_human_intervention: bool
    outcome_reason: str


def _build_escalation_summary(meta: AuditMetadataBase, outcome) -> str:
    assert isinstance(meta, _EscalationAuditMetadata)
    return (
        f"SLA escalation {outcome.value.lower()} "
        f"(trigger={meta.trigger_type}, level={meta.from_level}->{meta.to_level}, "
        f"human_intervention={meta.needs_human_intervention}, reason={meta.outcome_reason})."
    )


_SCHEMA_REGISTERED = False


def _ensure_escalation_audit_schema() -> None:
    global _SCHEMA_REGISTERED
    if _SCHEMA_REGISTERED:
        return
    register_audit_event_schema(
        _ESCALATION_AUDIT_ACTION,
        _EscalationAuditMetadata,
        summary_builder=_build_escalation_summary,
    )
    _SCHEMA_REGISTERED = True


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_escalation_hours(raw: str | None) -> EscalationWindows:
    """Parse '<supervisor_hours>|<senior_hours>' or apply documented '24|12' default for pre-V4."""
    if raw is None or not raw.strip():
        return EscalationWindows(
            supervisor_hours=24,
            senior_hours=12,
            raw=DEFAULT_ESCALATION_HOURS,
            is_default=True,
        )
    cleaned = raw.strip()
    match = _ESCALATION_HOURS_RE.match(cleaned)
    if not match:
        raise ValueError(
            f"Invalid escalation_hours '{raw}': expected '<supervisor_hours>|<senior_hours>'."
        )
    sup_h = int(match.group(1))
    sen_h = int(match.group(2))
    if sup_h <= 0 or sen_h <= 0:
        raise ValueError(
            f"Invalid escalation_hours '{raw}': both supervisor and senior hours must be positive integers."
        )
    return EscalationWindows(
        supervisor_hours=sup_h,
        senior_hours=sen_h,
        raw=f"{sup_h}|{sen_h}",
        is_default=False,
    )


def _build_trigger_tag(trigger_type: EscalationTriggerType, trigger_id: str) -> str:
    cleaned = trigger_id.strip()
    if not cleaned:
        raise ValueError("trigger_id must not be blank.")
    digest = hashlib.sha256(f"{trigger_type.value}:{cleaned}".encode("utf-8")).hexdigest()
    return f"esc:{trigger_type.value}:{digest}"


def _extract_escalation_history(
    db: Session,
    grievance_id: str,
) -> tuple[int, bool, list[GrievancePolicyReconciliation]]:
    """Derive current level, human-intervention flag, and chronological escalation records."""
    rows = list(
        db.scalars(
            select(GrievancePolicyReconciliation)
            .where(
                GrievancePolicyReconciliation.grievance_id == grievance_id,
                GrievancePolicyReconciliation.reconciliation_reason.like("escalation:%"),
            )
            .order_by(
                GrievancePolicyReconciliation.created_at.asc(),
                GrievancePolicyReconciliation.reconciliation_id.asc(),
            )
        ).all()
    )
    level = EscalationLevel.DUTY_OFFICER.value
    flagged = False
    for row in rows:
        reason = row.reconciliation_reason or ""
        if "human_intervention_flagged" in reason:
            flagged = True
        elif "->1" in reason:
            level = max(level, EscalationLevel.SUPERVISOR.value)
        elif "->2" in reason:
            level = max(level, EscalationLevel.SENIOR_OFFICER.value)
    return level, flagged, rows


def _base_sla_deadline(grievance: Grievance, state: GrievancePolicyState | None) -> datetime:
    if state is not None and state.effective_sla_due_at is not None:
        return _ensure_utc(state.effective_sla_due_at)
    return _ensure_utc(grievance.sla_due_at)


def evaluate_escalation_state(
    db: Session,
    grievance_id: str,
    *,
    now_utc: datetime | None = None,
) -> EscalationTimerStatus:
    """Compute current V4 escalation level, deadline, overdue flag, and preserved timeline."""
    grievance = db.get(Grievance, grievance_id)
    if grievance is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Grievance not found.",
        )

    state = db.get(GrievancePolicyState, grievance.grievance_id)
    windows = parse_escalation_hours(state.effective_escalation_hours if state else None)
    level, flagged, esc_rows = _extract_escalation_history(db, grievance.grievance_id)

    base_due = _base_sla_deadline(grievance, state)
    deadline_history: list[datetime] = [
        _ensure_utc(esc_rows[0].previous_due_at) if esc_rows else base_due
    ]
    current_due = base_due
    for row in esc_rows:
        pd = _ensure_utc(row.previous_due_at)
        if pd not in deadline_history:
            deadline_history.append(pd)
        nd = _ensure_utc(row.new_due_at)
        if nd not in deadline_history:
            deadline_history.append(nd)
        current_due = nd

    now = _ensure_utc(now_utc) if now_utc is not None else _ensure_utc(utc_now())
    is_terminal = grievance.status in _TERMINAL_STATUSES
    is_overdue = (not is_terminal) and (now > current_due)

    return EscalationTimerStatus(
        grievance_id=grievance.grievance_id,
        policy_version_code=state.effective_policy_version_code if state else None,
        is_legacy_default=(state is None) or windows.is_default,
        windows=windows,
        current_level=level,
        current_level_label=_LEVEL_LABELS[level],
        current_deadline_at=current_due,
        is_overdue=is_overdue,
        needs_human_intervention=flagged,
        is_terminal=is_terminal,
        deadline_history=deadline_history,
    )


def _reassign_on_escalation(
    db: Session,
    *,
    grievance: Grievance,
    dept_id: str,
    to_level: int,
    trigger_type: EscalationTriggerType,
    now: datetime,
) -> str | None:
    """Reassign to another eligible officer in the same department when available."""
    active_assignments = list(
        db.scalars(
            select(GrievanceAssignment).where(
                GrievanceAssignment.grievance_id == grievance.grievance_id,
                GrievanceAssignment.is_active.is_(True),
            )
        ).all()
    )
    current_officer_id = active_assignments[0].officer_user_id if active_assignments else None
    is_protected = bool(grievance.policy_sensitive or grievance.policy_identity_hiding)

    candidates_stmt = (
        select(User)
        .where(
            User.role == UserRole.OFFICER.value,
            User.is_active.is_(True),
            User.department_id == dept_id,
        )
        .order_by(User.created_at.asc(), User.user_id.asc())
    )
    if is_protected:
        candidates_stmt = candidates_stmt.where(User.can_handle_sensitive.is_(True))
    if current_officer_id is not None:
        candidates_stmt = candidates_stmt.where(User.user_id != current_officer_id)

    # Escalation moves the case UP: a supervisor level takes it first, a senior officer takes
    # the final level. If no supervisor exists, a senior may take the supervisor step.
    wanted_levels = (
        [OfficerLevel.SUPERVISOR.value, OfficerLevel.SENIOR.value]
        if to_level == EscalationLevel.SUPERVISOR.value
        else [OfficerLevel.SENIOR.value]
    )
    new_officer = None
    for wanted in wanted_levels:
        new_officer = db.scalar(candidates_stmt.where(User.officer_level == wanted))
        if new_officer is not None:
            break
    if new_officer is None:
        # No officer of the right level is available. Keep the current owner and let the
        # notification go to an admin so a person decides who takes over.
        return None

    for row in active_assignments:
        row.is_active = False
        row_assigned = _ensure_utc(row.assigned_at)
        row.ended_at = now if now >= row_assigned else row_assigned
        row.ended_by_user_id = None
        row.ended_reason = AssignmentEndedReason.REASSIGNED.value
    db.flush()

    db.add(
        GrievanceAssignment(
            grievance_id=grievance.grievance_id,
            officer_user_id=new_officer.user_id,
            department_id=dept_id,
            assigned_by_user_id=None,
            assigned_by_actor_type=AssignmentActorType.AI_SYSTEM.value,
            assignment_reason=(
                f"Escalated to {_LEVEL_LABELS[to_level]} ({trigger_type.value})"
            ),
            is_active=True,
            assigned_at=now,
        )
    )
    return new_officer.user_id


def _emit_escalation_notification(
    db: Session,
    *,
    grievance: Grievance,
    recipient_user_id: str | None,
    to_level: int,
    trigger_type: EscalationTriggerType,
    trigger_tag: str,
    new_due: datetime,
    flagged: bool,
    now: datetime,
) -> str:
    """Create one mock/in-app SystemNotification for the escalated owner or supervisor role."""
    if flagged:
        notif_type = "HUMAN_INTERVENTION_REQUIRED"
        recipient_role = UserRole.ADMIN.value
        target_user_id = db.scalar(
            select(User.user_id)
            .where(User.role == UserRole.ADMIN.value, User.is_active.is_(True))
            .order_by(User.created_at.asc(), User.user_id.asc())
        )
        title = "Human intervention required: top-level SLA missed"
        message = (
            f"Grievance {grievance.grievance_id} missed its {_LEVEL_LABELS[to_level]} "
            "deadline and requires human intervention."
        )
    else:
        notif_type = "SLA_ESCALATION"
        recipient_role = (
            UserRole.OFFICER.value if recipient_user_id is not None else UserRole.ADMIN.value
        )
        target_user_id = recipient_user_id or db.scalar(
            select(User.user_id)
            .where(User.role == UserRole.ADMIN.value, User.is_active.is_(True))
            .order_by(User.created_at.asc(), User.user_id.asc())
        )
        title = f"Grievance escalated to {_LEVEL_LABELS[to_level]}"
        message = (
            f"Grievance {grievance.grievance_id} escalated via {trigger_type.value} to "
            f"{_LEVEL_LABELS[to_level]}. Next deadline: {new_due.isoformat()}."
        )

    notif = SystemNotification(
        recipient_user_id=target_user_id,
        recipient_role=recipient_role,
        grievance_id=grievance.grievance_id,
        notification_type=notif_type,
        title=title,
        message=message,
        metadata_json={
            "trigger_key": trigger_tag,
            "trigger_type": trigger_type.value,
            "level": to_level,
            "level_label": _LEVEL_LABELS[to_level],
            "new_deadline_at": new_due.isoformat(),
            "needs_human_intervention": flagged,
            "is_mock": True,
        },
        is_read=False,
        created_at=now,
    )
    db.add(notif)
    db.flush()
    return notif.notification_id


def advance_escalation_level(
    db: Session,
    *,
    grievance_id: str,
    trigger_type: EscalationTriggerType,
    trigger_id: str,
    actor_user_id: str | None = None,
    actor_type: AuditActorType = AuditActorType.SYSTEM,
    now_utc: datetime | None = None,
    commit: bool = True,
) -> EscalationAdvanceResult:
    """Idempotently advance a grievance one escalation level or flag top-level human intervention."""
    _ensure_escalation_audit_schema()
    trigger_tag = _build_trigger_tag(trigger_type, trigger_id)
    now = _ensure_utc(now_utc) if now_utc is not None else _ensure_utc(utc_now())

    def _run() -> EscalationAdvanceResult:
        grievance = db.scalar(
            select(Grievance)
            .where(Grievance.grievance_id == grievance_id)
            .with_for_update()
        )
        if grievance is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grievance not found.",
            )

        state = db.scalar(
            select(GrievancePolicyState)
            .where(GrievancePolicyState.grievance_id == grievance.grievance_id)
            .with_for_update()
        )
        windows = parse_escalation_hours(state.effective_escalation_hours if state else None)
        level, flagged, esc_rows = _extract_escalation_history(db, grievance.grievance_id)
        base_due = _base_sla_deadline(grievance, state)
        current_due = _ensure_utc(esc_rows[-1].new_due_at) if esc_rows else base_due

        # Deduplicate identical trigger strictly once
        existing_trigger = db.scalar(
            select(GrievancePolicyReconciliation).where(
                GrievancePolicyReconciliation.grievance_id == grievance.grievance_id,
                GrievancePolicyReconciliation.activation_request_id == trigger_tag,
            )
        )
        if existing_trigger is not None:
            return EscalationAdvanceResult(
                grievance_id=grievance.grievance_id,
                advanced=False,
                duplicate_skipped=True,
                flagged_human_intervention=flagged,
                from_level=level,
                to_level=level,
                previous_deadline_at=_ensure_utc(existing_trigger.previous_due_at),
                new_deadline_at=_ensure_utc(existing_trigger.new_due_at),
                trigger_type=trigger_type.value,
                trigger_key=trigger_tag,
                policy_version_code=state.effective_policy_version_code if state else None,
                windows=windows,
            )

        if grievance.status in _TERMINAL_STATUSES:
            return EscalationAdvanceResult(
                grievance_id=grievance.grievance_id,
                advanced=False,
                duplicate_skipped=False,
                flagged_human_intervention=flagged,
                from_level=level,
                to_level=level,
                previous_deadline_at=current_due,
                new_deadline_at=current_due,
                trigger_type=trigger_type.value,
                trigger_key=trigger_tag,
                policy_version_code=state.effective_policy_version_code if state else None,
                windows=windows,
            )

        if trigger_type == EscalationTriggerType.SLA_MISSED and now <= current_due:
            return EscalationAdvanceResult(
                grievance_id=grievance.grievance_id,
                advanced=False,
                duplicate_skipped=False,
                flagged_human_intervention=flagged,
                from_level=level,
                to_level=level,
                previous_deadline_at=current_due,
                new_deadline_at=current_due,
                trigger_type=trigger_type.value,
                trigger_key=trigger_tag,
                policy_version_code=state.effective_policy_version_code if state else None,
                windows=windows,
            )

        eff_dept = state.effective_department_id if state else grievance.department_id
        eff_sla_days = int(state.effective_sla_days) if state else int(grievance.policy_sla_days)
        eff_ver = state.effective_policy_version_code if state else "LEGACY"

        if level == EscalationLevel.DUTY_OFFICER.value:
            to_level = EscalationLevel.SUPERVISOR.value
            new_due = now + timedelta(hours=windows.supervisor_hours)
            new_flagged = flagged
            reason = f"escalation:{trigger_type.value}:level={level}->{to_level}"
            outcome_reason = "escalated_to_supervisor"
        elif level == EscalationLevel.SUPERVISOR.value:
            to_level = EscalationLevel.SENIOR_OFFICER.value
            new_due = now + timedelta(hours=windows.senior_hours)
            new_flagged = flagged
            reason = f"escalation:{trigger_type.value}:level={level}->{to_level}"
            outcome_reason = "escalated_to_senior_officer"
        else:
            to_level = EscalationLevel.SENIOR_OFFICER.value
            new_due = current_due
            new_flagged = True
            reason = f"escalation:{trigger_type.value}:human_intervention_flagged"
            outcome_reason = "human_intervention_flagged"

        # Persist next deadline on effective policy state without touching immutable grievance fields
        if state is not None and to_level != level:
            state.effective_sla_due_at = new_due
            state.updated_at = now

        assigned_officer_id: str | None = None
        if to_level != level:
            assigned_officer_id = _reassign_on_escalation(
                db,
                grievance=grievance,
                dept_id=eff_dept,
                to_level=to_level,
                trigger_type=trigger_type,
                now=now,
            )

        notif_id = _emit_escalation_notification(
            db,
            grievance=grievance,
            recipient_user_id=assigned_officer_id,
            to_level=to_level,
            trigger_type=trigger_type,
            trigger_tag=trigger_tag,
            new_due=new_due,
            flagged=new_flagged,
            now=now,
        )

        db.add(
            GrievancePolicyReconciliation(
                grievance_id=grievance.grievance_id,
                policy_version_before=eff_ver,
                policy_version_after=eff_ver,
                previous_department_id=eff_dept,
                new_department_id=eff_dept,
                previous_sla_days=eff_sla_days,
                new_sla_days=eff_sla_days,
                previous_due_at=current_due,
                new_due_at=new_due,
                missing_fields_json=list(state.missing_required_fields_json or []) if state else [],
                reconciliation_reason=reason,
                activation_request_id=trigger_tag,
                actor_user_id=actor_user_id,
            )
        )

        # Ensure audit_actor_user_consistency constraint is always respected
        effective_actor_type = actor_type if actor_user_id is not None else AuditActorType.SYSTEM
        effective_actor_id = actor_user_id if effective_actor_type != AuditActorType.SYSTEM else None

        add_success_audit(
            db,
            action=_ESCALATION_AUDIT_ACTION,
            actor_type=effective_actor_type,
            actor_user_id=effective_actor_id,
            resource_type=AuditResourceType.GRIEVANCE,
            resource_id=grievance.grievance_id,
            policy_sensitive=bool(grievance.policy_sensitive),
            policy_identity_hiding=bool(grievance.policy_identity_hiding),
            has_grievance=True,
            metadata={
                "policy_version": state.effective_policy_version_code if state else None,
                "from_level": level,
                "to_level": to_level,
                "trigger_type": trigger_type.value,
                "supervisor_hours": windows.supervisor_hours,
                "senior_hours": windows.senior_hours,
                "needs_human_intervention": new_flagged,
                "outcome_reason": outcome_reason,
            },
        )
        if commit:
            db.commit()
        else:
            db.flush()

        return EscalationAdvanceResult(
            grievance_id=grievance.grievance_id,
            advanced=(to_level != level),
            duplicate_skipped=False,
            flagged_human_intervention=new_flagged,
            from_level=level,
            to_level=to_level,
            previous_deadline_at=current_due,
            new_deadline_at=new_due,
            trigger_type=trigger_type.value,
            trigger_key=trigger_tag,
            policy_version_code=state.effective_policy_version_code if state else None,
            windows=windows,
            assigned_officer_user_id=assigned_officer_id,
            notification_id=notif_id,
        )

    if commit:
        with sqlite_write_ctx(db):
            return _run()
    return _run()

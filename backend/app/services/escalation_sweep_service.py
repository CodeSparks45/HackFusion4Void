"""Extension 7: find missed deadlines, escalate each one once, and build one timeline per case.

The ladder itself (duty officer -> supervisor -> senior officer -> human intervention) lives in
`escalation_timer_service`. This module adds the two pieces around it:

* `sweep_missed_deadlines` looks at every open case and fires one SLA_MISSED trigger for each
  deadline that has passed. The trigger id contains the deadline, so a case is moved once per
  missed deadline no matter how often the check runs.
* `build_case_timeline` joins status changes, assignments, escalations and notifications into one
  chronological list under the original grievance id. Nothing is rewritten: the original age,
  original deadline and every earlier deadline stay in the result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.types import utc_now
from app.models.audit_log import AuditActorType
from app.models.autonomous_routing import SystemNotification
from app.models.grievance import Grievance
from app.models.grievance_assignment import GrievanceAssignment
from app.models.grievance_status_history import GrievanceStatusHistory
from app.models.policy_version import GrievancePolicyReconciliation
from app.models.user import User
from app.services.escalation_timer_service import (
    _LEVEL_LABELS,
    _TERMINAL_STATUSES,
    EscalationTriggerType,
    advance_escalation_level,
    evaluate_escalation_state,
)

logger = logging.getLogger(__name__)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


@dataclass
class SweepResult:
    as_of: datetime
    checked: int = 0
    escalated: list[dict] = field(default_factory=list)
    flagged_for_human: list[str] = field(default_factory=list)
    already_flagged: int = 0
    errors: int = 0


def sweep_missed_deadlines(db: Session, *, now_utc: datetime | None = None) -> SweepResult:
    """Escalate every open case whose current deadline has passed. Safe to run repeatedly."""
    now = _utc(now_utc) if now_utc is not None else _utc(utc_now())
    result = SweepResult(as_of=now)
    open_ids = list(
        db.scalars(
            select(Grievance.grievance_id)
            .where(Grievance.status.notin_(_TERMINAL_STATUSES))
            .order_by(Grievance.created_at.asc(), Grievance.grievance_id.asc())
        ).all()
    )
    for gid in open_ids:
        result.checked += 1
        try:
            st = evaluate_escalation_state(db, gid, now_utc=now)
            if not st.is_overdue:
                continue
            if st.needs_human_intervention:
                result.already_flagged += 1
                continue
            outcome = advance_escalation_level(
                db,
                grievance_id=gid,
                trigger_type=EscalationTriggerType.SLA_MISSED,
                trigger_id=f"sla-missed:{gid}:{st.current_deadline_at.isoformat()}",
                actor_user_id=None,
                actor_type=AuditActorType.SYSTEM,
                now_utc=now,
            )
            if outcome.duplicate_skipped:
                continue
            if outcome.flagged_human_intervention and not outcome.advanced:
                result.flagged_for_human.append(gid)
            elif outcome.advanced:
                result.escalated.append(
                    {
                        "grievance_id": gid,
                        "from_level": _LEVEL_LABELS[outcome.from_level],
                        "to_level": _LEVEL_LABELS[outcome.to_level],
                        "new_deadline_at": outcome.new_deadline_at,
                    }
                )
        except Exception:  # one bad case must never stop the others
            db.rollback()
            result.errors += 1
            logger.exception("Escalation sweep failed for grievance %s", gid)
    return result


def _event(at: datetime, kind: str, title: str, detail: str | None = None, **extra) -> dict:
    return {"at": _utc(at), "kind": kind, "title": title, "detail": detail, **extra}


_KIND_ORDER = {
    "CREATED": 0,
    "STATUS_CHANGE": 1,
    "ESCALATED": 2,
    "HUMAN_INTERVENTION": 2,
    "ASSIGNED": 3,
    "NOTIFIED": 4,
}


def build_case_timeline(db: Session, grievance_id: str, *, now_utc: datetime | None = None) -> dict:
    """Everything that happened to one grievance, oldest first, under its original id."""
    grievance = db.get(Grievance, grievance_id)
    if grievance is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found.")
    now = _utc(now_utc) if now_utc is not None else _utc(utc_now())
    st = evaluate_escalation_state(db, grievance_id, now_utc=now)

    events: list[dict] = [
        _event(
            grievance.created_at,
            "CREATED",
            "Complaint registered",
            f"Original deadline {_utc(grievance.sla_due_at).isoformat()}.",
        )
    ]

    for h in db.scalars(
        select(GrievanceStatusHistory)
        .where(GrievanceStatusHistory.grievance_id == grievance_id)
        .order_by(GrievanceStatusHistory.created_at.asc())
    ).all():
        who = {"CITIZEN": "Citizen", "OFFICER": "Officer", "ADMIN": "Admin"}.get(
            str(h.actor_type), "System"
        )
        events.append(
            _event(
                h.created_at,
                "STATUS_CHANGE",
                f"{who}: {h.from_status or 'NEW'} to {h.to_status}",
                None,
                to_status=h.to_status,
            )
        )

    esc_rows = list(
        db.scalars(
            select(GrievancePolicyReconciliation)
            .where(
                GrievancePolicyReconciliation.grievance_id == grievance_id,
                GrievancePolicyReconciliation.reconciliation_reason.like("escalation:%"),
            )
            .order_by(GrievancePolicyReconciliation.created_at.asc())
        ).all()
    )
    for r in esc_rows:
        reason = r.reconciliation_reason or ""
        trigger = reason.split(":")[1] if reason.count(":") >= 1 else "UNKNOWN"
        trigger_text = "citizen dispute" if trigger == "DISPUTE" else "missed deadline"
        if "human_intervention_flagged" in reason:
            events.append(
                _event(
                    r.created_at,
                    "HUMAN_INTERVENTION",
                    "Flagged for human intervention",
                    f"The senior officer missed the deadline of {_utc(r.previous_due_at).isoformat()}.",
                    trigger=trigger,
                )
            )
            continue
        frm, to = (reason.split("level=")[-1].split("->") + ["?", "?"])[:2]
        events.append(
            _event(
                r.created_at,
                "ESCALATED",
                f"Escalated to {_LEVEL_LABELS.get(int(to), to) if to.isdigit() else to} ({trigger_text})",
                f"Previous deadline {_utc(r.previous_due_at).isoformat()}. "
                f"New deadline {_utc(r.new_due_at).isoformat()}.",
                trigger=trigger,
                from_level=int(frm) if frm.isdigit() else None,
                to_level=int(to) if to.isdigit() else None,
                previous_due_at=_utc(r.previous_due_at),
                new_due_at=_utc(r.new_due_at),
            )
        )

    officers = {
        u.user_id: u
        for u in db.scalars(
            select(User).where(
                User.user_id.in_(
                    select(GrievanceAssignment.officer_user_id).where(
                        GrievanceAssignment.grievance_id == grievance_id
                    )
                )
            )
        ).all()
    }
    for a in db.scalars(
        select(GrievanceAssignment)
        .where(GrievanceAssignment.grievance_id == grievance_id)
        .order_by(GrievanceAssignment.assigned_at.asc())
    ).all():
        officer = officers.get(a.officer_user_id)
        level = (officer.officer_level if officer else None) or "officer"
        name = officer.full_name if officer else "Officer"
        events.append(
            _event(
                a.assigned_at,
                "ASSIGNED",
                f"Assigned to {name} ({level})",
                a.assignment_reason,
            )
        )

    for n in db.scalars(
        select(SystemNotification)
        .where(
            SystemNotification.grievance_id == grievance_id,
            SystemNotification.notification_type.in_(["SLA_ESCALATION", "HUMAN_INTERVENTION_REQUIRED"]),
        )
        .order_by(SystemNotification.created_at.asc())
    ).all():
        who = "admin" if n.recipient_role == "ADMIN" else "new owner"
        events.append(_event(n.created_at, "NOTIFIED", f"Notified {who}", n.title))

    events.sort(key=lambda e: (e["at"], _KIND_ORDER.get(e["kind"], 9)))
    created = _utc(grievance.created_at)
    return {
        "grievance_id": grievance.grievance_id,
        "status": grievance.status,
        "created_at": created,
        "age_hours": round(max((now - created).total_seconds(), 0) / 3600, 1),
        "original_due_at": _utc(grievance.sla_due_at),
        "current_level": st.current_level,
        "current_level_label": st.current_level_label,
        "current_deadline_at": st.current_deadline_at,
        "is_overdue": st.is_overdue,
        "needs_human_intervention": st.needs_human_intervention,
        "deadlines": st.deadline_history,
        "events": events,
    }

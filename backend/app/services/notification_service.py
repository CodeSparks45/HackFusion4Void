"""Persistent in-app notifications and Officer <-> Admin case coordination service.

Reuses existing ``system_notifications`` and ``officer_case_notes`` tables with ZERO
schema migrations so every workflow update works identically on SQLite and Supabase PostgreSQL.
"""

from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core.correlation import get_correlation_id
from app.db.session import sqlite_write_ctx
from app.db.types import utc_now
from app.models.audit_log import (
    AuditActorType,
    AuditResourceType,
)
from app.schemas.audit import AuditMetadataBase, register_audit_event_schema
from app.models.autonomous_routing import SystemNotification
from app.models.grievance import Grievance, GrievanceStatus, ResolutionActor
from app.models.grievance_assignment import AssignmentEndedReason, GrievanceAssignment
from app.models.grievance_status_history import GrievanceStatusHistory, HistoryActorType
from app.models.officer_workspace import OfficerCaseNote, OfficerNoteType
from app.models.sla_escalation import SlaEscalation, SlaEscalationStatus
from app.models.user import User, UserRole
from app.services.audit_service import add_success_audit
from app.services.grievance_service import normalize_grievance_id
from app.services.task_dependency_service import open_required_task_count

_TERMINAL_STATUSES = frozenset(
    {
        GrievanceStatus.RESOLVED.value,
        GrievanceStatus.CLOSED.value,
        GrievanceStatus.REJECTED.value,
    }
)

_ADMIN_MSG_ACTION = "ADMIN_OFFICER_MESSAGE_SENT"
_SENIOR_REVIEW_ACTION = "OFFICER_SENIOR_REVIEW_REQUESTED"
_ADMIN_RESOLVED_ACTION = "ADMIN_GRIEVANCE_RESOLVED"


class _CoordinationAuditMeta(AuditMetadataBase):
    from_status: str
    to_status: str
    outcome_reason: str


_COORD_SCHEMAS_REGISTERED = False


def _ensure_coordination_audit_schemas() -> None:
    global _COORD_SCHEMAS_REGISTERED
    if _COORD_SCHEMAS_REGISTERED:
        return
    register_audit_event_schema(
        _ADMIN_MSG_ACTION,
        _CoordinationAuditMeta,
        summary_builder=lambda meta, _outcome: f"Admin sent coordination note to officer ({meta.from_status}).",
    )
    register_audit_event_schema(
        _SENIOR_REVIEW_ACTION,
        _CoordinationAuditMeta,
        summary_builder=lambda meta, _outcome: f"Officer requested senior/admin review ({meta.from_status}).",
    )
    register_audit_event_schema(
        _ADMIN_RESOLVED_ACTION,
        _CoordinationAuditMeta,
        summary_builder=lambda meta, _outcome: f"Admin resolved grievance ({meta.from_status}->{meta.to_status}).",
    )
    _COORD_SCHEMAS_REGISTERED = True


def emit_notification(
    db: Session,
    *,
    recipient_user_id: str | None,
    recipient_role: str | None,
    grievance_id: str | None,
    notification_type: str,
    title: str,
    message: str,
    metadata: dict[str, Any] | None = None,
) -> SystemNotification:
    """Queue a persistent ``SystemNotification`` in the caller's active transaction."""
    notif = SystemNotification(
        recipient_user_id=recipient_user_id,
        recipient_role=recipient_role,
        grievance_id=grievance_id,
        notification_type=notification_type[:64],
        title=title.strip()[:255] or notification_type[:255],
        message=message.strip() or title.strip(),
        metadata_json=metadata or {},
        is_read=False,
    )
    db.add(notif)
    return notif


def get_latest_assigned_officer_id(db: Session, grievance_id: str) -> str | None:
    """Return the active assigned officer_user_id, falling back to the most recent assignment."""
    active_id = db.scalar(
        select(GrievanceAssignment.officer_user_id)
        .where(
            GrievanceAssignment.grievance_id == grievance_id,
            GrievanceAssignment.is_active.is_(True),
        )
        .order_by(GrievanceAssignment.assigned_at.desc())
        .limit(1)
    )
    if active_id:
        return active_id
    return db.scalar(
        select(GrievanceAssignment.officer_user_id)
        .where(GrievanceAssignment.grievance_id == grievance_id)
        .order_by(GrievanceAssignment.assigned_at.desc())
        .limit(1)
    )


def mark_all_notifications_read(db: Session, *, user: User) -> int:
    """Mark every unread notification visible to the authenticated Admin or Officer as read."""
    if user.role == UserRole.ADMIN.value:
        cond = or_(
            SystemNotification.recipient_user_id == user.user_id,
            SystemNotification.recipient_role == UserRole.ADMIN.value,
        )
    else:
        cond = SystemNotification.recipient_user_id == user.user_id

    result = db.execute(
        update(SystemNotification)
        .where(cond, SystemNotification.is_read.is_(False))
        .values(is_read=True)
    )
    db.commit()
    return int(result.rowcount or 0)


def enrich_case_notes(db: Session, notes: list[OfficerCaseNote]) -> list[dict[str, Any]]:
    """Attach safe author display metadata (name, email, role) to case notes."""
    author_ids = sorted({n.officer_user_id for n in notes if n.officer_user_id})
    users_by_id: dict[str, User] = {}
    if author_ids:
        for u in db.scalars(select(User).where(User.user_id.in_(author_ids))).all():
            users_by_id[u.user_id] = u

    enriched: list[dict[str, Any]] = []
    for n in notes:
        author = users_by_id.get(n.officer_user_id)
        enriched.append(
            {
                "note_id": n.note_id,
                "grievance_id": n.grievance_id,
                "officer_user_id": n.officer_user_id,
                "note_type": n.note_type,
                "content": n.content,
                "created_at": n.created_at,
                "author_role": author.role if author else None,
                "author_name": author.full_name if author else None,
                "author_email": author.email if author else None,
            }
        )
    return enriched


def list_admin_case_notes(db: Session, *, grievance_id: str) -> list[dict[str, Any]]:
    """Return the full Officer <-> Admin coordination note thread for a grievance."""
    cleaned_gid = normalize_grievance_id(grievance_id)
    grievance = db.get(Grievance, cleaned_gid)
    if grievance is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found.")
    notes = list(
        db.scalars(
            select(OfficerCaseNote)
            .where(OfficerCaseNote.grievance_id == cleaned_gid)
            .order_by(OfficerCaseNote.created_at.desc())
        ).all()
    )
    return enrich_case_notes(db, notes)


def create_admin_case_message(
    db: Session,
    *,
    acting_admin: User,
    grievance_id: str,
    content: str,
    note_type: OfficerNoteType = OfficerNoteType.CLARIFICATION_REQUEST,
) -> dict[str, Any]:
    """Save an Admin instruction/reply on a grievance and notify the assigned officer."""
    cleaned_gid = normalize_grievance_id(grievance_id)
    cleaned_text = (content or "").strip()
    if len(cleaned_text) < 3:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Message must be at least 3 characters.",
        )

    with sqlite_write_ctx(db):
        grievance = db.get(Grievance, cleaned_gid)
        if grievance is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found.")

        now = utc_now()
        note = OfficerCaseNote(
            grievance_id=cleaned_gid,
            officer_user_id=acting_admin.user_id,
            note_type=note_type.value,
            content=cleaned_text,
            created_at=now,
        )
        db.add(note)
        db.flush()

        target_officer_id = get_latest_assigned_officer_id(db, cleaned_gid)
        if target_officer_id:
            emit_notification(
                db,
                recipient_user_id=target_officer_id,
                recipient_role=UserRole.OFFICER.value,
                grievance_id=cleaned_gid,
                notification_type="ADMIN_MESSAGE_TO_OFFICER",
                title=f"Admin Update on {cleaned_gid[:8]} ({grievance.title[:60]})",
                message=f"{acting_admin.full_name} ({note_type.value}): {cleaned_text[:500]}",
                metadata={
                    "sender_user_id": acting_admin.user_id,
                    "sender_name": acting_admin.full_name,
                    "sender_role": UserRole.ADMIN.value,
                    "note_id": note.note_id,
                    "note_type": note_type.value,
                },
            )

        _ensure_coordination_audit_schemas()
        add_success_audit(
            db,
            action=_ADMIN_MSG_ACTION,
            actor_type=AuditActorType.ADMIN,
            actor_user_id=acting_admin.user_id,
            resource_type=AuditResourceType.GRIEVANCE,
            resource_id=cleaned_gid,
            policy_sensitive=grievance.policy_sensitive,
            policy_identity_hiding=grievance.policy_identity_hiding,
            has_grievance=True,
            created_at=now,
            metadata={
                "from_status": grievance.status,
                "to_status": grievance.status,
                "outcome_reason": "admin_officer_message",
            },
        )
        db.commit()
        db.refresh(note)
        return enrich_case_notes(db, [note])[0]


def request_officer_senior_review(
    db: Session,
    *,
    officer: User,
    grievance_id: str,
    reason: str,
) -> dict[str, Any]:
    """Allow an assigned officer to escalate a case for Admin / Senior Officer review."""
    from app.services.officer_workspace_service import _require_officer_grievance_access

    cleaned_gid = normalize_grievance_id(grievance_id)
    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < 5:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Explain why senior review is needed (at least 5 characters).",
        )

    grievance, _ = _require_officer_grievance_access(db, officer=officer, grievance_id=cleaned_gid)
    now = utc_now()
    with sqlite_write_ctx(db):
        note = OfficerCaseNote(
            grievance_id=cleaned_gid,
            officer_user_id=officer.user_id,
            note_type=OfficerNoteType.CLARIFICATION_REQUEST.value,
            content=f"[SENIOR REVIEW REQUESTED] {cleaned_reason}",
            created_at=now,
        )
        db.add(note)
        db.flush()

        emit_notification(
            db,
            recipient_user_id=None,
            recipient_role=UserRole.ADMIN.value,
            grievance_id=cleaned_gid,
            notification_type="SENIOR_REVIEW_REQUESTED",
            title=f"Senior Review Needed: {cleaned_gid[:8]} ({grievance.title[:60]})",
            message=f"{officer.full_name} ({grievance.department_id}) requested senior review: {cleaned_reason[:500]}",
            metadata={
                "officer_user_id": officer.user_id,
                "officer_name": officer.full_name,
                "department_id": grievance.department_id,
                "priority": grievance.priority,
                "status": grievance.status,
                "note_id": note.note_id,
                "requires_action": True,
            },
        )
        _ensure_coordination_audit_schemas()
        add_success_audit(
            db,
            action=_SENIOR_REVIEW_ACTION,
            actor_type=AuditActorType.OFFICER,
            actor_user_id=officer.user_id,
            resource_type=AuditResourceType.GRIEVANCE,
            resource_id=cleaned_gid,
            policy_sensitive=grievance.policy_sensitive,
            policy_identity_hiding=grievance.policy_identity_hiding,
            has_grievance=True,
            correlation_id=get_correlation_id(),
            created_at=now,
            metadata={
                "from_status": grievance.status,
                "to_status": grievance.status,
                "outcome_reason": "senior_review_requested",
            },
        )
        db.commit()
        db.refresh(note)
        return enrich_case_notes(db, [note])[0]


def admin_resolve_grievance(
    db: Session,
    *,
    acting_admin: User,
    grievance_id: str,
    resolution_summary: str,
    citizen_summary: str | None = None,
    internal_note: str | None = None,
) -> tuple[Grievance, list[GrievanceAssignment], list[GrievanceStatusHistory]]:
    """Allow Admin supervisor to directly resolve an active, escalated, or disputed grievance."""
    from app.services.lifecycle_service import (
        _load_grievance_assignments,
        _load_grievance_history,
        _lock_active_assignments,
        _lock_grievance,
    )

    cleaned_gid = normalize_grievance_id(grievance_id)
    cleaned_res = (resolution_summary or "").strip()
    if len(cleaned_res) < 5:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Resolution summary must be at least 5 characters.",
        )

    with sqlite_write_ctx(db):
        grievance = _lock_grievance(db, cleaned_gid)
        if grievance is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found.")
        if grievance.status in _TERMINAL_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot resolve grievance already in status '{grievance.status}'.",
            )
        if open_required_task_count(db, grievance.grievance_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="All required cross-department tasks must be resolved before marking resolved.",
            )

        active_assignments = _lock_active_assignments(db, grievance.grievance_id)
        prior_officer_ids = {a.officer_user_id for a in active_assignments if a.officer_user_id}
        if not prior_officer_ids:
            last_officer_id = get_latest_assigned_officer_id(db, grievance.grievance_id)
            if last_officer_id:
                prior_officer_ids.add(last_officer_id)
        now = utc_now()
        previous_status = grievance.status

        for active in active_assignments:
            active.is_active = False
            active.ended_at = now
            active.ended_by_user_id = acting_admin.user_id
            active.ended_reason = AssignmentEndedReason.RESOLVED.value

        grievance.status = GrievanceStatus.RESOLVED.value
        grievance.resolution_summary = cleaned_res
        grievance.resolution_actor = ResolutionActor.ADMIN_SUPERVISOR.value
        grievance.ai_auto_closed = False
        grievance.resolved_at = now
        grievance.closed_at = None
        grievance.updated_at = now

        for row in db.scalars(
            select(SlaEscalation).where(
                SlaEscalation.grievance_id == grievance.grievance_id,
                SlaEscalation.status == SlaEscalationStatus.ACTIVE.value,
            )
        ).all():
            row.status = SlaEscalationStatus.RESOLVED.value

        db.add(
            GrievanceStatusHistory(
                grievance_id=grievance.grievance_id,
                from_status=previous_status,
                to_status=GrievanceStatus.RESOLVED.value,
                actor_type=HistoryActorType.ADMIN.value,
                actor_user_id=acting_admin.user_id,
                citizen_summary=(citizen_summary or "").strip()
                or "Resolved after senior administrative review; awaiting citizen confirmation.",
                internal_note=(internal_note or "").strip() or None,
                outcome_summary=cleaned_res,
                outcome_actor=ResolutionActor.ADMIN_SUPERVISOR.value,
                outcome_at=now,
                created_at=now,
            )
        )

        for officer_id in prior_officer_ids:
            emit_notification(
                db,
                recipient_user_id=officer_id,
                recipient_role=UserRole.OFFICER.value,
                grievance_id=grievance.grievance_id,
                notification_type="ADMIN_RESOLVED",
                title=f"Admin Resolved Case {grievance.grievance_id[:8]}",
                message=f"{acting_admin.full_name} marked this case RESOLVED: {cleaned_res[:400]}",
                metadata={
                    "admin_user_id": acting_admin.user_id,
                    "admin_name": acting_admin.full_name,
                    "from_status": previous_status,
                },
            )
        emit_notification(
            db,
            recipient_user_id=None,
            recipient_role=UserRole.ADMIN.value,
            grievance_id=grievance.grievance_id,
            notification_type="GRIEVANCE_RESOLVED",
            title=f"Resolved by Admin: {grievance.grievance_id[:8]}",
            message=f"{acting_admin.full_name} resolved ({grievance.department_id}): {cleaned_res[:400]}",
            metadata={
                "resolved_by": acting_admin.full_name,
                "resolution_actor": ResolutionActor.ADMIN_SUPERVISOR.value,
                "department_id": grievance.department_id,
                "from_status": previous_status,
            },
        )
        _ensure_coordination_audit_schemas()
        add_success_audit(
            db,
            action=_ADMIN_RESOLVED_ACTION,
            actor_type=AuditActorType.ADMIN,
            actor_user_id=acting_admin.user_id,
            resource_type=AuditResourceType.GRIEVANCE,
            resource_id=grievance.grievance_id,
            policy_sensitive=grievance.policy_sensitive,
            policy_identity_hiding=grievance.policy_identity_hiding,
            has_grievance=True,
            created_at=now,
            metadata={
                "from_status": previous_status,
                "to_status": GrievanceStatus.RESOLVED.value,
                "outcome_reason": "admin_resolved",
            },
        )
        db.commit()
        db.refresh(grievance)
        return (
            grievance,
            _load_grievance_assignments(db, grievance.grievance_id),
            _load_grievance_history(db, grievance.grievance_id),
        )

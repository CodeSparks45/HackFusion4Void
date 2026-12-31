"""Phase 4.17 Autonomous Assignment, Score Card, Cross-Dept Sub-Tasks, Radar, and Notification APIs."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_roles
from app.db.types import utc_now
from app.models.autonomous_routing import (
    AssignmentDecision,
    AssignmentException,
    CrossDepartmentTask,
    SystemNotification,
)
from app.models.grievance import Grievance
from app.models.grievance_assignment import GrievanceAssignment
from app.models.user import User, UserRole
from app.services.autonomous_routing_service import (
    get_or_create_routing_config,
    get_ward_hotspot_and_bottleneck_radar,
    run_autonomous_routing_for_grievance,
)
from app.services.task_dependency_service import (
    TaskGraphError,
    serialize_tasks,
    update_task_status,
)

router = APIRouter(prefix="/api/v1/routing", tags=["autonomous-routing"])


class RoutingConfigUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_assignment_enabled: bool | None = None
    weight_workload: float | None = Field(default=None, ge=0.0, le=1.0)
    weight_priority_load: float | None = Field(default=None, ge=0.0, le=1.0)
    weight_sla_risk: float | None = Field(default=None, ge=0.0, le=1.0)
    weight_expertise: float | None = Field(default=None, ge=0.0, le=1.0)
    weight_jurisdiction: float | None = Field(default=None, ge=0.0, le=1.0)
    designation_bonus: float | None = Field(default=None, ge=0.0, le=0.5)


class CrossDeptTaskUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(pattern="^(OPEN|ACKNOWLEDGED|RESOLVED)$")


def _serialize_decision(d: AssignmentDecision) -> dict[str, Any]:
    return {
        "decision_id": d.decision_id,
        "grievance_id": d.grievance_id,
        "actor_type": d.actor_type,
        "model_or_provider": d.model_or_provider,
        "classification_confidence": d.classification_confidence,
        "original_category_id": d.original_category_id,
        "recommended_category_id": d.recommended_category_id,
        "final_department_id": d.final_department_id,
        "secondary_department_id": d.secondary_department_id,
        "policy_decision": d.policy_decision,
        "selected_officer_user_id": d.selected_officer_user_id,
        "selected_score": d.selected_score,
        "eligible_candidates": d.eligible_candidates_json,
        "ineligible_candidates": d.ineligible_candidates_json,
        "explanation": d.explanation,
        "execution_result": d.execution_result,
        "failure_reason": d.failure_reason,
        "pipeline_trace": d.pipeline_trace_json,
        "created_at": d.created_at.isoformat(),
    }


@router.get("/decisions")
def list_assignment_decisions_endpoint(
    grievance_id: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """List AI_SYSTEM assignment decisions (Officer sees own assigned decisions only)."""
    stmt = select(AssignmentDecision)
    if grievance_id:
        stmt = stmt.where(AssignmentDecision.grievance_id == grievance_id.strip())
    if current_user.role == UserRole.OFFICER.value:
        stmt = stmt.where(AssignmentDecision.selected_officer_user_id == current_user.user_id)
    rows = list(db.scalars(stmt.order_by(AssignmentDecision.created_at.desc()).limit(limit)).all())
    return {"items": [_serialize_decision(r) for r in rows], "total": len(rows)}


@router.get("/decisions/{grievance_id}")
def get_grievance_decision_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return latest Score Card, pipeline trace, and linked cross-department tasks for a grievance."""
    cleaned_gid = grievance_id.strip()
    if current_user.role == UserRole.OFFICER.value:
        active = db.scalar(
            select(GrievanceAssignment).where(
                GrievanceAssignment.grievance_id == cleaned_gid,
                GrievanceAssignment.officer_user_id == current_user.user_id,
                GrievanceAssignment.is_active.is_(True),
            )
        )
        if active is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not assigned to this grievance.")

    decision = db.scalar(
        select(AssignmentDecision)
        .where(AssignmentDecision.grievance_id == cleaned_gid)
        .order_by(AssignmentDecision.created_at.desc())
    )
    subtasks = list(
        db.scalars(
            select(CrossDepartmentTask)
            .where(CrossDepartmentTask.grievance_id == cleaned_gid)
            .order_by(CrossDepartmentTask.created_at.asc())
        ).all()
    )
    return {
        "decision": _serialize_decision(decision) if decision else None,
        "cross_department_tasks": serialize_tasks(db, subtasks),
    }


@router.get("/exceptions")
def list_assignment_exceptions_endpoint(
    status_filter: str | None = Query(default="OPEN", alias="status"),
    _admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """List assignment exceptions for Admin recovery and retry."""
    stmt = select(AssignmentException)
    if status_filter:
        stmt = stmt.where(AssignmentException.status == status_filter.strip().upper())
    rows = list(db.scalars(stmt.order_by(AssignmentException.created_at.desc())).all())
    return {
        "items": [
            {
                "exception_id": e.exception_id,
                "grievance_id": e.grievance_id,
                "department_id": e.department_id,
                "reason_code": e.reason_code,
                "reason_detail": e.reason_detail,
                "status": e.status,
                "retry_count": e.retry_count,
                "created_at": e.created_at.isoformat(),
                "updated_at": e.updated_at.isoformat(),
            }
            for e in rows
        ],
        "total": len(rows),
    }


@router.post("/exceptions/{exception_id}/retry")
def retry_assignment_exception_endpoint(
    exception_id: str = Path(..., min_length=1, max_length=64),
    _admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Safely retry autonomous assignment for an open exception."""
    exc = db.get(AssignmentException, exception_id.strip())
    if exc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assignment exception not found.")
    grievance = db.get(Grievance, exc.grievance_id)
    if grievance is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found.")
    decision = run_autonomous_routing_for_grievance(db, grievance=grievance)
    db.commit()
    return {"decision": _serialize_decision(decision)}


@router.post("/simulate/{grievance_id}")
def trigger_autonomous_routing_endpoint(
    grievance_id: str = Path(..., min_length=1, max_length=64),
    _admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Trigger/replay autonomous routing pipeline for an unassigned grievance (Admin only)."""
    grievance = db.get(Grievance, grievance_id.strip())
    if grievance is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found.")
    decision = run_autonomous_routing_for_grievance(db, grievance=grievance)
    db.commit()
    return {"decision": _serialize_decision(decision)}


@router.get("/radar")
def get_radar_endpoint(
    _user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return Live Ward Hotspot & Bottleneck Radar + Officer Workload Overview."""
    return get_ward_hotspot_and_bottleneck_radar(db)


@router.get("/config")
def get_routing_config_endpoint(
    _admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cfg = get_or_create_routing_config(db)
    db.commit()
    return {
        "auto_assignment_enabled": cfg.auto_assignment_enabled,
        "weight_workload": cfg.weight_workload,
        "weight_priority_load": cfg.weight_priority_load,
        "weight_sla_risk": cfg.weight_sla_risk,
        "weight_expertise": cfg.weight_expertise,
        "weight_jurisdiction": cfg.weight_jurisdiction,
        "designation_bonus": cfg.designation_bonus,
    }


@router.patch("/config")
def update_routing_config_endpoint(
    payload: RoutingConfigUpdateRequest,
    _admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    cfg = get_or_create_routing_config(db)
    for field in payload.model_fields_set:
        val = getattr(payload, field)
        if val is not None:
            setattr(cfg, field, val)
    cfg.updated_at = utc_now()
    db.commit()
    return {
        "auto_assignment_enabled": cfg.auto_assignment_enabled,
        "weight_workload": cfg.weight_workload,
        "weight_priority_load": cfg.weight_priority_load,
        "weight_sla_risk": cfg.weight_sla_risk,
        "weight_expertise": cfg.weight_expertise,
        "weight_jurisdiction": cfg.weight_jurisdiction,
        "designation_bonus": cfg.designation_bonus,
    }


@router.get("/cross-department-tasks")
def list_cross_department_tasks_endpoint(
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(CrossDepartmentTask)
    if current_user.role == UserRole.OFFICER.value and current_user.department_id:
        stmt = stmt.where(
            or_(
                CrossDepartmentTask.secondary_department_id == current_user.department_id,
                CrossDepartmentTask.primary_department_id == current_user.department_id,
            )
        )
    rows = list(db.scalars(stmt.order_by(CrossDepartmentTask.created_at.desc())).all())
    return {"items": serialize_tasks(db, rows), "total": len(rows)}


@router.patch("/cross-department-tasks/{subtask_id}")
def update_cross_department_task_endpoint(
    payload: CrossDeptTaskUpdateRequest,
    subtask_id: str = Path(..., min_length=1, max_length=64),
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    task = db.get(CrossDepartmentTask, subtask_id.strip())
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cross-department task not found.")
    owner_department = task.current_department_id or task.secondary_department_id
    if current_user.role == UserRole.OFFICER.value and current_user.department_id != owner_department:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Department access denied.")
    try:
        update_task_status(db, task=task, new_status=payload.status, actor=current_user)
    except TaskGraphError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return serialize_tasks(db, [task])[0]


@router.get("/notifications")
def list_notifications_endpoint(
    limit: int = Query(default=30, ge=1, le=100),
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Return persistent notifications scoped to the authenticated Admin or Officer."""
    if current_user.role == UserRole.ADMIN.value:
        cond = or_(
            SystemNotification.recipient_user_id == current_user.user_id,
            SystemNotification.recipient_role == UserRole.ADMIN.value,
        )
    else:
        cond = SystemNotification.recipient_user_id == current_user.user_id

    rows = list(
        db.scalars(
            select(SystemNotification)
            .where(cond)
            .order_by(SystemNotification.created_at.desc())
            .limit(limit)
        ).all()
    )
    unread_count = sum(1 for r in rows if not r.is_read)
    return {
        "items": [
            {
                "notification_id": n.notification_id,
                "grievance_id": n.grievance_id,
                "notification_type": n.notification_type,
                "title": n.title,
                "message": n.message,
                "metadata": n.metadata_json,
                "is_read": n.is_read,
                "created_at": n.created_at.isoformat(),
            }
            for n in rows
        ],
        "unread_count": unread_count,
    }


@router.post("/notifications/{notification_id}/read")
def mark_notification_read_endpoint(
    notification_id: str = Path(..., min_length=1, max_length=64),
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    notif = db.get(SystemNotification, notification_id.strip())
    if notif is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found.")
    if notif.recipient_user_id and notif.recipient_user_id != current_user.user_id:
        if current_user.role != UserRole.ADMIN.value:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not your notification.")
    notif.is_read = True
    db.commit()
    return {"notification_id": notif.notification_id, "is_read": True}


@router.post("/notifications/read-all")
def mark_all_notifications_read_endpoint(
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OFFICER)),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Mark all visible unread notifications as read for the authenticated Admin or Officer."""
    from app.services.notification_service import mark_all_notifications_read

    updated = mark_all_notifications_read(db, user=current_user)
    return {"updated_count": updated}

"""Grievance assignment isolation, transition engine, protected-read locking, and audit integration."""

from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import exists, func, select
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
from app.models.department import DepartmentDirectory
from app.models.grievance import Grievance, GrievanceStatus, ResolutionActor
from app.models.grievance_assignment import (
    AssignmentActorType,
    AssignmentEndedReason,
    GrievanceAssignment,
)
from app.models.grievance_status_history import (
    GrievanceStatusHistory,
    HistoryActorType,
)
from app.models.sla_escalation import SlaEscalation, SlaEscalationStatus
from app.models.user import User, UserRole
from app.schemas.lifecycle import (
    AdminAdjudicateAction,
    AdminAdjudicateRequest,
    AdminAssignGrievanceRequest,
    AdminGrievanceDetailResponse,
    CitizenConfirmResolutionRequest,
    CitizenDisputeRequest,
    OfficerGrievanceDetailResponse,
    OfficerTransitionAction,
    OfficerTransitionRequest,
    build_admin_detail_response,
    build_officer_detail_response,
)
from app.services.audit_service import (
    add_success_audit,
    record_business_failure_audit,
)
from app.services.evidence_policy_validator import (
    EvidencePolicyViolationError,
    enforce_resolution_evidence_policy,
)
from app.services.grievance_service import normalize_grievance_id
from app.services.notification_service import (
    emit_notification,
    get_latest_assigned_officer_id,
)
from app.services.task_dependency_service import open_required_task_count

_ASSIGNABLE_STATUSES = {
    GrievanceStatus.SUBMITTED.value,
    GrievanceStatus.UNDER_HUMAN_REVIEW.value,
    GrievanceStatus.REOPENED.value,
    GrievanceStatus.ASSIGNED.value,
    GrievanceStatus.IN_PROGRESS.value,
}

_REJECTABLE_STATUSES = {
    GrievanceStatus.SUBMITTED.value,
    GrievanceStatus.UNDER_HUMAN_REVIEW.value,
    GrievanceStatus.ASSIGNED.value,
    GrievanceStatus.IN_PROGRESS.value,
    GrievanceStatus.DISPUTED.value,
    GrievanceStatus.REOPENED.value,
}


def _discard_clean_read_tx(db: Session) -> None:
    if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
        db.rollback()


def _lock_ctx(db: Session):
    """Serialize SQLite writes in single-process tests; PostgreSQL uses row locks and MVCC."""
    return sqlite_write_ctx(db)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _lock_users(db: Session, user_ids: list[str]) -> dict[str, User]:
    ordered_ids = sorted(set(user_ids))
    rows = list(
        db.scalars(
            select(User)
            .where(User.user_id.in_(ordered_ids))
            .order_by(User.user_id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    )
    return {row.user_id: row for row in rows}


def _lock_grievance(db: Session, grievance_id: str) -> Grievance | None:
    return db.scalar(
        select(Grievance)
        .where(Grievance.grievance_id == grievance_id)
        .order_by(Grievance.grievance_id.asc())
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _resolve_active_sla_escalations(db: Session, grievance_id: str) -> int:
    """Mark any ACTIVE mock SLA escalations RESOLVED when a grievance leaves active status.

    Preserves escalation history rows and never auto-dispatches on subsequent reopen.
    """
    rows = list(
        db.scalars(
            select(SlaEscalation).where(
                SlaEscalation.grievance_id == grievance_id,
                SlaEscalation.status == SlaEscalationStatus.ACTIVE.value,
            )
        ).all()
    )
    for row in rows:
        row.status = SlaEscalationStatus.RESOLVED.value
    return len(rows)


def _lock_active_assignments(db: Session, grievance_id: str) -> list[GrievanceAssignment]:
    return list(
        db.scalars(
            select(GrievanceAssignment)
            .where(
                GrievanceAssignment.grievance_id == grievance_id,
                GrievanceAssignment.is_active.is_(True),
            )
            .order_by(GrievanceAssignment.assignment_id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
    )


def _is_officer_eligible_for_grievance(
    *,
    officer: User,
    grievance: Grievance,
    department_id: str,
) -> bool:
    if officer.role != UserRole.OFFICER.value or not officer.is_active:
        return False
    if officer.department_id != department_id:
        return False
    is_protected = bool(grievance.policy_sensitive or grievance.policy_identity_hiding)
    if is_protected and not officer.can_handle_sensitive:
        return False
    return True


def _load_grievance_history(db: Session, grievance_id: str) -> list[GrievanceStatusHistory]:
    return list(
        db.scalars(
            select(GrievanceStatusHistory)
            .where(GrievanceStatusHistory.grievance_id == grievance_id)
            .order_by(
                GrievanceStatusHistory.created_at.asc(),
                GrievanceStatusHistory.history_id.asc(),
            )
        ).all()
    )


def _load_grievance_assignments(
    db: Session,
    grievance_id: str,
) -> list[GrievanceAssignment]:
    return list(
        db.scalars(
            select(GrievanceAssignment)
            .where(GrievanceAssignment.grievance_id == grievance_id)
            .order_by(
                GrievanceAssignment.assigned_at.asc(),
                GrievanceAssignment.assignment_id.asc(),
            )
        ).all()
    )


def get_citizen_grievance_history(
    db: Session,
    *,
    citizen_user_id: str,
    grievance_id: str,
) -> tuple[Grievance, list[GrievanceStatusHistory]]:
    """Return chronological status history for a grievance owned by the citizen."""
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
    return grievance, _load_grievance_history(db, grievance.grievance_id)


def list_officer_assigned_grievances(
    db: Session,
    *,
    officer: User,
    status_filter: GrievanceStatus | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Grievance], int]:
    """List active assigned grievances matching the officer's live department and clearance."""
    if officer.role != UserRole.OFFICER.value or not officer.is_active or not officer.department_id:
        return [], 0

    filters = [
        GrievanceAssignment.grievance_id == Grievance.grievance_id,
        GrievanceAssignment.officer_user_id == officer.user_id,
        GrievanceAssignment.is_active.is_(True),
        GrievanceAssignment.department_id == officer.department_id,
    ]
    if not officer.can_handle_sensitive:
        filters.extend(
            [
                Grievance.policy_sensitive.is_(False),
                Grievance.policy_identity_hiding.is_(False),
            ]
        )
    if status_filter is not None:
        filters.append(Grievance.status == status_filter.value)

    total = int(
        db.scalar(
            select(func.count(Grievance.grievance_id))
            .select_from(Grievance)
            .join(
                GrievanceAssignment,
                GrievanceAssignment.grievance_id == Grievance.grievance_id,
            )
            .where(*filters)
        )
        or 0
    )
    items = list(
        db.scalars(
            select(Grievance)
            .join(
                GrievanceAssignment,
                GrievanceAssignment.grievance_id == Grievance.grievance_id,
            )
            .where(*filters)
            .order_by(Grievance.sla_due_at.asc(), Grievance.grievance_id.asc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return items, total


def _peek_grievance_protection(
    db: Session,
    cleaned_id: str,
) -> tuple[bool, bool] | None:
    """Inspect immutable submission-time protection flags without acquiring write locks."""
    row = db.execute(
        select(Grievance.policy_sensitive, Grievance.policy_identity_hiding).where(
            Grievance.grievance_id == cleaned_id
        )
    ).one_or_none()
    if row is None:
        return None
    return bool(row[0]), bool(row[1])


def get_officer_assigned_grievance_detail(
    db: Session,
    *,
    officer: User,
    grievance_id: str,
) -> OfficerGrievanceDetailResponse:
    """Return detail DTO for an assigned grievance; lock, DTO-materialize, and audit if protected."""
    cleaned_id = normalize_grievance_id(grievance_id)
    protection = _peek_grievance_protection(db, cleaned_id)
    if protection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Grievance not found.",
        )

    is_protected = protection[0] or protection[1]
    if not is_protected:
        grievance = db.get(Grievance, cleaned_id)
        active_assignment = db.scalar(
            select(GrievanceAssignment).where(
                GrievanceAssignment.grievance_id == cleaned_id,
                GrievanceAssignment.is_active.is_(True),
            )
        )
        if (
            grievance is None
            or active_assignment is None
            or active_assignment.officer_user_id != officer.user_id
            or not _is_officer_eligible_for_grievance(
                officer=officer,
                grievance=grievance,
                department_id=active_assignment.department_id,
            )
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grievance not found.",
            )
        return build_officer_detail_response(
            grievance=grievance,
            active_assignment=active_assignment,
            history=_load_grievance_history(db, grievance.grievance_id),
        )

    officer_id = officer.user_id
    expected_role = officer.role
    expected_tv = officer.token_version
    auth_failure_audit: dict[str, Any] | None = None

    try:
        with _lock_ctx(db):
            _discard_clean_read_tx(db)

            # 1. Lock user in global order: users -> grievances -> grievance_assignments
            locked_users = _lock_users(db, [officer_id])
            live_officer = locked_users.get(officer_id)
            if (
                live_officer is None
                or not live_officer.is_active
                or live_officer.role != expected_role
                or live_officer.token_version != expected_tv
            ):
                reason_code = (
                    "invalid_token"
                    if live_officer is None
                    else (
                        "inactive_user"
                        if not live_officer.is_active
                        else (
                            "role_mismatch"
                            if live_officer.role != expected_role
                            else "stale_token_version"
                        )
                    )
                )
                auth_failure_audit = {
                    "action": AuditAction.AUTH_TOKEN_REJECTED,
                    "actor_type": (
                        AuditActorType(live_officer.role)
                        if live_officer is not None
                        else AuditActorType.ANONYMOUS
                    ),
                    "actor_user_id": officer_id if live_officer is not None else None,
                    "resource_type": AuditResourceType.AUTH,
                    "resource_id": officer_id if live_officer is not None else None,
                    "outcome": AuditOutcome.DENIED,
                    "metadata": {
                        "reason_code": reason_code,
                        "route_name": "get_officer_grievance_detail_endpoint",
                    },
                }
                db.rollback()
                raise _unauthorized()

            # 2. Lock grievance
            grievance = _lock_grievance(db, cleaned_id)
            if grievance is None:
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Grievance not found.",
                )

            # 3. Lock active assignments and revalidate live eligibility under all locks
            active_assignments = _lock_active_assignments(db, grievance.grievance_id)
            active_assignment = active_assignments[0] if active_assignments else None
            if (
                active_assignment is None
                or active_assignment.officer_user_id != live_officer.user_id
                or not _is_officer_eligible_for_grievance(
                    officer=live_officer,
                    grievance=grievance,
                    department_id=active_assignment.department_id,
                )
            ):
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Grievance not found.",
                )

            # 4. Eagerly materialize complete DTO BEFORE audit commit (zero post-commit ORM reads)
            history = _load_grievance_history(db, grievance.grievance_id)
            dto = build_officer_detail_response(
                grievance=grievance,
                active_assignment=active_assignment,
                history=history,
            )

            if db.new or db.dirty or db.deleted:
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Protected read aborted due to unexpected session state.",
                )

            # 5. Fail-closed audit construct + commit while locks are still held
            try:
                add_success_audit(
                    db,
                    action=AuditAction.PROTECTED_GRIEVANCE_ACCESSED,
                    actor_type=AuditActorType.OFFICER,
                    actor_user_id=live_officer.user_id,
                    resource_type=AuditResourceType.GRIEVANCE,
                    resource_id=grievance.grievance_id,
                    policy_sensitive=grievance.policy_sensitive,
                    policy_identity_hiding=grievance.policy_identity_hiding,
                    has_grievance=True,
                    metadata={
                        "policy_sensitive": bool(grievance.policy_sensitive),
                        "policy_identity_hiding": bool(grievance.policy_identity_hiding),
                        "access_scope": "detail",
                        "actor_department_id": live_officer.department_id,
                    },
                )
                db.commit()
            except Exception as exc:
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Protected grievance access audit could not be recorded.",
                ) from exc

            return dto
    except HTTPException:
        if auth_failure_audit is not None:
            record_business_failure_audit(db, **auth_failure_audit)
        raise


def list_admin_grievances(
    db: Session,
    *,
    status_filter: GrievanceStatus | None = None,
    department_id: str | None = None,
    category_id: str | None = None,
    policy_sensitive: bool | None = None,
    unassigned_only: bool | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Grievance], int]:
    """List operational grievances for Admin triage and adjudication."""
    filters = []
    if status_filter is not None:
        filters.append(Grievance.status == status_filter.value)
    if department_id is not None:
        cleaned_dept = department_id.strip()
        if not cleaned_dept:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="department_id must not be blank.",
            )
        filters.append(Grievance.department_id == cleaned_dept)
    if category_id is not None:
        cleaned_cat = category_id.strip()
        if not cleaned_cat:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="category_id must not be blank.",
            )
        filters.append(Grievance.category_id == cleaned_cat)
    if policy_sensitive is not None:
        filters.append(Grievance.policy_sensitive.is_(policy_sensitive))
    if unassigned_only is not None:
        active_exists = exists().where(
            GrievanceAssignment.grievance_id == Grievance.grievance_id,
            GrievanceAssignment.is_active.is_(True),
        )
        filters.append(~active_exists if unassigned_only else active_exists)

    total = int(db.scalar(select(func.count(Grievance.grievance_id)).where(*filters)) or 0)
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


def get_admin_grievance_detail(
    db: Session,
    *,
    acting_admin: User,
    grievance_id: str,
) -> AdminGrievanceDetailResponse:
    """Return full grievance operational DTO; lock, DTO-materialize, and audit if protected."""
    cleaned_id = normalize_grievance_id(grievance_id)
    protection = _peek_grievance_protection(db, cleaned_id)
    if protection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Grievance not found.",
        )

    is_protected = protection[0] or protection[1]
    if not is_protected:
        grievance = db.get(Grievance, cleaned_id)
        if grievance is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Grievance not found.",
            )
        return build_admin_detail_response(
            grievance=grievance,
            assignments=_load_grievance_assignments(db, grievance.grievance_id),
            history=_load_grievance_history(db, grievance.grievance_id),
        )

    admin_id = acting_admin.user_id
    expected_tv = acting_admin.token_version
    auth_failure_audit: dict[str, Any] | None = None

    try:
        with _lock_ctx(db):
            _discard_clean_read_tx(db)

            # 1. Lock acting admin user
            locked_users = _lock_users(db, [admin_id])
            live_admin = locked_users.get(admin_id)
            if (
                live_admin is None
                or not live_admin.is_active
                or live_admin.role != UserRole.ADMIN.value
                or live_admin.token_version != expected_tv
            ):
                reason_code = (
                    "invalid_token"
                    if live_admin is None
                    else (
                        "inactive_user"
                        if not live_admin.is_active
                        else (
                            "role_mismatch"
                            if live_admin.role != UserRole.ADMIN.value
                            else "stale_token_version"
                        )
                    )
                )
                auth_failure_audit = {
                    "action": AuditAction.AUTH_TOKEN_REJECTED,
                    "actor_type": (
                        AuditActorType(live_admin.role)
                        if live_admin is not None
                        else AuditActorType.ANONYMOUS
                    ),
                    "actor_user_id": admin_id if live_admin is not None else None,
                    "resource_type": AuditResourceType.AUTH,
                    "resource_id": admin_id if live_admin is not None else None,
                    "outcome": AuditOutcome.DENIED,
                    "metadata": {
                        "reason_code": reason_code,
                        "route_name": "get_admin_grievance_detail_endpoint",
                    },
                }
                db.rollback()
                raise _unauthorized()

            # 2. Lock grievance
            grievance = _lock_grievance(db, cleaned_id)
            if grievance is None:
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Grievance not found.",
                )

            # 3. Lock active assignments (consistent global lock order)
            _lock_active_assignments(db, grievance.grievance_id)
            assignments = _load_grievance_assignments(db, grievance.grievance_id)
            history = _load_grievance_history(db, grievance.grievance_id)

            # 4. Eagerly materialize complete DTO BEFORE audit commit (zero post-commit ORM reads)
            dto = build_admin_detail_response(
                grievance=grievance,
                assignments=assignments,
                history=history,
            )

            if db.new or db.dirty or db.deleted:
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Protected read aborted due to unexpected session state.",
                )

            # 5. Fail-closed audit construct + commit while locks are still held
            try:
                add_success_audit(
                    db,
                    action=AuditAction.PROTECTED_GRIEVANCE_ACCESSED,
                    actor_type=AuditActorType.ADMIN,
                    actor_user_id=live_admin.user_id,
                    resource_type=AuditResourceType.GRIEVANCE,
                    resource_id=grievance.grievance_id,
                    policy_sensitive=grievance.policy_sensitive,
                    policy_identity_hiding=grievance.policy_identity_hiding,
                    has_grievance=True,
                    metadata={
                        "policy_sensitive": bool(grievance.policy_sensitive),
                        "policy_identity_hiding": bool(grievance.policy_identity_hiding),
                        "access_scope": "detail",
                        "actor_department_id": None,
                    },
                )
                db.commit()
            except Exception as exc:
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Protected grievance access audit could not be recorded.",
                ) from exc

            return dto
    except HTTPException:
        if auth_failure_audit is not None:
            record_business_failure_audit(db, **auth_failure_audit)
        raise


def _auth_fail_dict(
    *,
    live_user: User | None,
    user_id: str,
    route_name: str,
    expected_role: str,
) -> dict[str, Any]:
    reason_code = (
        "invalid_token"
        if live_user is None
        else (
            "inactive_user"
            if not live_user.is_active
            else (
                "role_mismatch"
                if live_user.role != expected_role
                else "stale_token_version"
            )
        )
    )
    return {
        "action": AuditAction.AUTH_TOKEN_REJECTED,
        "actor_type": (
            AuditActorType(live_user.role)
            if live_user is not None
            else AuditActorType.ANONYMOUS
        ),
        "actor_user_id": user_id if live_user is not None else None,
        "resource_type": AuditResourceType.AUTH,
        "resource_id": user_id if live_user is not None else None,
        "outcome": AuditOutcome.DENIED,
        "metadata": {"reason_code": reason_code, "route_name": route_name},
    }


def admin_assign_grievance(
    db: Session,
    *,
    acting_admin: User,
    grievance_id: str,
    payload: AdminAssignGrievanceRequest,
) -> tuple[Grievance, list[GrievanceAssignment], list[GrievanceStatusHistory]]:
    """Assign or reassign an eligible officer following global lock order users -> grievances -> assignments."""
    cleaned_gid = normalize_grievance_id(grievance_id)
    acting_admin_id = acting_admin.user_id
    expected_tv = acting_admin.token_version
    failure_audit: dict[str, Any] | None = None

    try:
        with _lock_ctx(db):
            _discard_clean_read_tx(db)

            # 1. Lock users in deterministic user_id ASC order
            locked_users = _lock_users(db, [acting_admin_id, payload.officer_user_id])
            live_admin = locked_users.get(acting_admin_id)
            if (
                live_admin is None
                or live_admin.role != UserRole.ADMIN.value
                or not live_admin.is_active
                or live_admin.token_version != expected_tv
            ):
                failure_audit = _auth_fail_dict(
                    live_user=live_admin,
                    user_id=acting_admin_id,
                    route_name="admin_assign_grievance_endpoint",
                    expected_role=UserRole.ADMIN.value,
                )
                db.rollback()
                raise _unauthorized()

            target_officer = locked_users.get(payload.officer_user_id)
            if target_officer is None:
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_ASSIGNED,
                    "actor_type": AuditActorType.ADMIN,
                    "actor_user_id": acting_admin_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": cleaned_gid,
                    "outcome": AuditOutcome.FAILURE,
                    "metadata": {"outcome_reason": "target_not_found"},
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Target officer user not found.",
                )
            if target_officer.role != UserRole.OFFICER.value or not target_officer.is_active:
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_ASSIGNED,
                    "actor_type": AuditActorType.ADMIN,
                    "actor_user_id": acting_admin_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": cleaned_gid,
                    "outcome": AuditOutcome.FAILURE,
                    "metadata": {
                        "officer_user_id": target_officer.user_id,
                        "outcome_reason": "inactive_or_non_officer",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Target user must be an active OFFICER account.",
                )

            # 2. Lock grievance in grievance_id ASC order
            grievance = _lock_grievance(db, cleaned_gid)
            if grievance is None:
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_ASSIGNED,
                    "actor_type": AuditActorType.ADMIN,
                    "actor_user_id": acting_admin_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": cleaned_gid,
                    "outcome": AuditOutcome.FAILURE,
                    "metadata": {
                        "officer_user_id": target_officer.user_id,
                        "outcome_reason": "grievance_not_found",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Grievance not found.",
                )
            if grievance.status not in _ASSIGNABLE_STATUSES:
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_ASSIGNED,
                    "actor_type": AuditActorType.ADMIN,
                    "actor_user_id": acting_admin_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": grievance.grievance_id,
                    "outcome": AuditOutcome.DENIED,
                    "policy_sensitive": grievance.policy_sensitive,
                    "policy_identity_hiding": grievance.policy_identity_hiding,
                    "has_grievance": True,
                    "metadata": {
                        "officer_user_id": target_officer.user_id,
                        "from_status": grievance.status,
                        "policy_sensitive": bool(grievance.policy_sensitive),
                        "policy_identity_hiding": bool(grievance.policy_identity_hiding),
                        "outcome_reason": "invalid_status",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Cannot assign grievance in status '{grievance.status}'.",
                )

            target_dept_id = payload.department_id or grievance.department_id
            if payload.department_id is not None:
                dept = db.get(DepartmentDirectory, target_dept_id)
                if dept is None:
                    failure_audit = {
                        "action": AuditAction.GRIEVANCE_ASSIGNED,
                        "actor_type": AuditActorType.ADMIN,
                        "actor_user_id": acting_admin_id,
                        "resource_type": AuditResourceType.GRIEVANCE,
                        "resource_id": grievance.grievance_id,
                        "outcome": AuditOutcome.FAILURE,
                        "policy_sensitive": grievance.policy_sensitive,
                        "policy_identity_hiding": grievance.policy_identity_hiding,
                        "has_grievance": True,
                        "metadata": {
                            "officer_user_id": target_officer.user_id,
                            "from_status": grievance.status,
                            "policy_sensitive": bool(grievance.policy_sensitive),
                            "policy_identity_hiding": bool(grievance.policy_identity_hiding),
                            "outcome_reason": "unknown_department",
                        },
                    }
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail=f"Unknown department_id '{target_dept_id}'.",
                    )

            if target_officer.department_id != target_dept_id:
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_ASSIGNED,
                    "actor_type": AuditActorType.ADMIN,
                    "actor_user_id": acting_admin_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": grievance.grievance_id,
                    "outcome": AuditOutcome.DENIED,
                    "policy_sensitive": grievance.policy_sensitive,
                    "policy_identity_hiding": grievance.policy_identity_hiding,
                    "has_grievance": True,
                    "metadata": {
                        "officer_user_id": target_officer.user_id,
                        "department_id": target_dept_id,
                        "from_status": grievance.status,
                        "policy_sensitive": bool(grievance.policy_sensitive),
                        "policy_identity_hiding": bool(grievance.policy_identity_hiding),
                        "outcome_reason": "department_mismatch",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Officer department_id does not match target grievance department.",
                )

            is_protected = bool(grievance.policy_sensitive or grievance.policy_identity_hiding)
            if is_protected and not target_officer.can_handle_sensitive:
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_ASSIGNED,
                    "actor_type": AuditActorType.ADMIN,
                    "actor_user_id": acting_admin_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": grievance.grievance_id,
                    "outcome": AuditOutcome.DENIED,
                    "policy_sensitive": grievance.policy_sensitive,
                    "policy_identity_hiding": grievance.policy_identity_hiding,
                    "has_grievance": True,
                    "metadata": {
                        "officer_user_id": target_officer.user_id,
                        "department_id": target_dept_id,
                        "from_status": grievance.status,
                        "policy_sensitive": bool(grievance.policy_sensitive),
                        "policy_identity_hiding": bool(grievance.policy_identity_hiding),
                        "outcome_reason": "clearance_required",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Protected grievances require an officer with sensitive-case clearance.",
                )

            # 3. Lock active grievance_assignments in assignment_id ASC order
            active_assignments = _lock_active_assignments(db, grievance.grievance_id)
            now = utc_now()
            was_reassignment = len(active_assignments) > 0
            prior_assignment_id = (
                active_assignments[0].assignment_id if active_assignments else None
            )
            for prior in active_assignments:
                prior.is_active = False
                prior.ended_at = now
                prior.ended_by_user_id = acting_admin_id
                prior.ended_reason = AssignmentEndedReason.REASSIGNED.value
            if active_assignments:
                db.flush()

            new_assignment = GrievanceAssignment(
                grievance_id=grievance.grievance_id,
                officer_user_id=target_officer.user_id,
                department_id=target_dept_id,
                assigned_by_user_id=acting_admin_id,
                assigned_by_actor_type=AssignmentActorType.ADMIN.value,
                assignment_reason=payload.assignment_reason,
                is_active=True,
                assigned_at=now,
                ended_at=None,
                ended_by_user_id=None,
                ended_reason=None,
            )
            db.add(new_assignment)
            db.flush()

            previous_status = grievance.status
            grievance.department_id = target_dept_id
            grievance.status = GrievanceStatus.ASSIGNED.value
            grievance.updated_at = now

            default_summary = (
                "Grievance reassigned to an authorized department officer."
                if was_reassignment
                else "Grievance assigned to an authorized department officer."
            )
            db.add(
                GrievanceStatusHistory(
                    grievance_id=grievance.grievance_id,
                    from_status=previous_status,
                    to_status=GrievanceStatus.ASSIGNED.value,
                    actor_type=HistoryActorType.ADMIN.value,
                    actor_user_id=acting_admin_id,
                    citizen_summary=payload.citizen_summary or default_summary,
                    internal_note=payload.assignment_reason,
                    outcome_summary=None,
                    outcome_actor=None,
                    outcome_at=None,
                    created_at=now,
                )
            )

            if was_reassignment:
                assert prior_assignment_id is not None
                add_success_audit(
                    db,
                    action=AuditAction.GRIEVANCE_REASSIGNED,
                    actor_type=AuditActorType.ADMIN,
                    actor_user_id=acting_admin_id,
                    resource_type=AuditResourceType.GRIEVANCE,
                    resource_id=grievance.grievance_id,
                    policy_sensitive=grievance.policy_sensitive,
                    policy_identity_hiding=grievance.policy_identity_hiding,
                    has_grievance=True,
                    created_at=now,
                    metadata={
                        "assignment_id": new_assignment.assignment_id,
                        "prior_assignment_id": prior_assignment_id,
                        "officer_user_id": target_officer.user_id,
                        "department_id": target_dept_id,
                        "from_status": previous_status,
                        "to_status": GrievanceStatus.ASSIGNED.value,
                        "policy_sensitive": bool(grievance.policy_sensitive),
                        "policy_identity_hiding": bool(grievance.policy_identity_hiding),
                        "outcome_reason": "reassigned",
                    },
                )
            else:
                add_success_audit(
                    db,
                    action=AuditAction.GRIEVANCE_ASSIGNED,
                    actor_type=AuditActorType.ADMIN,
                    actor_user_id=acting_admin_id,
                    resource_type=AuditResourceType.GRIEVANCE,
                    resource_id=grievance.grievance_id,
                    policy_sensitive=grievance.policy_sensitive,
                    policy_identity_hiding=grievance.policy_identity_hiding,
                    has_grievance=True,
                    created_at=now,
                    metadata={
                        "assignment_id": new_assignment.assignment_id,
                        "officer_user_id": target_officer.user_id,
                        "department_id": target_dept_id,
                        "from_status": previous_status,
                        "to_status": GrievanceStatus.ASSIGNED.value,
                        "policy_sensitive": bool(grievance.policy_sensitive),
                        "policy_identity_hiding": bool(grievance.policy_identity_hiding),
                        "outcome_reason": "assigned",
                    },
                )

            emit_notification(
                db,
                recipient_user_id=target_officer.user_id,
                recipient_role=UserRole.OFFICER.value,
                grievance_id=grievance.grievance_id,
                notification_type="MANUAL_ASSIGNMENT",
                title=(
                    f"Case Reassigned to You: {grievance.grievance_id[:8]}"
                    if was_reassignment
                    else f"New Case Assigned: {grievance.grievance_id[:8]}"
                ),
                message=(
                    f"Priority {grievance.priority} | Dept {target_dept_id} | "
                    f"Reason: {payload.assignment_reason[:300]}"
                ),
                metadata={
                    "department_id": target_dept_id,
                    "priority": grievance.priority,
                    "was_reassignment": was_reassignment,
                    "assigned_by_user_id": acting_admin_id,
                },
            )
            emit_notification(
                db,
                recipient_user_id=None,
                recipient_role=UserRole.ADMIN.value,
                grievance_id=grievance.grievance_id,
                notification_type="ADMIN_ASSIGNMENT_ALERT",
                title=(
                    f"Reassigned {grievance.grievance_id[:8]} → {target_officer.full_name}"
                    if was_reassignment
                    else f"Assigned {grievance.grievance_id[:8]} → {target_officer.full_name}"
                ),
                message=(
                    f"Dept {target_dept_id} | Priority {grievance.priority} | "
                    f"Reason: {payload.assignment_reason[:300]}"
                ),
                metadata={
                    "officer_user_id": target_officer.user_id,
                    "officer_name": target_officer.full_name,
                    "department_id": target_dept_id,
                    "priority": grievance.priority,
                    "was_reassignment": was_reassignment,
                },
            )

            conflict_audit = {
                "action": AuditAction.GRIEVANCE_ASSIGNED,
                "actor_type": AuditActorType.ADMIN,
                "actor_user_id": acting_admin_id,
                "resource_type": AuditResourceType.GRIEVANCE,
                "resource_id": grievance.grievance_id,
                "outcome": AuditOutcome.FAILURE,
                "policy_sensitive": bool(grievance.policy_sensitive),
                "policy_identity_hiding": bool(grievance.policy_identity_hiding),
                "has_grievance": True,
                "metadata": {
                    "officer_user_id": target_officer.user_id,
                    "department_id": target_dept_id,
                    "from_status": previous_status,
                    "policy_sensitive": bool(grievance.policy_sensitive),
                    "policy_identity_hiding": bool(grievance.policy_identity_hiding),
                    "outcome_reason": "concurrent_conflict",
                },
            }

            try:
                db.commit()
            except IntegrityError as exc:
                failure_audit = conflict_audit
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Concurrent assignment conflict detected; retry with current state.",
                ) from exc

            db.refresh(grievance)
            return (
                grievance,
                _load_grievance_assignments(db, grievance.grievance_id),
                _load_grievance_history(db, grievance.grievance_id),
            )
    except HTTPException:
        if failure_audit is not None:
            record_business_failure_audit(db, **failure_audit)
        raise


def officer_transition_grievance(
    db: Session,
    *,
    officer: User,
    grievance_id: str,
    payload: OfficerTransitionRequest,
) -> tuple[Grievance, GrievanceAssignment | None, list[GrievanceStatusHistory]]:
    """Execute ASSIGNED -> IN_PROGRESS or ASSIGNED/IN_PROGRESS -> RESOLVED for eligible officer."""
    cleaned_gid = normalize_grievance_id(grievance_id)
    officer_id = officer.user_id
    expected_tv = officer.token_version
    failure_audit: dict[str, Any] | None = None
    db_error_audit: dict[str, Any] | None = None

    try:
        with _lock_ctx(db):
            _discard_clean_read_tx(db)

            # 1. Lock user
            locked_users = _lock_users(db, [officer_id])
            live_officer = locked_users.get(officer_id)
            if (
                live_officer is None
                or live_officer.role != UserRole.OFFICER.value
                or not live_officer.is_active
                or live_officer.token_version != expected_tv
            ):
                failure_audit = _auth_fail_dict(
                    live_user=live_officer,
                    user_id=officer_id,
                    route_name="officer_transition_grievance_endpoint",
                    expected_role=UserRole.OFFICER.value,
                )
                db.rollback()
                raise _unauthorized()

            # 2. Lock grievance
            grievance = _lock_grievance(db, cleaned_gid)
            if grievance is None:
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_STATUS_TRANSITIONED,
                    "actor_type": AuditActorType.OFFICER,
                    "actor_user_id": live_officer.user_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": cleaned_gid,
                    "outcome": AuditOutcome.DENIED,
                    "metadata": {"outcome_reason": "grievance_not_assigned_or_ineligible"},
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Grievance not found.",
                )

            # 3. Lock active assignments
            active_assignments = _lock_active_assignments(db, grievance.grievance_id)
            active_assignment = active_assignments[0] if active_assignments else None
            if (
                active_assignment is None
                or active_assignment.officer_user_id != live_officer.user_id
                or not _is_officer_eligible_for_grievance(
                    officer=live_officer,
                    grievance=grievance,
                    department_id=active_assignment.department_id,
                )
            ):
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_STATUS_TRANSITIONED,
                    "actor_type": AuditActorType.OFFICER,
                    "actor_user_id": live_officer.user_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": grievance.grievance_id,
                    "outcome": AuditOutcome.DENIED,
                    "policy_sensitive": grievance.policy_sensitive,
                    "policy_identity_hiding": grievance.policy_identity_hiding,
                    "has_grievance": True,
                    "metadata": {
                        "from_status": grievance.status,
                        "outcome_reason": "grievance_not_assigned_or_ineligible",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Grievance not found.",
                )

            now = utc_now()
            previous_status = grievance.status

            if payload.target_status == OfficerTransitionAction.IN_PROGRESS:
                if previous_status != GrievanceStatus.ASSIGNED.value:
                    failure_audit = {
                        "action": AuditAction.GRIEVANCE_STATUS_TRANSITIONED,
                        "actor_type": AuditActorType.OFFICER,
                        "actor_user_id": live_officer.user_id,
                        "resource_type": AuditResourceType.GRIEVANCE,
                        "resource_id": grievance.grievance_id,
                        "outcome": AuditOutcome.FAILURE,
                        "policy_sensitive": grievance.policy_sensitive,
                        "policy_identity_hiding": grievance.policy_identity_hiding,
                        "has_grievance": True,
                        "metadata": {
                            "assignment_id": active_assignment.assignment_id,
                            "from_status": previous_status,
                            "outcome_reason": "invalid_status_transition",
                        },
                    }
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Cannot transition grievance from '{previous_status}' to IN_PROGRESS.",
                    )
                grievance.status = GrievanceStatus.IN_PROGRESS.value
                grievance.updated_at = now
                db.add(
                    GrievanceStatusHistory(
                        grievance_id=grievance.grievance_id,
                        from_status=previous_status,
                        to_status=GrievanceStatus.IN_PROGRESS.value,
                        actor_type=HistoryActorType.OFFICER.value,
                        actor_user_id=live_officer.user_id,
                        citizen_summary=payload.citizen_summary
                        or "Department officer has begun working on your grievance.",
                        internal_note=payload.internal_note,
                        outcome_summary=None,
                        outcome_actor=None,
                        outcome_at=None,
                        created_at=now,
                    )
                )
                add_success_audit(
                    db,
                    action=AuditAction.GRIEVANCE_STATUS_TRANSITIONED,
                    actor_type=AuditActorType.OFFICER,
                    actor_user_id=live_officer.user_id,
                    resource_type=AuditResourceType.GRIEVANCE,
                    resource_id=grievance.grievance_id,
                    policy_sensitive=grievance.policy_sensitive,
                    policy_identity_hiding=grievance.policy_identity_hiding,
                    has_grievance=True,
                    created_at=now,
                    metadata={
                        "assignment_id": active_assignment.assignment_id,
                        "from_status": previous_status,
                        "to_status": GrievanceStatus.IN_PROGRESS.value,
                        "resolution_actor": None,
                        "outcome_reason": "transitioned_in_progress",
                    },
                )
                emit_notification(
                    db,
                    recipient_user_id=None,
                    recipient_role=UserRole.ADMIN.value,
                    grievance_id=grievance.grievance_id,
                    notification_type="GRIEVANCE_IN_PROGRESS",
                    title=f"Investigation Started: {grievance.grievance_id[:8]}",
                    message=(
                        f"{live_officer.full_name} ({grievance.department_id}) moved case to IN_PROGRESS."
                        + (f" Note: {payload.internal_note[:250]}" if payload.internal_note else "")
                    ),
                    metadata={
                        "officer_user_id": live_officer.user_id,
                        "officer_name": live_officer.full_name,
                        "department_id": grievance.department_id,
                    },
                )
                returned_assignment: GrievanceAssignment | None = active_assignment
            else:
                if previous_status not in (
                    GrievanceStatus.ASSIGNED.value,
                    GrievanceStatus.IN_PROGRESS.value,
                ):
                    failure_audit = {
                        "action": AuditAction.GRIEVANCE_STATUS_TRANSITIONED,
                        "actor_type": AuditActorType.OFFICER,
                        "actor_user_id": live_officer.user_id,
                        "resource_type": AuditResourceType.GRIEVANCE,
                        "resource_id": grievance.grievance_id,
                        "outcome": AuditOutcome.FAILURE,
                        "policy_sensitive": grievance.policy_sensitive,
                        "policy_identity_hiding": grievance.policy_identity_hiding,
                        "has_grievance": True,
                        "metadata": {
                            "assignment_id": active_assignment.assignment_id,
                            "from_status": previous_status,
                            "outcome_reason": "invalid_status_transition",
                        },
                    }
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Cannot transition grievance from '{previous_status}' to RESOLVED.",
                    )
                open_required_tasks = open_required_task_count(db, grievance.grievance_id)
                if open_required_tasks:
                    failure_audit = {
                        "action": AuditAction.GRIEVANCE_STATUS_TRANSITIONED,
                        "actor_type": AuditActorType.OFFICER,
                        "actor_user_id": live_officer.user_id,
                        "resource_type": AuditResourceType.GRIEVANCE,
                        "resource_id": grievance.grievance_id,
                        "outcome": AuditOutcome.FAILURE,
                        "policy_sensitive": grievance.policy_sensitive,
                        "policy_identity_hiding": grievance.policy_identity_hiding,
                        "has_grievance": True,
                        "metadata": {
                            "assignment_id": active_assignment.assignment_id,
                            "from_status": previous_status,
                            "outcome_reason": "invalid_status_transition",
                        },
                    }
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "Cannot resolve grievance: "
                            f"{open_required_tasks} required department task(s) are still open."
                        ),
                    )
                assert payload.resolution_summary is not None
                try:
                    enforce_resolution_evidence_policy(
                        db,
                        grievance_id=grievance.grievance_id,
                        officer_user_id=live_officer.user_id,
                        inline_internal_note=payload.internal_note,
                    )
                except EvidencePolicyViolationError as exc:
                    failure_audit = {
                        "action": AuditAction.GRIEVANCE_STATUS_TRANSITIONED,
                        "actor_type": AuditActorType.OFFICER,
                        "actor_user_id": live_officer.user_id,
                        "resource_type": AuditResourceType.GRIEVANCE,
                        "resource_id": grievance.grievance_id,
                        "outcome": AuditOutcome.FAILURE,
                        "policy_sensitive": grievance.policy_sensitive,
                        "policy_identity_hiding": grievance.policy_identity_hiding,
                        "has_grievance": True,
                        "metadata": {
                            "assignment_id": active_assignment.assignment_id,
                            "from_status": previous_status,
                            "outcome_reason": exc.outcome_reason,
                        },
                    }
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail=exc.message,
                    ) from exc

                active_assignment.is_active = False
                active_assignment.ended_at = now
                active_assignment.ended_by_user_id = live_officer.user_id
                active_assignment.ended_reason = AssignmentEndedReason.RESOLVED.value

                grievance.status = GrievanceStatus.RESOLVED.value
                grievance.resolution_summary = payload.resolution_summary
                grievance.resolution_actor = ResolutionActor.HUMAN_OFFICER.value
                grievance.ai_auto_closed = False
                _resolve_active_sla_escalations(db, grievance.grievance_id)
                grievance.resolved_at = now
                grievance.closed_at = None
                grievance.updated_at = now

                db.add(
                    GrievanceStatusHistory(
                        grievance_id=grievance.grievance_id,
                        from_status=previous_status,
                        to_status=GrievanceStatus.RESOLVED.value,
                        actor_type=HistoryActorType.OFFICER.value,
                        actor_user_id=live_officer.user_id,
                        citizen_summary=payload.citizen_summary
                        or "Grievance has been marked resolved; awaiting citizen confirmation.",
                        internal_note=payload.internal_note,
                        outcome_summary=payload.resolution_summary,
                        outcome_actor=ResolutionActor.HUMAN_OFFICER.value,
                        outcome_at=now,
                        created_at=now,
                    )
                )
                add_success_audit(
                    db,
                    action=AuditAction.GRIEVANCE_STATUS_TRANSITIONED,
                    actor_type=AuditActorType.OFFICER,
                    actor_user_id=live_officer.user_id,
                    resource_type=AuditResourceType.GRIEVANCE,
                    resource_id=grievance.grievance_id,
                    policy_sensitive=grievance.policy_sensitive,
                    policy_identity_hiding=grievance.policy_identity_hiding,
                    has_grievance=True,
                    created_at=now,
                    metadata={
                        "assignment_id": active_assignment.assignment_id,
                        "from_status": previous_status,
                        "to_status": GrievanceStatus.RESOLVED.value,
                        "resolution_actor": ResolutionActor.HUMAN_OFFICER.value,
                        "outcome_reason": "resolved",
                    },
                )
                emit_notification(
                    db,
                    recipient_user_id=None,
                    recipient_role=UserRole.ADMIN.value,
                    grievance_id=grievance.grievance_id,
                    notification_type="GRIEVANCE_RESOLVED",
                    title=f"Case Resolved: {grievance.grievance_id[:8]} by {live_officer.full_name}",
                    message=(
                        f"Dept {grievance.department_id} marked RESOLVED — awaiting citizen confirmation. "
                        f"Summary: {(payload.resolution_summary or '')[:350]}"
                    ),
                    metadata={
                        "officer_user_id": live_officer.user_id,
                        "officer_name": live_officer.full_name,
                        "department_id": grievance.department_id,
                        "resolution_actor": ResolutionActor.HUMAN_OFFICER.value,
                    },
                )
                returned_assignment = None

            db_error_audit = {
                "action": AuditAction.GRIEVANCE_STATUS_TRANSITIONED,
                "actor_type": AuditActorType.OFFICER,
                "actor_user_id": live_officer.user_id,
                "resource_type": AuditResourceType.GRIEVANCE,
                "resource_id": grievance.grievance_id,
                "outcome": AuditOutcome.FAILURE,
                "policy_sensitive": grievance.policy_sensitive,
                "policy_identity_hiding": grievance.policy_identity_hiding,
                "has_grievance": True,
                "metadata": {
                    "assignment_id": active_assignment.assignment_id,
                    "from_status": previous_status,
                    "outcome_reason": "db_error",
                },
            }
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                raise
            db.refresh(grievance)
            return (
                grievance,
                returned_assignment,
                _load_grievance_history(db, grievance.grievance_id),
            )
    except HTTPException:
        if failure_audit is not None:
            record_business_failure_audit(db, **failure_audit)
        raise
    except IntegrityError:
        if db_error_audit is not None:
            record_business_failure_audit(db, **db_error_audit)
        raise


def citizen_confirm_resolution(
    db: Session,
    *,
    citizen: User,
    grievance_id: str,
    payload: CitizenConfirmResolutionRequest,
) -> Grievance:
    """Allow owning citizen to confirm a RESOLVED grievance, transitioning it to CLOSED."""
    cleaned_gid = normalize_grievance_id(grievance_id)
    citizen_id = citizen.user_id
    expected_tv = citizen.token_version
    failure_audit: dict[str, Any] | None = None
    db_error_audit: dict[str, Any] | None = None

    try:
        with _lock_ctx(db):
            _discard_clean_read_tx(db)

            locked_users = _lock_users(db, [citizen_id])
            live_citizen = locked_users.get(citizen_id)
            if (
                live_citizen is None
                or live_citizen.role != UserRole.CITIZEN.value
                or not live_citizen.is_active
                or live_citizen.token_version != expected_tv
            ):
                failure_audit = _auth_fail_dict(
                    live_user=live_citizen,
                    user_id=citizen_id,
                    route_name="confirm_grievance_resolution_endpoint",
                    expected_role=UserRole.CITIZEN.value,
                )
                db.rollback()
                raise _unauthorized()

            grievance = _lock_grievance(db, cleaned_gid)
            if grievance is None or grievance.citizen_user_id != live_citizen.user_id:
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_RESOLUTION_CONFIRMED,
                    "actor_type": AuditActorType.CITIZEN,
                    "actor_user_id": live_citizen.user_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": cleaned_gid,
                    "outcome": AuditOutcome.DENIED if grievance is not None else AuditOutcome.FAILURE,
                    "policy_sensitive": grievance.policy_sensitive if grievance else False,
                    "policy_identity_hiding": (
                        grievance.policy_identity_hiding if grievance else False
                    ),
                    "has_grievance": grievance is not None,
                    "metadata": {"outcome_reason": "grievance_not_found"},
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Grievance not found.",
                )

            _lock_active_assignments(db, grievance.grievance_id)

            if grievance.status != GrievanceStatus.RESOLVED.value:
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_RESOLUTION_CONFIRMED,
                    "actor_type": AuditActorType.CITIZEN,
                    "actor_user_id": live_citizen.user_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": grievance.grievance_id,
                    "outcome": AuditOutcome.FAILURE,
                    "policy_sensitive": grievance.policy_sensitive,
                    "policy_identity_hiding": grievance.policy_identity_hiding,
                    "has_grievance": True,
                    "metadata": {
                        "from_status": grievance.status,
                        "outcome_reason": "invalid_status_transition",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Cannot confirm resolution while grievance status is '{grievance.status}'.",
                )

            now = utc_now()
            grievance.status = GrievanceStatus.CLOSED.value
            grievance.closed_at = now
            grievance.updated_at = now
            _resolve_active_sla_escalations(db, grievance.grievance_id)

            db.add(
                GrievanceStatusHistory(
                    grievance_id=grievance.grievance_id,
                    from_status=GrievanceStatus.RESOLVED.value,
                    to_status=GrievanceStatus.CLOSED.value,
                    actor_type=HistoryActorType.CITIZEN.value,
                    actor_user_id=live_citizen.user_id,
                    citizen_summary=payload.citizen_summary
                    or "Resolution confirmed by citizen.",
                    internal_note=None,
                    outcome_summary=None,
                    outcome_actor=None,
                    outcome_at=None,
                    created_at=now,
                )
            )
            add_success_audit(
                db,
                action=AuditAction.GRIEVANCE_RESOLUTION_CONFIRMED,
                actor_type=AuditActorType.CITIZEN,
                actor_user_id=live_citizen.user_id,
                resource_type=AuditResourceType.GRIEVANCE,
                resource_id=grievance.grievance_id,
                policy_sensitive=grievance.policy_sensitive,
                policy_identity_hiding=grievance.policy_identity_hiding,
                has_grievance=True,
                created_at=now,
                metadata={
                    "from_status": GrievanceStatus.RESOLVED.value,
                    "to_status": GrievanceStatus.CLOSED.value,
                    "outcome_reason": "closed_by_citizen",
                },
            )
            emit_notification(
                db,
                recipient_user_id=None,
                recipient_role=UserRole.ADMIN.value,
                grievance_id=grievance.grievance_id,
                notification_type="CITIZEN_CONFIRMATION",
                title=f"Citizen Confirmed Resolution: {grievance.grievance_id[:8]}",
                message=(
                    f"Case CLOSED by citizen ({grievance.department_id}). "
                    f"Feedback: {payload.citizen_summary or 'Resolution confirmed.'}"
                ),
                metadata={
                    "department_id": grievance.department_id,
                    "to_status": GrievanceStatus.CLOSED.value,
                },
            )
            prior_officer_id = get_latest_assigned_officer_id(db, grievance.grievance_id)
            if prior_officer_id:
                emit_notification(
                    db,
                    recipient_user_id=prior_officer_id,
                    recipient_role=UserRole.OFFICER.value,
                    grievance_id=grievance.grievance_id,
                    notification_type="CITIZEN_CONFIRMATION",
                    title=f"Citizen Confirmed Your Fix: {grievance.grievance_id[:8]}",
                    message=payload.citizen_summary or "Citizen confirmed resolution and closed the case.",
                    metadata={"department_id": grievance.department_id},
                )
            db_error_audit = {
                "action": AuditAction.GRIEVANCE_RESOLUTION_CONFIRMED,
                "actor_type": AuditActorType.CITIZEN,
                "actor_user_id": live_citizen.user_id,
                "resource_type": AuditResourceType.GRIEVANCE,
                "resource_id": grievance.grievance_id,
                "outcome": AuditOutcome.FAILURE,
                "policy_sensitive": grievance.policy_sensitive,
                "policy_identity_hiding": grievance.policy_identity_hiding,
                "has_grievance": True,
                "metadata": {
                    "from_status": GrievanceStatus.RESOLVED.value,
                    "outcome_reason": "db_error",
                },
            }
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                raise
            db.refresh(grievance)
            return grievance
    except HTTPException:
        if failure_audit is not None:
            record_business_failure_audit(db, **failure_audit)
        raise
    except IntegrityError:
        if db_error_audit is not None:
            record_business_failure_audit(db, **db_error_audit)
        raise


def citizen_dispute_grievance(
    db: Session,
    *,
    citizen: User,
    grievance_id: str,
    payload: CitizenDisputeRequest,
) -> Grievance:
    """Allow owning citizen to dispute a RESOLVED or REJECTED grievance."""
    cleaned_gid = normalize_grievance_id(grievance_id)
    citizen_id = citizen.user_id
    expected_tv = citizen.token_version
    failure_audit: dict[str, Any] | None = None
    db_error_audit: dict[str, Any] | None = None

    try:
        with _lock_ctx(db):
            _discard_clean_read_tx(db)

            locked_users = _lock_users(db, [citizen_id])
            live_citizen = locked_users.get(citizen_id)
            if (
                live_citizen is None
                or live_citizen.role != UserRole.CITIZEN.value
                or not live_citizen.is_active
                or live_citizen.token_version != expected_tv
            ):
                failure_audit = _auth_fail_dict(
                    live_user=live_citizen,
                    user_id=citizen_id,
                    route_name="dispute_grievance_endpoint",
                    expected_role=UserRole.CITIZEN.value,
                )
                db.rollback()
                raise _unauthorized()

            grievance = _lock_grievance(db, cleaned_gid)
            if grievance is None or grievance.citizen_user_id != live_citizen.user_id:
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_DISPUTED,
                    "actor_type": AuditActorType.CITIZEN,
                    "actor_user_id": live_citizen.user_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": cleaned_gid,
                    "outcome": AuditOutcome.DENIED if grievance is not None else AuditOutcome.FAILURE,
                    "policy_sensitive": grievance.policy_sensitive if grievance else False,
                    "policy_identity_hiding": (
                        grievance.policy_identity_hiding if grievance else False
                    ),
                    "has_grievance": grievance is not None,
                    "metadata": {"outcome_reason": "grievance_not_found"},
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Grievance not found.",
                )

            _lock_active_assignments(db, grievance.grievance_id)

            previous_status = grievance.status
            if previous_status not in (
                GrievanceStatus.RESOLVED.value,
                GrievanceStatus.REJECTED.value,
            ):
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_DISPUTED,
                    "actor_type": AuditActorType.CITIZEN,
                    "actor_user_id": live_citizen.user_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": grievance.grievance_id,
                    "outcome": AuditOutcome.FAILURE,
                    "policy_sensitive": grievance.policy_sensitive,
                    "policy_identity_hiding": grievance.policy_identity_hiding,
                    "has_grievance": True,
                    "metadata": {
                        "from_status": previous_status,
                        "outcome_reason": "invalid_status_transition",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Cannot dispute grievance in status '{previous_status}'.",
                )

            now = utc_now()
            grievance.status = GrievanceStatus.DISPUTED.value
            grievance.updated_at = now

            dispute_history = GrievanceStatusHistory(
                grievance_id=grievance.grievance_id,
                from_status=previous_status,
                to_status=GrievanceStatus.DISPUTED.value,
                actor_type=HistoryActorType.CITIZEN.value,
                actor_user_id=live_citizen.user_id,
                citizen_summary=payload.reason,
                internal_note=None,
                outcome_summary=None,
                outcome_actor=None,
                outcome_at=None,
                created_at=now,
            )
            db.add(dispute_history)
            db.flush()

            from app.services.escalation_timer_service import (
                EscalationTriggerType,
                advance_escalation_level,
            )

            advance_escalation_level(
                db,
                grievance_id=grievance.grievance_id,
                trigger_type=EscalationTriggerType.DISPUTE,
                trigger_id=f"dispute:{grievance.grievance_id}:{dispute_history.history_id}",
                actor_user_id=None,
                actor_type=AuditActorType.SYSTEM,
                now_utc=now,
                commit=False,
            )

            add_success_audit(
                db,
                action=AuditAction.GRIEVANCE_DISPUTED,
                actor_type=AuditActorType.CITIZEN,
                actor_user_id=live_citizen.user_id,
                resource_type=AuditResourceType.GRIEVANCE,
                resource_id=grievance.grievance_id,
                policy_sensitive=grievance.policy_sensitive,
                policy_identity_hiding=grievance.policy_identity_hiding,
                has_grievance=True,
                created_at=now,
                metadata={
                    "from_status": previous_status,
                    "to_status": GrievanceStatus.DISPUTED.value,
                    "outcome_reason": "disputed_by_citizen",
                },
            )
            emit_notification(
                db,
                recipient_user_id=None,
                recipient_role=UserRole.ADMIN.value,
                grievance_id=grievance.grievance_id,
                notification_type="CITIZEN_DISPUTE",
                title=f"Citizen Disputed Outcome: {grievance.grievance_id[:8]}",
                message=(
                    f"Dept {grievance.department_id} disputed from {previous_status}. "
                    f"Reason: {payload.reason[:400]}"
                ),
                metadata={
                    "department_id": grievance.department_id,
                    "from_status": previous_status,
                    "requires_action": True,
                },
            )
            disputed_officer_id = get_latest_assigned_officer_id(db, grievance.grievance_id)
            if disputed_officer_id:
                emit_notification(
                    db,
                    recipient_user_id=disputed_officer_id,
                    recipient_role=UserRole.OFFICER.value,
                    grievance_id=grievance.grievance_id,
                    notification_type="CITIZEN_DISPUTE",
                    title=f"Citizen Disputed Case: {grievance.grievance_id[:8]}",
                    message=f"Reason: {payload.reason[:400]}",
                    metadata={"department_id": grievance.department_id, "from_status": previous_status},
                )
            db_error_audit = {
                "action": AuditAction.GRIEVANCE_DISPUTED,
                "actor_type": AuditActorType.CITIZEN,
                "actor_user_id": live_citizen.user_id,
                "resource_type": AuditResourceType.GRIEVANCE,
                "resource_id": grievance.grievance_id,
                "outcome": AuditOutcome.FAILURE,
                "policy_sensitive": grievance.policy_sensitive,
                "policy_identity_hiding": grievance.policy_identity_hiding,
                "has_grievance": True,
                "metadata": {
                    "from_status": previous_status,
                    "outcome_reason": "db_error",
                },
            }
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                raise
            db.refresh(grievance)
            return grievance
    except HTTPException:
        if failure_audit is not None:
            record_business_failure_audit(db, **failure_audit)
        raise
    except IntegrityError:
        if db_error_audit is not None:
            record_business_failure_audit(db, **db_error_audit)
        raise


def admin_adjudicate_grievance(
    db: Session,
    *,
    acting_admin: User,
    grievance_id: str,
    payload: AdminAdjudicateRequest,
) -> tuple[Grievance, list[GrievanceAssignment], list[GrievanceStatusHistory]]:
    """Execute Admin REOPEN, CLOSE, or REJECT adjudication preserving original outcome history."""
    cleaned_gid = normalize_grievance_id(grievance_id)
    acting_admin_id = acting_admin.user_id
    expected_tv = acting_admin.token_version
    failure_audit: dict[str, Any] | None = None
    db_error_audit: dict[str, Any] | None = None

    try:
        with _lock_ctx(db):
            _discard_clean_read_tx(db)

            # 1. Lock user
            locked_users = _lock_users(db, [acting_admin_id])
            live_admin = locked_users.get(acting_admin_id)
            if (
                live_admin is None
                or live_admin.role != UserRole.ADMIN.value
                or not live_admin.is_active
                or live_admin.token_version != expected_tv
            ):
                failure_audit = _auth_fail_dict(
                    live_user=live_admin,
                    user_id=acting_admin_id,
                    route_name="admin_adjudicate_grievance_endpoint",
                    expected_role=UserRole.ADMIN.value,
                )
                db.rollback()
                raise _unauthorized()

            # 2. Lock grievance
            grievance = _lock_grievance(db, cleaned_gid)
            if grievance is None:
                failure_audit = {
                    "action": AuditAction.GRIEVANCE_ADJUDICATED,
                    "actor_type": AuditActorType.ADMIN,
                    "actor_user_id": acting_admin_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": cleaned_gid,
                    "outcome": AuditOutcome.FAILURE,
                    "has_grievance": False,
                    "metadata": {
                        "action": payload.action.value,
                        "outcome_reason": "grievance_not_found",
                    },
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Grievance not found.",
                )

            # 3. Lock active assignments
            active_assignments = _lock_active_assignments(db, grievance.grievance_id)
            now = utc_now()
            previous_status = grievance.status
            ended_assignment_id: str | None = None

            if payload.action == AdminAdjudicateAction.REOPEN:
                if previous_status != GrievanceStatus.DISPUTED.value:
                    failure_audit = {
                        "action": AuditAction.GRIEVANCE_ADJUDICATED,
                        "actor_type": AuditActorType.ADMIN,
                        "actor_user_id": acting_admin_id,
                        "resource_type": AuditResourceType.GRIEVANCE,
                        "resource_id": grievance.grievance_id,
                        "outcome": AuditOutcome.FAILURE,
                        "policy_sensitive": grievance.policy_sensitive,
                        "policy_identity_hiding": grievance.policy_identity_hiding,
                        "has_grievance": True,
                        "metadata": {
                            "action": payload.action.value,
                            "from_status": previous_status,
                            "outcome_reason": "invalid_status_transition",
                        },
                    }
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Cannot reopen grievance from status '{previous_status}'.",
                    )
                if active_assignments:
                    ended_assignment_id = active_assignments[0].assignment_id
                for active in active_assignments:
                    active.is_active = False
                    active.ended_at = now
                    active.ended_by_user_id = acting_admin_id
                    active.ended_reason = AssignmentEndedReason.DISPUTE_REOPENED.value

                grievance.status = GrievanceStatus.REOPENED.value
                grievance.reopened_count += 1
                grievance.resolution_summary = None
                grievance.resolution_actor = None
                grievance.resolved_at = None
                grievance.closed_at = None
                grievance.ai_auto_closed = False
                grievance.updated_at = now

                db.add(
                    GrievanceStatusHistory(
                        grievance_id=grievance.grievance_id,
                        from_status=previous_status,
                        to_status=GrievanceStatus.REOPENED.value,
                        actor_type=HistoryActorType.ADMIN.value,
                        actor_user_id=acting_admin_id,
                        citizen_summary=payload.citizen_summary,
                        internal_note=payload.internal_note,
                        outcome_summary=None,
                        outcome_actor=None,
                        outcome_at=None,
                        created_at=now,
                    )
                )
                outcome_reason = "reopened"
            elif payload.action == AdminAdjudicateAction.CLOSE:
                if previous_status not in (
                    GrievanceStatus.RESOLVED.value,
                    GrievanceStatus.DISPUTED.value,
                ):
                    failure_audit = {
                        "action": AuditAction.GRIEVANCE_ADJUDICATED,
                        "actor_type": AuditActorType.ADMIN,
                        "actor_user_id": acting_admin_id,
                        "resource_type": AuditResourceType.GRIEVANCE,
                        "resource_id": grievance.grievance_id,
                        "outcome": AuditOutcome.FAILURE,
                        "policy_sensitive": grievance.policy_sensitive,
                        "policy_identity_hiding": grievance.policy_identity_hiding,
                        "has_grievance": True,
                        "metadata": {
                            "action": payload.action.value,
                            "from_status": previous_status,
                            "outcome_reason": "invalid_status_transition",
                        },
                    }
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Cannot close grievance from status '{previous_status}'.",
                    )
                open_required_tasks = open_required_task_count(db, grievance.grievance_id)
                if open_required_tasks:
                    failure_audit = {
                        "action": AuditAction.GRIEVANCE_ADJUDICATED,
                        "actor_type": AuditActorType.ADMIN,
                        "actor_user_id": acting_admin_id,
                        "resource_type": AuditResourceType.GRIEVANCE,
                        "resource_id": grievance.grievance_id,
                        "outcome": AuditOutcome.FAILURE,
                        "policy_sensitive": grievance.policy_sensitive,
                        "policy_identity_hiding": grievance.policy_identity_hiding,
                        "has_grievance": True,
                        "metadata": {
                            "action": payload.action.value,
                            "from_status": previous_status,
                            "outcome_reason": "invalid_status_transition",
                        },
                    }
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "Cannot close grievance: "
                            f"{open_required_tasks} required department task(s) are still open."
                        ),
                    )
                # Preserve original resolution_summary, resolution_actor, and resolved_at
                # (including resolved_at=None when upholding an originally REJECTED grievance).
                grievance.status = GrievanceStatus.CLOSED.value
                grievance.closed_at = now
                grievance.updated_at = now
                _resolve_active_sla_escalations(db, grievance.grievance_id)

                db.add(
                    GrievanceStatusHistory(
                        grievance_id=grievance.grievance_id,
                        from_status=previous_status,
                        to_status=GrievanceStatus.CLOSED.value,
                        actor_type=HistoryActorType.ADMIN.value,
                        actor_user_id=acting_admin_id,
                        citizen_summary=payload.citizen_summary,
                        internal_note=payload.internal_note,
                        outcome_summary=None,
                        outcome_actor=None,
                        outcome_at=None,
                        created_at=now,
                    )
                )
                outcome_reason = "closed"
            else:
                if previous_status not in _REJECTABLE_STATUSES:
                    failure_audit = {
                        "action": AuditAction.GRIEVANCE_ADJUDICATED,
                        "actor_type": AuditActorType.ADMIN,
                        "actor_user_id": acting_admin_id,
                        "resource_type": AuditResourceType.GRIEVANCE,
                        "resource_id": grievance.grievance_id,
                        "outcome": AuditOutcome.FAILURE,
                        "policy_sensitive": grievance.policy_sensitive,
                        "policy_identity_hiding": grievance.policy_identity_hiding,
                        "has_grievance": True,
                        "metadata": {
                            "action": payload.action.value,
                            "from_status": previous_status,
                            "outcome_reason": "invalid_status_transition",
                        },
                    }
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Cannot reject grievance from status '{previous_status}'.",
                    )
                assert payload.rejection_reason is not None
                if active_assignments:
                    ended_assignment_id = active_assignments[0].assignment_id
                for active in active_assignments:
                    active.is_active = False
                    active.ended_at = now
                    active.ended_by_user_id = acting_admin_id
                    active.ended_reason = AssignmentEndedReason.REJECTED.value

                grievance.status = GrievanceStatus.REJECTED.value
                grievance.resolution_summary = payload.rejection_reason
                grievance.resolution_actor = ResolutionActor.ADMIN_SUPERVISOR.value
                grievance.ai_auto_closed = False
                grievance.resolved_at = None
                grievance.closed_at = None
                grievance.updated_at = now
                _resolve_active_sla_escalations(db, grievance.grievance_id)

                db.add(
                    GrievanceStatusHistory(
                        grievance_id=grievance.grievance_id,
                        from_status=previous_status,
                        to_status=GrievanceStatus.REJECTED.value,
                        actor_type=HistoryActorType.ADMIN.value,
                        actor_user_id=acting_admin_id,
                        citizen_summary=payload.citizen_summary,
                        internal_note=payload.internal_note,
                        outcome_summary=payload.rejection_reason,
                        outcome_actor=ResolutionActor.ADMIN_SUPERVISOR.value,
                        outcome_at=None,
                        created_at=now,
                    )
                )
                outcome_reason = "rejected"

            add_success_audit(
                db,
                action=AuditAction.GRIEVANCE_ADJUDICATED,
                actor_type=AuditActorType.ADMIN,
                actor_user_id=acting_admin_id,
                resource_type=AuditResourceType.GRIEVANCE,
                resource_id=grievance.grievance_id,
                policy_sensitive=grievance.policy_sensitive,
                policy_identity_hiding=grievance.policy_identity_hiding,
                has_grievance=True,
                created_at=now,
                metadata={
                    "action": payload.action.value,
                    "from_status": previous_status,
                    "to_status": grievance.status,
                    "reopened_count": grievance.reopened_count,
                    "ended_assignment_id": ended_assignment_id,
                    "outcome_reason": outcome_reason,
                },
            )
            adj_officer_ids = {a.officer_user_id for a in active_assignments if a.officer_user_id}
            if not adj_officer_ids:
                last_off = get_latest_assigned_officer_id(db, grievance.grievance_id)
                if last_off:
                    adj_officer_ids.add(last_off)
            for off_id in adj_officer_ids:
                emit_notification(
                    db,
                    recipient_user_id=off_id,
                    recipient_role=UserRole.OFFICER.value,
                    grievance_id=grievance.grievance_id,
                    notification_type="ADMIN_ADJUDICATION",
                    title=f"Admin Adjudicated {grievance.grievance_id[:8]}: {payload.action.value}",
                    message=f"New status: {grievance.status}. {payload.citizen_summary[:350]}",
                    metadata={
                        "action": payload.action.value,
                        "to_status": grievance.status,
                    },
                )
            db_error_audit = {
                "action": AuditAction.GRIEVANCE_ADJUDICATED,
                "actor_type": AuditActorType.ADMIN,
                "actor_user_id": acting_admin_id,
                "resource_type": AuditResourceType.GRIEVANCE,
                "resource_id": grievance.grievance_id,
                "outcome": AuditOutcome.FAILURE,
                "policy_sensitive": grievance.policy_sensitive,
                "policy_identity_hiding": grievance.policy_identity_hiding,
                "has_grievance": True,
                "metadata": {
                    "action": payload.action.value,
                    "from_status": previous_status,
                    "outcome_reason": "db_error",
                },
            }
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                raise

            db.refresh(grievance)
            return (
                grievance,
                _load_grievance_assignments(db, grievance.grievance_id),
                _load_grievance_history(db, grievance.grievance_id),
            )
    except HTTPException:
        if failure_audit is not None:
            record_business_failure_audit(db, **failure_audit)
        raise
    except IntegrityError:
        if db_error_audit is not None:
            record_business_failure_audit(db, **db_error_audit)
        raise

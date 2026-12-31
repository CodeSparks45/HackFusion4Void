"""Direct Rule Editor service backed by immutable versioned policy snapshots.

Reads directly from the current ACTIVE PolicyVersion and applies edits safely by
cloning the active snapshot into a new internal version, validating it through
`import_policy_snapshot` (which invokes `validate_policy_snapshot_bytes`), and
activating it atomically via `activate_policy_version`.
"""

import csv
import io
import re
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.policy_version import (
    PolicyCategory,
    PolicyDepartment,
    PolicyField,
    PolicyLocalRule,
    PolicyVersion,
)
from app.schemas.policy import (
    PolicyCategoryRuleItem,
    PolicyCategoryRuleUpdateRequest,
    PolicyCategoryRuleUpdateResponse,
    PolicyRuleDepartmentOption,
    PolicyRuleFieldOption,
    PolicyRuleLocalOverrideItem,
    PolicyRulesSnapshotResponse,
)
from app.services.active_policy_resolver import get_active_policy_version
from app.services.escalation_timer_service import DEFAULT_ESCALATION_HOURS
from app.services.policy_activation_service import activate_policy_version
from app.services.policy_csv_parser import (
    CATEGORY_BASE_REQUIRED_COLS,
    CATEGORY_OPTIONAL_COLS,
    DEPARTMENT_REQUIRED_COLS,
    FIELDS_REQUIRED_COLS,
    LOCAL_RULES_REQUIRED_COLS,
    version_number,
)
from app.services.policy_import_service import import_policy_snapshot

_TALUKA_LIST_PREFIX_RE = re.compile(r"^[^:]+:\s*")


def _extract_supported_talukas(
    departments: list[PolicyDepartment],
    local_rules: list[PolicyLocalRule],
) -> list[str]:
    """Derive supported talukas strictly from active DB policy records."""
    found: set[str] = set()
    for dept in departments:
        mapping = (dept.jurisdiction_mapping or "").strip()
        if ";" in mapping:
            body = _TALUKA_LIST_PREFIX_RE.sub("", mapping)
            for item in body.split(";"):
                cleaned = item.strip()
                if cleaned:
                    found.add(cleaned)
    for rule in local_rules:
        if rule.taluka and rule.taluka.strip():
            found.add(rule.taluka.strip())
    return sorted(found)


def _category_to_rule_item(
    cat: PolicyCategory,
    overrides: list[PolicyLocalRule],
) -> PolicyCategoryRuleItem:
    is_protected = bool(cat.sensitive or cat.identity_hiding)
    auto_close_allowed = bool(cat.auto_resolution_allowed) and (not is_protected)
    requires_human_review = is_protected or (not auto_close_allowed)
    req_fields = [f.strip() for f in (cat.required_fields or "").split("|") if f.strip()]
    return PolicyCategoryRuleItem(
        category_id=cat.category_id,
        category=cat.category,
        subcategory=cat.subcategory,
        department_id=cat.responsible_department_id,
        department_name=cat.responsible_department,
        default_priority=cat.default_priority,
        sla_days=int(cat.sla_days),
        required_fields=req_fields,
        evidence_mode=cat.evidence_mode or None,
        sensitive=bool(cat.sensitive),
        identity_hiding=bool(cat.identity_hiding),
        requires_human_review=requires_human_review,
        auto_resolution_allowed=bool(cat.auto_resolution_allowed),
        auto_close_allowed=auto_close_allowed,
        escalation_hours=cat.escalation_hours or None,
        policy_note=cat.policy_note,
        local_overrides=[
            PolicyRuleLocalOverrideItem(
                taluka=lr.taluka,
                department_id=lr.department_id,
                sla_days=int(lr.sla_days),
                require_review=bool(lr.require_review),
            )
            for lr in sorted(overrides, key=lambda r: r.taluka.lower())
        ],
    )


def _next_internal_version_code(db: Session) -> tuple[str, int]:
    """Allocate the next sequential internal policy snapshot code (e.g. V2, V3, V4)."""
    existing_codes = list(db.scalars(select(PolicyVersion.version_code)).all())
    max_num = 0
    for code in existing_codes:
        try:
            max_num = max(max_num, version_number(code))
        except ValueError:
            continue
    next_num = max_num + 1
    return f"V{next_num}", next_num


def _bool_csv(value: bool) -> str:
    return "True" if value else "False"


def _to_csv_bytes(headers: tuple[str, ...], rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(headers)
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def get_active_rules_snapshot(db: Session) -> PolicyRulesSnapshotResponse:
    """Return real active category rules, declared fields, departments, and talukas."""
    active_ver = get_active_policy_version(db)
    departments = list(
        db.scalars(
            select(PolicyDepartment)
            .where(PolicyDepartment.policy_version_id == active_ver.version_id)
            .order_by(PolicyDepartment.department_id.asc())
        ).all()
    )
    fields = list(
        db.scalars(
            select(PolicyField)
            .where(PolicyField.policy_version_id == active_ver.version_id)
            .order_by(PolicyField.field_id.asc())
        ).all()
    )
    categories = list(
        db.scalars(
            select(PolicyCategory)
            .where(PolicyCategory.policy_version_id == active_ver.version_id)
            .order_by(PolicyCategory.category_id.asc())
        ).all()
    )
    local_rules = list(
        db.scalars(
            select(PolicyLocalRule)
            .where(PolicyLocalRule.policy_version_id == active_ver.version_id)
            .order_by(PolicyLocalRule.category_id.asc(), PolicyLocalRule.taluka.asc())
        ).all()
    )

    overrides_by_cat: dict[str, list[PolicyLocalRule]] = {}
    for lr in local_rules:
        overrides_by_cat.setdefault(lr.category_id, []).append(lr)

    return PolicyRulesSnapshotResponse(
        categories=[
            _category_to_rule_item(cat, overrides_by_cat.get(cat.category_id, []))
            for cat in categories
        ],
        available_fields=[
            PolicyRuleFieldOption(
                field_id=f.field_id,
                prompt=f.prompt,
                field_type=f.field_type,
                constraint_expr=f.constraint_expr,
            )
            for f in fields
        ],
        departments=[
            PolicyRuleDepartmentOption(
                department_id=d.department_id,
                department_name=d.department_name,
            )
            for d in departments
        ],
        supported_talukas=_extract_supported_talukas(departments, local_rules),
        last_updated_at=active_ver.activated_at or active_ver.created_at,
    )


def update_category_rule(
    db: Session,
    *,
    category_id: str,
    payload: PolicyCategoryRuleUpdateRequest,
    admin_user_id: str,
) -> PolicyCategoryRuleUpdateResponse:
    """Update a single category rule through internal snapshot validation & live activation."""
    active_ver = get_active_policy_version(db)
    departments = list(
        db.scalars(
            select(PolicyDepartment)
            .where(PolicyDepartment.policy_version_id == active_ver.version_id)
            .order_by(PolicyDepartment.department_id.asc())
        ).all()
    )
    fields = list(
        db.scalars(
            select(PolicyField)
            .where(PolicyField.policy_version_id == active_ver.version_id)
            .order_by(PolicyField.field_id.asc())
        ).all()
    )
    categories = list(
        db.scalars(
            select(PolicyCategory)
            .where(PolicyCategory.policy_version_id == active_ver.version_id)
            .order_by(PolicyCategory.category_id.asc())
        ).all()
    )
    local_rules = list(
        db.scalars(
            select(PolicyLocalRule)
            .where(PolicyLocalRule.policy_version_id == active_ver.version_id)
            .order_by(PolicyLocalRule.category_id.asc(), PolicyLocalRule.taluka.asc())
        ).all()
    )

    target_cat = next((c for c in categories if c.category_id == category_id), None)
    if target_cat is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Category '{category_id}' was not found in the active policy.",
        )

    # Preserve deterministic governance rule semantics:
    # - Requiring human review disables auto-resolution/auto-closure.
    # - Protected categories (sensitive / identity_hiding) can never auto-close; if an Admin
    #   requests auto_resolution_allowed=True on one, pass it through so the policy validator
    #   rejects it with UNSAFE_PROTECTED_CLOSURE.
    desired_auto_resolution = bool(payload.auto_resolution_allowed)
    if payload.require_human_review and desired_auto_resolution:
        desired_auto_resolution = False

    cleaned_req_fields: list[str] = []
    seen_fields: set[str] = set()
    for fid in payload.required_fields:
        cleaned = fid.strip()
        if cleaned and cleaned not in seen_fields:
            cleaned_req_fields.append(cleaned)
            seen_fields.add(cleaned)

    next_code, next_num = _next_internal_version_code(db)

    dept_bytes = _to_csv_bytes(
        DEPARTMENT_REQUIRED_COLS,
        [
            [
                d.department_id,
                d.department_name,
                d.service_scope,
                d.jurisdiction_type,
                d.jurisdiction_mapping,
                d.contact_email_demo,
                d.contact_channel,
                d.mock_webhook_id,
                _bool_csv(bool(d.is_real_contact)),
                d.notes,
            ]
            for d in departments
        ],
    )

    field_bytes = _to_csv_bytes(
        FIELDS_REQUIRED_COLS,
        [
            [f.field_id, f.prompt, f.field_type, f.constraint_expr]
            for f in fields
        ],
    )

    cat_headers = CATEGORY_BASE_REQUIRED_COLS + CATEGORY_OPTIONAL_COLS
    cat_rows: list[list[str]] = []
    for c in categories:
        if c.category_id == category_id:
            sla_days = int(payload.sla_days)
            auto_res = desired_auto_resolution
            req_fields_str = "|".join(cleaned_req_fields)
            ev_mode = (payload.evidence_mode or "").strip()
            esc_hours = (payload.escalation_hours or "").strip()
            policy_note = payload.policy_note.strip() if payload.policy_note is not None else c.policy_note
        else:
            sla_days = int(c.sla_days)
            auto_res = bool(c.auto_resolution_allowed)
            req_fields_str = c.required_fields or ""
            ev_mode = (c.evidence_mode or "").strip()
            esc_hours = (c.escalation_hours or "").strip()
            policy_note = c.policy_note

        # Respect version-aware validator requirements without altering explicit choices.
        if next_num >= 3 and not ev_mode:
            ev_mode = "officer_note"
        if next_num >= 4 and not esc_hours:
            esc_hours = DEFAULT_ESCALATION_HOURS

        cat_rows.append(
            [
                c.category_id,
                c.category,
                c.subcategory,
                c.responsible_department_id,
                c.responsible_department,
                c.default_assignee,
                str(sla_days),
                _bool_csv(bool(c.sensitive)),
                _bool_csv(bool(c.identity_hiding)),
                c.default_priority,
                _bool_csv(auto_res),
                policy_note,
                req_fields_str,
                ev_mode,
                esc_hours,
            ]
        )
    cat_bytes = _to_csv_bytes(cat_headers, cat_rows)

    lr_rows: list[list[str]] = [
        [
            lr.category_id,
            lr.taluka,
            lr.department_id,
            str(int(lr.sla_days)),
            _bool_csv(bool(lr.require_review)),
        ]
        for lr in local_rules
        if lr.category_id != category_id
    ]
    for ov in payload.local_overrides:
        lr_rows.append(
            [
                category_id,
                ov.taluka.strip(),
                ov.department_id.strip(),
                str(int(ov.sla_days)),
                _bool_csv(bool(ov.require_review)),
            ]
        )
    lr_bytes = _to_csv_bytes(LOCAL_RULES_REQUIRED_COLS, lr_rows)

    # Validate & persist through the exact existing policy import service.
    req_id = f"rule-edit-{category_id}-{uuid.uuid4().hex[:12]}"
    import_result = import_policy_snapshot(
        db,
        version_code=next_code,
        department_directory_bytes=dept_bytes,
        fields_bytes=field_bytes,
        category_master_bytes=cat_bytes,
        local_rules_bytes=lr_bytes,
        initiating_admin_id=admin_user_id,
        import_request_id=req_id,
    )
    if import_result.status == "REJECTED":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "Rule update failed validation.",
                "errors": [e.model_dump(mode="json") for e in import_result.errors],
            },
        )

    # Atomically activate & reconcile through the exact existing activation service.
    act_result = activate_policy_version(
        db,
        version_code=next_code,
        admin_user_id=admin_user_id,
        activation_request_id=f"activate-{req_id}",
    )

    updated_cat = db.scalar(
        select(PolicyCategory).where(
            PolicyCategory.policy_version_id == act_result.version_id,
            PolicyCategory.category_id == category_id,
        )
    )
    updated_overrides = list(
        db.scalars(
            select(PolicyLocalRule).where(
                PolicyLocalRule.policy_version_id == act_result.version_id,
                PolicyLocalRule.category_id == category_id,
            )
        ).all()
    )
    assert updated_cat is not None

    return PolicyCategoryRuleUpdateResponse(
        category=_category_to_rule_item(updated_cat, updated_overrides),
        updated_at=act_result.activated_at,
        reconciled_open_grievances=act_result.reconciled_open_grievances,
        grievances_missing_fields=act_result.grievances_missing_fields,
        message=(
            f"Rules updated for {updated_cat.category} — {updated_cat.subcategory} "
            "and applied live to new grievances without restarting the server."
        ),
    )

"""Admin-only endpoints for policy snapshot listing and CSV import validation."""

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_roles
from app.models.user import User, UserRole
from app.schemas.policy import (
    PolicyActivationRequest,
    PolicyActivationResponse,
    PolicyCategoryRuleUpdateRequest,
    PolicyCategoryRuleUpdateResponse,
    PolicyImportResponse,
    PolicyRulesSnapshotResponse,
    PolicyVersionListResponse,
)
from app.services.policy_activation_service import activate_policy_version
from app.services.policy_import_service import import_policy_snapshot, list_policy_versions
from app.services.policy_rule_editor_service import (
    get_active_rules_snapshot,
    update_category_rule,
)

router = APIRouter(prefix="/api/v1/admin/policies", tags=["admin-policies"])

MAX_POLICY_CSV_BYTES = 10 * 1024 * 1024


@router.get("/rules", response_model=PolicyRulesSnapshotResponse)
def get_active_rules_endpoint(
    _current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> PolicyRulesSnapshotResponse:
    """Return active category rules for the Direct Rule Editor (ADMIN only)."""
    return get_active_rules_snapshot(db)


@router.patch("/rules/{category_id}", response_model=PolicyCategoryRuleUpdateResponse)
def update_category_rule_endpoint(
    category_id: str,
    payload: PolicyCategoryRuleUpdateRequest,
    current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> PolicyCategoryRuleUpdateResponse:
    """Validate, persist internally as a new immutable snapshot, and activate live (ADMIN only)."""
    return update_category_rule(
        db,
        category_id=category_id,
        payload=payload,
        admin_user_id=current_admin.user_id,
    )


@router.get("", response_model=PolicyVersionListResponse)
def list_policy_versions_endpoint(
    _current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> PolicyVersionListResponse:
    """List all policy snapshot versions and active policy version."""
    return list_policy_versions(db)


@router.post("/import", response_model=PolicyImportResponse)
async def import_policy_snapshot_endpoint(
    version_code: str = Form(...),
    import_request_id: str | None = Form(default=None),
    department_directory: UploadFile = File(...),
    fields: UploadFile = File(...),
    grievance_category_master: UploadFile = File(...),
    local_rules: UploadFile = File(...),
    current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> PolicyImportResponse:
    """Parse, validate, and atomically persist a complete 4-CSV policy snapshot (non-active)."""
    dept_bytes = await department_directory.read(MAX_POLICY_CSV_BYTES + 1)
    fields_bytes = await fields.read(MAX_POLICY_CSV_BYTES + 1)
    cat_bytes = await grievance_category_master.read(MAX_POLICY_CSV_BYTES + 1)
    lr_bytes = await local_rules.read(MAX_POLICY_CSV_BYTES + 1)

    for name, payload in (
        ("department_directory", dept_bytes),
        ("fields", fields_bytes),
        ("grievance_category_master", cat_bytes),
        ("local_rules", lr_bytes),
    ):
        if len(payload) > MAX_POLICY_CSV_BYTES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"{name} exceeds maximum allowed CSV size.",
            )

    result = import_policy_snapshot(
        db,
        version_code=version_code,
        department_directory_bytes=dept_bytes,
        fields_bytes=fields_bytes,
        category_master_bytes=cat_bytes,
        local_rules_bytes=lr_bytes,
        initiating_admin_id=current_admin.user_id,
        import_request_id=import_request_id,
    )
    if result.status == "REJECTED":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=result.model_dump(mode="json"),
        )
    return result


@router.post("/{version_code}/activate", response_model=PolicyActivationResponse)
def activate_policy_version_endpoint(
    version_code: str,
    payload: PolicyActivationRequest | None = None,
    current_admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> PolicyActivationResponse:
    """Atomically activate a VALIDATED policy version without restarting the backend."""
    return activate_policy_version(
        db,
        version_code=version_code,
        admin_user_id=current_admin.user_id,
        activation_request_id=payload.activation_request_id if payload else None,
    )

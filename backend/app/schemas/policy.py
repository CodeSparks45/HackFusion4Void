"""Pydantic schemas for Extension 1 policy CSV import and strict validation."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class PolicyValidationErrorItem(BaseModel):
    """Structured deterministic validation error without sensitive citizen data."""

    model_config = ConfigDict(extra="forbid")

    file_name: str
    row_number: int | None = None
    record_id: str | None = None
    field_name: str | None = None
    error_code: str
    message: str


class PolicyImportSummaryCounts(BaseModel):
    """Row counts per configuration file in a policy snapshot."""

    model_config = ConfigDict(extra="forbid")

    departments: int = 0
    fields: int = 0
    categories: int = 0
    local_rules: int = 0


class PolicyImportResponse(BaseModel):
    """Response returned by policy snapshot import & validation."""

    model_config = ConfigDict(extra="forbid")

    version_id: str | None = None
    version_code: str
    status: Literal["VALIDATED", "REJECTED"]
    import_request_id: str | None = None
    content_hash: str
    idempotent_replay: bool = False
    counts: PolicyImportSummaryCounts
    errors: list[PolicyValidationErrorItem] = Field(default_factory=list)
    active_version_code: str | None = None


class PolicyVersionSummaryItem(BaseModel):
    """Summary of a persisted policy version."""

    model_config = ConfigDict(extra="forbid")

    version_id: str
    version_code: str
    policy_scope: str
    status: str
    import_request_id: str | None = None
    content_hash: str
    created_at: datetime
    validated_at: datetime | None = None
    activated_at: datetime | None = None
    superseded_at: datetime | None = None
    counts: PolicyImportSummaryCounts


class PolicyVersionListResponse(BaseModel):
    """List of policy versions and the current active version code."""

    model_config = ConfigDict(extra="forbid")

    active_version_code: str | None = None
    items: list[PolicyVersionSummaryItem] = Field(default_factory=list)


class PolicyActivationRequest(BaseModel):
    """Optional request metadata for runtime policy activation."""

    model_config = ConfigDict(extra="forbid")

    activation_request_id: str | None = Field(default=None, max_length=128)


class PolicyActivationResponse(BaseModel):
    """Structured response returned after runtime policy activation."""

    model_config = ConfigDict(extra="forbid")

    version_id: str
    version_code: str
    previous_active_version_code: str | None = None
    status: str
    activated_at: datetime | None = None
    reconciled_open_grievances: int = 0
    grievances_missing_fields: int = 0
    idempotent_replay: bool = False
    activation_request_id: str | None = None


class PolicyRuleFieldOption(BaseModel):
    """Declared dynamic intake field available for category required_fields."""

    model_config = ConfigDict(extra="forbid")

    field_id: str
    prompt: str
    field_type: str
    constraint_expr: str


class PolicyRuleDepartmentOption(BaseModel):
    """Department option from the active policy snapshot."""

    model_config = ConfigDict(extra="forbid")

    department_id: str
    department_name: str


class PolicyRuleLocalOverrideItem(BaseModel):
    """Local/taluka-specific SLA, department, and review override for a category."""

    model_config = ConfigDict(extra="forbid")

    taluka: str = Field(..., min_length=1, max_length=120)
    department_id: str = Field(..., min_length=1, max_length=64)
    sla_days: int = Field(..., ge=1, le=3650)
    require_review: bool = False


class PolicyCategoryRuleItem(BaseModel):
    """Active governance rule configuration for a single grievance category."""

    model_config = ConfigDict(extra="forbid")

    category_id: str
    category: str
    subcategory: str
    department_id: str
    department_name: str
    default_priority: str
    sla_days: int
    required_fields: list[str] = Field(default_factory=list)
    evidence_mode: str | None = None
    sensitive: bool
    identity_hiding: bool
    requires_human_review: bool
    auto_resolution_allowed: bool
    auto_close_allowed: bool
    escalation_hours: str | None = None
    policy_note: str
    local_overrides: list[PolicyRuleLocalOverrideItem] = Field(default_factory=list)


class PolicyRulesSnapshotResponse(BaseModel):
    """Direct municipal rule view backed by the active policy snapshot (no version jargon)."""

    model_config = ConfigDict(extra="forbid")

    categories: list[PolicyCategoryRuleItem] = Field(default_factory=list)
    available_fields: list[PolicyRuleFieldOption] = Field(default_factory=list)
    departments: list[PolicyRuleDepartmentOption] = Field(default_factory=list)
    supported_talukas: list[str] = Field(default_factory=list)
    last_updated_at: datetime | None = None


class PolicyCategoryRuleUpdateRequest(BaseModel):
    """Editable fields for a single category rule in the Direct Rule Editor."""

    model_config = ConfigDict(extra="forbid")

    sla_days: int = Field(..., ge=1, le=3650)
    required_fields: list[str] = Field(default_factory=list)
    evidence_mode: Literal["before_after", "officer_note", ""] | None = None
    require_human_review: bool
    auto_resolution_allowed: bool
    escalation_hours: str | None = Field(default=None, max_length=32)
    policy_note: str | None = Field(default=None, max_length=2000)
    local_overrides: list[PolicyRuleLocalOverrideItem] = Field(default_factory=list)


class PolicyCategoryRuleUpdateResponse(BaseModel):
    """Result returned after saving and live-activating a category rule edit."""

    model_config = ConfigDict(extra="forbid")

    category: PolicyCategoryRuleItem
    updated_at: datetime | None = None
    reconciled_open_grievances: int = 0
    grievances_missing_fields: int = 0
    message: str

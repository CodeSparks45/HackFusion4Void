"""Allowlisted metadata schemas, approved registries, summary templates, and masked audit DTOs."""

from datetime import datetime
import json
import re
from typing import Annotated, Any, Callable, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.config import settings
from app.models.audit_log import (
    AuditAction,
    AuditActorType,
    AuditAgentName,
    AuditLog,
    AuditOutcome,
    AuditResourceType,
    AuditRetentionClass,
)
from app.models.grievance import (
    GrievanceLanguage,
    GrievanceStatus,
    ResolutionActor,
)
from app.models.grievance_assignment import AssignmentEndedReason
from app.models.user import UserRole
from app.schemas.lifecycle import AdminAdjudicateAction

MAX_AUDIT_METADATA_DEPTH = 3
MAX_AUDIT_METADATA_KEYS = 24
MAX_AUDIT_METADATA_STR_LEN = 256
MAX_AUDIT_METADATA_BYTES = 4096
MAX_AUDIT_SUMMARY_LEN = 500

_UUID_PATTERN = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
_CODE_ID_PATTERN = r"^[A-Za-z0-9_-]{2,32}$"
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{1,63}$")
_JWT_LIKE_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")

# Closed registry of approved FastAPI route names across the API surface.
APPROVED_AUDIT_ROUTE_NAMES: frozenset[str] = frozenset(
    {
        "health_check",
        "register_citizen_endpoint",
        "login_endpoint",
        "refresh_token_endpoint",
        "logout_endpoint",
        "read_current_user_endpoint",
        "change_password_endpoint",
        "create_user_as_admin",
        "list_users_as_admin",
        "update_user_as_admin",
        "list_policy_versions_endpoint",
        "import_policy_snapshot_endpoint",
        "activate_policy_version_endpoint",
        "get_active_intake_schema_endpoint",
        "submit_citizen_followup_endpoint",
        "list_categories_endpoint",
        "get_category_endpoint",
        "list_departments_endpoint",
        "get_department_endpoint",
        "submit_grievance_endpoint",
        "list_citizen_grievances_endpoint",
        "get_citizen_grievance_endpoint",
        "get_citizen_grievance_history_endpoint",
        "confirm_grievance_resolution_endpoint",
        "dispute_grievance_endpoint",
        "list_officer_grievances_endpoint",
        "get_officer_grievance_detail_endpoint",
        "officer_transition_grievance_endpoint",
        "officer_dashboard_endpoint",
        "officer_handover_endpoint",
        "list_officer_pins_endpoint",
        "pin_grievance_endpoint",
        "unpin_grievance_endpoint",
        "get_acknowledge_endpoint",
        "acknowledge_grievance_endpoint",
        "list_case_notes_endpoint",
        "create_case_note_endpoint",
        "list_evidence_endpoint",
        "upload_evidence_endpoint",
        "download_evidence_endpoint",
        "officer_ai_summary_endpoint",
        "list_admin_grievances_endpoint",
        "get_admin_grievance_detail_endpoint",
        "admin_assign_grievance_endpoint",
        "admin_adjudicate_grievance_endpoint",
        "triage_grievance_endpoint",
        "list_grievance_triage_endpoint",
        "review_grievance_triage_endpoint",
        "list_admin_audit_logs_endpoint",
        "get_admin_audit_log_endpoint",
        "list_intake_languages_endpoint",
        "create_text_intake_draft_endpoint",
        "create_voice_intake_draft_endpoint",
        "list_intake_drafts_endpoint",
        "get_intake_draft_endpoint",
        "append_text_intake_turn_endpoint",
        "append_voice_intake_turn_endpoint",
        "patch_intake_draft_endpoint",
        "confirm_intake_draft_endpoint",
        "analyze_intake_images_endpoint",
        "upload_citizen_grievance_evidence_endpoint",
        "ingest_kb_document_endpoint",
        "list_kb_documents_endpoint",
        "list_kb_document_versions_endpoint",
        "get_kb_diagnostics_endpoint",
        "search_kb_endpoint",
        "rag_query_endpoint",
        "detect_duplicates_endpoint",
        "create_duplicate_group_endpoint",
        "list_duplicate_groups_endpoint",
        "get_duplicate_group_endpoint",
        "link_duplicate_member_endpoint",
        "list_sla_alerts_endpoint",
        "escalate_grievance_endpoint",
        "mark_all_notifications_read_endpoint",
        "list_admin_case_notes_endpoint",
        "create_admin_case_note_endpoint",
        "admin_resolve_grievance_endpoint",
        "request_senior_review_endpoint",
    }
)

APPROVED_AUDIT_AGENT_NAMES: frozenset[str] = frozenset(a.value for a in AuditAgentName)


def validate_approved_route_name(value: str) -> str:
    """Reject any route name not in the registered FastAPI route allowlist."""
    if not isinstance(value, str) or value not in APPROVED_AUDIT_ROUTE_NAMES:
        raise ValueError(f"Unapproved route_name '{value}' for audit metadata.")
    return value


def validate_approved_agent_name(value: str) -> str:
    """Reject any agent name not in the fixed approved agent registry."""
    if isinstance(value, AuditAgentName):
        return value.value
    if not isinstance(value, str) or value not in APPROVED_AUDIT_AGENT_NAMES:
        raise ValueError(f"Unapproved agent_name '{value}' for audit logging.")
    return value


def validate_approved_model_name(value: str) -> str:
    """Reject any model name not present in the configured approved model allowlist."""
    if not isinstance(value, str):
        raise ValueError("model_name must be a string.")
    cleaned = value.strip()
    if not _MODEL_NAME_RE.match(cleaned):
        raise ValueError(f"Invalid model_name format '{value}'.")
    configured = {
        entry.strip()
        for entry in settings.approved_audit_model_names
        if isinstance(entry, str) and entry.strip()
    }
    if cleaned not in configured:
        raise ValueError(
            f"Unconfigured/unapproved model_name '{cleaned}' for audit logging."
        )
    return cleaned


UUIDStr = Annotated[str, Field(min_length=36, max_length=36, pattern=_UUID_PATTERN)]
CodeIdStr = Annotated[str, Field(min_length=2, max_length=32, pattern=_CODE_ID_PATTERN)]
RouteNameStr = Annotated[str, AfterValidator(validate_approved_route_name)]
AgentNameStr = Annotated[str, AfterValidator(validate_approved_agent_name)]
ModelNameStr = Annotated[str, AfterValidator(validate_approved_model_name)]
ConfidenceScore = Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
PolicyRuleCode = Literal[
    "CATEGORY_MASTER_STANDARD",
    "SENSITIVE_HUMAN_REVIEW",
    "IDENTITY_HIDING_HUMAN_REVIEW",
    "AUTO_RES_DISABLED_HUMAN_REVIEW",
    "AI_AUTO_CLOSE_BLOCKED",
    "AI_REJECTION_BLOCKED",
    "CITIZEN_CONFIRMATION_REQUIRED",
    "OFFICER_CLEARANCE_REQUIRED",
    "OFFICER_DEPT_MATCH_REQUIRED",
]


class AuditMetadataBase(BaseModel):
    """Base schema for allowlisted, immutable per-action audit metadata."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class AuthCitizenRegisteredMetadata(AuditMetadataBase):
    role: Literal[UserRole.CITIZEN] = UserRole.CITIZEN
    outcome_reason: Literal["registered", "duplicate_email", "rate_limited"]


class AuthLoginMetadata(AuditMetadataBase):
    outcome_reason: Literal[
        "authenticated",
        "invalid_credentials",
        "inactive_account",
        "rate_limited",
    ]
    token_version: Annotated[int, Field(ge=1)] | None = None


class AuthPasswordChangedMetadata(AuditMetadataBase):
    outcome_reason: Literal[
        "rotated",
        "invalid_current_password",
        "same_password_rejected",
        "inactive_account",
    ]
    new_token_version: Annotated[int, Field(ge=1)] | None = None


class AuthTokenRejectedMetadata(AuditMetadataBase):
    reason_code: Literal[
        "inactive_user",
        "stale_token_version",
        "role_mismatch",
        "invalid_token",
    ]
    route_name: RouteNameStr


class RbacAccessDeniedMetadata(AuditMetadataBase):
    required_roles: Annotated[list[UserRole], Field(min_length=1, max_length=3)]
    actual_role: UserRole
    route_name: RouteNameStr


class AdminBootstrapCreatedMetadata(AuditMetadataBase):
    target_role: Literal[UserRole.ADMIN] = UserRole.ADMIN
    allow_additional_admin: bool
    outcome_reason: Literal[
        "provisioned",
        "admin_exists_rejected",
        "duplicate_email",
        "validation_failed",
    ]


class AdminUserCreatedMetadata(AuditMetadataBase):
    target_role: UserRole
    department_id: CodeIdStr | None = None
    can_handle_sensitive: bool
    outcome_reason: Literal[
        "created",
        "duplicate_email",
        "invalid_department",
        "invalid_role_shape",
        "weak_admin_password",
    ]


class AdminUserUpdatedMetadata(AuditMetadataBase):
    changed_fields: Annotated[
        list[
            Literal[
                "full_name",
                "role",
                "department_id",
                "can_handle_sensitive",
                "is_active",
            ]
        ],
        Field(max_length=5),
    ]
    security_state_changed: bool
    revoked_assignment_count: Annotated[int, Field(ge=0)]
    revocation_reason: AssignmentEndedReason | None = None
    outcome_reason: Literal[
        "updated",
        "updated_with_revocation",
        "target_not_found",
        "promotion_blocked",
        "self_lockout_blocked",
        "last_admin_blocked",
        "invalid_department",
        "invalid_role_shape",
        "missing_fields",
        "db_error",
    ]


class GrievanceSubmittedMetadata(AuditMetadataBase):
    category_id: CodeIdStr | None = None
    department_id: CodeIdStr | None = None
    initial_status: Literal[
        GrievanceStatus.SUBMITTED,
        GrievanceStatus.UNDER_HUMAN_REVIEW,
    ] | None = None
    policy_sensitive: bool | None = None
    policy_identity_hiding: bool | None = None
    policy_requires_human_review: bool | None = None
    policy_routing_mode: Literal["HUMAN_REVIEW_REQUIRED", "STANDARD_ELIGIBLE"] | None = None
    input_language: GrievanceLanguage
    outcome_reason: Literal[
        "created",
        "confirmation_required",
        "unknown_category",
        "integrity_error",
        "policy_field_validation_failed",
        "missing_active_policy",
    ]


class GrievanceIdempotencyConflictMetadata(AuditMetadataBase):
    outcome_reason: Literal["payload_mismatch_409"] = "payload_mismatch_409"


class GrievanceAssignedMetadata(AuditMetadataBase):
    assignment_id: UUIDStr | None = None
    officer_user_id: UUIDStr | None = None
    department_id: CodeIdStr | None = None
    from_status: GrievanceStatus | None = None
    to_status: Literal[GrievanceStatus.ASSIGNED] | None = None
    policy_sensitive: bool | None = None
    policy_identity_hiding: bool | None = None
    outcome_reason: Literal[
        "assigned",
        "target_not_found",
        "inactive_or_non_officer",
        "grievance_not_found",
        "invalid_status",
        "unknown_department",
        "department_mismatch",
        "clearance_required",
        "concurrent_conflict",
    ]


class GrievanceReassignedMetadata(AuditMetadataBase):
    assignment_id: UUIDStr
    prior_assignment_id: UUIDStr
    officer_user_id: UUIDStr
    department_id: CodeIdStr
    from_status: GrievanceStatus
    to_status: Literal[GrievanceStatus.ASSIGNED] = GrievanceStatus.ASSIGNED
    policy_sensitive: bool
    policy_identity_hiding: bool
    outcome_reason: Literal["reassigned"] = "reassigned"


class GrievanceAssignmentRevokedMetadata(AuditMetadataBase):
    assignment_id: UUIDStr
    officer_user_id: UUIDStr
    ended_reason: Literal[
        AssignmentEndedReason.OFFICER_DEACTIVATED,
        AssignmentEndedReason.OFFICER_DEMOTED,
        AssignmentEndedReason.OFFICER_DEPT_CHANGED,
        AssignmentEndedReason.CLEARANCE_REVOKED,
    ]
    from_status: GrievanceStatus
    to_status: GrievanceStatus


class GrievanceStatusTransitionedMetadata(AuditMetadataBase):
    assignment_id: UUIDStr | None = None
    from_status: GrievanceStatus | None = None
    to_status: Literal[
        GrievanceStatus.IN_PROGRESS,
        GrievanceStatus.RESOLVED,
    ] | None = None
    resolution_actor: Literal[ResolutionActor.HUMAN_OFFICER] | None = None
    outcome_reason: Literal[
        "transitioned_in_progress",
        "resolved",
        "grievance_not_assigned_or_ineligible",
        "invalid_status_transition",
        "evidence_mode_before_after_required",
        "evidence_mode_before_after_duplicate",
        "evidence_mode_officer_note_required",
        "unsupported_evidence_mode",
        "db_error",
    ]


class GrievanceResolutionConfirmedMetadata(AuditMetadataBase):
    from_status: GrievanceStatus | None = None
    to_status: Literal[GrievanceStatus.CLOSED] | None = None
    outcome_reason: Literal[
        "closed_by_citizen",
        "grievance_not_found",
        "invalid_status_transition",
        "db_error",
    ]


class GrievanceDisputedMetadata(AuditMetadataBase):
    from_status: GrievanceStatus | None = None
    to_status: Literal[GrievanceStatus.DISPUTED] | None = None
    outcome_reason: Literal[
        "disputed_by_citizen",
        "grievance_not_found",
        "invalid_status_transition",
        "db_error",
    ]


class GrievanceAdjudicatedMetadata(AuditMetadataBase):
    action: AdminAdjudicateAction
    from_status: GrievanceStatus | None = None
    to_status: Literal[
        GrievanceStatus.REOPENED,
        GrievanceStatus.CLOSED,
        GrievanceStatus.REJECTED,
    ] | None = None
    reopened_count: Annotated[int, Field(ge=0)] | None = None
    ended_assignment_id: UUIDStr | None = None
    outcome_reason: Literal[
        "reopened",
        "closed",
        "rejected",
        "grievance_not_found",
        "invalid_status_transition",
        "db_error",
    ]


class ProtectedGrievanceAccessedMetadata(AuditMetadataBase):
    policy_sensitive: bool
    policy_identity_hiding: bool
    access_scope: Literal["detail"] = "detail"
    actor_department_id: CodeIdStr | None = None


class AiIntakeStructuredMetadata(AuditMetadataBase):
    agent_name: AgentNameStr
    model_name: ModelNameStr
    input_language: GrievanceLanguage | Literal["uncertain"]
    candidate_category_id: CodeIdStr | None = None
    confidence: ConfidenceScore | None = None
    outcome_reason: Literal["draft_generated", "follow_up_requested", "extraction_failed"]


class AiPolicyEvaluatedMetadata(AuditMetadataBase):
    agent_name: AgentNameStr
    model_name: ModelNameStr
    policy_rule: PolicyRuleCode
    policy_routing_mode: Literal["HUMAN_REVIEW_REQUIRED", "STANDARD_ELIGIBLE"]
    policy_sensitive: bool
    policy_identity_hiding: bool
    confidence: ConfidenceScore | None = None
    outcome_reason: Literal["evaluated", "escalated_to_human_review", "blocked_by_policy"]


class AiRagRetrievedMetadata(AuditMetadataBase):
    agent_name: AgentNameStr
    model_name: ModelNameStr
    retrieved_case_count: Annotated[int, Field(ge=0, le=100)]
    confidence: ConfidenceScore | None = None
    outcome_reason: Literal["retrieved", "no_matches", "retrieval_failed"]


class AiDuplicateLinkedMetadata(AuditMetadataBase):
    agent_name: AgentNameStr
    model_name: ModelNameStr
    candidate_count: Annotated[int, Field(ge=0, le=100)]
    confidence: ConfidenceScore | None = None
    outcome_reason: Literal["root_incident_suggested", "no_duplicate", "detection_failed"]


class AiAssignmentRecommendedMetadata(AuditMetadataBase):
    agent_name: AgentNameStr
    model_name: ModelNameStr
    recommended_department_id: CodeIdStr
    policy_rule: PolicyRuleCode
    confidence: ConfidenceScore | None = None
    notification_simulated: bool
    outcome_reason: Literal["recommended", "blocked_sensitive_policy", "failed"]


class AiActionBlockedMetadata(AuditMetadataBase):
    agent_name: AgentNameStr
    model_name: ModelNameStr
    policy_rule: PolicyRuleCode
    attempted_status: GrievanceStatus | None = None
    confidence: ConfidenceScore | None = None
    outcome_reason: Literal[
        "ai_closure_prohibited",
        "ai_rejection_prohibited",
        "sensitive_policy_lock",
        "unauthorized_transition",
    ]


AUDIT_METADATA_SCHEMAS: dict[str, type[AuditMetadataBase]] = {
    AuditAction.AUTH_CITIZEN_REGISTERED.value: AuthCitizenRegisteredMetadata,
    AuditAction.AUTH_LOGIN.value: AuthLoginMetadata,
    AuditAction.AUTH_PASSWORD_CHANGED.value: AuthPasswordChangedMetadata,
    AuditAction.AUTH_TOKEN_REJECTED.value: AuthTokenRejectedMetadata,
    AuditAction.RBAC_ACCESS_DENIED.value: RbacAccessDeniedMetadata,
    AuditAction.ADMIN_BOOTSTRAP_CREATED.value: AdminBootstrapCreatedMetadata,
    AuditAction.ADMIN_USER_CREATED.value: AdminUserCreatedMetadata,
    AuditAction.ADMIN_USER_UPDATED.value: AdminUserUpdatedMetadata,
    AuditAction.GRIEVANCE_SUBMITTED.value: GrievanceSubmittedMetadata,
    AuditAction.GRIEVANCE_IDEMPOTENCY_CONFLICT.value: GrievanceIdempotencyConflictMetadata,
    AuditAction.GRIEVANCE_ASSIGNED.value: GrievanceAssignedMetadata,
    AuditAction.GRIEVANCE_REASSIGNED.value: GrievanceReassignedMetadata,
    AuditAction.GRIEVANCE_ASSIGNMENT_REVOKED.value: GrievanceAssignmentRevokedMetadata,
    AuditAction.GRIEVANCE_STATUS_TRANSITIONED.value: GrievanceStatusTransitionedMetadata,
    AuditAction.GRIEVANCE_RESOLUTION_CONFIRMED.value: GrievanceResolutionConfirmedMetadata,
    AuditAction.GRIEVANCE_DISPUTED.value: GrievanceDisputedMetadata,
    AuditAction.GRIEVANCE_ADJUDICATED.value: GrievanceAdjudicatedMetadata,
    AuditAction.PROTECTED_GRIEVANCE_ACCESSED.value: ProtectedGrievanceAccessedMetadata,
    AuditAction.AI_INTAKE_STRUCTURED.value: AiIntakeStructuredMetadata,
    AuditAction.AI_POLICY_EVALUATED.value: AiPolicyEvaluatedMetadata,
    AuditAction.AI_RAG_RETRIEVED.value: AiRagRetrievedMetadata,
    AuditAction.AI_DUPLICATE_LINKED.value: AiDuplicateLinkedMetadata,
    AuditAction.AI_ASSIGNMENT_RECOMMENDED.value: AiAssignmentRecommendedMetadata,
    AuditAction.AI_ACTION_BLOCKED.value: AiActionBlockedMetadata,
}
AUDIT_EXTENSION_SCHEMAS: dict[str, type[AuditMetadataBase]] = {}
CUSTOM_AUDIT_SUMMARY_BUILDERS: dict[str, Callable[[AuditMetadataBase, AuditOutcome], str]] = {}


def register_audit_event_schema(
    action: str,
    schema_cls: type[AuditMetadataBase],
    *,
    summary_builder: Callable[[AuditMetadataBase, AuditOutcome], str] | None = None,
) -> None:
    """Register a strict allowlisted schema (and optional fixed summary builder) for an audit action."""
    cleaned_action = action.strip()
    if not cleaned_action or len(cleaned_action) > 64:
        raise ValueError("Audit action name must be 1..64 non-blank characters.")
    if not issubclass(schema_cls, AuditMetadataBase):
        raise ValueError("Audit metadata schema must inherit from AuditMetadataBase.")
    if schema_cls.model_config.get("extra") != "forbid":
        raise ValueError("Audit metadata schema must forbid unknown extra fields.")
    existing = AUDIT_METADATA_SCHEMAS.get(cleaned_action) or AUDIT_EXTENSION_SCHEMAS.get(
        cleaned_action
    )
    if existing is not None and existing is not schema_cls:
        raise ValueError(f"Audit action '{cleaned_action}' is already registered.")
    if cleaned_action in AUDIT_METADATA_SCHEMAS:
        AUDIT_METADATA_SCHEMAS[cleaned_action] = schema_cls
    else:
        AUDIT_EXTENSION_SCHEMAS[cleaned_action] = schema_cls
    if summary_builder is not None:
        existing_builder = CUSTOM_AUDIT_SUMMARY_BUILDERS.get(cleaned_action)
        if existing_builder is not None and existing_builder is not summary_builder:
            raise ValueError(f"Audit summary builder for '{cleaned_action}' is already registered.")
        CUSTOM_AUDIT_SUMMARY_BUILDERS[cleaned_action] = summary_builder


def _contains_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _contains_secret_pattern(value: str) -> bool:
    lowered = value.lower()
    if "$argon2" in lowered or "bearer " in lowered:
        return True
    return bool(_JWT_LIKE_RE.search(value))


def _check_metadata_structure(
    node: Any,
    *,
    depth: int,
    counter: list[int],
) -> None:
    if depth > MAX_AUDIT_METADATA_DEPTH:
        raise ValueError(
            f"Audit metadata exceeds maximum nesting depth of {MAX_AUDIT_METADATA_DEPTH}."
        )
    if isinstance(node, dict):
        for key, val in node.items():
            counter[0] += 1
            if counter[0] > MAX_AUDIT_METADATA_KEYS:
                raise ValueError(
                    f"Audit metadata exceeds maximum key count of {MAX_AUDIT_METADATA_KEYS}."
                )
            if not isinstance(key, str) or _contains_control_chars(key):
                raise ValueError("Audit metadata keys must be clean strings.")
            _check_metadata_structure(val, depth=depth + 1, counter=counter)
    elif isinstance(node, list):
        for item in node:
            _check_metadata_structure(item, depth=depth + 1, counter=counter)
    elif isinstance(node, str):
        if len(node) > MAX_AUDIT_METADATA_STR_LEN:
            raise ValueError(
                f"Audit metadata string exceeds {MAX_AUDIT_METADATA_STR_LEN} characters."
            )
        if _contains_control_chars(node) or _contains_secret_pattern(node):
            raise ValueError("Audit metadata contains forbidden control characters or secrets.")


def validate_audit_metadata(
    action: str | AuditAction,
    metadata: AuditMetadataBase | dict[str, Any],
) -> tuple[AuditMetadataBase, dict[str, Any]]:
    """Validate metadata against the action's strict allowlist and structural bounds."""
    action_key = action.value if isinstance(action, AuditAction) else action
    schema_cls = AUDIT_METADATA_SCHEMAS.get(action_key) or AUDIT_EXTENSION_SCHEMAS.get(
        action_key
    )
    if schema_cls is None:
        raise ValueError(f"Unregistered audit action '{action_key}'.")

    if isinstance(metadata, AuditMetadataBase):
        if type(metadata) is not schema_cls:
            raise ValueError(
                f"Metadata type '{type(metadata).__name__}' does not match '{schema_cls.__name__}'."
            )
        validated = metadata
    elif isinstance(metadata, dict):
        validated = schema_cls.model_validate(metadata)
    else:
        raise ValueError("Audit metadata must be an allowlisted schema or dict.")

    serialized = validated.model_dump(mode="json")
    _check_metadata_structure(serialized, depth=1, counter=[0])
    encoded_bytes = len(
        json.dumps(serialized, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    )
    if encoded_bytes > MAX_AUDIT_METADATA_BYTES:
        raise ValueError(
            f"Serialized audit metadata exceeds {MAX_AUDIT_METADATA_BYTES} bytes."
        )
    return validated, serialized


def validate_rendered_summary(summary: str) -> str:
    """Apply final defense-in-depth checks to template-rendered audit summary text."""
    cleaned = summary.strip()
    if not cleaned:
        raise ValueError("Audit summary must not be blank.")
    if len(cleaned) > MAX_AUDIT_SUMMARY_LEN:
        raise ValueError(f"Audit summary exceeds {MAX_AUDIT_SUMMARY_LEN} characters.")
    if _contains_control_chars(cleaned) or _contains_secret_pattern(cleaned):
        raise ValueError("Audit summary contains forbidden control characters or secret patterns.")
    return cleaned


def build_audit_summary(
    action: AuditAction | str,
    outcome: AuditOutcome,
    meta: AuditMetadataBase,
) -> str:
    """Render a deterministic, non-PII summary strictly from fixed templates and allowlisted fields."""
    if action == AuditAction.AUTH_CITIZEN_REGISTERED:
        assert isinstance(meta, AuthCitizenRegisteredMetadata)
        text = (
            f"Citizen registration {outcome.value.lower()} "
            f"(reason={meta.outcome_reason})."
        )
    elif action == AuditAction.AUTH_LOGIN:
        assert isinstance(meta, AuthLoginMetadata)
        if outcome == AuditOutcome.SUCCESS:
            text = f"User login succeeded (token_version={meta.token_version})."
        else:
            text = f"User login {outcome.value.lower()} (reason={meta.outcome_reason})."
    elif action == AuditAction.AUTH_PASSWORD_CHANGED:
        assert isinstance(meta, AuthPasswordChangedMetadata)
        if outcome == AuditOutcome.SUCCESS:
            text = f"User password rotated (new_token_version={meta.new_token_version})."
        else:
            text = f"Password change {outcome.value.lower()} (reason={meta.outcome_reason})."
    elif action == AuditAction.AUTH_TOKEN_REJECTED:
        assert isinstance(meta, AuthTokenRejectedMetadata)
        text = (
            f"Access token rejected on route={meta.route_name} "
            f"(reason={meta.reason_code})."
        )
    elif action == AuditAction.RBAC_ACCESS_DENIED:
        assert isinstance(meta, RbacAccessDeniedMetadata)
        required = ",".join(r.value for r in meta.required_roles)
        text = (
            f"RBAC access denied for role={meta.actual_role.value} "
            f"on route={meta.route_name} (required={required})."
        )
    elif action == AuditAction.ADMIN_BOOTSTRAP_CREATED:
        assert isinstance(meta, AdminBootstrapCreatedMetadata)
        text = (
            f"Admin bootstrap {outcome.value.lower()} "
            f"(allow_additional={meta.allow_additional_admin}, reason={meta.outcome_reason})."
        )
    elif action == AuditAction.ADMIN_USER_CREATED:
        assert isinstance(meta, AdminUserCreatedMetadata)
        text = (
            f"Admin user provisioning {outcome.value.lower()} "
            f"(role={meta.target_role.value}, department={meta.department_id or 'none'}, "
            f"reason={meta.outcome_reason})."
        )
    elif action == AuditAction.ADMIN_USER_UPDATED:
        assert isinstance(meta, AdminUserUpdatedMetadata)
        fields = ",".join(meta.changed_fields) if meta.changed_fields else "none"
        text = (
            f"Admin user update {outcome.value.lower()} "
            f"(fields={fields}, security_changed={meta.security_state_changed}, "
            f"revoked={meta.revoked_assignment_count}, reason={meta.outcome_reason})."
        )
    elif action == AuditAction.GRIEVANCE_SUBMITTED:
        assert isinstance(meta, GrievanceSubmittedMetadata)
        status_label = meta.initial_status.value if meta.initial_status else "none"
        text = (
            f"Grievance submission {outcome.value.lower()} "
            f"(category={meta.category_id or 'none'}, department={meta.department_id or 'none'}, "
            f"status={status_label}, sensitive={meta.policy_sensitive}, "
            f"identity_hiding={meta.policy_identity_hiding}, reason={meta.outcome_reason})."
        )
    elif action == AuditAction.GRIEVANCE_IDEMPOTENCY_CONFLICT:
        assert isinstance(meta, GrievanceIdempotencyConflictMetadata)
        text = f"Grievance submission idempotency conflict ({meta.outcome_reason})."
    elif action == AuditAction.GRIEVANCE_ASSIGNED:
        assert isinstance(meta, GrievanceAssignedMetadata)
        to_label = meta.to_status.value if meta.to_status else "none"
        text = (
            f"Grievance assignment {outcome.value.lower()} "
            f"(department={meta.department_id or 'none'}, to_status={to_label}, "
            f"reason={meta.outcome_reason})."
        )
    elif action == AuditAction.GRIEVANCE_REASSIGNED:
        assert isinstance(meta, GrievanceReassignedMetadata)
        text = (
            f"Grievance reassigned to department={meta.department_id} "
            f"(from={meta.from_status.value}, to={meta.to_status.value})."
        )
    elif action == AuditAction.GRIEVANCE_ASSIGNMENT_REVOKED:
        assert isinstance(meta, GrievanceAssignmentRevokedMetadata)
        text = (
            f"Grievance assignment revoked ({meta.ended_reason.value}; "
            f"{meta.from_status.value}->{meta.to_status.value})."
        )
    elif action == AuditAction.GRIEVANCE_STATUS_TRANSITIONED:
        assert isinstance(meta, GrievanceStatusTransitionedMetadata)
        from_label = meta.from_status.value if meta.from_status else "none"
        to_label = meta.to_status.value if meta.to_status else "none"
        text = (
            f"Officer status transition {outcome.value.lower()} "
            f"({from_label}->{to_label}, reason={meta.outcome_reason})."
        )
    elif action == AuditAction.GRIEVANCE_RESOLUTION_CONFIRMED:
        assert isinstance(meta, GrievanceResolutionConfirmedMetadata)
        text = (
            f"Citizen resolution confirmation {outcome.value.lower()} "
            f"(reason={meta.outcome_reason})."
        )
    elif action == AuditAction.GRIEVANCE_DISPUTED:
        assert isinstance(meta, GrievanceDisputedMetadata)
        text = f"Citizen dispute {outcome.value.lower()} (reason={meta.outcome_reason})."
    elif action == AuditAction.GRIEVANCE_ADJUDICATED:
        assert isinstance(meta, GrievanceAdjudicatedMetadata)
        to_label = meta.to_status.value if meta.to_status else "none"
        text = (
            f"Admin adjudication {meta.action.value} {outcome.value.lower()} "
            f"(to_status={to_label}, reason={meta.outcome_reason})."
        )
    elif action == AuditAction.PROTECTED_GRIEVANCE_ACCESSED:
        assert isinstance(meta, ProtectedGrievanceAccessedMetadata)
        text = (
            f"Protected grievance detail accessed "
            f"(sensitive={meta.policy_sensitive}, identity_hiding={meta.policy_identity_hiding})."
        )
    elif action == AuditAction.AI_INTAKE_STRUCTURED:
        assert isinstance(meta, AiIntakeStructuredMetadata)
        text = (
            f"AI intake structuring {outcome.value.lower()} "
            f"(agent={meta.agent_name}, model={meta.model_name}, reason={meta.outcome_reason})."
        )
    elif action == AuditAction.AI_POLICY_EVALUATED:
        assert isinstance(meta, AiPolicyEvaluatedMetadata)
        text = (
            f"AI policy evaluation {outcome.value.lower()} "
            f"(agent={meta.agent_name}, rule={meta.policy_rule}, routing={meta.policy_routing_mode})."
        )
    elif action == AuditAction.AI_RAG_RETRIEVED:
        assert isinstance(meta, AiRagRetrievedMetadata)
        text = (
            f"AI historical retrieval {outcome.value.lower()} "
            f"(agent={meta.agent_name}, cases={meta.retrieved_case_count}, reason={meta.outcome_reason})."
        )
    elif action == AuditAction.AI_DUPLICATE_LINKED:
        assert isinstance(meta, AiDuplicateLinkedMetadata)
        text = (
            f"AI duplicate detection {outcome.value.lower()} "
            f"(agent={meta.agent_name}, candidates={meta.candidate_count}, reason={meta.outcome_reason})."
        )
    elif action == AuditAction.AI_ASSIGNMENT_RECOMMENDED:
        assert isinstance(meta, AiAssignmentRecommendedMetadata)
        text = (
            f"AI assignment recommendation {outcome.value.lower()} "
            f"(agent={meta.agent_name}, dept={meta.recommended_department_id}, "
            f"simulated_notif={meta.notification_simulated})."
        )
    elif action == AuditAction.AI_ACTION_BLOCKED:
        assert isinstance(meta, AiActionBlockedMetadata)
        text = (
            f"AI action blocked deterministically "
            f"(agent={meta.agent_name}, rule={meta.policy_rule}, reason={meta.outcome_reason})."
        )
    elif (
        (action.value if isinstance(action, AuditAction) else str(action))
        in CUSTOM_AUDIT_SUMMARY_BUILDERS
    ):
        action_key = action.value if isinstance(action, AuditAction) else str(action)
        text = CUSTOM_AUDIT_SUMMARY_BUILDERS[action_key](meta, outcome)
    else:  # pragma: no cover - defensive fallback if new schema registered externally
        raise ValueError(f"No fixed summary template registered for action '{action}'.")

    return validate_rendered_summary(text)


class AuditLogResponse(BaseModel):
    """Admin API response projection for an immutable audit record."""

    model_config = ConfigDict(frozen=True)

    audit_id: str
    actor_type: AuditActorType
    actor_user_id: str | None
    action: str
    resource_type: AuditResourceType
    resource_id: str | None
    outcome: AuditOutcome
    retention_class: AuditRetentionClass
    is_identity_protected: bool
    summary: str
    metadata: dict[str, Any]
    correlation_id: str | None
    agent_name: str | None
    model_name: str | None
    created_at: datetime


class AuditLogListResponse(BaseModel):
    """Paginated Admin audit-log query response."""

    model_config = ConfigDict(frozen=True)

    items: list[AuditLogResponse]
    total: int
    limit: int
    offset: int


def to_audit_log_response(entry: AuditLog) -> AuditLogResponse:
    """Project an AuditLog row, masking actor_user_id whenever is_identity_protected applies."""
    masked_actor_id = None if entry.is_identity_protected else entry.actor_user_id
    return AuditLogResponse(
        audit_id=entry.audit_id,
        actor_type=AuditActorType(entry.actor_type),
        actor_user_id=masked_actor_id,
        action=entry.action,
        resource_type=AuditResourceType(entry.resource_type),
        resource_id=entry.resource_id,
        outcome=AuditOutcome(entry.outcome),
        retention_class=AuditRetentionClass(entry.retention_class),
        is_identity_protected=bool(entry.is_identity_protected),
        summary=entry.summary,
        metadata=dict(entry.metadata_json),
        correlation_id=entry.correlation_id,
        agent_name=entry.agent_name,
        model_name=entry.model_name,
        created_at=entry.created_at,
    )

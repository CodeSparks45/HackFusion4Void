"""Phase 1 zero-friction citizen AI auto-triage service (uses existing LLMGateway)."""

from dataclasses import dataclass
import logging

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import (
    AIGatewayError,
    AIRequest,
    AgentExecutionMetadata,
    LLMGateway,
    redact_grievance_text,
)
from app.ai.errors import sanitize_error_message
from app.models.audit_log import AuditAgentName
from app.models.category_master import GrievanceCategoryMaster
from app.models.policy_version import PolicyCategory
from app.services.auto_triage_rules import rule_based_matches, rule_based_triage
from app.services.active_policy_resolver import (
    ActivePolicyNotFoundError,
    get_active_policy_version,
)

logger = logging.getLogger(__name__)

AUTO_TRIAGE_CONFIDENCE_THRESHOLD = 0.70
_VALID_PRIORITIES = frozenset({"LOW", "MEDIUM", "HIGH", "CRITICAL"})
_PRIORITY_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}


class AutoTriageSecondaryModelOutput(BaseModel):
    """Strict structured JSON schema for an additional detected issue."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=5, max_length=120)
    category_id: str = Field(min_length=1, max_length=32)
    priority: str = Field(min_length=3, max_length=16)
    confidence: float = Field(ge=0.0, le=1.0)
    # Faithful 1-2 sentence English summary of what the citizen said. Optional so older outputs still validate.
    summary: str | None = Field(default=None, max_length=400)


class AutoTriageModelOutput(BaseModel):
    """Strict structured JSON schema expected from the existing LLMGateway."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=5, max_length=120)
    category_id: str = Field(min_length=1, max_length=32)
    priority: str = Field(min_length=3, max_length=16)
    confidence: float = Field(ge=0.0, le=1.0)
    # Faithful 1-2 sentence English summary of what the citizen said. Optional so older outputs still validate.
    summary: str | None = Field(default=None, max_length=400)
    additional_issues: list[AutoTriageSecondaryModelOutput] = Field(default_factory=list, max_length=5)


class AutoTriageRequest(BaseModel):
    """Citizen natural-language complaint input (no title or category required)."""

    model_config = ConfigDict(extra="forbid")

    complaint_text: str = Field(min_length=5, max_length=6000)
    preferred_language: str | None = Field(default=None, max_length=16)


class AutoTriageSecondaryIssue(BaseModel):
    """Validated secondary civic issue mapped to a server-verified category & department."""

    model_config = ConfigDict(extra="forbid")

    title: str
    category_id: str
    category: str
    subcategory: str
    department_code: str
    department_name: str
    priority: str
    confidence: float
    needs_review: bool = False


class AlsoInvolves(BaseModel):
    """A second issue named in the same complaint, with the department that would handle it."""

    model_config = ConfigDict(extra="forbid")

    category_id: str
    category: str
    department_code: str | None = None
    department_name: str | None = None


class AutoTriageResponse(BaseModel):
    """Validated AI auto-triage response with safe manual fallback semantics."""

    model_config = ConfigDict(extra="forbid")

    auto_filled: bool
    title: str | None = None
    description: str | None = None
    category_id: str | None = None
    category: str | None = None
    subcategory: str | None = None
    department_code: str | None = None
    department_name: str | None = None
    priority: str | None = None
    confidence: float = 0.0
    needs_manual_input: bool = True
    fallback_reason: str | None = None
    additional_issues: list[AutoTriageSecondaryIssue] = Field(default_factory=list)
    # "AI" = model result; "RULES" = built-in keyword backup used when the model was unavailable or unsure.
    source: str = "AI"
    # Other departments the same complaint also touches, found by reading the whole text.
    also_involves: list[AlsoInvolves] = Field(default_factory=list)


@dataclass(frozen=True)
class _VerifiedCategory:
    category_id: str
    category: str
    subcategory: str
    department_code: str
    department_name: str
    default_priority: str
    is_protected: bool


def _load_active_categories(db: Session) -> dict[str, _VerifiedCategory]:
    """Load verified categories strictly from active PolicyVersion, else GrievanceCategoryMaster."""
    try:
        active_ver = get_active_policy_version(db)
        rows = list(
            db.scalars(
                select(PolicyCategory)
                .where(PolicyCategory.policy_version_id == active_ver.version_id)
                .order_by(PolicyCategory.category_id.asc())
            ).all()
        )
        if rows:
            return {
                r.category_id: _VerifiedCategory(
                    category_id=r.category_id,
                    category=r.category,
                    subcategory=r.subcategory,
                    department_code=r.responsible_department_id,
                    department_name=r.responsible_department,
                    default_priority=(r.default_priority or "MEDIUM").upper(),
                    is_protected=bool(r.sensitive or r.identity_hiding),
                )
                for r in rows
            }
    except ActivePolicyNotFoundError:
        pass

    master_rows = list(
        db.scalars(
            select(GrievanceCategoryMaster).order_by(GrievanceCategoryMaster.category_id.asc())
        ).all()
    )
    return {
        r.category_id: _VerifiedCategory(
            category_id=r.category_id,
            category=r.category,
            subcategory=r.subcategory,
            department_code=r.responsible_department_id,
            department_name=r.responsible_department,
            default_priority=(r.default_priority or "MEDIUM").upper(),
            is_protected=bool(r.sensitive or r.identity_hiding),
        )
        for r in master_rows
    }


def _fallback(reason: str, confidence: float = 0.0) -> AutoTriageResponse:
    return AutoTriageResponse(
        auto_filled=False,
        confidence=max(0.0, min(1.0, float(confidence))),
        needs_manual_input=True,
        fallback_reason=reason,
    )


def _rules_or_fallback(
    reason: str,
    *,
    cleaned_text: str,
    categories: dict[str, _VerifiedCategory],
    ai_confidence: float = 0.0,
) -> AutoTriageResponse:
    """Try the built-in keyword rules before asking the citizen to fill everything in by hand."""
    match = rule_based_triage(cleaned_text, set(categories))
    if match is None:
        return _fallback(reason, confidence=ai_confidence)
    category_id, title, confidence = match
    cat = categories[category_id]
    secondary_issues: list[AutoTriageSecondaryIssue] = []
    seen_departments: set[str] = {cat.department_code}
    for sec_cat_id, sec_hits in rule_based_matches(cleaned_text, set(categories)):
        sec_cat = categories[sec_cat_id]
        if sec_cat.department_code in seen_departments:
            continue
        seen_departments.add(sec_cat.department_code)
        sec_conf = round(min(0.80, 0.62 + 0.06 * sec_hits), 4)
        secondary_issues.append(
            AutoTriageSecondaryIssue(
                title=f"{sec_cat.subcategory} ({sec_cat.department_name})"[:120],
                category_id=sec_cat.category_id,
                category=sec_cat.category,
                subcategory=sec_cat.subcategory,
                department_code=sec_cat.department_code,
                department_name=sec_cat.department_name,
                priority=sec_cat.default_priority if sec_cat.default_priority in _VALID_PRIORITIES else "MEDIUM",
                confidence=sec_conf,
                needs_review=sec_conf < AUTO_TRIAGE_CONFIDENCE_THRESHOLD,
            )
        )
        if len(secondary_issues) >= 5:
            break
    return AutoTriageResponse(
        auto_filled=True,
        title=title,
        description=cleaned_text[:400],
        category_id=cat.category_id,
        category=cat.category,
        subcategory=cat.subcategory,
        department_code=cat.department_code,
        department_name=cat.department_name,
        priority=cat.default_priority if cat.default_priority in _VALID_PRIORITIES else "MEDIUM",
        confidence=confidence,
        needs_manual_input=False,
        fallback_reason=reason,
        additional_issues=secondary_issues,
        source="RULES",
    )


def _validate_priority(raw_priority: str, cat: _VerifiedCategory) -> str:
    candidate = (raw_priority or "").strip().upper()
    if candidate not in _VALID_PRIORITIES:
        return cat.default_priority if cat.default_priority in _VALID_PRIORITIES else "MEDIUM"
    if cat.is_protected and _PRIORITY_RANK.get(candidate, 0) < _PRIORITY_RANK.get(
        cat.default_priority, 2
    ):
        return cat.default_priority if cat.default_priority in _VALID_PRIORITIES else "HIGH"
    return candidate


def run_auto_triage(
    db: Session,
    *,
    payload: AutoTriageRequest,
    llm_gateway: LLMGateway,
) -> AutoTriageResponse:
    """Classify a complaint and note every other department it mentions. Never raises."""
    try:
        result = _run_auto_triage_core(db, payload=payload, llm_gateway=llm_gateway)
    except Exception as exc:  # the form must stay usable even if something unexpected breaks
        logger.exception("auto-triage failed unexpectedly: %s", sanitize_error_message(str(exc)))
        try:
            categories = _load_active_categories(db)
            result = _rules_or_fallback(
                "ai_provider_unavailable",
                cleaned_text=payload.complaint_text.strip(),
                categories=categories,
            )
        except Exception:
            return _fallback("ai_provider_unavailable")
    if not result.auto_filled or not result.category_id:
        return result
    try:
        categories = _load_active_categories(db)
        extras: list[AlsoInvolves] = []
        seen_departments = {result.department_code}
        for category_id, _hits in rule_based_matches(payload.complaint_text, set(categories)):
            cat = categories[category_id]
            if cat.department_code in seen_departments:
                continue
            seen_departments.add(cat.department_code)
            extras.append(
                AlsoInvolves(
                    category_id=cat.category_id,
                    category=cat.category,
                    department_code=cat.department_code,
                    department_name=cat.department_name,
                )
            )
        result.also_involves = extras[:3]
    except Exception:
        logger.exception("auto-triage could not read extra departments")
    return result


def _run_auto_triage_core(
    db: Session,
    *,
    payload: AutoTriageRequest,
    llm_gateway: LLMGateway,
) -> AutoTriageResponse:
    """Classify a natural-language complaint safely using existing LLMGateway + DB validation."""
    cleaned_text = payload.complaint_text.strip()
    if len(cleaned_text) < 5:
        return _fallback("complaint_too_short")

    categories = _load_active_categories(db)
    if not categories:
        return _fallback("no_categories_configured")

    taxonomy_lines = "\n".join(
        f"{c.category_id} | {c.category} | {c.subcategory}" for c in categories.values()
    )
    redacted_text = redact_grievance_text(cleaned_text).redacted_text
    lang_hint = (payload.preferred_language or "auto").strip()

    prompt = (
        "Classify the citizen grievance below. Select the primary category_id from the "
        "allowed list, and if the complaint describes multiple distinct actionable civic issues "
        "(for example water leak + road damage + streetlight outage), list each secondary issue in "
        "additional_issues (max 5). Never invent a category_id. Generate concise clear English "
        "titles (5-80 characters), priority (LOW, MEDIUM, HIGH, or CRITICAL), confidence (0.0-1.0), "
        "and a summary: one or two plain English sentences restating only what the citizen said. "
        "Never add facts that are not in the complaint.\n\n"
        f"Preferred language hint: {lang_hint}\n"
        f"Allowed categories:\n{taxonomy_lines}\n\n"
        f"Citizen complaint:\n{redacted_text}"
    )

    request = AIRequest(
        system_instruction=(
            "You are a deterministic civic grievance triage classifier. "
            "Respond only with valid JSON matching the requested schema."
        ),
        user_content=prompt,
        output_schema=AutoTriageModelOutput,
        execution=AgentExecutionMetadata(
            agent_name=AuditAgentName.CLASSIFICATION_AGENT.value,
            prompt_id="citizen_auto_triage",
            prompt_version="1.1",
        ),
        temperature=0.0,
        max_output_tokens=1024,
        timeout_seconds=15.0,
    )

    try:
        ai_resp = llm_gateway.execute_structured(request)
    except (AIGatewayError, Exception) as exc:
        # Never hide why the AI failed: log the error type and a secret-free message for operators.
        logger.warning(
            "auto-triage AI call failed (%s): %s",
            type(exc).__name__,
            sanitize_error_message(str(exc)),
        )
        return _rules_or_fallback(
            "ai_provider_unavailable", cleaned_text=cleaned_text, categories=categories
        )

    parsed = ai_resp.output
    if not isinstance(parsed, AutoTriageModelOutput):
        return _rules_or_fallback("invalid_ai_output", cleaned_text=cleaned_text, categories=categories)

    cat = categories.get(parsed.category_id.strip())
    if cat is None:
        return _rules_or_fallback(
            "invalid_category_from_ai",
            cleaned_text=cleaned_text,
            categories=categories,
            ai_confidence=parsed.confidence,
        )

    if parsed.confidence < AUTO_TRIAGE_CONFIDENCE_THRESHOLD:
        return _rules_or_fallback(
            "low_confidence",
            cleaned_text=cleaned_text,
            categories=categories,
            ai_confidence=parsed.confidence,
        )

    cleaned_title = parsed.title.strip()
    if len(cleaned_title) < 5:
        return _rules_or_fallback(
            "invalid_title_from_ai",
            cleaned_text=cleaned_text,
            categories=categories,
            ai_confidence=parsed.confidence,
        )

    validated_priority = _validate_priority(parsed.priority, cat)
    validated_additional: list[AutoTriageSecondaryIssue] = []
    seen_keys: set[tuple[str, str, str]] = {
        (cat.category_id, cat.department_code, cleaned_title[:120].lower())
    }
    for sec in parsed.additional_issues[:5]:
        sec_cat = categories.get(sec.category_id.strip())
        if sec_cat is None:
            continue
        sec_title = sec.title.strip()[:120]
        if len(sec_title) < 5:
            continue
        dedup_key = (sec_cat.category_id, sec_cat.department_code, sec_title.lower())
        if dedup_key in seen_keys:
            continue
        # Skip if identical category_id to primary and title is essentially the same
        if sec_cat.category_id == cat.category_id and sec_title.lower() == cleaned_title[:120].lower():
            continue
        seen_keys.add(dedup_key)
        sec_conf = round(float(sec.confidence), 4)
        validated_additional.append(
            AutoTriageSecondaryIssue(
                title=sec_title,
                category_id=sec_cat.category_id,
                category=sec_cat.category,
                subcategory=sec_cat.subcategory,
                department_code=sec_cat.department_code,
                department_name=sec_cat.department_name,
                priority=_validate_priority(sec.priority, sec_cat),
                confidence=sec_conf,
                needs_review=sec_conf < AUTO_TRIAGE_CONFIDENCE_THRESHOLD,
            )
        )

    return AutoTriageResponse(
        auto_filled=True,
        title=cleaned_title[:120],
        description=(parsed.summary or "").strip()[:400] or None,
        category_id=cat.category_id,
        category=cat.category,
        subcategory=cat.subcategory,
        department_code=cat.department_code,
        department_name=cat.department_name,
        priority=validated_priority,
        confidence=round(float(parsed.confidence), 4),
        needs_manual_input=False,
        fallback_reason=None,
        additional_issues=validated_additional,
    )

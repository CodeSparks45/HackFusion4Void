"""Multilingual and multimodal conversational intake service orchestrating AI, speech, and Phase 3 submission."""

from datetime import datetime
import hmac
import json
from typing import Any
import uuid

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai import (
    AIConfigurationError,
    AIErrorCode,
    AIGatewayError,
    AIProviderName,
    AIRequest,
    AgentExecutionMetadata,
    LLMGateway,
    RedactionMode,
    add_ai_domain_audit,
    add_gateway_success_audit,
    build_ai_config,
    default_prompt_registry,
    record_gateway_failure_audit,
    redact_grievance_text,
)
from app.ai.intake_contracts import IntakeModelExtractionOutput
from app.ai.speech import (
    CAPABILITY_BY_LANGUAGE,
    GEMINI_SPEECH_LANGUAGE_CAPABILITIES,
    SpeechGateway,
    SpeechProviderName,
)
from app.config import settings
from app.core.correlation import get_correlation_id
from app.db.session import sqlite_write_ctx
from app.db.types import utc_now
from app.models.audit_log import (
    AuditAction,
    AuditActorType,
    AuditAgentName,
    AuditOutcome,
    AuditResourceType,
)
from app.models.category_master import GrievanceCategoryMaster
from app.models.grievance import Grievance, GrievanceLanguage
from app.models.intake_draft import (
    CONFIRMED_LANGUAGE_CODES,
    IntakeDraft,
    IntakeDraftStatus,
    IntakeModality,
    IntakeTurn,
    IntakeTurnRole,
    IntakeUrgencyLevel,
)
from app.models.user import User
from app.schemas.audit import AiIntakeStructuredMetadata
from app.schemas.grievance import GrievanceCreateRequest
from app.schemas.intake import (
    IntakeConfirmSubmitRequest,
    IntakeDraftCreateTextRequest,
    IntakeDraftPatchRequest,
    IntakeDraftResponse,
    IntakeSupportedLanguagesResponse,
    IntakeTurnCreateRequest,
    IntakeTurnResponse,
    capability_to_item,
)
from app.services.audit_service import record_business_failure_audit
from app.services.category_policy import CategoryPolicy, build_policy_from_record
from app.services.grievance_service import (
    DeferredGrievanceFailure,
    _find_by_citizen_idempotency_key,
    _resolve_idempotency_collision,
    compute_grievance_request_hash,
    normalize_grievance_id,
    normalize_idempotency_key,
    record_grievance_integrity_failure_audit,
    stage_grievance_submission_in_tx,
)

_NATIVE_LANGUAGE_LABELS: dict[str, str] = {
    "mr": "मराठी (Marathi)",
    "hi": "हिन्दी (Hindi)",
    "en": "English",
    "kn": "ಕನ್ನಡ (Kannada)",
    "te": "తెలుగు (Telugu)",
    "bho": "भोजपुरी (Bhojpuri)",
    "gu": "ગુજરાતી (Gujarati)",
    "bn": "বাংলা (Bengali)",
    "ta": "தமிழ் (Tamil)",
    "fr": "Français (French)",
}


def get_llm_gateway() -> LLMGateway:
    """Dependency factory for provider-independent LLMGateway."""
    return LLMGateway(config=build_ai_config(settings))


def get_speech_gateway() -> SpeechGateway:
    """Dependency factory for provider-independent SpeechGateway."""
    return SpeechGateway(app_settings=settings, ai_config=build_ai_config(settings))


def list_supported_intake_languages() -> IntakeSupportedLanguagesResponse:
    """Return authoritative text and honest speech capability status for all 10 languages."""
    return IntakeSupportedLanguagesResponse(
        speech_provider=settings.speech_provider,
        items=[
            capability_to_item(
                cap,
                native_label=_NATIVE_LANGUAGE_LABELS.get(cap.language_code, cap.language_name),
            )
            for cap in GEMINI_SPEECH_LANGUAGE_CAPABILITIES
        ],
    )


def _normalize_draft_id(raw_id: str) -> str:
    return normalize_grievance_id(raw_id)


def _load_category_policies(db: Session) -> tuple[str, dict[str, CategoryPolicy]]:
    records = db.scalars(
        select(GrievanceCategoryMaster).order_by(GrievanceCategoryMaster.category_id)
    ).all()
    policies: dict[str, CategoryPolicy] = {}
    lines: list[str] = []
    for rec in records:
        pol = build_policy_from_record(rec)
        policies[pol.category_id] = pol
        # Public reference only: omit internal sensitive/identity_hiding/policy_note flags.
        lines.append(f"{pol.category_id} | {pol.category} | {pol.subcategory}")
    return "\n".join(lines) if lines else "No categories configured.", policies


def _get_owned_draft(
    db: Session,
    *,
    citizen_user_id: str,
    draft_id: str,
    lock: bool = False,
) -> IntakeDraft:
    cleaned_id = _normalize_draft_id(draft_id)
    stmt = select(IntakeDraft).where(
        IntakeDraft.draft_id == cleaned_id,
        IntakeDraft.citizen_user_id == citizen_user_id,
    )
    if lock:
        if db.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        stmt = stmt.execution_options(populate_existing=True)
    draft = db.scalar(stmt)
    if draft is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Intake draft not found.",
        )
    return draft


def _is_draft_ready_for_confirmation(draft: IntakeDraft) -> bool:
    lang = draft.citizen_confirmed_language or (
        draft.detected_language if draft.detected_language in CONFIRMED_LANGUAGE_CODES else None
    )
    return bool(
        draft.candidate_category_id
        and lang
        and draft.title
        and len(draft.title.strip()) >= 5
        and draft.complaint_text
        and len(draft.complaint_text.strip()) >= 10
        and draft.broad_location_taluka
        and len(draft.broad_location_taluka.strip()) >= 2
        and draft.broad_location_locality
        and len(draft.broad_location_locality.strip()) >= 2
    )


def _compute_draft_status(draft: IntakeDraft) -> str:
    if draft.status == IntakeDraftStatus.CONFIRMED_SUBMITTED.value:
        return IntakeDraftStatus.CONFIRMED_SUBMITTED.value
    if draft.status == IntakeDraftStatus.ABANDONED.value:
        return IntakeDraftStatus.ABANDONED.value
    return (
        IntakeDraftStatus.READY_FOR_REVIEW.value
        if _is_draft_ready_for_confirmation(draft)
        else IntakeDraftStatus.ACTIVE.value
    )


def to_intake_draft_response(
    db: Session,
    draft: IntakeDraft,
    *,
    include_turns: bool = True,
    policy_map: dict[str, CategoryPolicy] | None = None,
) -> IntakeDraftResponse:
    policy: CategoryPolicy | None = None
    if draft.candidate_category_id:
        if policy_map is not None:
            policy = policy_map.get(draft.candidate_category_id)
        else:
            rec = db.get(GrievanceCategoryMaster, draft.candidate_category_id)
            if rec is not None:
                policy = build_policy_from_record(rec)

    turns_rows: list[IntakeTurn] = []
    if include_turns:
        turns_rows = list(
            db.scalars(
                select(IntakeTurn)
                .where(IntakeTurn.draft_id == draft.draft_id)
                .order_by(IntakeTurn.turn_index.asc())
            ).all()
        )

    return IntakeDraftResponse(
        draft_id=draft.draft_id,
        status=IntakeDraftStatus(draft.status),
        turn_count=draft.turn_count,
        candidate_category_id=draft.candidate_category_id,
        candidate_category_name=policy.category if policy else None,
        candidate_subcategory=policy.subcategory if policy else None,
        candidate_department_name=policy.responsible_department if policy else None,
        candidate_requires_human_review=policy.requires_human_review if policy else None,
        title=draft.title,
        complaint_text=draft.complaint_text,
        original_text=draft.original_text,
        transcript_text=draft.transcript_text,
        detected_language=draft.detected_language,
        language_confidence=draft.language_confidence,
        language_uncertainty_reason=draft.language_uncertainty_reason,
        citizen_confirmed_language=(
            GrievanceLanguage(draft.citizen_confirmed_language)
            if draft.citizen_confirmed_language
            else None
        ),
        broad_location_taluka=draft.broad_location_taluka,
        broad_location_locality=draft.broad_location_locality,
        location_district=draft.location_district,
        location_state=draft.location_state,
        location_uncertainty_note=draft.location_uncertainty_note,
        suggested_urgency=(
            IntakeUrgencyLevel(draft.suggested_urgency) if draft.suggested_urgency else None
        ),
        urgency_evidence=draft.urgency_evidence,
        extraction_confidence=draft.extraction_confidence,
        missing_details=list(draft.missing_details_json or []),
        clarification_questions=list(draft.clarification_questions_json or []),
        uncertainties=list(draft.uncertainties_json or []),
        ready_for_confirmation=_is_draft_ready_for_confirmation(draft),
        submitted_grievance_id=draft.submitted_grievance_id,
        created_at=draft.created_at,
        updated_at=draft.updated_at,
        confirmed_at=draft.confirmed_at,
        turns=[IntakeTurnResponse.model_validate(t) for t in turns_rows],
    )


def _translate_ai_error_to_http(exc: AIGatewayError) -> HTTPException:
    if exc.code in (AIErrorCode.INVALID_REQUEST, AIErrorCode.INVALID_STRUCTURED_OUTPUT):
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.safe_message,
        )
    if exc.code == AIErrorCode.TIMEOUT:
        return HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="AI intake processing timed out. Please retry.",
        )
    if exc.code == AIErrorCode.RATE_LIMITED:
        return HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="AI intake capacity is temporarily busy. Please retry shortly.",
        )
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="AI intake service is temporarily unavailable.",
    )


def _sanitize_draft_snapshot_for_prompt(draft: IntakeDraft | None) -> str:
    if draft is None:
        return "{}"
    payload = {
        "candidate_category_id": draft.candidate_category_id,
        "title": draft.title,
        "description": draft.complaint_text,
        "detected_language": draft.detected_language,
        "citizen_confirmed_language": draft.citizen_confirmed_language,
        "broad_location_taluka": draft.broad_location_taluka,
        "broad_location_locality": draft.broad_location_locality,
        "location_district": draft.location_district,
        "location_state": draft.location_state,
        "suggested_urgency": draft.suggested_urgency,
        "missing_details": list(draft.missing_details_json or []),
    }
    return json.dumps(payload, ensure_ascii=False)


def _deduplicate_followups(
    new_questions: list[str],
    prior_questions: set[str],
) -> list[str]:
    result: list[str] = []
    seen = set(prior_questions)
    for q in new_questions:
        cleaned = q.strip()
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def _run_intake_turn_pipeline(
    db: Session,
    *,
    citizen: User,
    raw_message_text: str,
    input_modality: IntakeModality,
    preferred_language: str | None,
    llm_gateway: LLMGateway,
    existing_draft_id: str | None = None,
    voice_transcript: str | None = None,
    speech_detected_language: str | None = None,
    speech_language_confidence: float | None = None,
    speech_uncertainty_reason: str | None = None,
    speech_warnings: tuple[str, ...] = (),
    audio_mime_type: str | None = None,
    audio_duration_seconds: float | None = None,
    speech_provider_name: str | None = None,
) -> IntakeDraft:
    # ------------------------------------------------------------------
    # Phase 1: Short read snapshot (close transaction BEFORE LLM call)
    # ------------------------------------------------------------------
    draft_snapshot: IntakeDraft | None = None
    prior_assistant_questions: set[str] = set()
    category_catalog_text, policy_map = _load_category_policies(db)

    if existing_draft_id is not None:
        existing_draft = _get_owned_draft(
            db,
            citizen_user_id=citizen.user_id,
            draft_id=existing_draft_id,
            lock=False,
        )
        if existing_draft.status == IntakeDraftStatus.CONFIRMED_SUBMITTED.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Confirmed drafts cannot receive additional turns.",
            )
        if existing_draft.status == IntakeDraftStatus.ABANDONED.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Abandoned drafts cannot be modified.",
            )
        if existing_draft.turn_count + 2 > settings.intake_max_turns:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Maximum conversational turn limit ({settings.intake_max_turns}) reached; please review and submit or edit the draft directly.",
            )
        prior_turns = list(
            db.scalars(
                select(IntakeTurn)
                .where(IntakeTurn.draft_id == existing_draft.draft_id)
                .order_by(IntakeTurn.turn_index.asc())
            ).all()
        )
        for t in prior_turns:
            if t.role == IntakeTurnRole.ASSISTANT.value:
                for line in t.message_text.splitlines():
                    norm = line.strip().lower()
                    if norm:
                        prior_assistant_questions.add(norm)
        for q in existing_draft.clarification_questions_json or []:
            prior_assistant_questions.add(str(q).strip().lower())
        db.expunge(existing_draft)
        draft_snapshot = existing_draft

    # End read snapshot so ZERO DB connections/locks wait on external LLM inference.
    db.rollback()

    candidate_policy = (
        policy_map.get(draft_snapshot.candidate_category_id)
        if draft_snapshot and draft_snapshot.candidate_category_id
        else None
    )
    is_sensitive = bool(candidate_policy.sensitive) if candidate_policy else False
    is_identity_hiding = bool(candidate_policy.identity_hiding) if candidate_policy else False

    effective_pref_lang = (
        preferred_language
        or (draft_snapshot.citizen_confirmed_language if draft_snapshot else None)
        or (speech_detected_language if speech_detected_language not in (None, "uncertain") else None)
        or "auto-detect"
    )
    if len(raw_message_text.strip()) < 2:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Complaint text must not be blank.",
        )

    redaction_res = redact_grievance_text(
        raw_message_text,
        policy_sensitive=is_sensitive,
        policy_identity_hiding=is_identity_hiding,
    )
    rendered = default_prompt_registry.render(
        "intake.multilingual_extract",
        version="v1",
        variables={
            "category_catalog": category_catalog_text,
            "preferred_language": effective_pref_lang,
            "asked_questions": "\n".join(sorted(prior_assistant_questions)) or "None",
            "existing_draft_json": _sanitize_draft_snapshot_for_prompt(draft_snapshot),
            "redacted_citizen_text": redaction_res.redacted_text or "[REDACTED]",
        },
    )
    target_draft_id = draft_snapshot.draft_id if draft_snapshot else str(uuid.uuid4())
    correlation_id = get_correlation_id()
    exec_meta = AgentExecutionMetadata(
        agent_name=AuditAgentName.INTAKE_AGENT,
        correlation_id=correlation_id,
        grievance_id=target_draft_id,
        prompt_id=rendered.metadata.prompt_id,
        prompt_version=rendered.metadata.version,
        redaction_mode=redaction_res.summary.mode,
        policy_sensitive=is_sensitive,
        policy_identity_hiding=is_identity_hiding,
    )

    # ------------------------------------------------------------------
    # Phase 2: External LLM call outside DB transactions and row locks
    # ------------------------------------------------------------------
    try:
        ai_response = llm_gateway.execute_structured(
            AIRequest(
                system_instruction=rendered.system_instruction,
                user_content=rendered.user_content,
                output_schema=IntakeModelExtractionOutput,
                execution=exec_meta,
            )
        )
    except AIGatewayError as exc:
        record_gateway_failure_audit(
            db,
            execution=exec_meta,
            model_name=llm_gateway.config.default_model,
            provider=llm_gateway.provider.provider_name,
            error=exc,
            latency_ms=0,
            redactions_applied=redaction_res.summary.redactions_applied,
            resource_type=AuditResourceType.WORKFLOW,
            resource_id=target_draft_id,
            raise_on_audit_failure=False,
        )
        raise _translate_ai_error_to_http(exc) from exc

    extracted = ai_response.output
    assert isinstance(extracted, IntakeModelExtractionOutput)

    # Strict Category Master allowlist check on model output
    resolved_cat_id: str | None = (
        draft_snapshot.candidate_category_id if draft_snapshot else None
    )
    uncertainties = list(extracted.uncertainties)
    if extracted.candidate_category_id is not None:
        if extracted.candidate_category_id in policy_map:
            resolved_cat_id = extracted.candidate_category_id
        else:
            uncertainties.append(
                f"AI suggested unapproved category '{extracted.candidate_category_id}'; manual selection required."
            )
    if extracted.category_uncertainty_reason:
        uncertainties.append(extracted.category_uncertainty_reason)

    # Re-evaluate protection flags if category resolved to sensitive/identity_hiding
    final_policy = policy_map.get(resolved_cat_id) if resolved_cat_id else None
    final_sensitive = bool(final_policy.sensitive) if final_policy else False
    final_identity_hiding = bool(final_policy.identity_hiding) if final_policy else False

    # Never overwrite citizen-confirmed language automatically
    final_detected_lang = extracted.detected_language
    final_lang_confidence = extracted.language_confidence
    final_lang_uncertainty = extracted.language_uncertainty_reason
    if preferred_language == "bho" and speech_warnings:
        final_detected_lang = "uncertain" if final_detected_lang == "hi" else final_detected_lang
        uncertainties.extend(speech_warnings)
    elif speech_uncertainty_reason and not final_lang_uncertainty:
        final_lang_uncertainty = speech_uncertainty_reason

    # Avoid repeating already-asked clarification questions
    deduped_questions = _deduplicate_followups(
        extracted.clarification_questions,
        prior_assistant_questions,
    )

    now = utc_now()
    exec_meta_final = AgentExecutionMetadata(
        agent_name=AuditAgentName.INTAKE_AGENT,
        correlation_id=correlation_id,
        grievance_id=target_draft_id,
        prompt_id=rendered.metadata.prompt_id,
        prompt_version=rendered.metadata.version,
        redaction_mode=redaction_res.summary.mode,
        policy_sensitive=final_sensitive,
        policy_identity_hiding=final_identity_hiding,
    )

    # ------------------------------------------------------------------
    # Phase 3: Atomic write transaction (persist draft, turns, & audit)
    # ------------------------------------------------------------------
    with sqlite_write_ctx(db):
        if existing_draft_id is None:
            draft = IntakeDraft(
                draft_id=target_draft_id,
                citizen_user_id=citizen.user_id,
                status=IntakeDraftStatus.ACTIVE.value,
                turn_count=0,
                candidate_category_id=resolved_cat_id,
                title=extracted.title,
                complaint_text=extracted.description or raw_message_text.strip()[:5000],
                original_text=raw_message_text.strip(),
                transcript_text=voice_transcript,
                detected_language=final_detected_lang,
                language_confidence=final_lang_confidence,
                language_uncertainty_reason=final_lang_uncertainty,
                citizen_confirmed_language=(
                    preferred_language
                    if preferred_language in CONFIRMED_LANGUAGE_CODES
                    else None
                ),
                broad_location_taluka=extracted.broad_location_taluka,
                broad_location_locality=extracted.broad_location_locality,
                location_district=extracted.location_district,
                location_state=extracted.location_state,
                location_uncertainty_note=extracted.location_uncertainty_note,
                suggested_urgency=extracted.suggested_urgency.value,
                urgency_evidence=extracted.urgency_evidence,
                extraction_confidence=extracted.extraction_confidence,
                missing_details_json=list(extracted.missing_details),
                clarification_questions_json=deduped_questions,
                uncertainties_json=uncertainties[:8],
                created_at=now,
                updated_at=now,
            )
            db.add(draft)
            db.flush()
        else:
            draft = _get_owned_draft(
                db,
                citizen_user_id=citizen.user_id,
                draft_id=existing_draft_id,
                lock=True,
            )
            if draft.status in (
                IntakeDraftStatus.CONFIRMED_SUBMITTED.value,
                IntakeDraftStatus.ABANDONED.value,
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Draft status changed and can no longer be updated.",
                )
            if draft.turn_count + 2 > settings.intake_max_turns:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Maximum conversational turn limit reached.",
                )
            draft.candidate_category_id = resolved_cat_id
            if extracted.title:
                draft.title = extracted.title
            if extracted.description:
                draft.complaint_text = extracted.description
            if voice_transcript:
                draft.transcript_text = (
                    f"{draft.transcript_text}\n{voice_transcript}".strip()
                    if draft.transcript_text
                    else voice_transcript
                )
            if draft.citizen_confirmed_language is None:
                draft.detected_language = final_detected_lang
                draft.language_confidence = final_lang_confidence
                draft.language_uncertainty_reason = final_lang_uncertainty
            if preferred_language in CONFIRMED_LANGUAGE_CODES:
                draft.citizen_confirmed_language = preferred_language
            if extracted.broad_location_taluka:
                draft.broad_location_taluka = extracted.broad_location_taluka
            if extracted.broad_location_locality:
                draft.broad_location_locality = extracted.broad_location_locality
            if extracted.location_district:
                draft.location_district = extracted.location_district
            if extracted.location_state:
                draft.location_state = extracted.location_state
            draft.location_uncertainty_note = extracted.location_uncertainty_note
            draft.suggested_urgency = extracted.suggested_urgency.value
            if extracted.urgency_evidence:
                draft.urgency_evidence = extracted.urgency_evidence
            draft.extraction_confidence = extracted.extraction_confidence
            draft.missing_details_json = list(extracted.missing_details)
            draft.clarification_questions_json = deduped_questions
            draft.uncertainties_json = uncertainties[:8]
            draft.updated_at = now

        next_idx = draft.turn_count + 1
        citizen_turn = IntakeTurn(
            draft_id=draft.draft_id,
            turn_index=next_idx,
            role=IntakeTurnRole.CITIZEN.value,
            input_modality=input_modality.value,
            message_text=raw_message_text.strip(),
            transcript_text=voice_transcript,
            detected_language=speech_detected_language or final_detected_lang,
            audio_mime_type=audio_mime_type,
            audio_duration_seconds=audio_duration_seconds,
            speech_provider=speech_provider_name,
            created_at=now,
        )
        assistant_turn = IntakeTurn(
            draft_id=draft.draft_id,
            turn_index=next_idx + 1,
            role=IntakeTurnRole.ASSISTANT.value,
            input_modality=IntakeModality.TEXT.value,
            message_text=extracted.assistant_reply,
            detected_language=draft.citizen_confirmed_language or final_detected_lang,
            created_at=now,
        )
        draft.turn_count = next_idx + 1
        draft.status = _compute_draft_status(draft)
        db.add_all([citizen_turn, assistant_turn])

        # Record Phase 4.1 Gateway telemetry audit + Phase 3 AI_INTAKE_STRUCTURED domain audit
        resp_for_audit = ai_response.model_copy(update={"execution": exec_meta_final})
        add_gateway_success_audit(
            db,
            response=resp_for_audit,
            redactions_applied=redaction_res.summary.redactions_applied,
            resource_type=AuditResourceType.WORKFLOW,
            resource_id=draft.draft_id,
        )
        audit_lang_val: GrievanceLanguage | str = (
            GrievanceLanguage(draft.detected_language)
            if draft.detected_language in CONFIRMED_LANGUAGE_CODES
            else "uncertain"
        )
        add_ai_domain_audit(
            db,
            action=AuditAction.AI_INTAKE_STRUCTURED,
            execution=exec_meta_final,
            model_name=ai_response.model.resolved_model,
            metadata=AiIntakeStructuredMetadata(
                agent_name=AuditAgentName.INTAKE_AGENT.value,
                model_name=ai_response.model.resolved_model,
                input_language=audit_lang_val,  # type: ignore[arg-type]
                candidate_category_id=draft.candidate_category_id,
                confidence=extracted.extraction_confidence,
                outcome_reason=(
                    "follow_up_requested" if deduped_questions else "draft_generated"
                ),
            ),
            resource_type=AuditResourceType.WORKFLOW,
            resource_id=draft.draft_id,
        )
        db.commit()
        db.refresh(draft)
    return draft


def create_text_intake_draft(
    db: Session,
    *,
    citizen: User,
    payload: IntakeDraftCreateTextRequest,
    llm_gateway: LLMGateway,
) -> IntakeDraft:
    return _run_intake_turn_pipeline(
        db,
        citizen=citizen,
        raw_message_text=payload.message_text,
        input_modality=IntakeModality.TEXT,
        preferred_language=payload.preferred_language,
        llm_gateway=llm_gateway,
    )


def append_text_intake_turn(
    db: Session,
    *,
    citizen: User,
    draft_id: str,
    payload: IntakeTurnCreateRequest,
    llm_gateway: LLMGateway,
) -> IntakeDraft:
    return _run_intake_turn_pipeline(
        db,
        citizen=citizen,
        raw_message_text=payload.message_text,
        input_modality=IntakeModality.TEXT,
        preferred_language=payload.preferred_language,
        llm_gateway=llm_gateway,
        existing_draft_id=draft_id,
    )


def handle_voice_intake(
    db: Session,
    *,
    citizen: User,
    audio_bytes: bytes,
    claimed_content_type: str | None,
    language_hint: str | None,
    claimed_duration_seconds: float | None,
    llm_gateway: LLMGateway,
    speech_gateway: SpeechGateway,
    draft_id: str | None = None,
) -> IntakeDraft:
    """Validate/transcribe recorded audio cleanly outside DB transactions, then feed intake."""
    if draft_id is not None:
        existing = _get_owned_draft(
            db,
            citizen_user_id=citizen.user_id,
            draft_id=draft_id,
            lock=False,
        )
        if existing.status in (
            IntakeDraftStatus.CONFIRMED_SUBMITTED.value,
            IntakeDraftStatus.ABANDONED.value,
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Confirmed or abandoned drafts cannot accept voice turns.",
            )
        if existing.turn_count + 2 > settings.intake_max_turns:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Maximum conversational turn limit reached.",
            )
        db.rollback()

    cleaned_hint = language_hint.strip().lower() if language_hint and language_hint.strip() else None
    if cleaned_hint and cleaned_hint not in {
        *CONFIRMED_LANGUAGE_CODES,
    }:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported language hint '{cleaned_hint}'.",
        )

    correlation_id = get_correlation_id()
    try:
        transcript_res, audio_val, attempts = speech_gateway.transcribe_upload(
            audio_bytes=audio_bytes,
            claimed_content_type=claimed_content_type,
            language_hint=cleaned_hint,
            claimed_duration_seconds=claimed_duration_seconds,
            correlation_id=correlation_id,
            draft_id=draft_id,
        )
    except AIGatewayError as exc:
        exec_meta = AgentExecutionMetadata(
            agent_name=AuditAgentName.INTAKE_AGENT,
            correlation_id=correlation_id,
            grievance_id=draft_id,
            prompt_id="intake.speech_transcribe",
            prompt_version="v1",
            redaction_mode=RedactionMode.STANDARD,
        )
        record_gateway_failure_audit(
            db,
            execution=exec_meta,
            model_name=settings.speech_model_name,
            provider=AIProviderName(speech_gateway.provider.provider_name.value),
            error=exc,
            latency_ms=0,
            resource_type=AuditResourceType.WORKFLOW,
            resource_id=draft_id,
            raise_on_audit_failure=False,
        )
        raise _translate_ai_error_to_http(exc) from exc

    return _run_intake_turn_pipeline(
        db,
        citizen=citizen,
        raw_message_text=transcript_res.transcript_text,
        input_modality=IntakeModality.VOICE,
        preferred_language=cleaned_hint,
        llm_gateway=llm_gateway,
        existing_draft_id=draft_id,
        voice_transcript=transcript_res.transcript_text,
        speech_detected_language=transcript_res.detected_language,
        speech_language_confidence=transcript_res.language_confidence,
        speech_uncertainty_reason=transcript_res.language_uncertainty_reason,
        speech_warnings=transcript_res.warnings,
        audio_mime_type=audio_val.detected_mime_type,
        audio_duration_seconds=audio_val.duration_seconds,
        speech_provider_name=transcript_res.provider.value,
    )


def list_citizen_intake_drafts(
    db: Session,
    *,
    citizen_user_id: str,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[IntakeDraft], int]:
    total = int(
        db.scalar(
            select(func.count(IntakeDraft.draft_id)).where(
                IntakeDraft.citizen_user_id == citizen_user_id
            )
        )
        or 0
    )
    rows = list(
        db.scalars(
            select(IntakeDraft)
            .where(IntakeDraft.citizen_user_id == citizen_user_id)
            .order_by(IntakeDraft.updated_at.desc(), IntakeDraft.draft_id.asc())
            .limit(limit)
            .offset(offset)
        ).all()
    )
    return rows, total


def get_citizen_intake_draft(
    db: Session,
    *,
    citizen_user_id: str,
    draft_id: str,
) -> IntakeDraft:
    return _get_owned_draft(
        db,
        citizen_user_id=citizen_user_id,
        draft_id=draft_id,
        lock=False,
    )


def patch_citizen_intake_draft(
    db: Session,
    *,
    citizen: User,
    draft_id: str,
    payload: IntakeDraftPatchRequest,
) -> IntakeDraft:
    fields_set = payload.model_fields_set
    if not fields_set:
        return _get_owned_draft(db, citizen_user_id=citizen.user_id, draft_id=draft_id)

    with sqlite_write_ctx(db):
        if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
            db.rollback()
        draft = _get_owned_draft(
            db,
            citizen_user_id=citizen.user_id,
            draft_id=draft_id,
            lock=True,
        )
        if draft.status == IntakeDraftStatus.CONFIRMED_SUBMITTED.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Confirmed drafts cannot be modified.",
            )

        if "candidate_category_id" in fields_set:
            if payload.candidate_category_id is not None:
                cat = db.get(GrievanceCategoryMaster, payload.candidate_category_id)
                if cat is None:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail=f"Unknown category_id '{payload.candidate_category_id}'.",
                    )
            draft.candidate_category_id = payload.candidate_category_id

        if "title" in fields_set:
            draft.title = payload.title
        if "complaint_text" in fields_set:
            draft.complaint_text = payload.complaint_text
        if "transcript_text" in fields_set:
            draft.transcript_text = payload.transcript_text
        if "citizen_confirmed_language" in fields_set:
            draft.citizen_confirmed_language = (
                payload.citizen_confirmed_language.value
                if payload.citizen_confirmed_language
                else None
            )
            if payload.citizen_confirmed_language is not None:
                draft.language_uncertainty_reason = None
        if "broad_location_taluka" in fields_set:
            draft.broad_location_taluka = payload.broad_location_taluka
        if "broad_location_locality" in fields_set:
            draft.broad_location_locality = payload.broad_location_locality
        if "location_district" in fields_set:
            draft.location_district = payload.location_district
        if "location_state" in fields_set:
            draft.location_state = payload.location_state

        if payload.status == IntakeDraftStatus.ABANDONED:
            draft.status = IntakeDraftStatus.ABANDONED.value
        else:
            draft.status = _compute_draft_status(draft)

        if draft.turn_count + 1 <= settings.intake_max_turns:
            draft.turn_count += 1
            edit_turn = IntakeTurn(
                draft_id=draft.draft_id,
                turn_index=draft.turn_count,
                role=IntakeTurnRole.CITIZEN.value,
                input_modality=IntakeModality.EDIT.value,
                message_text="Citizen updated draft fields during review.",
                transcript_text=payload.transcript_text if "transcript_text" in fields_set else None,
                detected_language=draft.citizen_confirmed_language or draft.detected_language,
                created_at=utc_now(),
            )
            db.add(edit_turn)

        draft.updated_at = utc_now()
        db.commit()
        db.refresh(draft)
    return draft


def _build_confirmed_grievance_payload(
    draft: IntakeDraft,
    *,
    confirm_submission: bool,
    location_payload: IntakeConfirmSubmitRequest | None = None,
) -> GrievanceCreateRequest:
    """Validate draft completeness and construct the immutable Phase 3 submission payload."""
    resolved_language_code = draft.citizen_confirmed_language or (
        draft.detected_language if draft.detected_language in CONFIRMED_LANGUAGE_CODES else None
    )
    missing_for_submit: list[str] = []
    if not draft.candidate_category_id:
        missing_for_submit.append("candidate_category_id")
    if not resolved_language_code:
        missing_for_submit.append("citizen_confirmed_language")
    if not draft.title or len(draft.title.strip()) < 5:
        missing_for_submit.append("title")
    if not draft.complaint_text or len(draft.complaint_text.strip()) < 10:
        missing_for_submit.append("complaint_text")
    if not draft.broad_location_taluka or len(draft.broad_location_taluka.strip()) < 2:
        missing_for_submit.append("broad_location_taluka")
    if not draft.broad_location_locality or len(draft.broad_location_locality.strip()) < 2:
        missing_for_submit.append("broad_location_locality")

    if missing_for_submit:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Draft is incomplete and cannot be submitted yet; confirm missing fields: "
                + ", ".join(missing_for_submit)
            ),
        )

    return GrievanceCreateRequest(
        category_id=draft.candidate_category_id,  # type: ignore[arg-type]
        title=draft.title,  # type: ignore[arg-type]
        complaint_text=draft.complaint_text,  # type: ignore[arg-type]
        input_language=GrievanceLanguage(resolved_language_code),
        broad_location_taluka=draft.broad_location_taluka,  # type: ignore[arg-type]
        broad_location_locality=draft.broad_location_locality,  # type: ignore[arg-type]
        location_source=location_payload.location_source if location_payload else None,
        latitude=location_payload.latitude if location_payload else None,
        longitude=location_payload.longitude if location_payload else None,
        location_accuracy_m=location_payload.location_accuracy_m if location_payload else None,
        location_address=location_payload.location_address if location_payload else None,
        reverse_geocoded_address=(
            location_payload.reverse_geocoded_address if location_payload else None
        ),
        confirm_submission=confirm_submission,
        additional_issues=location_payload.additional_issues if location_payload else [],
    )


def _link_confirmed_draft(
    *,
    draft: IntakeDraft,
    grievance: Grievance,
    confirmed_at: datetime,
) -> None:
    """Bind a locked intake draft atomically to its confirmed Phase 3 grievance."""
    draft.status = IntakeDraftStatus.CONFIRMED_SUBMITTED.value
    draft.submitted_grievance_id = grievance.grievance_id
    draft.confirmed_at = confirmed_at
    draft.updated_at = confirmed_at


def confirm_and_submit_intake_draft(
    db: Session,
    *,
    citizen: User,
    draft_id: str,
    idempotency_key: str | None,
    payload: IntakeConfirmSubmitRequest,
) -> tuple[IntakeDraft, Grievance, bool]:
    """Explicit confirmation gate converting an owned draft into a Phase 3 Grievance atomically."""
    if payload.confirm_submission is not True:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Explicit citizen confirmation (confirm_submission=true) is required.",
        )

    cleaned_draft_id = _normalize_draft_id(draft_id)
    cleaned_key = normalize_idempotency_key(idempotency_key)
    citizen_id = citizen.user_id

    pending_failure_audit: dict[str, Any] | None = None
    captured_policy: list[CategoryPolicy] = []
    submitted_language = GrievanceLanguage.EN.value
    submitted_request_hash: str | None = None

    try:
        with sqlite_write_ctx(db):
            # Discard any clean read snapshot (e.g., from get_current_user) before locking.
            if db.in_transaction() and not db.new and not db.dirty and not db.deleted:
                db.rollback()

            draft = _get_owned_draft(
                db,
                citizen_user_id=citizen_id,
                draft_id=cleaned_draft_id,
                lock=True,
            )
            if draft.status == IntakeDraftStatus.ABANDONED.value:
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Abandoned drafts cannot be submitted.",
                )

            create_payload = _build_confirmed_grievance_payload(
                draft,
                confirm_submission=payload.confirm_submission,
                location_payload=payload,
            )
            submitted_language = create_payload.input_language.value
            request_hash = compute_grievance_request_hash(create_payload)
            submitted_request_hash = request_hash

            if draft.status == IntakeDraftStatus.CONFIRMED_SUBMITTED.value:
                existing_g = (
                    db.get(Grievance, draft.submitted_grievance_id)
                    if draft.submitted_grievance_id
                    else None
                )
                if existing_g is None or existing_g.idempotency_key != cleaned_key:
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="This intake draft has already been confirmed and submitted.",
                    )
                if hmac.compare_digest(existing_g.idempotency_request_hash, request_hash):
                    # Commit clean SELECT ... FOR UPDATE transaction so PG releases the row lock
                    # immediately while keeping ORM attributes intact under expire_on_commit=False.
                    db.commit()
                    return draft, existing_g, True

                pending_failure_audit = {
                    "action": AuditAction.GRIEVANCE_IDEMPOTENCY_CONFLICT,
                    "actor_type": AuditActorType.CITIZEN,
                    "actor_user_id": citizen_id,
                    "resource_type": AuditResourceType.GRIEVANCE,
                    "resource_id": None,
                    "outcome": AuditOutcome.DENIED,
                    "metadata": {"outcome_reason": "payload_mismatch_409"},
                }
                db.rollback()
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Idempotency key already used with a different request payload.",
                )

            grievance, is_replay, _ = stage_grievance_submission_in_tx(
                db,
                citizen=citizen,
                cleaned_key=cleaned_key,
                payload=create_payload,
                request_hash=request_hash,
                policy_capture=captured_policy,
            )
            if is_replay:
                bound_draft_id = db.scalar(
                    select(IntakeDraft.draft_id).where(
                        IntakeDraft.submitted_grievance_id == grievance.grievance_id,
                        IntakeDraft.draft_id != draft.draft_id,
                    )
                )
                if bound_draft_id is not None:
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Idempotency key is already used by another submitted draft.",
                    )

            _link_confirmed_draft(
                draft=draft,
                grievance=grievance,
                confirmed_at=utc_now(),
            )
            if not is_replay:
                from app.config import settings
                from app.services.grievance_service import resolve_secondary_issues_in_tx

                resolved_secondary = resolve_secondary_issues_in_tx(
                    db,
                    additional_issues=create_payload.additional_issues,
                )
                if settings.auto_assignment_on_submit:
                    from app.services.autonomous_routing_service import run_autonomous_routing_for_grievance

                    run_autonomous_routing_for_grievance(
                        db,
                        grievance=grievance,
                        confirmed_secondary_issues=resolved_secondary,
                    )
                elif resolved_secondary:
                    from app.services.autonomous_routing_service import create_secondary_cross_department_tasks

                    create_secondary_cross_department_tasks(
                        db,
                        grievance=grievance,
                        primary_department_id=grievance.department_id,
                        secondary_issues=resolved_secondary,
                        assign_officers=False,
                    )
            db.commit()
            db.refresh(draft)
            db.refresh(grievance)
            return draft, grievance, is_replay
    except DeferredGrievanceFailure as exc:
        db.rollback()
        if exc.audit_kwargs is not None:
            record_business_failure_audit(db, **exc.audit_kwargs)
        raise exc.http_exc from None
    except HTTPException:
        db.rollback()
        if pending_failure_audit is not None:
            record_business_failure_audit(db, **pending_failure_audit)
        raise
    except IntegrityError as exc:
        db.rollback()
        raced = _find_by_citizen_idempotency_key(
            db,
            citizen_user_id=citizen_id,
            idempotency_key=cleaned_key,
        )
        if raced is not None and submitted_request_hash is not None:
            _resolve_idempotency_collision(
                db,
                raced,
                citizen_user_id=citizen_id,
                request_hash=submitted_request_hash,
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency key conflict during draft confirmation.",
            ) from exc
        record_grievance_integrity_failure_audit(
            db,
            citizen_id=citizen_id,
            input_language=submitted_language,
            policy=captured_policy[0] if captured_policy else None,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Grievance confirmation violated a database integrity constraint.",
        ) from exc
    except Exception:
        db.rollback()
        raise

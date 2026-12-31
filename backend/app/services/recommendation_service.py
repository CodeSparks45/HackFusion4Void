"""Phase 4.9 Grounded Resolution Recommendation service with strict human-in-the-loop review.

CRITICAL INVARIANTS:
- Advisory only: NEVER mutates grievance status, assignment, or resolution_actor.
- Strict RBAC: department scope + sensitive clearance enforced BEFORE context/RAG retrieval.
- PII minimization: grievance description, internal notes, and retrieved SOP excerpts are
  redacted before outbound LLM calls and never logged verbatim.
- Anti-hallucination: only retrieved chunk IDs may survive citation verification; empty or
  insufficient evidence produces an explicit NEEDS_REVIEW advisory recommendation.
"""

import json

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai import (
    AIGatewayError,
    AIRequest,
    AgentExecutionMetadata,
    LLMGateway,
    add_gateway_success_audit,
    build_ai_config,
    default_prompt_registry,
    record_gateway_failure_audit,
    redact_grievance_text,
)
from app.ai.embedding_service import EmbeddingService
from app.ai.rag_contracts import RetrievedChunkEvidence
from app.ai.rag_retrieval import retrieve_historical_cases, retrieve_knowledge_chunks
from app.ai.recommendation_audit import (
    AI_RECOMMENDATION_ACCESS_DENIED_ACTION,
    AI_RECOMMENDATION_CITATION_FAILED_ACTION,
    AI_RECOMMENDATION_GENERATED_ACTION,
    AI_RECOMMENDATION_REVIEWED_ACTION,
    AI_RECOMMENDATION_SUBMITTED_ACTION,
    AiRecommendationAccessDeniedMetadata,
    AiRecommendationCitationFailedMetadata,
    AiRecommendationGeneratedMetadata,
    AiRecommendationReviewedMetadata,
    AiRecommendationSubmittedMetadata,
    ensure_recommendation_audit_schemas_registered,
)
from app.ai.recommendation_contracts import (
    AlternativeActionOption,
    AuthorizedDuplicateRef,
    EvidenceGapSummary,
    GrievanceInvestigationContext,
    LifecycleEventContext,
    RecommendationModelOutput,
)
from app.config import settings
from app.core.correlation import get_correlation_id
from app.db.types import utc_now
from app.models.audit_log import (
    AuditActorType,
    AuditAgentName,
    AuditOutcome,
    AuditResourceType,
)
from app.models.duplicate import DuplicateGroupMember
from app.models.grievance import Grievance
from app.models.grievance_status_history import GrievanceStatusHistory
from app.models.resolution_recommendation import (
    RecommendationStatus,
    ResolutionRecommendation,
)
from app.models.user import User, UserRole
from app.schemas.recommendation import (
    GenerateRecommendationRequest,
    ResolutionRecommendationResponse,
    ReviewRecommendationRequest,
    SubmitRecommendationReviewRequest,
)
from app.services.audit_service import add_success_audit, record_business_failure_audit
from app.services.lifecycle_service import _lock_ctx, _lock_users
from app.services.notification_service import emit_notification

_ALLOWED_REVIEW_TRANSITIONS: dict[str, frozenset[str]] = {
    RecommendationStatus.DRAFT.value: frozenset({RecommendationStatus.PENDING_REVIEW.value}),
    RecommendationStatus.NEEDS_REVISION.value: frozenset({RecommendationStatus.PENDING_REVIEW.value}),
    RecommendationStatus.PENDING_REVIEW.value: frozenset(
        {
            RecommendationStatus.APPROVED.value,
            RecommendationStatus.REJECTED.value,
            RecommendationStatus.NEEDS_REVISION.value,
        }
    ),
    RecommendationStatus.APPROVED.value: frozenset(),
    RecommendationStatus.REJECTED.value: frozenset(),
}


def get_recommendation_llm_gateway() -> LLMGateway:
    return LLMGateway(config=build_ai_config(settings))


def _actor_type(user: User) -> AuditActorType:
    return AuditActorType.ADMIN if user.role == UserRole.ADMIN.value else AuditActorType.OFFICER


def _is_protected(grievance: Grievance) -> bool:
    return bool(grievance.policy_sensitive or grievance.policy_identity_hiding)


def _check_grievance_access(
    db: Session,
    *,
    user: User,
    grievance: Grievance,
) -> None:
    """Enforce role, department scope, and sensitive-grievance clearance with audit logging."""
    ensure_recommendation_audit_schemas_registered()
    correlation_id = get_correlation_id()

    if user.role not in {UserRole.OFFICER.value, UserRole.ADMIN.value}:
        record_business_failure_audit(
            db,
            action=AI_RECOMMENDATION_ACCESS_DENIED_ACTION,
            actor_type=AuditActorType.CITIZEN,
            actor_user_id=user.user_id,
            resource_type=AuditResourceType.GRIEVANCE,
            resource_id=grievance.grievance_id,
            outcome=AuditOutcome.DENIED,
            correlation_id=correlation_id,
            metadata=AiRecommendationAccessDeniedMetadata(
                actor_role=user.role,
                department_id=grievance.department_id,
                outcome_reason="role_denied",
            ),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only authorized officers and admins can access resolution recommendations.",
        )

    if user.role == UserRole.ADMIN.value:
        return

    if grievance.department_id != user.department_id:
        record_business_failure_audit(
            db,
            action=AI_RECOMMENDATION_ACCESS_DENIED_ACTION,
            actor_type=AuditActorType.OFFICER,
            actor_user_id=user.user_id,
            resource_type=AuditResourceType.GRIEVANCE,
            resource_id=grievance.grievance_id,
            outcome=AuditOutcome.DENIED,
            correlation_id=correlation_id,
            metadata=AiRecommendationAccessDeniedMetadata(
                actor_role=user.role,
                department_id=grievance.department_id,
                outcome_reason="cross_department_denied",
            ),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Officers cannot access resolution recommendations for another department.",
        )

    if _is_protected(grievance) and not user.can_handle_sensitive:
        record_business_failure_audit(
            db,
            action=AI_RECOMMENDATION_ACCESS_DENIED_ACTION,
            actor_type=AuditActorType.OFFICER,
            actor_user_id=user.user_id,
            resource_type=AuditResourceType.GRIEVANCE,
            resource_id=grievance.grievance_id,
            outcome=AuditOutcome.DENIED,
            correlation_id=correlation_id,
            metadata=AiRecommendationAccessDeniedMetadata(
                actor_role=user.role,
                department_id=grievance.department_id,
                outcome_reason="sensitive_clearance_required",
            ),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Sensitive grievance clearance is required for this grievance.",
        )


def _can_see_duplicate_peer(user: User, peer: Grievance) -> bool:
    if user.role == UserRole.ADMIN.value:
        return True
    if peer.department_id != user.department_id:
        return False
    if _is_protected(peer) and not user.can_handle_sensitive:
        return False
    return True


def build_grievance_context(
    db: Session,
    *,
    user: User,
    grievance: Grievance,
) -> tuple[GrievanceInvestigationContext, int]:
    """Build a structured, RBAC-scoped, PII-minimized context without raw citizen identifiers."""
    sensitive = bool(grievance.policy_sensitive)
    identity_hiding = bool(grievance.policy_identity_hiding)

    desc_red = redact_grievance_text(
        f"{grievance.title}\n{grievance.complaint_text}",
        policy_sensitive=sensitive,
        policy_identity_hiding=identity_hiding,
    )
    total_redactions = desc_red.summary.redactions_applied

    # Lifecycle events & redacted investigation notes (newest 12 events)
    history_rows = list(
        db.scalars(
            select(GrievanceStatusHistory)
            .where(GrievanceStatusHistory.grievance_id == grievance.grievance_id)
            .order_by(GrievanceStatusHistory.created_at.asc())
            .limit(12)
        ).all()
    )
    events: list[LifecycleEventContext] = []
    for row in history_rows:
        sum_red = redact_grievance_text(
            row.citizen_summary,
            policy_sensitive=sensitive,
            policy_identity_hiding=identity_hiding,
            explicit_mode=desc_red.summary.mode,
        )
        total_redactions += sum_red.summary.redactions_applied
        note_red_text: str | None = None
        if row.internal_note:
            note_red = redact_grievance_text(
                row.internal_note,
                policy_sensitive=sensitive,
                policy_identity_hiding=identity_hiding,
                explicit_mode=desc_red.summary.mode,
            )
            total_redactions += note_red.summary.redactions_applied
            note_red_text = note_red.redacted_text
        events.append(
            LifecycleEventContext(
                from_status=row.from_status,
                to_status=row.to_status,
                actor_type=row.actor_type,
                summary=sum_red.redacted_text,
                internal_note_redacted=note_red_text,
                created_at=row.created_at,
            )
        )

    # Authorized duplicate references only (never leak cross-dept or protected peers)
    dup_group_ids = list(
        db.scalars(
            select(DuplicateGroupMember.group_id).where(
                DuplicateGroupMember.grievance_id == grievance.grievance_id
            )
        ).all()
    )
    authorized_dups: list[AuthorizedDuplicateRef] = []
    if dup_group_ids:
        peer_rows = list(
            db.execute(
                select(DuplicateGroupMember, Grievance)
                .join(Grievance, DuplicateGroupMember.grievance_id == Grievance.grievance_id)
                .where(
                    DuplicateGroupMember.group_id.in_(dup_group_ids),
                    DuplicateGroupMember.grievance_id != grievance.grievance_id,
                )
            ).all()
        )
        for member, peer in peer_rows:
            if _can_see_duplicate_peer(user, peer):
                authorized_dups.append(
                    AuthorizedDuplicateRef(
                        group_id=member.group_id,
                        related_grievance_id=peer.grievance_id,
                        member_role=member.member_role,
                        similarity_score=float(member.similarity_score or 0.0),
                    )
                )

    ctx = GrievanceInvestigationContext(
        grievance_id=grievance.grievance_id,
        category_id=grievance.category_id,
        category_name=grievance.policy_category,
        department_id=grievance.department_id,
        department_name=grievance.policy_department_name,
        priority=grievance.priority,
        status=grievance.status,
        policy_sla_days=grievance.policy_sla_days,
        sla_due_at=grievance.sla_due_at,
        reopened_count=grievance.reopened_count,
        policy_sensitive=sensitive,
        policy_identity_hiding=identity_hiding,
        redaction_mode=desc_red.summary.mode.value,
        redactions_applied=total_redactions,
        redacted_description=desc_red.redacted_text or "[REDACTED]",
        lifecycle_events=events,
        authorized_duplicates=authorized_dups,
        evidence_metadata={
            "input_language": grievance.input_language,
            "broad_location_taluka": grievance.broad_location_taluka,
            "broad_location_locality": grievance.broad_location_locality,
            "citizen_confirmed": bool(grievance.citizen_confirmed),
            "lifecycle_event_count": len(events),
            "authorized_duplicate_count": len(authorized_dups),
        },
    )
    return ctx, total_redactions


def _to_response(rec: ResolutionRecommendation) -> ResolutionRecommendationResponse:
    return ResolutionRecommendationResponse(
        recommendation_id=rec.recommendation_id,
        grievance_id=rec.grievance_id,
        requested_by_user_id=rec.requested_by_user_id,
        status=RecommendationStatus(rec.status),
        advisory_only=rec.advisory_only,
        retrieval_mode=rec.retrieval_mode,  # type: ignore[arg-type]
        insufficient_evidence=rec.insufficient_evidence,
        conflicting_evidence=rec.conflicting_evidence,
        invalid_citations_rejected=rec.invalid_citations_rejected,
        confidence=rec.confidence,
        recommended_next_action=rec.recommended_next_action,
        explanation=rec.explanation,
        uncertainty_note=rec.uncertainty_note,
        ai_provider=rec.ai_provider,
        ai_model_name=rec.ai_model_name,
        prompt_id=rec.prompt_id,
        prompt_version=rec.prompt_version,
        sop_references=list(rec.sop_references_json or []),
        retrieved_evidence=[
            RetrievedChunkEvidence.model_validate(item)
            for item in (rec.retrieved_evidence_json or [])
        ],
        cited_chunk_ids=list(rec.cited_chunk_ids_json or []),
        supporting_evidence=list(rec.supporting_evidence_json or []),
        evidence_gaps=EvidenceGapSummary.model_validate(rec.evidence_gaps_json or {}),
        facts=list(rec.facts_json or []),
        claims=list(rec.claims_json or []),
        assumptions=list(rec.assumptions_json or []),
        risks_and_limitations=list(rec.risks_json or []),
        alternative_actions=[
            AlternativeActionOption.model_validate(item)
            for item in (rec.alternative_actions_json or [])
        ],
        reviewed_by_user_id=rec.reviewed_by_user_id,
        review_comment=rec.review_comment,
        reviewed_at=rec.reviewed_at,
        created_at=rec.created_at,
        updated_at=rec.updated_at,
    )


def _needs_review_output(
    *,
    reason: str,
    missing_docs: list[str] | None = None,
    context_facts: list[str] | None = None,
    conflicting: bool = False,
) -> RecommendationModelOutput:
    return RecommendationModelOutput(
        recommended_next_action=f"NEEDS_REVIEW: {reason}",
        explanation=(
            "Insufficient verified policy evidence is currently available to produce an "
            "automated grounded resolution recommendation. Manual officer verification is required."
        ),
        cited_chunk_ids=[],
        sop_references=[],
        supporting_evidence=[],
        evidence_gaps=EvidenceGapSummary(
            missing_information=["Verified applicable policy/SOP evidence for this grievance."],
            missing_documents=missing_docs or ["Current department SOP covering this issue type."],
            unverified_claims=["Complaint statements remain unverified until officer inspection."],
            contradictory_notes=(
                ["Multiple versions of the same policy appeared in retrieved evidence."]
                if conflicting
                else []
            ),
            officer_questions=[
                "Can field staff verify the current on-site status before determining resolution?",
                "Which active departmental SOP version applies to this case?",
            ],
        ),
        facts=context_facts or [],
        claims=["Citizen grievance description reflects unverified reporter claims."],
        assumptions=["No binding policy conclusion can be inferred without retrieved evidence."],
        risks_and_limitations=[
            "Advisory output only; officer must verify applicable policy manually.",
            reason,
        ],
        confidence=0.0,
        uncertainty_note="Evidence insufficient or retrieval/synthesis unavailable; human review mandatory.",
        alternative_actions=[
            AlternativeActionOption(
                action="Escalate to senior officer or admin reviewer",
                when_appropriate="When policy applicability or evidence remains unclear.",
                trade_off="Adds review latency but prevents unsupported resolution decisions.",
            )
        ],
        insufficient_evidence=True,
    )


def generate_resolution_recommendation(
    db: Session,
    *,
    user: User,
    grievance_id: str,
    payload: GenerateRecommendationRequest,
    llm_gateway: LLMGateway,
    embedding_service: EmbeddingService | None = None,
) -> ResolutionRecommendationResponse:
    """Build PII-minimized context, retrieve authorized RAG evidence, and persist recommendation.

    NEVER mutates parent grievance status or resolution_actor.
    """
    ensure_recommendation_audit_schemas_registered()
    grievance = db.get(Grievance, grievance_id)
    if grievance is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Grievance not found.",
        )

    _check_grievance_access(db, user=user, grievance=grievance)

    ctx, total_redactions = build_grievance_context(db, user=user, grievance=grievance)
    query_text = f"{ctx.category_name} {ctx.redacted_description}"

    # Retrieve strictly authorized, active, date-valid policy/SOP evidence (Phase 4.8 RAG)
    hits, retrieval_mode, rag_insufficient, conflicting = retrieve_knowledge_chunks(
        db,
        user=user,
        query_text=query_text,
        department_id=ctx.department_id if user.role == UserRole.OFFICER.value else None,
        include_superseded=payload.include_superseded and user.role == UserRole.ADMIN.value,
        top_k=payload.top_k,
        min_relevance_score=payload.min_relevance_score,
        embedding_service=embedding_service,
    )
    historical_cases = retrieve_historical_cases(
        db,
        user=user,
        query_text=query_text,
        department_id=ctx.department_id if user.role == UserRole.OFFICER.value else None,
        category_id=ctx.category_id,
        top_k=3,
        min_relevance_score=payload.min_relevance_score,
    )
    # Release any read transaction locks prior to outbound LLM invocation.
    db.rollback()

    correlation_id = get_correlation_id()
    baseline_facts = [
        f"Grievance status is {ctx.status} with priority {ctx.priority}.",
        f"Assigned department is {ctx.department_id} ({ctx.department_name}); category is {ctx.category_id} ({ctx.category_name}).",
        f"Immutable submission SLA snapshot is {ctx.policy_sla_days} day(s).",
    ]
    if ctx.authorized_duplicates:
        baseline_facts.append(
            f"{len(ctx.authorized_duplicates)} authorized duplicate link(s) exist."
        )
    if historical_cases:
        baseline_facts.append(
            f"Retrieved {len(historical_cases)} similar synthetic historical case(s) for officer reference "
            f"(top match: {historical_cases[0].grievance_id}, status={historical_cases[0].status})."
        )

    initial_status = (
        RecommendationStatus.PENDING_REVIEW.value
        if payload.submit_for_review
        else RecommendationStatus.DRAFT.value
    )
    prompt_id: str | None = None
    prompt_version: str | None = None
    ai_provider: str | None = None
    ai_model_name: str | None = None
    invalid_citations_rejected = 0
    valid_citations: list[str] = []
    outcome_reason: str = "generated"

    # Case 1: Empty or insufficient retrieval -> NEEDS_REVIEW (no fabricated answer, no LLM call)
    if rag_insufficient or not hits:
        model_out = _needs_review_output(
            reason="No sufficiently relevant authorized SOP/policy evidence was retrieved.",
            context_facts=baseline_facts,
            conflicting=conflicting,
        )
        outcome_reason = "insufficient_evidence"
        # Always require officer review when evidence is insufficient.
        initial_status = RecommendationStatus.PENDING_REVIEW.value
    else:
        evidence_text = "\n\n".join(
            f"[chunk_id={h.chunk_id} | document_id={h.document_id} | source_key={h.source_key} | "
            f"v{h.version} | status={h.status} | retrieval={h.retrieval_source} | synthetic={h.is_synthetic}]\n"
            f"Title: {h.title}\n"
            f"Excerpt: {h.excerpt}"
            for h in hits
        )
        if historical_cases:
            hist_block = "\n\n".join(
                f"[HISTORICAL_CASE grievance_id={hc.grievance_id} | category={hc.category} | "
                f"status={hc.status} | sla_days={hc.sla_days} | origin={hc.data_origin}]\n"
                f"Complaint: {hc.complaint_excerpt}\n"
                f"Resolution: {hc.resolution_excerpt or 'N/A'}"
                for hc in historical_cases
            )
            evidence_text = f"{evidence_text}\n\n{hist_block}"
        redacted_evidence = redact_grievance_text(
            evidence_text,
            policy_sensitive=ctx.policy_sensitive,
            policy_identity_hiding=ctx.policy_identity_hiding,
            explicit_mode=None,
        )
        total_redactions += redacted_evidence.summary.redactions_applied

        ctx_json = json.dumps(ctx.model_dump(mode="json"), ensure_ascii=False)
        rendered = default_prompt_registry.render(
            "recommendation.grounded_resolution",
            version="v1",
            variables={
                "grievance_context": ctx_json[:11900],
                "retrieved_evidence": redacted_evidence.redacted_text[:15900],
            },
        )
        prompt_id = rendered.metadata.prompt_id
        prompt_version = rendered.metadata.version

        exec_meta = AgentExecutionMetadata(
            agent_name=AuditAgentName.RAG_AGENT,
            correlation_id=correlation_id,
            grievance_id=grievance_id,
            prompt_id=prompt_id,
            prompt_version=prompt_version,
            redaction_mode=redact_grievance_text(
                "x",
                policy_sensitive=ctx.policy_sensitive,
                policy_identity_hiding=ctx.policy_identity_hiding,
            ).summary.mode,
        )

        try:
            ai_resp = llm_gateway.execute_structured(
                AIRequest(
                    system_instruction=rendered.system_instruction,
                    user_content=rendered.user_content,
                    output_schema=RecommendationModelOutput,
                    execution=exec_meta,
                )
            )
            assert isinstance(ai_resp.output, RecommendationModelOutput)
            model_out = ai_resp.output
            ai_provider = ai_resp.model.provider.value
            ai_model_name = ai_resp.model.resolved_model
        except AIGatewayError as exc:
            record_gateway_failure_audit(
                db,
                execution=exec_meta,
                model_name=llm_gateway.config.default_model,
                provider=llm_gateway.provider.provider_name,
                error=exc,
                latency_ms=0,
                redactions_applied=total_redactions,
                resource_type=AuditResourceType.GRIEVANCE,
                resource_id=grievance_id,
                raise_on_audit_failure=False,
            )
            model_out = _needs_review_output(
                reason="AI synthesis is temporarily unavailable; retrieved evidence is preserved below.",
                context_facts=baseline_facts,
                conflicting=conflicting,
            )
            outcome_reason = "gateway_unavailable"
            initial_status = RecommendationStatus.PENDING_REVIEW.value
            ai_resp = None  # type: ignore[assignment]
        else:
            # Strict citation verification: strip any fabricated/unretrieved chunk_id.
            allowed_ids = {h.chunk_id for h in hits}
            valid_citations = [cid for cid in model_out.cited_chunk_ids if cid in allowed_ids]
            invalid_citations_rejected = len(model_out.cited_chunk_ids) - len(valid_citations)

            if invalid_citations_rejected > 0 and not valid_citations:
                model_out = model_out.model_copy(
                    update={
                        "recommended_next_action": f"NEEDS_REVIEW: All citations were invalid/unretrieved. {model_out.recommended_next_action[:300]}",
                        "insufficient_evidence": True,
                        "confidence": min(model_out.confidence, 0.2),
                    }
                )
                outcome_reason = "citations_rejected"
                initial_status = RecommendationStatus.PENDING_REVIEW.value
            elif model_out.insufficient_evidence or not valid_citations:
                if not model_out.recommended_next_action.upper().startswith("NEEDS_REVIEW"):
                    model_out = model_out.model_copy(
                        update={
                            "recommended_next_action": f"NEEDS_REVIEW: {model_out.recommended_next_action[:450]}",
                            "insufficient_evidence": True,
                        }
                    )
                outcome_reason = "insufficient_evidence"
                initial_status = RecommendationStatus.PENDING_REVIEW.value

    # Persist recommendation + immutable audit records inside a single transaction.
    now = utc_now()
    rec = ResolutionRecommendation(
        grievance_id=grievance_id,
        requested_by_user_id=user.user_id,
        status=initial_status,
        advisory_only=True,
        retrieval_mode=retrieval_mode,
        insufficient_evidence=bool(model_out.insufficient_evidence or not valid_citations),
        conflicting_evidence=conflicting,
        invalid_citations_rejected=invalid_citations_rejected,
        confidence=float(model_out.confidence),
        recommended_next_action=model_out.recommended_next_action,
        explanation=model_out.explanation,
        uncertainty_note=model_out.uncertainty_note,
        ai_provider=ai_provider,
        ai_model_name=ai_model_name,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
        sop_references_json=list(model_out.sop_references),
        retrieved_evidence_json=[h.model_dump(mode="json") for h in hits],
        cited_chunk_ids_json=valid_citations,
        supporting_evidence_json=list(model_out.supporting_evidence),
        evidence_gaps_json=model_out.evidence_gaps.model_dump(mode="json"),
        facts_json=list(model_out.facts) or baseline_facts,
        claims_json=list(model_out.claims),
        assumptions_json=list(model_out.assumptions),
        risks_json=list(model_out.risks_and_limitations),
        alternative_actions_json=[a.model_dump(mode="json") for a in model_out.alternative_actions],
        created_at=now,
        updated_at=now,
    )

    with _lock_ctx(db):
        db.add(rec)
        db.flush()

        if ai_model_name is not None and "ai_resp" in locals() and ai_resp is not None:
            add_gateway_success_audit(
                db,
                response=ai_resp,
                redactions_applied=total_redactions,
                resource_type=AuditResourceType.GRIEVANCE,
                resource_id=grievance_id,
            )

        add_success_audit(
            db,
            action=AI_RECOMMENDATION_GENERATED_ACTION,
            actor_type=_actor_type(user),
            actor_user_id=user.user_id,
            resource_type=AuditResourceType.GRIEVANCE,
            resource_id=grievance_id,
            correlation_id=correlation_id,
            metadata=AiRecommendationGeneratedMetadata(
                agent_name=AuditAgentName.RAG_AGENT.value,
                retrieval_mode=retrieval_mode,
                status=RecommendationStatus(initial_status),
                retrieved_chunk_count=len(hits),
                cited_chunk_count=len(valid_citations),
                invalid_citations_rejected=invalid_citations_rejected,
                insufficient_evidence=rec.insufficient_evidence,
                conflicting_evidence=conflicting,
                confidence=rec.confidence,
                model_name=ai_model_name,
                outcome_reason=outcome_reason,  # type: ignore[arg-type]
            ),
        )

        if invalid_citations_rejected > 0:
            add_success_audit(
                db,
                action=AI_RECOMMENDATION_CITATION_FAILED_ACTION,
                actor_type=AuditActorType.SYSTEM,
                actor_user_id=None,
                resource_type=AuditResourceType.GRIEVANCE,
                resource_id=grievance_id,
                correlation_id=correlation_id,
                metadata=AiRecommendationCitationFailedMetadata(
                    agent_name=AuditAgentName.RAG_AGENT.value,
                    invalid_citation_count=invalid_citations_rejected,
                    valid_citation_count=len(valid_citations),
                    outcome_reason="fabricated_citations_stripped",
                ),
            )

        db.commit()
        db.refresh(rec)

    return _to_response(rec)


def list_grievance_recommendations(
    db: Session,
    *,
    user: User,
    grievance_id: str,
) -> list[ResolutionRecommendationResponse]:
    grievance = db.get(Grievance, grievance_id)
    if grievance is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found.")
    _check_grievance_access(db, user=user, grievance=grievance)

    rows = list(
        db.scalars(
            select(ResolutionRecommendation)
            .where(ResolutionRecommendation.grievance_id == grievance_id)
            .order_by(ResolutionRecommendation.created_at.desc())
        ).all()
    )
    return [_to_response(r) for r in rows]


def get_recommendation_detail(
    db: Session,
    *,
    user: User,
    recommendation_id: str,
) -> ResolutionRecommendationResponse:
    rec = db.get(ResolutionRecommendation, recommendation_id)
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recommendation not found.",
        )
    grievance = db.get(Grievance, rec.grievance_id)
    if grievance is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found.")
    _check_grievance_access(db, user=user, grievance=grievance)
    return _to_response(rec)


def submit_recommendation_for_review(
    db: Session,
    *,
    user: User,
    recommendation_id: str,
    payload: SubmitRecommendationReviewRequest,
) -> ResolutionRecommendationResponse:
    ensure_recommendation_audit_schemas_registered()
    correlation_id = get_correlation_id()

    with _lock_ctx(db):
        locked_users = _lock_users(db, [user.user_id])
        acting_user = locked_users.get(user.user_id)
        if acting_user is None or not acting_user.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Inactive user.")

        rec = db.get(ResolutionRecommendation, recommendation_id)
        if rec is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Recommendation not found.",
            )
        grievance = db.get(Grievance, rec.grievance_id)
        if grievance is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found.")

        _check_grievance_access(db, user=acting_user, grievance=grievance)

        prev_status = rec.status
        target = RecommendationStatus.PENDING_REVIEW.value
        if target not in _ALLOWED_REVIEW_TRANSITIONS.get(prev_status, frozenset()):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot submit recommendation from status '{prev_status}' to '{target}'.",
            )

        rec.status = target
        if payload.note:
            rec.review_comment = payload.note.strip() or rec.review_comment
        rec.updated_at = utc_now()

        add_success_audit(
            db,
            action=AI_RECOMMENDATION_SUBMITTED_ACTION,
            actor_type=_actor_type(acting_user),
            actor_user_id=acting_user.user_id,
            resource_type=AuditResourceType.GRIEVANCE,
            resource_id=rec.grievance_id,
            correlation_id=correlation_id,
            metadata=AiRecommendationSubmittedMetadata(
                from_status=RecommendationStatus(prev_status),
                to_status=RecommendationStatus(target),
                outcome_reason="submitted_for_review",
            ),
        )
        if acting_user.role == UserRole.OFFICER.value:
            emit_notification(
                db,
                recipient_user_id=None,
                recipient_role=UserRole.ADMIN.value,
                grievance_id=rec.grievance_id,
                notification_type="RECOMMENDATION_REVIEW_NEEDED",
                title=f"AI Recommendation Submitted: {rec.grievance_id[:8]}",
                message=(
                    f"{acting_user.full_name} submitted recommendation {rec.recommendation_id[:8]} "
                    f"for review."
                    + (f" Note: {payload.note[:250]}" if payload.note else "")
                ),
                metadata={
                    "recommendation_id": rec.recommendation_id,
                    "officer_user_id": acting_user.user_id,
                    "officer_name": acting_user.full_name,
                    "requires_action": True,
                },
            )
        db.commit()
        db.refresh(rec)

    return _to_response(rec)


def review_recommendation(
    db: Session,
    *,
    user: User,
    recommendation_id: str,
    payload: ReviewRecommendationRequest,
) -> ResolutionRecommendationResponse:
    """Record an authorized officer review decision without modifying grievance status."""
    ensure_recommendation_audit_schemas_registered()
    correlation_id = get_correlation_id()

    with _lock_ctx(db):
        locked_users = _lock_users(db, [user.user_id])
        acting_user = locked_users.get(user.user_id)
        if acting_user is None or not acting_user.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Inactive user.")

        rec = db.get(ResolutionRecommendation, recommendation_id)
        if rec is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Recommendation not found.",
            )
        grievance = db.get(Grievance, rec.grievance_id)
        if grievance is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found.")

        _check_grievance_access(db, user=acting_user, grievance=grievance)

        prev_status = rec.status
        target = payload.decision
        if target not in _ALLOWED_REVIEW_TRANSITIONS.get(prev_status, frozenset()):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot review recommendation in status '{prev_status}' -> '{target}'.",
            )

        now = utc_now()
        rec.status = target
        rec.reviewed_by_user_id = acting_user.user_id
        rec.review_comment = payload.review_comment
        rec.reviewed_at = now
        rec.updated_at = now

        reason_map = {
            "APPROVED": "approved",
            "REJECTED": "rejected",
            "NEEDS_REVISION": "needs_revision",
        }
        add_success_audit(
            db,
            action=AI_RECOMMENDATION_REVIEWED_ACTION,
            actor_type=_actor_type(acting_user),
            actor_user_id=acting_user.user_id,
            resource_type=AuditResourceType.GRIEVANCE,
            resource_id=rec.grievance_id,
            correlation_id=correlation_id,
            metadata=AiRecommendationReviewedMetadata(
                from_status=RecommendationStatus(prev_status),
                decision=RecommendationStatus(target),
                has_comment=bool(payload.review_comment),
                outcome_reason=reason_map[target],  # type: ignore[arg-type]
            ),
        )
        if acting_user.role == UserRole.OFFICER.value:
            emit_notification(
                db,
                recipient_user_id=None,
                recipient_role=UserRole.ADMIN.value,
                grievance_id=rec.grievance_id,
                notification_type="RECOMMENDATION_REVIEWED",
                title=f"Officer Marked AI Rec {target}: {rec.grievance_id[:8]}",
                message=(
                    f"{acting_user.full_name} reviewed AI recommendation as {target}."
                    + (f" Comment: {payload.review_comment[:300]}" if payload.review_comment else "")
                ),
                metadata={
                    "recommendation_id": rec.recommendation_id,
                    "decision": target,
                    "officer_user_id": acting_user.user_id,
                    "officer_name": acting_user.full_name,
                    "requires_action": target in {"NEEDS_REVISION", "REJECTED"},
                },
            )
        db.commit()
        db.refresh(rec)

    return _to_response(rec)

/** Strictly typed frontend contracts aligned with Phase 3 & Phase 4.6 FastAPI DTOs. */

export type SlaRiskLevel = 'BREACHED' | 'HIGH_BREACH_RISK' | 'AT_RISK' | 'NORMAL'

export type AdminAdjudicateAction = 'REOPEN' | 'CLOSE' | 'REJECT'

export interface SlaAlertItem {
  grievance_id: string
  title: string
  category_id: string
  department_id: string
  status: string
  priority: string
  broad_location_taluka: string
  policy_sensitive: boolean
  policy_identity_hiding: boolean
  created_at: string
  sla_due_at: string
  elapsed_hours: number
  remaining_hours: number
  utilization_ratio: number
  risk_level: SlaRiskLevel
  recommended_action: string
  has_active_escalation: boolean
}

export interface SlaAlertListResponse {
  items: SlaAlertItem[]
  total: number
  skipped_invalid_records: number
  risk_counts: Record<string, number>
}

export interface SlaEscalationResponse {
  escalation_id: string
  grievance_id: string
  department_id: string
  action_type: 'SLA_ESCALATION'
  status: 'ACTIVE' | 'RESOLVED'
  risk_level: SlaRiskLevel
  mock_webhook_id: string
  is_mock_dispatch: boolean
  dispatch_outcome: 'MOCK_DISPATCHED'
  triggered_by_user_id: string
  grievance_status_unchanged: boolean
  created_at: string
}

export interface OperationalGrievanceListItem {
  grievance_id: string
  category_id: string
  department_id: string
  policy_category: string
  policy_subcategory: string
  policy_department_name: string
  policy_sla_days: number
  policy_sensitive: boolean
  policy_identity_hiding: boolean
  policy_requires_human_review: boolean
  status: string
  priority: string
  sla_due_at: string
  created_at: string
  updated_at: string
  reopened_count: number
}

export interface OperationalGrievanceListResponse {
  items: OperationalGrievanceListItem[]
  total: number
  limit: number
  offset: number
}

export interface InternalHistoryEntry {
  history_id: string
  from_status: string | null
  to_status: string
  actor_type: string
  actor_user_id: string | null
  citizen_summary: string
  internal_note: string | null
  outcome_summary: string | null
  outcome_actor: string | null
  outcome_at: string | null
  created_at: string
}

export interface OperationalGrievanceDetail {
  grievance_id: string
  category_id: string
  department_id: string
  policy_category: string
  policy_subcategory: string
  policy_department_name: string
  status: string
  priority: string
  resolution_summary: string | null
  resolution_actor: string | null
  /** Backend `OfficerGrievanceDetailResponse` / `AdminGrievanceDetailResponse` field. */
  status_history?: InternalHistoryEntry[] | null
  /** Normalized canonical frontend history array. */
  history: InternalHistoryEntry[]
}

export interface AdminAdjudicatePayload {
  action: AdminAdjudicateAction
  citizen_summary: string
  internal_note?: string | null
  rejection_reason?: string | null
}

export type OfficerTransitionTargetStatus = 'IN_PROGRESS' | 'RESOLVED'

export interface OfficerTransitionPayload {
  target_status: OfficerTransitionTargetStatus
  resolution_summary?: string | null
  citizen_summary?: string | null
  internal_note?: string | null
}

export interface AdminAssignPayload {
  officer_user_id: string
  department_id?: string | null
  assignment_reason: string
  citizen_summary?: string | null
}

/** Phase 4.9 Grounded Resolution Recommendation contracts. */
export type RecommendationStatus =
  | 'DRAFT'
  | 'PENDING_REVIEW'
  | 'APPROVED'
  | 'REJECTED'
  | 'NEEDS_REVISION'

export type RecommendationDecision = 'APPROVED' | 'REJECTED' | 'NEEDS_REVISION'

export type RetrievalMode = 'KEYWORD_ONLY_PGVECTOR_UNAVAILABLE' | 'HYBRID_PGVECTOR'

export type RetrievalSource =
  | 'KEYWORD_FTS'
  | 'KEYWORD_LEXICAL'
  | 'VECTOR_PGVECTOR'
  | 'HYBRID_RRF'

export interface RetrievedChunkEvidence {
  chunk_id: string
  document_id: string
  source_key: string
  title: string
  version: number
  status: string
  department_id: string | null
  category_id: string | null
  source_origin: string
  is_synthetic: boolean
  access_scope: string
  excerpt: string
  score: number
  retrieval_source: RetrievalSource
}

export interface EvidenceGapSummary {
  missing_information: string[]
  missing_documents: string[]
  unverified_claims: string[]
  contradictory_notes: string[]
  officer_questions: string[]
}

export interface AlternativeActionOption {
  action: string
  when_appropriate: string
  trade_off: string
}

export interface ResolutionRecommendation {
  recommendation_id: string
  grievance_id: string
  requested_by_user_id: string
  status: RecommendationStatus
  advisory_only: boolean
  retrieval_mode: RetrievalMode
  insufficient_evidence: boolean
  conflicting_evidence: boolean
  invalid_citations_rejected: number
  confidence: number
  recommended_next_action: string
  explanation: string
  uncertainty_note: string
  ai_provider: string | null
  ai_model_name: string | null
  prompt_id: string | null
  prompt_version: string | null
  sop_references: string[]
  retrieved_evidence: RetrievedChunkEvidence[]
  cited_chunk_ids: string[]
  supporting_evidence: string[]
  evidence_gaps: EvidenceGapSummary
  facts: string[]
  claims: string[]
  assumptions: string[]
  risks_and_limitations: string[]
  alternative_actions: AlternativeActionOption[]
  reviewed_by_user_id: string | null
  review_comment: string | null
  reviewed_at: string | null
  created_at: string
  updated_at: string
}

export interface ResolutionRecommendationListResponse {
  items: ResolutionRecommendation[]
  total: number
}

export interface GenerateRecommendationPayload {
  top_k?: number
  min_relevance_score?: number
  include_superseded?: boolean
  submit_for_review?: boolean
}

export interface SubmitRecommendationReviewPayload {
  note?: string | null
}

export interface ReviewRecommendationPayload {
  decision: RecommendationDecision
  review_comment?: string | null
}

/** Phase 4.11 Citizen Communication Intelligence contracts. */
export type CommunicationType =
  | 'STATUS_UPDATE'
  | 'CLARIFICATION_REQUEST'
  | 'RESOLUTION_NOTICE'
  | 'ESCALATION_NOTICE'

export type CommunicationLanguage = 'en' | 'hi' | 'mr'

export type CommunicationStatus =
  | 'DRAFT'
  | 'PENDING_REVIEW'
  | 'APPROVED'
  | 'REJECTED'
  | 'NEEDS_REVISION'
  | 'QUEUED'
  | 'SENT'
  | 'FAILED'

export type CommunicationDeliveryStatus =
  | 'NOT_SENT'
  | 'QUEUED'
  | 'MOCK_DELIVERED'
  | 'DELIVERED'
  | 'FAILED'

export type CommunicationDecision = 'APPROVED' | 'REJECTED' | 'NEEDS_REVISION'

export interface OfficerCommunication {
  communication_id: string
  grievance_id: string
  communication_type: CommunicationType
  language: CommunicationLanguage
  draft_content: string
  final_content: string | null
  verified_facts: string[]
  source_context: Record<string, unknown>
  ai_provider: string | null
  ai_model_name: string | null
  prompt_id: string | null
  prompt_version: string | null
  fallback_used: boolean
  status: CommunicationStatus
  delivery_status: CommunicationDeliveryStatus
  delivery_provider: string | null
  delivery_reference_id: string | null
  delivery_error_sanitized: string | null
  created_by_user_id: string
  reviewed_by_user_id: string | null
  review_comment: string | null
  approved_at: string | null
  queued_at: string | null
  delivered_at: string | null
  created_at: string
  updated_at: string
}

export interface OfficerCommunicationListResponse {
  items: OfficerCommunication[]
  total: number
}

export interface GenerateCommunicationPayload {
  communication_type?: CommunicationType
  language?: CommunicationLanguage
  submit_for_review?: boolean
}

export interface EditCommunicationDraftPayload {
  draft_content: string
  language?: CommunicationLanguage | null
}

export interface SubmitCommunicationReviewPayload {
  note?: string | null
}

export interface ReviewCommunicationPayload {
  decision: CommunicationDecision
  review_comment?: string | null
}

export interface CitizenCommunicationPublic {
  communication_id: string
  grievance_id: string
  communication_type: CommunicationType
  language: CommunicationLanguage
  message_content: string
  status: CommunicationStatus
  delivery_status: CommunicationDeliveryStatus
  approved_at: string
  delivered_at: string | null
  created_at: string
}

export interface CitizenCommunicationListResponse {
  grievance_id: string
  grievance_status: string
  items: CitizenCommunicationPublic[]
  total: number
}

export interface CitizenGrievanceSummary {
  grievance_id: string
  title: string
  status: string
  policy_department_name: string
  policy_category: string
  created_at: string
  linked_tasks?: {
    subtask_id: string
    category_id?: string | null
    department_id: string
    department_name: string
    title: string
    status: string
    due_at?: string | null
  }[]
}

export type WorkflowStatus =
  | 'RUNNING'
  | 'WAITING_FOR_REVIEW'
  | 'COMPLETED'
  | 'COMPLETED_WITH_WARNINGS'
  | 'FAILED'
  | 'CANCELLED'

export type WorkflowResumeAction = 'APPROVED' | 'REJECTED' | 'PROCEED_WITH_WARNINGS'

export interface WorkflowRun {
  workflow_run_id: string
  grievance_id: string
  initiated_by_user_id: string
  department_id: string | null
  is_sensitive: boolean
  workflow_status: WorkflowStatus
  current_stage: string
  pending_human_approval: string | null
  completed_stages: string[]
  warnings: string[]
  failed_stage: string | null
  retry_count: number
  error_code: string | null
  safe_error_message: string | null
  recommendation_id: string | null
  communication_id: string | null
  state_snapshot: Record<string, unknown>
  created_at: string
  updated_at: string
  completed_at: string | null
  cancelled_at: string | null
  grievance_resolved_by_workflow: boolean
}

export interface WorkflowStageEvent {
  event_id: string
  workflow_run_id: string
  stage_name: string
  stage_status: string
  actor_user_id: string | null
  attempt_number: number
  summary: string
  error_code: string | null
  metadata: Record<string, unknown>
  correlation_id: string | null
  started_at: string
  ended_at: string | null
}

export interface WorkflowHistoryResponse {
  workflow_run_id: string
  grievance_id: string
  workflow_status: WorkflowStatus
  events: WorkflowStageEvent[]
}

export type AutomationTaskStatus = 'OPEN' | 'IN_PROGRESS' | 'COMPLETED' | 'CANCELLED'
export type ActionProposalStatus = 'PROPOSED' | 'APPROVED' | 'REJECTED' | 'EXECUTED' | 'FAILED'

export interface AutomationTask {
  task_id: string
  grievance_id: string
  department_id: string | null
  assigned_officer_user_id: string | null
  is_sensitive: boolean
  task_type: string
  rule_id: string
  rule_version: string
  explanation: string
  priority: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL'
  status: AutomationTaskStatus
  due_at: string | null
  idempotency_key: string
  created_by_user_id: string
  created_at: string
  updated_at: string
  completed_at: string | null
}

export interface AutomationProposal {
  proposal_id: string
  grievance_id: string
  department_id: string | null
  is_sensitive: boolean
  action_type: string
  rule_id: string
  rule_version: string
  reason: string
  context: Record<string, unknown>
  requires_approval: boolean
  status: ActionProposalStatus
  idempotency_key: string
  proposed_by_user_id: string
  reviewed_by_user_id: string | null
  review_comment: string | null
  reviewed_at: string | null
  executed_by_user_id: string | null
  executed_at: string | null
  execution_outcome: string | null
  created_at: string
  updated_at: string
}

export interface RuleEvaluationResponse {
  grievance_id: string
  matched_rules: Array<{
    rule_id: string
    rule_version: string
    preconditions_summary: string
    priority: string
    action_type: string
    task_type: string
    requires_approval: boolean
    reason: string
    idempotency_key: string
  }>
  tasks_created: number
  proposals_created: number
  tasks: AutomationTask[]
  proposals: AutomationProposal[]
}

export interface AutomationHistoryResponse {
  grievance_id: string
  events: Array<{
    event_id: string
    grievance_id: string
    event_type: string
    rule_id: string | null
    rule_version: string | null
    proposal_id: string | null
    task_id: string | null
    actor_user_id: string
    summary: string
    created_at: string
  }>
}

/** Phase 4.14 AI Evaluation & Observability contracts. */
export type EvalMetricKind = 'RECOMMENDATION' | 'RAG' | 'WORKFLOW'
export type EvalMetricStatus = 'PASS' | 'WARN' | 'FAIL' | 'NOT_EVALUATED'
export type EvalMode = 'mock' | 'gemini'

export interface StartEvaluationPayload {
  mode?: EvalMode
  max_cases?: number
  baseline_run_id?: string | null
  idempotency_key?: string | null
}

export interface EvalMetricItem {
  name: string
  kind: EvalMetricKind
  value: number | null
  status: EvalMetricStatus
  definition: string
}

export interface EvalCaseResult {
  case_id: string
  scenario_type: string
  language: string
  department_id: string
  is_sensitive: boolean
  status: EvalMetricStatus
  schema_valid: boolean
  citation_valid: boolean
  insufficient_evidence_match: boolean
  expired_docs_excluded: boolean
  unauthorized_docs_excluded: boolean
  fallback_used: boolean
  latency_ms: number
  failure_reasons: string[]
}

export interface WorkflowQualitySummary {
  status: EvalMetricStatus
  total_runs: number
  completed_runs: number
  warning_runs: number
  failed_runs: number
  stage_success_rate: number | null
  human_gate_preservation_rate: number | null
  failure_categories: Record<string, number>
}

export interface EvaluationComparisonResult {
  baseline_run_id: string | null
  compatible: boolean
  compatibility_status: 'COMPATIBLE' | 'NOT_AVAILABLE' | 'INCOMPATIBLE'
  reason: string
  regression_detected: boolean
  regressed_metrics: string[]
  metric_deltas: Record<string, number>
}

export interface EvaluationRunReport {
  run_id: string
  dataset_version: string
  metric_schema_version: string
  provider: string
  model_name: string
  mode: EvalMode
  created_by_user_id: string
  created_at: string
  total_cases: number
  passed_count: number
  failed_count: number
  warning_count: number
  not_evaluated_count: number
  recommendation_metrics: EvalMetricItem[]
  rag_metrics: EvalMetricItem[]
  workflow_metrics: WorkflowQualitySummary
  case_results: EvalCaseResult[]
  comparison: EvaluationComparisonResult
  limitations: string[]
  langfuse_enabled: boolean
  idempotency_key: string | null
}

export interface EvaluationRunSummary {
  run_id: string
  dataset_version: string
  provider: string
  model_name: string
  mode: EvalMode
  created_at: string
  total_cases: number
  passed_count: number
  failed_count: number
  warning_count: number
  regression_detected: boolean
}

export interface ObservabilityStageEvent {
  trace_id: string
  stage_name: string
  provider: string
  model_name: string
  latency_ms: number
  total_tokens: number
  status: string
  error_category: string | null
  retry_count: number
  fallback_used: boolean
  recorded_at: string
}

export interface ObservabilitySummaryResponse {
  langfuse_enabled: boolean
  langfuse_configured: boolean
  total_workflow_runs: number
  total_eval_runs: number
  recent_stage_events: ObservabilityStageEvent[]
  workflow_quality: WorkflowQualitySummary
  privacy_guarantees: string[]
}

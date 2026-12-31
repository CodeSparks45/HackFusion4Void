import { fetchWithAuthRefresh } from './authSession.ts'
import { ApiClientError } from './intakeClient.ts'
import type {
  AdminAdjudicatePayload,
  AdminAssignPayload,
  AutomationHistoryResponse,
  AutomationProposal,
  AutomationTask,
  EditCommunicationDraftPayload,
  GenerateCommunicationPayload,
  GenerateRecommendationPayload,
  InternalHistoryEntry,
  OfficerCommunication,
  OfficerCommunicationListResponse,
  OfficerTransitionPayload,
  OperationalGrievanceDetail,
  OperationalGrievanceListResponse,
  ResolutionRecommendation,
  ResolutionRecommendationListResponse,
  ReviewCommunicationPayload,
  ReviewRecommendationPayload,
  RuleEvaluationResponse,
  SlaAlertListResponse,
  SlaEscalationResponse,
  SubmitCommunicationReviewPayload,
  SubmitRecommendationReviewPayload,
  WorkflowHistoryResponse,
  WorkflowResumeAction,
  WorkflowRun,
} from '../types/operations.ts'

async function parseErrorDetail(resp: Response): Promise<string> {
  try {
    const data = (await resp.json()) as { detail?: unknown }
    if (typeof data?.detail === 'string' && data.detail.trim()) {
      return data.detail
    }
    if (Array.isArray(data?.detail)) {
      return data.detail
        .map((item) => {
          if (item && typeof item === 'object' && 'msg' in item) {
            return String((item as { msg: unknown }).msg)
          }
          return JSON.stringify(item)
        })
        .join('; ')
    }
  } catch {
    // Ignore non-JSON error bodies safely
  }
  return `Request failed with status ${resp.status}.`
}

async function opsRequest<T>(
  url: string,
  options: { method?: string; token: string; body?: unknown },
): Promise<T> {
  const headers: Record<string, string> = {}
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json'
  }
  const resp = await fetchWithAuthRefresh(
    url,
    {
      method: options.method ?? 'GET',
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    },
    options.token,
  )
  if (!resp.ok) {
    throw new ApiClientError(await parseErrorDetail(resp), resp.status)
  }
  return (await resp.json()) as T
}

export async function fetchSlaAlerts(token: string): Promise<SlaAlertListResponse> {
  return opsRequest<SlaAlertListResponse>('/api/v1/sla/alerts', { token })
}

export async function dispatchMockEscalation(
  token: string,
  grievanceId: string,
): Promise<SlaEscalationResponse> {
  return opsRequest<SlaEscalationResponse>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/escalate`,
    { method: 'POST', token },
  )
}

export async function fetchDisputedGrievances(
  token: string,
  role: 'OFFICER' | 'ADMIN',
): Promise<OperationalGrievanceListResponse> {
  const base =
    role === 'ADMIN'
      ? '/api/v1/admin/grievances?status=DISPUTED'
      : '/api/v1/officer/grievances?status=DISPUTED'
  return opsRequest<OperationalGrievanceListResponse>(base, { token })
}

export async function fetchOperationalGrievances(
  token: string,
  role: 'OFFICER' | 'ADMIN',
  statusFilter?: string,
): Promise<OperationalGrievanceListResponse> {
  const prefix = role === 'ADMIN' ? '/api/v1/admin/grievances' : '/api/v1/officer/grievances'
  const params = new URLSearchParams({ limit: '50' })
  if (statusFilter && statusFilter !== 'ALL') {
    params.set('status', statusFilter)
  }
  return opsRequest<OperationalGrievanceListResponse>(`${prefix}?${params.toString()}`, { token })
}

type RawOperationalGrievanceDetail = Omit<OperationalGrievanceDetail, 'history'> & {
  history?: InternalHistoryEntry[] | null
  status_history?: InternalHistoryEntry[] | null
}

function normalizeOperationalGrievanceDetail(
  raw: RawOperationalGrievanceDetail,
): OperationalGrievanceDetail {
  const normalizedHistory = Array.isArray(raw.status_history)
    ? raw.status_history
    : Array.isArray(raw.history)
      ? raw.history
      : []
  return {
    ...raw,
    history: normalizedHistory,
  }
}

export async function transitionOfficerGrievance(
  token: string,
  grievanceId: string,
  payload: OfficerTransitionPayload,
): Promise<OperationalGrievanceDetail> {
  const raw = await opsRequest<RawOperationalGrievanceDetail>(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/transition`,
    { method: 'POST', token, body: payload },
  )
  return normalizeOperationalGrievanceDetail(raw)
}

export async function adminAssignGrievance(
  token: string,
  grievanceId: string,
  payload: AdminAssignPayload,
): Promise<OperationalGrievanceDetail> {
  const raw = await opsRequest<RawOperationalGrievanceDetail>(
    `/api/v1/admin/grievances/${encodeURIComponent(grievanceId)}/assign`,
    { method: 'POST', token, body: payload },
  )
  return normalizeOperationalGrievanceDetail(raw)
}

export async function fetchOperationalGrievanceDetail(
  token: string,
  role: 'OFFICER' | 'ADMIN',
  grievanceId: string,
): Promise<OperationalGrievanceDetail> {
  const base =
    role === 'ADMIN'
      ? `/api/v1/admin/grievances/${encodeURIComponent(grievanceId)}`
      : `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}`
  const raw = await opsRequest<RawOperationalGrievanceDetail>(base, { token })
  return normalizeOperationalGrievanceDetail(raw)
}

export async function adjudicateDisputedGrievance(
  token: string,
  grievanceId: string,
  payload: AdminAdjudicatePayload,
): Promise<OperationalGrievanceDetail> {
  const raw = await opsRequest<RawOperationalGrievanceDetail>(
    `/api/v1/admin/grievances/${encodeURIComponent(grievanceId)}/adjudicate`,
    { method: 'POST', token, body: payload },
  )
  return normalizeOperationalGrievanceDetail(raw)
}

export async function fetchGrievanceRecommendations(
  token: string,
  grievanceId: string,
): Promise<ResolutionRecommendationListResponse> {
  return opsRequest<ResolutionRecommendationListResponse>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/recommendations`,
    { token },
  )
}

export async function fetchRecommendationDetail(
  token: string,
  recommendationId: string,
): Promise<ResolutionRecommendation> {
  return opsRequest<ResolutionRecommendation>(
    `/api/v1/recommendations/${encodeURIComponent(recommendationId)}`,
    { token },
  )
}

export async function generateGrievanceRecommendation(
  token: string,
  grievanceId: string,
  payload: GenerateRecommendationPayload = {},
): Promise<ResolutionRecommendation> {
  return opsRequest<ResolutionRecommendation>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/recommendations`,
    { method: 'POST', token, body: payload },
  )
}

export async function submitRecommendationForReview(
  token: string,
  recommendationId: string,
  payload: SubmitRecommendationReviewPayload = {},
): Promise<ResolutionRecommendation> {
  return opsRequest<ResolutionRecommendation>(
    `/api/v1/recommendations/${encodeURIComponent(recommendationId)}/submit`,
    { method: 'POST', token, body: payload },
  )
}

export async function reviewGrievanceRecommendation(
  token: string,
  recommendationId: string,
  payload: ReviewRecommendationPayload,
): Promise<ResolutionRecommendation> {
  return opsRequest<ResolutionRecommendation>(
    `/api/v1/recommendations/${encodeURIComponent(recommendationId)}/review`,
    { method: 'POST', token, body: payload },
  )
}

export async function fetchGrievanceCommunications(
  token: string,
  grievanceId: string,
): Promise<OfficerCommunicationListResponse> {
  return opsRequest<OfficerCommunicationListResponse>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/communications`,
    { token },
  )
}

export async function generateGrievanceCommunication(
  token: string,
  grievanceId: string,
  payload: GenerateCommunicationPayload = {},
): Promise<OfficerCommunication> {
  return opsRequest<OfficerCommunication>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/communications`,
    { method: 'POST', token, body: payload },
  )
}

export async function editCommunicationDraft(
  token: string,
  communicationId: string,
  payload: EditCommunicationDraftPayload,
): Promise<OfficerCommunication> {
  return opsRequest<OfficerCommunication>(
    `/api/v1/communications/${encodeURIComponent(communicationId)}`,
    { method: 'PATCH', token, body: payload },
  )
}

export async function submitCommunicationForReview(
  token: string,
  communicationId: string,
  payload: SubmitCommunicationReviewPayload = {},
): Promise<OfficerCommunication> {
  return opsRequest<OfficerCommunication>(
    `/api/v1/communications/${encodeURIComponent(communicationId)}/submit`,
    { method: 'POST', token, body: payload },
  )
}

export async function reviewCommunication(
  token: string,
  communicationId: string,
  payload: ReviewCommunicationPayload,
): Promise<OfficerCommunication> {
  return opsRequest<OfficerCommunication>(
    `/api/v1/communications/${encodeURIComponent(communicationId)}/review`,
    { method: 'POST', token, body: payload },
  )
}

export async function sendApprovedCommunication(
  token: string,
  communicationId: string,
): Promise<OfficerCommunication> {
  return opsRequest<OfficerCommunication>(
    `/api/v1/communications/${encodeURIComponent(communicationId)}/send`,
    { method: 'POST', token },
  )
}

export async function fetchGrievanceWorkflows(
  token: string,
  grievanceId: string,
): Promise<WorkflowRun[]> {
  return opsRequest<WorkflowRun[]>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/workflows`,
    { token },
  )
}

export async function startGrievanceWorkflow(
  token: string,
  grievanceId: string,
  language: 'en' | 'hi' | 'mr' = 'en',
): Promise<WorkflowRun> {
  return opsRequest<WorkflowRun>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/workflow`,
    { method: 'POST', token, body: { language } },
  )
}

export async function fetchWorkflowStatus(
  token: string,
  workflowRunId: string,
): Promise<WorkflowRun> {
  return opsRequest<WorkflowRun>(
    `/api/v1/workflows/${encodeURIComponent(workflowRunId)}`,
    { token },
  )
}

export async function fetchWorkflowHistory(
  token: string,
  workflowRunId: string,
): Promise<WorkflowHistoryResponse> {
  return opsRequest<WorkflowHistoryResponse>(
    `/api/v1/workflows/${encodeURIComponent(workflowRunId)}/history`,
    { token },
  )
}

export async function resumeWorkflowRun(
  token: string,
  workflowRunId: string,
  action: WorkflowResumeAction,
  notes?: string,
): Promise<WorkflowRun> {
  return opsRequest<WorkflowRun>(
    `/api/v1/workflows/${encodeURIComponent(workflowRunId)}/resume`,
    { method: 'POST', token, body: { action, notes: notes || null } },
  )
}

export async function cancelWorkflowRun(
  token: string,
  workflowRunId: string,
  reason?: string,
): Promise<WorkflowRun> {
  return opsRequest<WorkflowRun>(
    `/api/v1/workflows/${encodeURIComponent(workflowRunId)}/cancel`,
    { method: 'POST', token, body: { reason: reason || null } },
  )
}

export async function evaluateGrievanceAutomation(
  token: string,
  grievanceId: string,
): Promise<RuleEvaluationResponse> {
  return opsRequest<RuleEvaluationResponse>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/automation/evaluate`,
    { method: 'POST', token, body: { create_tasks: true, create_proposals: true } },
  )
}

export async function fetchAutomationTasks(
  token: string,
  grievanceId: string,
): Promise<AutomationTask[]> {
  return opsRequest<AutomationTask[]>(
    `/api/v1/automation/tasks?grievance_id=${encodeURIComponent(grievanceId)}`,
    { token },
  )
}

export async function fetchActionProposals(
  token: string,
  grievanceId: string,
): Promise<AutomationProposal[]> {
  return opsRequest<AutomationProposal[]>(
    `/api/v1/automation/proposals?grievance_id=${encodeURIComponent(grievanceId)}`,
    { token },
  )
}

export async function reviewActionProposal(
  token: string,
  proposalId: string,
  decision: 'APPROVED' | 'REJECTED',
  reviewComment?: string,
): Promise<AutomationProposal> {
  return opsRequest<AutomationProposal>(
    `/api/v1/automation/proposals/${encodeURIComponent(proposalId)}/review`,
    {
      method: 'POST',
      token,
      body: { decision, review_comment: reviewComment || null },
    },
  )
}

export async function executeApprovedProposal(
  token: string,
  proposalId: string,
): Promise<AutomationProposal> {
  return opsRequest<AutomationProposal>(
    `/api/v1/automation/proposals/${encodeURIComponent(proposalId)}/execute`,
    { method: 'POST', token },
  )
}

export async function fetchAutomationHistory(
  token: string,
  grievanceId: string,
): Promise<AutomationHistoryResponse> {
  return opsRequest<AutomationHistoryResponse>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/automation/history`,
    { token },
  )
}

export async function startEvaluationRun(
  token: string,
  payload: import('../types/operations').StartEvaluationPayload,
): Promise<import('../types/operations').EvaluationRunReport> {
  return opsRequest<import('../types/operations').EvaluationRunReport>(
    '/api/v1/evaluations/runs',
    { method: 'POST', token, body: payload },
  )
}

export async function fetchEvaluationRuns(
  token: string,
): Promise<import('../types/operations').EvaluationRunSummary[]> {
  return opsRequest<import('../types/operations').EvaluationRunSummary[]>(
    '/api/v1/evaluations/runs',
    { token },
  )
}

export async function fetchEvaluationReport(
  token: string,
  runId: string,
): Promise<import('../types/operations').EvaluationRunReport> {
  return opsRequest<import('../types/operations').EvaluationRunReport>(
    `/api/v1/evaluations/runs/${encodeURIComponent(runId)}`,
    { token },
  )
}

export async function fetchObservabilitySummary(
  token: string,
): Promise<import('../types/operations').ObservabilitySummaryResponse> {
  return opsRequest<import('../types/operations').ObservabilitySummaryResponse>(
    '/api/v1/observability/summary',
    { token },
  )
}

export interface OfficerDashboardMetrics {
  officer_user_id: string
  officer_email: string
  department_id: string | null
  assigned_total: number
  open_count: number
  in_progress_count: number
  overdue_count: number
  due_within_24h_count: number
  due_1_to_3_days_count: number
  later_count: number
  resolved_count: number
  disputed_count: number
  priority_distribution: Record<string, number>
  capacity_status: string
}

export interface OfficerAcknowledgmentRecord {
  grievance_id: string
  officer_user_id: string
  note: string | null
  acknowledged_at: string
}

export interface OfficerCaseNoteRecord {
  note_id: string
  grievance_id: string
  officer_user_id: string
  note_type: 'INTERNAL_NOTE' | 'CLARIFICATION_REQUEST' | 'DISPUTE_FINDING'
  content: string
  created_at: string
  author_role?: string | null
  author_name?: string | null
  author_email?: string | null
}

export interface GrievanceEvidenceRecord {
  evidence_id: string
  grievance_id: string
  uploaded_by_user_id: string
  original_filename: string
  content_type: string
  size_bytes: number
  sha256: string
  description: string | null
  created_at: string
}

export interface OfficerHandoverReport {
  officer_user_id: string
  officer_email: string
  department_id: string | null
  generated_at: string
  pending_count: number
  overdue_count: number
  items: Array<{
    grievance_id: string
    title: string
    department_id: string
    category: string
    priority: string
    status: string
    sla_due_at: string
    is_overdue: boolean
    acknowledged: boolean
    latest_note_excerpt: string | null
  }>
}

export interface OfficerAiSummary {
  grievance_id: string
  ai_generated: boolean
  available: boolean
  provider: string | null
  model_name: string | null
  concise_summary: string
  main_issue: string
  important_facts: string[]
  requested_action: string
  missing_information: string[]
  error_note: string | null
}

export async function fetchOfficerDashboard(token: string): Promise<OfficerDashboardMetrics> {
  return opsRequest<OfficerDashboardMetrics>('/api/v1/officer/dashboard', { token })
}

export async function fetchOfficerHandover(token: string): Promise<OfficerHandoverReport> {
  return opsRequest<OfficerHandoverReport>('/api/v1/officer/handover', { token })
}

export async function fetchOfficerPins(token: string): Promise<{ grievance_ids: string[] }> {
  return opsRequest<{ grievance_ids: string[] }>('/api/v1/officer/pins', { token })
}

export async function pinOfficerGrievance(
  token: string,
  grievanceId: string,
): Promise<{ grievance_ids: string[] }> {
  return opsRequest<{ grievance_ids: string[] }>(
    `/api/v1/officer/pins/${encodeURIComponent(grievanceId)}`,
    { method: 'POST', token },
  )
}

export async function unpinOfficerGrievance(
  token: string,
  grievanceId: string,
): Promise<{ grievance_ids: string[] }> {
  return opsRequest<{ grievance_ids: string[] }>(
    `/api/v1/officer/pins/${encodeURIComponent(grievanceId)}`,
    { method: 'DELETE', token },
  )
}

export async function fetchGrievanceAck(
  token: string,
  grievanceId: string,
): Promise<OfficerAcknowledgmentRecord | null> {
  return opsRequest<OfficerAcknowledgmentRecord | null>(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/acknowledge`,
    { token },
  )
}

export async function acknowledgeGrievance(
  token: string,
  grievanceId: string,
  note?: string,
): Promise<OfficerAcknowledgmentRecord> {
  return opsRequest<OfficerAcknowledgmentRecord>(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/acknowledge`,
    { method: 'POST', token, body: note ? { note } : {} },
  )
}

export async function fetchOfficerCaseNotes(
  token: string,
  grievanceId: string,
): Promise<{ items: OfficerCaseNoteRecord[]; total: number }> {
  return opsRequest<{ items: OfficerCaseNoteRecord[]; total: number }>(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/notes`,
    { token },
  )
}

export async function createOfficerCaseNote(
  token: string,
  grievanceId: string,
  noteType: OfficerCaseNoteRecord['note_type'],
  content: string,
): Promise<OfficerCaseNoteRecord> {
  return opsRequest<OfficerCaseNoteRecord>(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/notes`,
    { method: 'POST', token, body: { note_type: noteType, content } },
  )
}

export async function requestOfficerSeniorReview(
  token: string,
  grievanceId: string,
  reason: string,
): Promise<OfficerCaseNoteRecord> {
  return opsRequest<OfficerCaseNoteRecord>(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/request-senior-review`,
    { method: 'POST', token, body: { reason } },
  )
}

export async function fetchGrievanceEvidence(
  token: string,
  grievanceId: string,
): Promise<{ items: GrievanceEvidenceRecord[]; total: number }> {
  return opsRequest<{ items: GrievanceEvidenceRecord[]; total: number }>(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/evidence`,
    { token },
  )
}

export async function uploadGrievanceEvidence(
  token: string,
  grievanceId: string,
  file: File,
  description?: string,
): Promise<GrievanceEvidenceRecord> {
  const form = new FormData()
  form.append('file', file)
  if (description?.trim()) {
    form.append('description', description.trim())
  }
  const resp = await fetchWithAuthRefresh(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/evidence`,
    { method: 'POST', body: form },
    token,
  )
  if (!resp.ok) {
    throw new ApiClientError(await parseErrorDetail(resp), resp.status)
  }
  return (await resp.json()) as GrievanceEvidenceRecord
}

export function evidenceDownloadUrl(grievanceId: string, evidenceId: string): string {
  return `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/evidence/${encodeURIComponent(evidenceId)}/download`
}

export async function generateOfficerAiSummary(
  token: string,
  grievanceId: string,
): Promise<OfficerAiSummary> {
  return opsRequest<OfficerAiSummary>(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/ai-summary`,
    { method: 'POST', token },
  )
}

export async function queryOfficerKnowledgeRag(
  token: string,
  query: string,
  departmentId?: string,
): Promise<{
  retrieval_mode: string
  insufficient_evidence: boolean
  answer: string
  recommended_officer_action: string
  cited_chunk_ids: string[]
  retrieved_evidence: Array<{ chunk_id: string; title: string; excerpt: string; score: number }>
  historical_cases: Array<{ grievance_id: string; status: string; complaint_excerpt: string }>
}> {
  return opsRequest('/api/v1/knowledge/rag-query', {
    method: 'POST',
    token,
    body: {
      query,
      department_id: departmentId,
      top_k: 4,
      include_historical_cases: true,
      historical_top_k: 3,
    },
  })
}

// ---- Extension 4: field verification of repairs ----

export type RepairCheckOutcome = 'MATCH' | 'SUSPICIOUS' | 'UNCERTAIN'

export interface RepairVerificationCheck {
  check: string
  label: string
  outcome: RepairCheckOutcome
  detail: string
  blocking: boolean
}

export interface RepairVerification {
  verification_id: string
  grievance_id: string
  before_evidence_id: string | null
  after_evidence_id: string
  status: 'CONSISTENT' | 'NEEDS_MORE_EVIDENCE' | 'NEEDS_REVIEW'
  summary: string
  change_summary: string | null
  checks: RepairVerificationCheck[]
  ai_model: string | null
  review_decision: 'ACCEPTED' | 'MORE_EVIDENCE_REQUESTED' | null
  review_note: string | null
  reviewed_at: string | null
  created_at: string
  holds_resolution: boolean
  hold_reason: string | null
  disclaimer: string
}

export async function uploadRepairPhoto(
  token: string,
  grievanceId: string,
  file: File,
  stage: 'BEFORE' | 'AFTER',
): Promise<GrievanceEvidenceRecord> {
  const form = new FormData()
  form.append('file', file)
  form.append('evidence_stage', stage)
  const resp = await fetchWithAuthRefresh(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/evidence`,
    { method: 'POST', body: form },
    token,
  )
  if (!resp.ok) {
    throw new ApiClientError(await parseErrorDetail(resp), resp.status)
  }
  return (await resp.json()) as GrievanceEvidenceRecord
}

export async function runRepairVerification(
  token: string,
  grievanceId: string,
  body: { after_evidence_id?: string; before_evidence_id?: string } = {},
): Promise<RepairVerification> {
  return opsRequest<RepairVerification>(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/repair-verification`,
    { method: 'POST', token, body },
  )
}

export async function fetchLatestRepairVerification(
  token: string,
  grievanceId: string,
): Promise<RepairVerification | null> {
  const data = await opsRequest<RepairVerification | null>(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/repair-verification`,
    { token },
  )
  return data && Array.isArray(data.checks) ? data : null
}

export async function fetchRepairReviewQueue(
  token: string,
): Promise<{ items: RepairVerification[] }> {
  const data = await opsRequest<{ items?: RepairVerification[] }>('/api/v1/officer/repair-reviews', { token })
  return { items: Array.isArray(data.items) ? data.items : [] }
}

export async function reviewRepairVerification(
  token: string,
  verificationId: string,
  decision: 'ACCEPTED' | 'MORE_EVIDENCE_REQUESTED',
  note: string,
): Promise<RepairVerification> {
  return opsRequest<RepairVerification>(
    `/api/v1/officer/repair-verifications/${encodeURIComponent(verificationId)}/review`,
    { method: 'POST', token, body: { decision, note } },
  )
}

// ---- Extension 7: escalation timeline ----

export interface CaseTimelineEvent {
  at: string
  kind: 'CREATED' | 'STATUS_CHANGE' | 'ESCALATED' | 'HUMAN_INTERVENTION' | 'ASSIGNED' | 'NOTIFIED' | string
  title: string
  detail: string | null
}

export interface CaseTimeline {
  grievance_id: string
  status: string
  created_at: string
  age_hours: number
  original_due_at: string
  current_level: number
  current_level_label: string
  current_deadline_at: string
  is_overdue: boolean
  needs_human_intervention: boolean
  deadlines: string[]
  events: CaseTimelineEvent[]
}

export async function fetchCaseTimeline(token: string, grievanceId: string): Promise<CaseTimeline> {
  const data = await opsRequest<CaseTimeline>(
    `/api/v1/officer/grievances/${encodeURIComponent(grievanceId)}/escalation-timeline`,
    { token },
  )
  return { ...data, events: Array.isArray(data.events) ? data.events : [], deadlines: data.deadlines ?? [] }
}

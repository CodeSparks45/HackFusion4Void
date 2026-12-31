import { fetchWithAuthRefresh } from './authSession.ts'

const API_BASE = ''

export interface CandidateBreakdown {
  workload_score: number
  priority_score: number
  sla_score: number
  expertise_score: number
  jurisdiction_score: number
  designation_bonus: number
}

export interface EligibleCandidate {
  user_id: string
  full_name: string
  email: string
  active_count: number
  high_priority_count: number
  sla_risk_count: number
  is_designated_duty_officer: boolean
  can_handle_sensitive: boolean
  total_score: number
  breakdown: CandidateBreakdown
}

export interface IneligibleCandidate {
  user_id: string
  full_name: string
  email: string
  reasons: string[]
}

export interface PipelineTraceStep {
  stage: string
  status: string
  duration_ms: number
  detail: string
}

export interface AssignmentDecisionItem {
  decision_id: string
  grievance_id: string
  actor_type: string
  model_or_provider: string
  classification_confidence: number
  original_category_id: string
  recommended_category_id: string
  final_department_id: string
  secondary_department_id: string | null
  policy_decision: string
  selected_officer_user_id: string | null
  selected_score: number | null
  eligible_candidates: EligibleCandidate[]
  ineligible_candidates: IneligibleCandidate[]
  explanation: string
  execution_result: string
  failure_reason: string | null
  pipeline_trace: PipelineTraceStep[]
  created_at: string
}

export interface CrossDepartmentTaskItem {
  subtask_id: string
  grievance_id: string
  primary_department_id: string
  secondary_department_id: string
  secondary_category_id: string | null
  issue_summary: string
  status: string
  assigned_officer_user_id: string | null
  created_by_actor: string
  created_at: string
  updated_at: string
  // Extension 3 fields (present on current backends)
  title?: string | null
  readiness?: 'READY' | 'BLOCKED' | 'IN_PROGRESS' | 'COMPLETED'
  waiting_on_task_ids?: string[]
  due_at?: string | null
  is_overdue?: boolean
}

export interface AssignmentExceptionItem {
  exception_id: string
  grievance_id: string
  department_id: string
  reason_code: string
  reason_detail: string
  status: string
  retry_count: number
  created_at: string
  updated_at: string
}

export interface WardRadarResponse {
  hotspots: Array<{
    taluka: string
    locality: string
    total_count: number
    active_count: number
    high_critical_count: number
    departments: string[]
    is_hotspot: boolean
  }>
  department_bottlenecks: Array<{
    department_id: string
    department_name: string
    total_grievances: number
    unassigned_count: number
    sla_risk_count: number
    active_officer_count: number
  }>
  officer_workloads: Array<{
    user_id: string
    full_name: string
    department_id: string | null
    department_name: string
    is_available: boolean
    can_handle_sensitive: boolean
    is_designated_duty_officer: boolean
    active_count: number
    high_priority_count: number
    sla_risk_count: number
  }>
}

export interface RoutingConfigItem {
  auto_assignment_enabled: boolean
  weight_workload: number
  weight_priority_load: number
  weight_sla_risk: number
  weight_expertise: number
  weight_jurisdiction: number
  designation_bonus: number
}

export interface SystemNotificationItem {
  notification_id: string
  grievance_id: string | null
  notification_type: string
  title: string
  message: string
  metadata: Record<string, unknown>
  is_read: boolean
  created_at: string
}

async function req<T>(path: string, token: string, init?: RequestInit): Promise<T> {
  const res = await fetchWithAuthRefresh(
    `${API_BASE}${path}`,
    {
      ...init,
      headers: {
        'Content-Type': 'application/json',
        ...(init?.headers ?? {}),
      },
    },
    token,
  )
  const text = await res.text()
  const data = text ? (JSON.parse(text) as T & { detail?: unknown }) : ({} as T)
  if (!res.ok) {
    const detail = (data as { detail?: unknown })?.detail
    // Blocked hand-offs return {message, outcome, ...}; other errors return a plain string.
    const message =
      typeof detail === 'string'
        ? detail
        : detail && typeof detail === 'object' && typeof (detail as { message?: unknown }).message === 'string'
          ? (detail as { message: string }).message
          : ''
    throw Object.assign(new Error(message || `Request failed (${res.status})`), {
      status: res.status,
      outcome:
        detail && typeof detail === 'object' ? (detail as { outcome?: string }).outcome : undefined,
    })
  }
  return data
}

export async function fetchGrievanceRoutingDecision(
  token: string,
  grievanceId: string,
): Promise<{ decision: AssignmentDecisionItem | null; cross_department_tasks: CrossDepartmentTaskItem[] }> {
  return req(`/api/v1/routing/decisions/${encodeURIComponent(grievanceId)}`, token)
}

export async function simulateAutonomousRouting(
  token: string,
  grievanceId: string,
): Promise<{ decision: AssignmentDecisionItem }> {
  return req(`/api/v1/routing/simulate/${encodeURIComponent(grievanceId)}`, token, { method: 'POST' })
}

export async function fetchWardRadar(token: string): Promise<WardRadarResponse> {
  const raw = await req<Partial<WardRadarResponse> | null>('/api/v1/routing/radar', token)
  return {
    hotspots: Array.isArray(raw?.hotspots) ? raw.hotspots : [],
    department_bottlenecks: Array.isArray(raw?.department_bottlenecks)
      ? raw.department_bottlenecks
      : [],
    officer_workloads: Array.isArray(raw?.officer_workloads) ? raw.officer_workloads : [],
  }
}

export async function fetchAssignmentExceptions(
  token: string,
  status = 'OPEN',
): Promise<{ items: AssignmentExceptionItem[]; total: number }> {
  const raw = await req<{ items?: AssignmentExceptionItem[] | null; total?: number } | null>(
    `/api/v1/routing/exceptions?status=${encodeURIComponent(status)}`,
    token,
  )
  const items = Array.isArray(raw?.items) ? raw.items : []
  return {
    items,
    total: typeof raw?.total === 'number' ? raw.total : items.length,
  }
}

export async function retryAssignmentException(
  token: string,
  exceptionId: string,
): Promise<{ decision: AssignmentDecisionItem }> {
  return req(`/api/v1/routing/exceptions/${encodeURIComponent(exceptionId)}/retry`, token, {
    method: 'POST',
  })
}

export async function fetchRoutingConfig(token: string): Promise<RoutingConfigItem> {
  return req('/api/v1/routing/config', token)
}

export async function updateRoutingConfig(
  token: string,
  patch: Partial<RoutingConfigItem>,
): Promise<RoutingConfigItem> {
  return req('/api/v1/routing/config', token, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

export async function updateCrossDepartmentTask(
  token: string,
  subtaskId: string,
  status: 'OPEN' | 'ACKNOWLEDGED' | 'RESOLVED',
): Promise<CrossDepartmentTaskItem> {
  return req(`/api/v1/routing/cross-department-tasks/${encodeURIComponent(subtaskId)}`, token, {
    method: 'PATCH',
    body: JSON.stringify({ status }),
  })
}

export async function fetchRoutingNotifications(
  token: string,
): Promise<{ items: SystemNotificationItem[]; unread_count: number }> {
  return req('/api/v1/routing/notifications', token)
}

export async function markRoutingNotificationRead(
  token: string,
  notificationId: string,
): Promise<{ notification_id: string; is_read: boolean }> {
  return req(`/api/v1/routing/notifications/${encodeURIComponent(notificationId)}/read`, token, {
    method: 'POST',
  })
}

export async function markAllRoutingNotificationsRead(
  token: string,
): Promise<{ updated_count: number }> {
  return req('/api/v1/routing/notifications/read-all', token, {
    method: 'POST',
  })
}

/* ------------------------------------------------------------------------------------------
 * Extension 3: linked department tasks, dependencies, hand-offs
 * ---------------------------------------------------------------------------------------- */

export type TaskReadiness = 'READY' | 'BLOCKED' | 'IN_PROGRESS' | 'COMPLETED'
export type TaskStatus = 'OPEN' | 'ACKNOWLEDGED' | 'RESOLVED'

export interface DepartmentTask {
  task_id: string
  grievance_id: string
  title: string | null
  issue_summary: string
  current_department_id: string
  status: TaskStatus
  readiness: TaskReadiness
  can_update?: boolean
  can_start: boolean
  waiting_on_task_ids: string[]
  depends_on_task_ids: string[]
  is_required: boolean
  assigned_officer_user_id: string | null
  due_at: string | null
  is_overdue: boolean
  resolved_at: string | null
  transfer_count: number
}

export interface TaskGraph {
  grievance_id: string
  tasks: DepartmentTask[]
  can_start_task_ids: string[]
  blocked_task_ids: string[]
  in_progress_task_ids: string[]
  completed_task_ids: string[]
  open_required_task_count: number
  all_required_tasks_complete: boolean
}

export type TransferOutcome = 'APPLIED' | 'BLOCKED_LOOP' | 'BLOCKED_LIMIT'

export interface TaskTransferItem {
  transfer_id: string
  task_id: string
  grievance_id: string
  from_department_id: string
  to_department_id: string
  reason: string
  outcome: TransferOutcome
  outcome_detail: string | null
  created_at: string
}

export interface SuggestedPlanItem {
  key: string
  department_id: string
  department_name: string | null
  title: string
  issue_summary: string
  depends_on_keys: string[]
  depends_on_task_ids: string[]
  holds_existing_tasks?: { task_id: string; title: string | null }[]
  matched_terms: string[]
  rationale: string
}

export interface SuggestedPlan {
  grievance_id: string
  engine: string
  requires_human_confirmation: boolean
  notice: string
  items: SuggestedPlanItem[]
}

export interface CitizenProgressStep {
  step: number
  title: string | null
  department: string | null
  status: TaskReadiness
  status_text: string
  waiting_on_steps: number[]
  expected_by: string | null
  is_overdue: boolean
}

export interface CitizenProgress {
  grievance_id: string
  total_steps: number
  completed_steps: number
  can_start_now: number
  summary: string
  steps: CitizenProgressStep[]
}

const R = '/api/v1/routing'

export async function fetchTaskGraph(token: string, grievanceId: string): Promise<TaskGraph> {
  const raw = await req<Partial<TaskGraph> | null>(
    `${R}/grievances/${encodeURIComponent(grievanceId)}/tasks`,
    token,
  )
  return {
    grievance_id: raw?.grievance_id ?? grievanceId,
    tasks: Array.isArray(raw?.tasks) ? raw.tasks : [],
    can_start_task_ids: raw?.can_start_task_ids ?? [],
    blocked_task_ids: raw?.blocked_task_ids ?? [],
    in_progress_task_ids: raw?.in_progress_task_ids ?? [],
    completed_task_ids: raw?.completed_task_ids ?? [],
    open_required_task_count: raw?.open_required_task_count ?? 0,
    all_required_tasks_complete: raw?.all_required_tasks_complete ?? true,
  }
}

export async function fetchGrievanceTransfers(
  token: string,
  grievanceId: string,
): Promise<TaskTransferItem[]> {
  const raw = await req<{ items?: TaskTransferItem[] | null } | null>(
    `${R}/grievances/${encodeURIComponent(grievanceId)}/transfers`,
    token,
  )
  return Array.isArray(raw?.items) ? raw.items : []
}

export async function setDepartmentTaskStatus(
  token: string,
  taskId: string,
  status: TaskStatus,
): Promise<DepartmentTask> {
  return req(`${R}/tasks/${encodeURIComponent(taskId)}/status`, token, {
    method: 'PATCH',
    body: JSON.stringify({ status }),
  })
}

export async function transferDepartmentTask(
  token: string,
  taskId: string,
  toDepartmentId: string,
  reason: string,
): Promise<{ task: DepartmentTask; transfer: TaskTransferItem }> {
  return req(`${R}/cross-department-tasks/${encodeURIComponent(taskId)}/transfer`, token, {
    method: 'POST',
    body: JSON.stringify({ to_department_id: toDepartmentId, reason }),
  })
}

export async function suggestTaskPlan(token: string, grievanceId: string): Promise<SuggestedPlan> {
  const raw = await req<Partial<SuggestedPlan> | null>(
    `${R}/grievances/${encodeURIComponent(grievanceId)}/tasks/suggest`,
    token,
    { method: 'POST' },
  )
  return {
    grievance_id: raw?.grievance_id ?? grievanceId,
    engine: raw?.engine ?? '',
    requires_human_confirmation: true,
    notice: raw?.notice ?? '',
    items: Array.isArray(raw?.items) ? raw.items : [],
  }
}

export async function confirmTaskPlan(
  token: string,
  grievanceId: string,
  items: Array<{
    key: string
    department_id: string
    title: string
    issue_summary: string
    depends_on_keys: string[]
    depends_on_task_ids: string[]
  }>,
): Promise<{ created: DepartmentTask[]; graph: TaskGraph }> {
  return req(`${R}/grievances/${encodeURIComponent(grievanceId)}/tasks/confirm-plan`, token, {
    method: 'POST',
    body: JSON.stringify({ items }),
  })
}

export async function escalateOverdueTasks(
  token: string,
): Promise<{ escalated_count: number }> {
  return req(`${R}/tasks/escalate-overdue`, token, { method: 'POST', body: JSON.stringify({}) })
}

export async function fetchCitizenProgress(
  token: string,
  grievanceId: string,
): Promise<CitizenProgress> {
  const raw = await req<Partial<CitizenProgress> | null>(
    `${R}/citizen/grievances/${encodeURIComponent(grievanceId)}/progress`,
    token,
  )
  const steps = Array.isArray(raw?.steps)
    ? raw.steps.map((s) => ({ ...s, waiting_on_steps: Array.isArray(s.waiting_on_steps) ? s.waiting_on_steps : [] }))
    : []
  return {
    grievance_id: raw?.grievance_id ?? grievanceId,
    total_steps: steps.length,
    completed_steps: steps.filter((s) => s.status === 'COMPLETED').length,
    can_start_now: steps.filter((s) => s.status === 'READY').length,
    summary: typeof raw?.summary === 'string' ? raw.summary : '',
    steps,
  }
}

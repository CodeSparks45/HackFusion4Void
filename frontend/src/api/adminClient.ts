import { fetchWithAuthRefresh } from './authSession.ts'
import { ApiClientError } from './intakeClient.ts'

export type Row = Record<string, unknown>

export interface PaginatedResult {
  items: Row[]
  total: number
  limit: number
  offset: number
}

async function request<T>(token: string, url: string, method = 'GET', body?: unknown): Promise<T> {
  const headers: Record<string, string> = {}
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const resp = await fetchWithAuthRefresh(
    url,
    {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    },
    token,
  )
  if (!resp.ok) {
    let detail = `Request failed with status ${resp.status}.`
    try {
      const data = await resp.json()
      if (typeof data.detail === 'string') detail = data.detail
      else if (Array.isArray(data.detail)) {
        detail = data.detail
          .map((d: { loc?: string[]; msg: string }) => `${d.loc?.join('.') ?? ''} ${d.msg}`)
          .join('; ')
      }
    } catch {
      /* non-JSON body */
    }
    throw new ApiClientError(detail, resp.status)
  }
  return (await resp.json()) as T
}

export async function list(token: string, path: string, limit = 100): Promise<Row[]> {
  const sep = path.includes('?') ? '&' : '?'
  const data = await request<Row[] | { items?: Row[] }>(token, `/api/v1/${path}${sep}limit=${limit}`)
  const items = Array.isArray(data) ? data : data.items
  if (!items) throw new ApiClientError('Unexpected response shape.', 200)
  return items
}

export async function listPaged(
  token: string,
  path: string,
  params: Record<string, string | number | boolean | undefined> = {},
): Promise<PaginatedResult> {
  const qs = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== '') qs.set(k, String(v))
  }
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  const data = await request<{ items?: Row[]; total?: number; limit?: number; offset?: number }>(
    token,
    `/api/v1/${path}${suffix}`,
  )
  const items = Array.isArray(data) ? data : (data.items ?? [])
  return {
    items,
    total: typeof data.total === 'number' ? data.total : items.length,
    limit: typeof data.limit === 'number' ? data.limit : items.length,
    offset: typeof data.offset === 'number' ? data.offset : 0,
  }
}

export const getOne = (token: string, path: string) => request<Row>(token, `/api/v1/${path}`)

export const createUser = (token: string, body: Row) =>
  request<Row>(token, '/api/v1/admin/users', 'POST', body)

export const updateUser = (token: string, id: string, body: Row) =>
  request<Row>(token, `/api/v1/admin/users/${encodeURIComponent(id)}`, 'PATCH', body)

export const listAdminGrievances = (
  token: string,
  params: {
    status?: string
    department_id?: string
    category_id?: string
    policy_sensitive?: boolean
    unassigned_only?: boolean
    limit?: number
    offset?: number
  } = {},
) => listPaged(token, 'admin/grievances', params)

export const getAdminGrievanceDetail = (token: string, grievanceId: string) =>
  request<Row>(token, `/api/v1/admin/grievances/${encodeURIComponent(grievanceId)}`)

export const listAuditLogs = (
  token: string,
  params: {
    action?: string
    actor_type?: string
    resource_type?: string
    outcome?: string
    retention_class?: string
    from_at?: string
    to_at?: string
    limit?: number
    offset?: number
  } = {},
) => listPaged(token, 'admin/audit-logs', params)

export const getAuditLogDetail = (token: string, auditId: string) =>
  request<Row>(token, `/api/v1/admin/audit-logs/${encodeURIComponent(auditId)}`)

export const getKnowledgeDiagnostics = (token: string) =>
  request<Row>(token, '/api/v1/admin/knowledge/diagnostics')

export const listKnowledgeDocuments = (token: string) =>
  request<{ items: Row[]; total: number }>(token, '/api/v1/admin/knowledge/documents')

export const ingestKnowledgeDocument = (token: string, body: Row) =>
  request<Row>(token, '/api/v1/admin/knowledge/documents', 'POST', body)

export const searchKnowledge = (
  token: string,
  body: {
    query: string
    department_id?: string
    category_id?: string
    top_k?: number
    include_historical_cases?: boolean
    historical_top_k?: number
  },
) => request<Row>(token, '/api/v1/knowledge/search', 'POST', body)

export const listDuplicateGroups = (
  token: string,
  params: { department_id?: string; status?: string; limit?: number; offset?: number } = {},
) => listPaged(token, 'duplicate-groups', params)

export const getDuplicateGroupDetail = (token: string, groupId: string) =>
  request<Row>(token, `/api/v1/duplicate-groups/${encodeURIComponent(groupId)}`)

export const detectGrievanceDuplicates = (token: string, grievanceId: string) =>
  request<Row>(
    token,
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/duplicates/detect`,
    'POST',
    {},
  )

export const listGrievanceTriage = (token: string, grievanceId: string) =>
  request<{ items: Row[]; total: number }>(
    token,
    `/api/v1/admin/grievances/${encodeURIComponent(grievanceId)}/triage`,
  )

export const runGrievanceTriage = (token: string, grievanceId: string) =>
  request<Row>(
    token,
    `/api/v1/admin/grievances/${encodeURIComponent(grievanceId)}/triage`,
    'POST',
    {},
  )

export async function fetchHealthStatus(): Promise<Row> {
  const resp = await fetch('/health', { credentials: 'include' })
  if (!resp.ok) throw new ApiClientError(`Health check failed (${resp.status})`, resp.status)
  return (await resp.json()) as Row
}

export interface PolicyValidationErrorItem {
  file_name: string
  row_number: number | null
  record_id: string | null
  field_name: string | null
  error_code: string
  message: string
}

export interface PolicyImportSummaryCounts {
  departments: number
  fields: number
  categories: number
  local_rules: number
}

export interface PolicyVersionSummaryItem {
  version_id: string
  version_code: string
  policy_scope: string
  status: string
  import_request_id: string | null
  content_hash: string
  created_at: string
  validated_at: string | null
  activated_at: string | null
  superseded_at: string | null
  counts: PolicyImportSummaryCounts
}

export interface PolicyVersionListResponse {
  active_version_code: string | null
  items: PolicyVersionSummaryItem[]
}

export interface PolicyImportResponse {
  version_id: string | null
  version_code: string
  status: 'VALIDATED' | 'REJECTED'
  import_request_id: string | null
  content_hash: string
  idempotent_replay: boolean
  counts: PolicyImportSummaryCounts
  errors: PolicyValidationErrorItem[]
  active_version_code: string | null
}

export interface PolicyActivationResponse {
  version_id: string
  version_code: string
  previous_active_version_code: string | null
  status: string
  activated_at: string | null
  reconciled_open_grievances: number
  grievances_missing_fields: number
  idempotent_replay: boolean
  activation_request_id: string | null
}

export class PolicyImportValidationError extends ApiClientError {
  readonly validationErrors: PolicyValidationErrorItem[]
  readonly versionCode: string

  constructor(
    message: string,
    status: number,
    validationErrors: PolicyValidationErrorItem[],
    versionCode = '',
  ) {
    super(message, status)
    this.name = 'PolicyImportValidationError'
    this.validationErrors = validationErrors
    this.versionCode = versionCode
  }
}

export const listPolicyVersions = (token: string) =>
  request<PolicyVersionListResponse>(token, '/api/v1/admin/policies')

export async function importPolicySnapshot(
  token: string,
  payload: {
    version_code: string
    department_directory: File
    fields: File
    grievance_category_master: File
    local_rules: File
    import_request_id?: string
  },
): Promise<PolicyImportResponse> {
  const form = new FormData()
  form.append('version_code', payload.version_code.trim().toUpperCase())
  if (payload.import_request_id?.trim()) {
    form.append('import_request_id', payload.import_request_id.trim())
  }
  form.append('department_directory', payload.department_directory)
  form.append('fields', payload.fields)
  form.append('grievance_category_master', payload.grievance_category_master)
  form.append('local_rules', payload.local_rules)

  const resp = await fetchWithAuthRefresh(
    '/api/v1/admin/policies/import',
    {
      method: 'POST',
      body: form,
    },
    token,
  )

  if (!resp.ok) {
    let message = `Policy import failed with status ${resp.status}.`
    let validationErrors: PolicyValidationErrorItem[] = []
    let versionCode = payload.version_code.trim().toUpperCase()
    try {
      const data = await resp.json()
      const detail = data?.detail
      if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
        if (Array.isArray(detail.errors)) {
          validationErrors = detail.errors as PolicyValidationErrorItem[]
        }
        if (typeof detail.version_code === 'string') {
          versionCode = detail.version_code
        }
        message =
          validationErrors.length > 0
            ? `Policy snapshot ${versionCode} was rejected with ${validationErrors.length} validation error${validationErrors.length === 1 ? '' : 's'}.`
            : `Policy import rejected (${resp.status}).`
      } else if (typeof detail === 'string') {
        message = detail
      } else if (Array.isArray(detail)) {
        message = detail
          .map((d: { loc?: string[]; msg: string }) => `${d.loc?.join('.') ?? ''} ${d.msg}`)
          .join('; ')
      }
    } catch {
      /* non-JSON body */
    }
    throw new PolicyImportValidationError(message, resp.status, validationErrors, versionCode)
  }

  return (await resp.json()) as PolicyImportResponse
}

export const activatePolicyVersion = (
  token: string,
  versionCode: string,
  activationRequestId?: string,
) =>
  request<PolicyActivationResponse>(
    token,
    `/api/v1/admin/policies/${encodeURIComponent(versionCode)}/activate`,
    'POST',
    activationRequestId ? { activation_request_id: activationRequestId } : {},
  )

export interface PolicyRuleFieldOption {
  field_id: string
  prompt: string
  field_type: string
  constraint_expr: string
}

export interface PolicyRuleDepartmentOption {
  department_id: string
  department_name: string
}

export interface PolicyRuleLocalOverrideItem {
  taluka: string
  department_id: string
  sla_days: number
  require_review: boolean
}

export interface PolicyCategoryRuleItem {
  category_id: string
  category: string
  subcategory: string
  department_id: string
  department_name: string
  default_priority: string
  sla_days: number
  required_fields: string[]
  evidence_mode: string | null
  sensitive: boolean
  identity_hiding: boolean
  requires_human_review: boolean
  auto_resolution_allowed: boolean
  auto_close_allowed: boolean
  escalation_hours: string | null
  policy_note: string
  local_overrides: PolicyRuleLocalOverrideItem[]
}

export interface PolicyRulesSnapshotResponse {
  categories: PolicyCategoryRuleItem[]
  available_fields: PolicyRuleFieldOption[]
  departments: PolicyRuleDepartmentOption[]
  supported_talukas: string[]
  last_updated_at: string | null
}

export interface PolicyCategoryRuleUpdateRequest {
  sla_days: number
  required_fields: string[]
  evidence_mode: 'before_after' | 'officer_note' | '' | null
  require_human_review: boolean
  auto_resolution_allowed: boolean
  escalation_hours: string | null
  policy_note?: string | null
  local_overrides: PolicyRuleLocalOverrideItem[]
}

export interface PolicyCategoryRuleUpdateResponse {
  category: PolicyCategoryRuleItem
  updated_at: string | null
  reconciled_open_grievances: number
  grievances_missing_fields: number
  message: string
}

export const getActivePolicyRules = (token: string) =>
  request<PolicyRulesSnapshotResponse>(token, '/api/v1/admin/policies/rules')

export async function updatePolicyCategoryRule(
  token: string,
  categoryId: string,
  payload: PolicyCategoryRuleUpdateRequest,
): Promise<PolicyCategoryRuleUpdateResponse> {
  const resp = await fetchWithAuthRefresh(
    `/api/v1/admin/policies/rules/${encodeURIComponent(categoryId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
    token,
  )

  if (!resp.ok) {
    let message = `Failed to save rule changes (${resp.status}).`
    let validationErrors: PolicyValidationErrorItem[] = []
    try {
      const data = await resp.json()
      const detail = data?.detail
      if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
        if (Array.isArray(detail.errors)) {
          validationErrors = detail.errors as PolicyValidationErrorItem[]
        }
        if (typeof detail.message === 'string') {
          message = detail.message
        }
      } else if (typeof detail === 'string') {
        message = detail
      } else if (Array.isArray(detail)) {
        message = detail
          .map((d: { loc?: string[]; msg: string }) => `${d.loc?.join('.') ?? ''} ${d.msg}`)
          .join('; ')
      }
    } catch {
      /* non-JSON body */
    }
    throw new PolicyImportValidationError(message, resp.status, validationErrors, categoryId)
  }

  return (await resp.json()) as PolicyCategoryRuleUpdateResponse
}

export interface CaseCoordinationNote {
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

export const listAdminCaseNotes = (token: string, grievanceId: string) =>
  request<{ items: CaseCoordinationNote[]; total: number }>(
    token,
    `/api/v1/admin/grievances/${encodeURIComponent(grievanceId)}/notes`,
  )

export const sendAdminCaseMessage = (
  token: string,
  grievanceId: string,
  body: {
    content: string
    note_type?: 'INTERNAL_NOTE' | 'CLARIFICATION_REQUEST' | 'DISPUTE_FINDING'
  },
) =>
  request<CaseCoordinationNote>(
    token,
    `/api/v1/admin/grievances/${encodeURIComponent(grievanceId)}/notes`,
    'POST',
    { note_type: body.note_type ?? 'CLARIFICATION_REQUEST', content: body.content },
  )

export const adminResolveGrievance = (
  token: string,
  grievanceId: string,
  body: {
    resolution_summary: string
    citizen_summary?: string
    internal_note?: string
  },
) =>
  request<Row>(
    token,
    `/api/v1/admin/grievances/${encodeURIComponent(grievanceId)}/resolve`,
    'POST',
    body,
  )

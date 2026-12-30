import { fetchWithAuthRefresh } from './authSession.ts'

export type PatternType =
  | 'RECURRING_HOTSPOT'
  | 'CROSS_CATEGORY_HOTSPOT'
  | 'SINGLE_INCIDENT_BURST'
  | 'ONGOING_UNRESOLVED'
  | 'UNCERTAIN_GROUPING'

export type ConfidenceBand = 'LOW' | 'MEDIUM' | 'HIGH'
export type TrendDirection = 'INCREASING' | 'STABLE' | 'DECREASING' | 'INSUFFICIENT_DATA'
export type DataSourceKind = 'LIVE' | 'SYNTHETIC_DEMO'
export type ProposalStatus = 'PROPOSED' | 'APPROVED' | 'REJECTED' | 'MODIFIED'
export type ReviewDecision = 'APPROVE' | 'REJECT' | 'MODIFY'
export type OutcomeStatus = 'SCHEDULED' | 'IN_PROGRESS' | 'COMPLETED' | 'NO_FAULT_FOUND'

export interface HotspotEvidenceCase {
  case_id: string
  source: DataSourceKind
  source_label: string
  taluka: string
  locality: string
  category_id: string
  category: string
  department_id: string
  department_name: string
  submission_date: string
  resolution_date: string | null
  status: string
  resolution_verification: 'REPAIR_VERIFIED' | 'ADMINISTRATIVELY_RESOLVED' | 'UNRESOLVED'
  priority: string
  episode_number: number
  grouping_reason: string
  gap_days_after_prior_resolution: number | null
  has_gps: boolean
  location_granularity: 'GPS_POINT' | 'LOCALITY_ONLY'
  asset_id: string | null
  asset_evidence: 'IDENTIFIED' | 'UNAVAILABLE'
  redacted: boolean
  summary_snippet: string | null
}

export interface HotspotTimelineEntry {
  episode_number: number
  episode_start_date: string
  episode_end_date: string
  report_count: number
  grouping_confidence: 'CONFIRMED_DUPLICATE_GROUP' | 'HIGH' | 'UNCERTAIN' | 'SINGLE'
  category_id: string
  category: string
  department_id: string
  department_name: string
  latest_resolution_date: string | null
  repair_verified: boolean
  gap_days_from_previous_episode: number | null
  gap_days_after_previous_resolution: number | null
  sources: DataSourceKind[]
  case_ids: string[]
  note: string
}

export interface HotspotHypothesis {
  rule_id: string
  possible_root_cause: string
  supporting_evidence: string[]
  alternative_explanations: string[]
  missing_information: string[]
  recommended_inspection_scope: string
}

export interface HotspotSeverityBreakdown {
  distinct_episodes_points: number
  repair_cycles_points: number
  cross_category_points: number
  recurrence_interval_points: number
  criticality_points: number
  note: string
}

export interface HotspotClusterItem {
  hotspot_id: string
  taluka: string
  locality: string
  domain_key?: string
  domain_label?: string
  pattern_type: PatternType
  pattern_label: string
  why_classified: string
  is_recurring: boolean
  total_reports: number
  distinct_episodes: number
  uncertain_pairs_count: number
  post_repair_recurrences: number
  verified_repairs_count: number
  admin_resolved_unverified_count: number
  departments: string[]
  department_names: string[]
  categories: string[]
  data_sources: DataSourceKind[]
  has_synthetic_demo_data: boolean
  severity_score: number
  severity_breakdown: HotspotSeverityBreakdown
  confidence_band: ConfidenceBand
  trend: TrendDirection
  first_seen_date: string
  last_seen_date: string
  asset_evidence_status: 'PARTIAL' | 'IDENTIFIED' | 'UNAVAILABLE'
  location_uncertainty_present: boolean
  hypothesis: HotspotHypothesis
  uncertainty_notes: string[]
  advisory_disclaimer: string
  timeline: HotspotTimelineEntry[]
  cited_cases: HotspotEvidenceCase[]
}

export interface HotspotAnalysisResponse {
  total: number
  limit: number
  offset: number
  summary: Record<string, number>
  synthetic_notice: string
  items: HotspotClusterItem[]
}

export interface HotspotCompareResponse {
  single_incident_example: HotspotClusterItem
  recurring_hotspot_example: HotspotClusterItem
  comparison_explanation: string[]
  is_synthetic_demo_comparison: boolean
}

export interface InspectionOutcomeResponse {
  outcome_id: string
  proposal_id: string
  findings: string
  asset_id: string | null
  repair_verified: boolean
  repair_recommendations: string | null
  completion_status: OutcomeStatus
  recorded_by_user_id: string
  recorded_at: string
}

export interface InspectionProposalResponse {
  proposal_id: string
  hotspot_id: string
  taluka: string
  locality: string
  pattern_type: string
  severity_score: number
  confidence_band: ConfidenceBand
  hypothesis: string
  alternative_causes: string[]
  recommended_action: string
  target_departments: string[]
  evidence_snapshot: Record<string, unknown>
  uncertainty_notes: string[]
  missing_information: string[]
  status: ProposalStatus
  version: number
  proposed_by_actor: string
  revised_scope: Record<string, unknown> | null
  reviewed_by_user_id: string | null
  review_comment: string | null
  reviewed_at: string | null
  created_at: string
  outcomes: InspectionOutcomeResponse[]
}

async function _json<T>(url: string, init: RequestInit, token: string): Promise<T> {
  const resp = await fetchWithAuthRefresh(url, init, token)
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({}))
    throw new Error(
      typeof data?.detail === 'string' ? data.detail : `Request failed (${resp.status})`,
    )
  }
  return (await resp.json()) as T
}

export async function fetchHotspotsAnalysis(
  token: string,
  params: {
    patternType?: PatternType | ''
    includeSynthetic?: boolean
    limit?: number
  } = {},
): Promise<HotspotAnalysisResponse> {
  const q = new URLSearchParams()
  if (params.patternType) q.set('pattern_type', params.patternType)
  if (params.includeSynthetic === false) q.set('include_synthetic', 'false')
  if (params.limit) q.set('limit', String(params.limit))
  const qs = q.toString()
  return _json<HotspotAnalysisResponse>(`/api/v1/hotspots/analysis${qs ? `?${qs}` : ''}`, { method: 'GET' }, token)
}

export async function fetchHotspotComparison(token: string): Promise<HotspotCompareResponse> {
  return _json<HotspotCompareResponse>('/api/v1/hotspots/compare', { method: 'GET' }, token)
}

export async function fetchInspectionProposals(token: string): Promise<InspectionProposalResponse[]> {
  return _json<InspectionProposalResponse[]>('/api/v1/hotspots/proposals', { method: 'GET' }, token)
}

export async function generateInspectionProposals(
  token: string,
  opts: { hotspotId?: string; includeSynthetic?: boolean } = {},
): Promise<{ created_count: number; existing_count: number; proposals: InspectionProposalResponse[] }> {
  return _json(
    '/api/v1/hotspots/proposals/generate',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ...(opts.hotspotId ? { hotspot_id: opts.hotspotId } : {}),
        include_synthetic_history: opts.includeSynthetic ?? true,
        max_proposals: 10,
      }),
    },
    token,
  )
}

export async function reviewInspectionProposal(
  token: string,
  proposalId: string,
  payload: {
    decision: ReviewDecision
    expected_version: number
    review_comment: string
    revised_scope?: Record<string, unknown>
  },
): Promise<InspectionProposalResponse> {
  return _json<InspectionProposalResponse>(
    `/api/v1/hotspots/proposals/${encodeURIComponent(proposalId)}/review`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
    token,
  )
}

export async function recordInspectionOutcome(
  token: string,
  proposalId: string,
  payload: {
    findings: string
    asset_id?: string | null
    repair_verified: boolean
    repair_recommendations?: string | null
    completion_status: OutcomeStatus
  },
): Promise<InspectionOutcomeResponse> {
  return _json<InspectionOutcomeResponse>(
    `/api/v1/hotspots/inspections/${encodeURIComponent(proposalId)}/outcome`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
    token,
  )
}

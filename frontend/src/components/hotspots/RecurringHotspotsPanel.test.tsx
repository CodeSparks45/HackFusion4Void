import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { RecurringHotspotsPanel } from './RecurringHotspotsPanel.tsx'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const sampleBurst = {
  hotspot_id: 'hs-burst-1',
  taluka: 'Nanded',
  locality: 'Vazirabad',
  pattern_type: 'SINGLE_INCIDENT_BURST',
  pattern_label: 'Single-Incident Burst (Not Recurring)',
  why_classified: '4 reports collapse into 1 episode within 2 days.',
  is_recurring: false,
  total_reports: 4,
  distinct_episodes: 1,
  uncertain_pairs_count: 0,
  post_repair_recurrences: 0,
  verified_repairs_count: 0,
  admin_resolved_unverified_count: 0,
  departments: ['D002'],
  department_names: ['Water Supply Department'],
  categories: ['C003'],
  data_sources: ['LIVE'],
  has_synthetic_demo_data: false,
  severity_score: 12.5,
  severity_breakdown: {
    distinct_episodes_points: 7.5,
    repair_cycles_points: 0,
    cross_category_points: 0,
    recurrence_interval_points: 0,
    criticality_points: 5,
    note: 'Rule-based score.',
  },
  confidence_band: 'LOW',
  trend: 'INSUFFICIENT_DATA',
  first_seen_date: '2026-12-20',
  last_seen_date: '2026-12-21',
  asset_evidence_status: 'UNAVAILABLE',
  location_uncertainty_present: false,
  hypothesis: {
    rule_id: 'RULE_REPEAT_LOCALITY_ISSUE',
    possible_root_cause: 'Isolated single event.',
    supporting_evidence: ['Single burst'],
    alternative_explanations: ['Duplicate citizen submissions'],
    missing_information: ['Asset ID unavailable'],
    recommended_inspection_scope: 'No preventive inspection needed yet.',
  },
  uncertainty_notes: ['No physical asset IDs are recorded.'],
  advisory_disclaimer: 'Advisory hypothesis only.',
  timeline: [],
  cited_cases: [],
}

const sampleRecurring = {
  ...sampleBurst,
  hotspot_id: 'hs-kuntur-1',
  taluka: 'Biloli',
  locality: 'Kuntur',
  pattern_type: 'CROSS_CATEGORY_HOTSPOT',
  pattern_label: 'Cross-Category Recurring Hotspot',
  why_classified: '4 separate episodes returned after earlier resolutions.',
  is_recurring: true,
  total_reports: 6,
  distinct_episodes: 4,
  post_repair_recurrences: 2,
  has_synthetic_demo_data: true,
  data_sources: ['SYNTHETIC_DEMO'],
  severity_score: 68.0,
  confidence_band: 'MEDIUM',
  trend: 'INCREASING',
  location_uncertainty_present: true,
  hypothesis: {
    rule_id: 'RULE_WATER_ROAD_SUBSURFACE',
    possible_root_cause: 'Possible damaged underground water pipeline.',
    supporting_evidence: ['4 distinct episodes'],
    alternative_explanations: ['Monsoon rainfall', 'Heavy vehicle traffic'],
    missing_information: ['Asset IDs unavailable'],
    recommended_inspection_scope: 'Joint D001 + D002 inspection.',
  },
  uncertainty_notes: [
    'Prior cases are administratively resolved only — physical repair verification is missing.',
    'Location uncertainty: locality-level only (no GPS).',
  ],
  timeline: [
    {
      episode_number: 1,
      episode_start_date: '2024-01-14',
      episode_end_date: '2024-01-14',
      report_count: 1,
      grouping_confidence: 'SINGLE',
      category_id: 'C003',
      category: 'Water Supply',
      department_id: 'D002',
      department_name: 'Water Supply Department',
      latest_resolution_date: '2024-01-19',
      repair_verified: false,
      gap_days_from_previous_episode: null,
      gap_days_after_previous_resolution: null,
      sources: ['SYNTHETIC_DEMO'],
      case_ids: ['GRV-00101'],
      note: 'Single standalone report.',
    },
  ],
  cited_cases: [
    {
      case_id: 'GRV-00101',
      source: 'SYNTHETIC_DEMO',
      source_label: 'Synthetic Demo History (Mock)',
      taluka: 'Biloli',
      locality: 'Kuntur',
      category_id: 'C003',
      category: 'Water Supply',
      department_id: 'D002',
      department_name: 'Water Supply Department',
      submission_date: '2024-01-14',
      resolution_date: '2024-01-19',
      status: 'Resolved',
      resolution_verification: 'ADMINISTRATIVELY_RESOLVED',
      priority: 'HIGH',
      episode_number: 1,
      grouping_reason: 'Standalone report.',
      gap_days_after_prior_resolution: null,
      has_gps: false,
      location_granularity: 'LOCALITY_ONLY',
      asset_id: null,
      asset_evidence: 'UNAVAILABLE',
      redacted: false,
      summary_snippet: 'Pipe leak near market',
    },
  ],
}

describe('RecurringHotspotsPanel (Extension 06)', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders Demo Check comparison, expands evidence & uncertainty, and submits proposal review', async () => {
    let reviewed = false
    let propStatus = 'PROPOSED'
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url.startsWith('/api/v1/hotspots/analysis')) {
          return jsonResponse({
            total: 1,
            limit: 25,
            offset: 0,
            summary: { recurring_hotspots: 1 },
            synthetic_notice: 'Records tagged SYNTHETIC_DEMO are mock demo data.',
            items: [sampleRecurring],
          })
        }
        if (url === '/api/v1/hotspots/compare') {
          return jsonResponse({
            single_incident_example: sampleBurst,
            recurring_hotspot_example: sampleRecurring,
            comparison_explanation: ['Only the second pattern returns after prior repairs.'],
            is_synthetic_demo_comparison: true,
          })
        }
        if (url === '/api/v1/hotspots/proposals') {
          return jsonResponse([
            {
              proposal_id: 'prop-1',
              hotspot_id: 'hs-kuntur-1',
              taluka: 'Biloli',
              locality: 'Kuntur',
              pattern_type: 'CROSS_CATEGORY_HOTSPOT',
              severity_score: 68,
              confidence_band: 'MEDIUM',
              hypothesis: 'Possible damaged underground water pipeline.',
              alternative_causes: ['Monsoon rainfall'],
              recommended_action: 'Joint D001 + D002 inspection.',
              target_departments: ['D001', 'D002'],
              evidence_snapshot: { cited_case_ids: ['GRV-00101'] },
              uncertainty_notes: [],
              missing_information: [],
              status: propStatus,
              version: reviewed ? 2 : 1,
              proposed_by_actor: 'AI_SYSTEM',
              revised_scope: null,
              reviewed_by_user_id: null,
              review_comment: reviewed ? 'Approved for joint audit' : null,
              reviewed_at: null,
              created_at: '2026-12-30T10:00:00Z',
              outcomes: [],
            },
          ])
        }
        if (url === '/api/v1/hotspots/proposals/prop-1/review') {
          const body = JSON.parse(String(init?.body ?? '{}')) as {
            decision: string
            expected_version: number
            review_comment: string
          }
          expect(body.decision).toBe('APPROVE')
          expect(body.expected_version).toBe(1)
          expect(body.review_comment).toBe('Approved for joint audit')
          reviewed = true
          propStatus = 'APPROVED'
          return jsonResponse({ proposal_id: 'prop-1', status: 'APPROVED', version: 2 })
        }
        return jsonResponse({}, 404)
      }),
    )

    render(<RecurringHotspotsPanel token="tok-admin" role="ADMIN" />)

    expect(await screen.findByText(/Demo Check: Single-Incident Burst vs Recurring Problem/i)).toBeInTheDocument()
    expect(screen.getByText(/NOT Recurring/i)).toBeInTheDocument()
    expect(screen.getByText(/Only the second pattern returns after prior repairs./i)).toBeInTheDocument()

    // Expand evidence & check alternatives + uncertainty + cited ID
    fireEvent.click(screen.getByRole('button', { name: /Inspect evidence/i }))
    expect(screen.getByText(/Monsoon rainfall/i)).toBeInTheDocument()
    expect(screen.getByText(/Why this might be uncertain/i)).toBeInTheDocument()
    fireEvent.click(screen.getByText(/Show cited case IDs/i))
    expect(screen.getByText(/GRV-00101/)).toBeInTheDocument()

    // Review proposal with mandatory comment & optimistic version
    fireEvent.click(screen.getByRole('button', { name: /Review Proposal/i }))
    fireEvent.change(screen.getByLabelText(/Review comment/i), {
      target: { value: 'Approved for joint audit' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Submit Decision/i }))

    await waitFor(() => expect(reviewed).toBe(true))
    expect(await screen.findByRole('button', { name: /Record Outcome/i })).toBeInTheDocument()
  })
})

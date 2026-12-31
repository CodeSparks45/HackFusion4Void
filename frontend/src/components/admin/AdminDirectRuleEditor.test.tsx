import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AdminDirectRuleEditor } from './AdminDirectRuleEditor.tsx'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const SAMPLE_RULES = {
  categories: [
    {
      category_id: 'C001',
      category: 'Roads and Infrastructure',
      subcategory: 'Potholes / damaged roads',
      department_id: 'D001',
      department_name: 'Public Works Department',
      default_priority: 'HIGH',
      sla_days: 5,
      required_fields: [],
      evidence_mode: null,
      sensitive: false,
      identity_hiding: false,
      requires_human_review: false,
      auto_resolution_allowed: true,
      auto_close_allowed: true,
      escalation_hours: null,
      policy_note: 'Standard road policy.',
      local_overrides: [],
    },
    {
      category_id: 'C010',
      category: 'Public Safety',
      subcategory: 'Live wire hazard',
      department_id: 'D005',
      department_name: 'Electricity Department',
      default_priority: 'CRITICAL',
      sla_days: 1,
      required_fields: [],
      evidence_mode: null,
      sensitive: true,
      identity_hiding: false,
      requires_human_review: true,
      auto_resolution_allowed: false,
      auto_close_allowed: false,
      escalation_hours: null,
      policy_note: 'Protected safety hazard.',
      local_overrides: [],
    },
  ],
  available_fields: [
    { field_id: 'landmark', prompt: 'Nearest landmark', field_type: 'text', constraint_expr: '' },
  ],
  departments: [
    { department_id: 'D001', department_name: 'Public Works Department' },
    { department_id: 'D005', department_name: 'Electricity Department' },
  ],
  supported_talukas: ['Nanded', 'Bhokar'],
  last_updated_at: '2026-12-30T12:00:00Z',
}

describe('AdminDirectRuleEditor', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('loads real categories without version jargon and saves rule edits live', async () => {
    let savedBody: Record<string, unknown> | null = null
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString()
        const method = init?.method ?? 'GET'
        if (method === 'GET' && url === '/api/v1/admin/policies/rules') {
          return jsonResponse(SAMPLE_RULES)
        }
        if (method === 'PATCH' && url === '/api/v1/admin/policies/rules/C001') {
          savedBody = JSON.parse(String(init?.body))
          return jsonResponse({
            category: {
              ...SAMPLE_RULES.categories[0],
              sla_days: 2,
              evidence_mode: 'before_after',
              escalation_hours: '12|6',
              requires_human_review: true,
              auto_resolution_allowed: false,
              auto_close_allowed: false,
              local_overrides: [
                { taluka: 'Nanded', department_id: 'D001', sla_days: 1, require_review: true },
              ],
            },
            updated_at: '2026-12-30T12:30:00Z',
            reconciled_open_grievances: 1,
            grievances_missing_fields: 0,
            message: 'Rules updated for Roads and Infrastructure — Potholes / damaged roads and applied live to new grievances without restarting the server.',
          })
        }
        return jsonResponse({ detail: 'Not found' }, 404)
      }),
    )

    const onPolicyChanged = vi.fn()
    render(<AdminDirectRuleEditor token="tok-admin" onPolicyChanged={onPolicyChanged} />)

    expect(await screen.findByText(/Roads and Infrastructure — Potholes \/ damaged roads/i)).toBeInTheDocument()
    // Ensure no version-management or CSV upload UI is shown
    expect(screen.queryByText(/Validate & Import Snapshot/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Policy Versions/i)).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('SLA days'), { target: { value: '2' } })
    fireEvent.change(screen.getByLabelText('Evidence requirement'), { target: { value: 'before_after' } })
    fireEvent.change(screen.getByLabelText('Supervisor escalation hours'), { target: { value: '12' } })
    fireEvent.change(screen.getByLabelText('Senior officer escalation hours'), { target: { value: '6' } })
    fireEvent.click(screen.getByLabelText('Require human review'))
    fireEvent.click(screen.getByRole('button', { name: /\+ Add Taluka Override/i }))
    fireEvent.change(screen.getByLabelText('Override SLA days 1'), { target: { value: '1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }))

    expect(await screen.findByText(/applied live to new grievances without restarting the server/i)).toBeInTheDocument()
    await waitFor(() => expect(onPolicyChanged).toHaveBeenCalledTimes(1))
    expect(savedBody).toMatchObject({
      sla_days: 2,
      evidence_mode: 'before_after',
      escalation_hours: '12|6',
      require_human_review: true,
      auto_resolution_allowed: false,
      local_overrides: [{ taluka: 'Nanded', department_id: 'D001', sla_days: 1, require_review: true }],
    })
  })

  it('locks review and auto-close controls on protected categories', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => jsonResponse(SAMPLE_RULES)),
    )

    render(<AdminDirectRuleEditor token="tok-admin" />)
    await screen.findByText('Live wire hazard')
    fireEvent.click(screen.getByRole('button', { name: /Live wire hazard/i }))

    expect(screen.getByText(/Protected Category \(Mandatory Human Review\)/i)).toBeInTheDocument()
    expect(screen.getByLabelText('Require human review')).toBeDisabled()
    expect(screen.getByLabelText('Allow auto-close')).toBeDisabled()
  })
})

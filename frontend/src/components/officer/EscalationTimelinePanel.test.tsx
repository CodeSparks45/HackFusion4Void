import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import * as client from '../../api/operationsClient.ts'
import { EscalationTimelinePanel } from './EscalationTimelinePanel.tsx'

vi.mock('../../api/operationsClient.ts', async (orig) => ({
  ...(await orig<typeof import('../../api/operationsClient.ts')>()),
  fetchCaseTimeline: vi.fn(),
}))

const base: client.CaseTimeline = {
  grievance_id: 'g1',
  status: 'DISPUTED',
  created_at: '2026-12-27T10:00:00Z',
  age_hours: 80.5,
  original_due_at: '2026-12-31T10:00:00Z',
  current_level: 2,
  current_level_label: 'SENIOR_OFFICER',
  current_deadline_at: '2026-12-31T22:00:00Z',
  is_overdue: true,
  needs_human_intervention: true,
  deadlines: [],
  events: [
    { at: '2026-12-27T10:00:00Z', kind: 'CREATED', title: 'Complaint registered', detail: null },
    { at: '2026-12-30T10:00:00Z', kind: 'ESCALATED', title: 'Escalated to SUPERVISOR (citizen dispute)', detail: 'New deadline X.' },
    { at: '2026-12-31T12:00:00Z', kind: 'HUMAN_INTERVENTION', title: 'Flagged for human intervention', detail: null },
  ],
}

describe('EscalationTimelinePanel', () => {
  it('shows every event under one case and the human-intervention flag', async () => {
    vi.mocked(client.fetchCaseTimeline).mockResolvedValue(base)
    render(<EscalationTimelinePanel token="t" grievanceId="g1" />)
    expect(await screen.findByText('Complaint registered')).toBeTruthy()
    expect(screen.getByText('Escalated to SUPERVISOR (citizen dispute)')).toBeTruthy()
    expect(screen.getByText(/Human intervention required/)).toBeTruthy()
    expect(screen.getByText(/Senior officer/)).toBeTruthy()
  })

  it('shows a readable error when the timeline cannot load', async () => {
    vi.mocked(client.fetchCaseTimeline).mockRejectedValue(new Error('Not allowed'))
    render(<EscalationTimelinePanel token="t" grievanceId="g1" />)
    expect(await screen.findByRole('alert')).toBeTruthy()
  })
})

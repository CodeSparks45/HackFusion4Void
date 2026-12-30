import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ToastProvider } from '../ui/index.ts'
import { RepairProofPanel } from './RepairProofPanel.tsx'
import * as client from '../../api/operationsClient.ts'
import type { RepairVerification } from '../../api/operationsClient.ts'

vi.mock('../../api/operationsClient.ts', async (orig) => ({
  ...(await orig<typeof import('../../api/operationsClient.ts')>()),
  fetchLatestRepairVerification: vi.fn(),
  runRepairVerification: vi.fn(),
  fetchRepairReviewQueue: vi.fn(),
  reviewRepairVerification: vi.fn(),
  uploadRepairPhoto: vi.fn(),
}))

const held: RepairVerification = {
  verification_id: 'v1',
  grievance_id: 'g1234567890',
  before_evidence_id: 'b',
  after_evidence_id: 'a',
  status: 'NEEDS_REVIEW',
  summary: 'One photo looks reused.',
  change_summary: null,
  checks: [
    { check: 'LOCATION', label: 'Location', outcome: 'MATCH', detail: 'Within 20 m of the complaint.', blocking: false },
    { check: 'REUSE', label: 'Photo reuse', outcome: 'SUSPICIOUS', detail: 'Matches a photo on another complaint.', blocking: true },
    { check: 'TIME', label: 'Time', outcome: 'UNCERTAIN', detail: 'No timestamp in the photo.', blocking: true },
  ],
  ai_model: null,
  review_decision: null,
  review_note: null,
  reviewed_at: null,
  created_at: '2026-12-30T10:00:00Z',
  holds_resolution: true,
  hold_reason: 'A senior officer must review this evidence before the case is closed.',
  disclaimer: 'This is an automated comparison. It cannot prove that a repair happened.',
}

const after = {
  evidence_id: 'a', grievance_id: 'g1', uploaded_by_user_id: 'u', original_filename: 'after.jpg',
  content_type: 'image/jpeg', size_bytes: 10, sha256: 'x', description: '[AFTER] fixed', created_at: '2026-12-30T10:00:00Z',
}

function mount() {
  return render(
    <ToastProvider>
      <RepairProofPanel token="t" grievanceId="g1234567890" evidence={[after]} onEvidenceAdded={() => {}} />
    </ToastProvider>,
  )
}

describe('RepairProofPanel', () => {
  beforeEach(() => {
    vi.mocked(client.fetchLatestRepairVerification).mockResolvedValue(null)
    vi.mocked(client.fetchRepairReviewQueue).mockResolvedValue({ items: [] })
  })

  it('shows matched, suspicious and uncertain groups after a check', async () => {
    vi.mocked(client.runRepairVerification).mockResolvedValue(held)
    mount()
    fireEvent.click(screen.getByRole('button', { name: 'Check repair' }))
    expect(await screen.findByText('What matched')).toBeTruthy()
    expect(screen.getByText('What looks suspicious')).toBeTruthy()
    expect(screen.getByText('What remains uncertain')).toBeTruthy()
    expect(screen.getByText(/Matches a photo on another complaint/)).toBeTruthy()
    expect(screen.getByText(/senior officer must review/)).toBeTruthy()
  })

  it('disables the check until an after photo exists', () => {
    render(
      <ToastProvider>
        <RepairProofPanel token="t" grievanceId="g1" evidence={[]} onEvidenceAdded={() => {}} />
      </ToastProvider>,
    )
    expect((screen.getByRole('button', { name: 'Check repair' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('requires a note before a senior decision', async () => {
    vi.mocked(client.fetchRepairReviewQueue).mockResolvedValue({ items: [held] })
    const { container } = mount()
    const details = container.querySelector('details') as HTMLDetailsElement
    details.open = true
    fireEvent(details, new Event('toggle'))
    fireEvent.click(await screen.findByRole('button', { name: 'Accept evidence' }))
    expect(await screen.findByText(/at least 5 characters/)).toBeTruthy()
    expect(client.reviewRepairVerification).not.toHaveBeenCalled()
    await waitFor(() => expect(client.fetchRepairReviewQueue).toHaveBeenCalled())
  })
})

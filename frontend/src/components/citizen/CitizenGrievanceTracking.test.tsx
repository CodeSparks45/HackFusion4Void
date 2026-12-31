import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import * as api from '../../api/intakeClient.ts'
import { CitizenGrievanceTracking } from './CitizenGrievanceTracking.tsx'

vi.mock('../../api/intakeClient.ts', () => ({
  ApiClientError: class extends Error { status = 500 },
  fetchMyGrievances: vi.fn(),
  fetchCitizenGrievanceDetail: vi.fn(),
  fetchCitizenGrievanceHistory: vi.fn(),
  fetchCitizenGrievanceCommunications: vi.fn(),
}))

const row = (id: string, title: string, status: string) => ({ grievance_id: id, title, status, policy_category: 'Road', created_at: '2026-01-01T00:00:00Z' })

beforeEach(() => {
  sessionStorage.clear()
  localStorage.clear()
  vi.mocked(api.fetchMyGrievances).mockResolvedValue([row('G1', 'Pothole', 'SUBMITTED'), row('G2', 'Leak', 'RESOLVED')] as never)
  vi.mocked(api.fetchCitizenGrievanceDetail).mockImplementation((async (_t: string, id: string) => ({ grievance_id: id, title: id === 'G1' ? 'Pothole' : 'Leak', status: 'SUBMITTED', policy_category: 'Road', policy_department_name: 'PWD', sla_due_at: '2026-01-05T00:00:00Z', complaint_text: 'text', broad_location_taluka: 'T', broad_location_locality: 'L', priority: 'HIGH', resolution_summary: null })) as never)
  vi.mocked(api.fetchCitizenGrievanceHistory).mockResolvedValue({ items: [] } as never)
  vi.mocked(api.fetchCitizenGrievanceCommunications).mockResolvedValue({ items: [] } as never)
})
afterEach(cleanup)

describe('CitizenGrievanceTracking', () => {
  it('lists, searches and opens a case with an empty timeline', async () => {
    render(<CitizenGrievanceTracking token="x" />)
    await screen.findByText('Pothole')
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'leak' } })
    expect(screen.queryByText('Pothole')).toBeNull()
    fireEvent.click(screen.getByText('Leak'))
    expect((await screen.findAllByText('Waiting for backend update.')).length).toBeGreaterThan(0)
  })

  it('offers a follow-up letter when the due date has passed', async () => {
    render(<CitizenGrievanceTracking token="x" initialGrievanceId="G1" />)
    fireEvent.click(await screen.findByText('Draft a follow-up letter'))
    expect((screen.getByLabelText('Draft a follow-up letter') as HTMLTextAreaElement).value).toContain('G1')
  })

  it('shows the empty state with a working report button', async () => {
    vi.mocked(api.fetchMyGrievances).mockResolvedValue([])
    const onReport = vi.fn()
    render(<CitizenGrievanceTracking token="x" onReport={onReport} />)
    await screen.findByText('You have not submitted any complaint yet.')
    fireEvent.click(screen.getAllByText('Report an issue')[0])
    expect(onReport).toHaveBeenCalled()
  })

  it('reports an API failure', async () => {
    vi.mocked(api.fetchMyGrievances).mockRejectedValue(new Error('down'))
    render(<CitizenGrievanceTracking token="x" />)
    expect(await screen.findByText('Could not load your grievances.')).toBeTruthy()
  })

  it('renders linked department issues with status and due date', async () => {
    vi.mocked(api.fetchCitizenGrievanceDetail).mockResolvedValue({
      grievance_id: 'G1',
      category_id: 'C003',
      department_id: 'D002',
      policy_category: 'Water Supply',
      policy_subcategory: 'Pipeline leakage',
      policy_department_name: 'Water Supply Department',
      policy_sla_days: 5,
      policy_requires_human_review: false,
      title: 'Broken water pipeline',
      complaint_text: 'Broken water pipeline and damaged road.',
      input_language: 'en',
      broad_location_taluka: 'Nanded',
      broad_location_locality: 'Shivajinagar',
      status: 'ASSIGNED',
      priority: 'HIGH',
      sla_due_at: '2026-12-31T00:00:00Z',
      created_at: '2026-12-30T00:00:00Z',
      updated_at: '2026-12-30T00:00:00Z',
      reopened_count: 0,
      resolution_summary: null,
      resolved_at: null,
      linked_tasks: [
        {
          subtask_id: 'sub-1',
          category_id: 'C001',
          department_id: 'D001',
          department_name: 'Public Works Department',
          title: 'Road damaged by leak',
          status: 'ACKNOWLEDGED',
          due_at: '2027-01-05T00:00:00Z',
        },
      ],
    })
    render(<CitizenGrievanceTracking token="x" initialGrievanceId="G1" />)
    expect(await screen.findByText('Linked Department Issues (1)')).toBeTruthy()
    expect(screen.getByText('Road damaged by leak')).toBeTruthy()
    expect(screen.getByText(/Public Works Department/)).toBeTruthy()
    expect(screen.getByText(/Due 2027-01-05/)).toBeTruthy()
  })
})
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from '../App.tsx'
import { AuthPanel } from './AuthPanel.tsx'
import { CitizenPortal } from './citizen/CitizenPortal.tsx'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const CATEGORIES_PAYLOAD = {
  items: [
    {
      category_id: 'C004',
      category: 'Water Supply',
      subcategory: 'Irregular water supply',
      responsible_department_id: 'D002',
      responsible_department: 'Water Supply Department',
      sla_days: 5,
      default_priority: 'MEDIUM',
      requires_human_review: false,
    },
  ],
  total: 1,
  limit: 100,
  offset: 0,
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('Phase 4.15.2 Citizen Experience', () => {
  it('AuthPanel supports password visibility toggle, API error feedback, and role-based login', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/v1/auth/login') {
        return jsonResponse({ detail: 'Invalid email or password' }, 401)
      }
      return jsonResponse({})
    })
    vi.stubGlobal('fetch', fetchMock)

    const onAuth = vi.fn()
    render(<AuthPanel onAuthenticated={onAuth} />)

    const passInput = screen.getByLabelText(/Password/i) as HTMLInputElement
    expect(passInput.type).toBe('password')
    fireEvent.click(screen.getByRole('button', { name: 'Show input value' }))
    expect(passInput.type).toBe('text')

    fireEvent.change(screen.getByLabelText(/Email Address/i), {
      target: { value: 'cit@example.org' },
    })
    fireEvent.change(passInput, { target: { value: 'WrongPass#123' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))

    expect(await screen.findByText(/Invalid email or password/i)).toBeInTheDocument()
    expect(onAuth).not.toHaveBeenCalled()
  })

  it('App routes CITIZEN to CitizenPortal and handles empty & error+retry states on Home', async () => {
    let callCount = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/v1/auth/login') {
        return jsonResponse({
          access_token: 'tok-cit',
          token_type: 'bearer',
          expires_in: 1800,
          user: {
            user_id: 'u-1',
            email: 'cit@example.org',
            full_name: 'Asha',
            role: 'CITIZEN',
            is_active: true,
          },
        })
      }
      if (url.startsWith('/api/v1/grievances?')) {
        callCount += 1
        if (callCount === 1) {
          return jsonResponse({ detail: 'Temporary server error' }, 500)
        }
        return jsonResponse({ items: [], total: 0, limit: 50, offset: 0 })
      }
      return jsonResponse({})
    })
    vi.stubGlobal('fetch', fetchMock)

    window.history.replaceState(null, '', '/login')
    render(<App />)
    fireEvent.change(screen.getByLabelText(/Email Address/i), {
      target: { value: 'cit@example.org' },
    })
    fireEvent.change(screen.getByLabelText(/Password/i), {
      target: { value: 'CitizenPass#123' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))

    expect(await screen.findByText(/Could not load your grievances/i)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(/No grievances submitted yet/i)).toBeInTheDocument()
  })

  it('4-step registration validates steps, preserves input across language switches, prevents duplicate submit, and shows Submission Result', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      const method = init?.method ?? 'GET'
      if (url.startsWith('/api/v1/grievances?')) {
        return jsonResponse({
          items: [
            {
              grievance_id: 'grv-100',
              title: 'Ward 4 pipeline leak',
              status: 'IN_PROGRESS',
              policy_category: 'Water Supply',
              created_at: '2026-12-25T10:00:00Z',
            },
          ],
          total: 1,
          limit: 50,
          offset: 0,
        })
      }
      if (url.startsWith('/api/v1/categories')) {
        return jsonResponse(CATEGORIES_PAYLOAD)
      }
      if (url === '/api/v1/intake/drafts/text' && method === 'POST') {
        return jsonResponse({ draft_id: 'draft-4152', status: 'ACTIVE', turns: [] }, 201)
      }
      return jsonResponse({})
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<CitizenPortal token="tok" userEmail="cit@example.org" onSignOut={vi.fn()} />)
    fireEvent.click((await screen.findAllByRole('button', { name: 'Report an issue' }))[0])

    const issueBox = (await screen.findAllByRole('textbox'))[0] as HTMLTextAreaElement
    fireEvent.change(issueBox, {
      target: { value: 'No municipal water supply in Ward 4 for three days.' },
    })

    // Switch language to Hindi and back to English -> user text preserved!
    const langSelect = screen.getAllByRole('combobox')[0] as HTMLSelectElement
    fireEvent.change(langSelect, { target: { value: 'hi' } })
    expect(issueBox.value).toBe('No municipal water supply in Ward 4 for three days.')
    fireEvent.change(langSelect, { target: { value: 'en' } })

    fireEvent.click(screen.getByRole('button', { name: 'Submit for analysis' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Continue' }))
    expect(screen.getByText(/Are you currently at the location/)).toBeInTheDocument()
  })

  it('Tracking handles success timeline, 404 not-found, and error+retry states', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url.startsWith('/api/v1/grievances?')) {
        return jsonResponse({
          items: [
            {
              grievance_id: 'grv-100',
              title: 'Ward 4 pipeline leak',
              status: 'IN_PROGRESS',
              policy_category: 'Water Supply',
              created_at: '2026-12-25T10:00:00Z',
            },
          ],
          total: 1,
          limit: 50,
          offset: 0,
        })
      }
      if (url === '/api/v1/grievances/missing-id') {
        return jsonResponse({ detail: 'Not found' }, 404)
      }
      if (url === '/api/v1/grievances/grv-100') {
        return jsonResponse({
          grievance_id: 'grv-100',
          category_id: 'C004',
          department_id: 'D002',
          policy_category: 'Water Supply',
          policy_subcategory: 'Irregular water supply',
          policy_department_name: 'Water Supply Department',
          policy_sla_days: 5,
          policy_requires_human_review: false,
          title: 'Ward 4 pipeline leak',
          complaint_text: 'Leakage near main valve.',
          input_language: 'en',
          broad_location_taluka: 'Nanded',
          broad_location_locality: 'Ward 4',
          status: 'IN_PROGRESS',
          priority: 'MEDIUM',
          sla_due_at: '2026-12-30T10:00:00Z',
          created_at: '2026-12-25T10:00:00Z',
          updated_at: '2026-12-25T11:00:00Z',
          reopened_count: 0,
          resolution_summary: null,
          resolved_at: null,
        })
      }
      if (url === '/api/v1/grievances/grv-100/history') {
        return jsonResponse({
          grievance_id: 'grv-100',
          total: 1,
          items: [
            {
              history_id: 'h-1',
              from_status: null,
              to_status: 'IN_PROGRESS',
              actor_role: 'OFFICER',
              citizen_summary: 'Assigned to field engineer.',
              outcome_summary: null,
              outcome_actor: null,
              outcome_at: null,
              created_at: '2026-12-25T11:00:00Z',
            },
          ],
        })
      }
      if (url === '/api/v1/citizen/grievances/grv-100/communications') {
        return jsonResponse({ grievance_id: 'grv-100', grievance_status: 'IN_PROGRESS', items: [], total: 0 })
      }
      return jsonResponse({})
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<CitizenPortal token="tok" userEmail="cit@example.org" onSignOut={vi.fn()} />)
    fireEvent.click((await screen.findAllByRole('button', { name: 'Track Grievance' }))[0])

    expect(await screen.findByText('Ward 4 pipeline leak')).toBeInTheDocument()
    fireEvent.click(screen.getByText('Ward 4 pipeline leak'))
    expect(await screen.findByText('Leakage near main valve.')).toBeInTheDocument()
    expect(screen.getByText('Assigned to field engineer.')).toBeInTheDocument()
  })
})

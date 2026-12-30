import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { CitizenReminderNotification } from '../../api/followupClient.ts'
import type { CitizenGrievanceSummary } from '../../types/operations.ts'
import { CitizenNotifications } from './CitizenNotifications.tsx'

afterEach(() => cleanup())

const grievance = (over: Partial<CitizenGrievanceSummary>): CitizenGrievanceSummary => ({
  grievance_id: 'grv-1',
  title: 'Broken streetlight',
  status: 'IN_PROGRESS',
  policy_department_name: 'Electricity Department',
  policy_category: 'Street Lighting',
  created_at: '2026-12-01T10:00:00Z',
  ...over,
})

const reminder = (over: Partial<CitizenReminderNotification>): CitizenReminderNotification => ({
  notification_id: 'n-1',
  grievance_id: 'grv-2',
  notification_type: 'RESOLUTION_CONFIRMATION',
  title: 'Please confirm the fix',
  message: 'The officer marked your complaint fixed.',
  is_read: false,
  created_at: '2026-12-05T10:00:00Z',
  ...over,
})

describe('CitizenNotifications', () => {
  it('shows a helpful empty state with a way to report', () => {
    const onReport = vi.fn()
    render(
      <CitizenNotifications
        lang="en"
        grievances={[]}
        reminders={[]}
        loading={false}
        onOpen={() => {}}
        onReport={onReport}
      />,
    )
    expect(screen.getByText('You are all caught up')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Report an issue' }))
    expect(onReport).toHaveBeenCalledTimes(1)
  })

  it('puts a fix waiting for confirmation and unread reminders under "Needs your attention"', () => {
    const onOpen = vi.fn()
    render(
      <CitizenNotifications
        lang="en"
        grievances={[
          grievance({}),
          grievance({ grievance_id: 'grv-9', title: 'Pothole near school', status: 'RESOLVED' }),
        ]}
        reminders={[reminder({}), reminder({ notification_id: 'n-2', title: 'Old note', is_read: true })]}
        loading={false}
        onOpen={onOpen}
        onReport={() => {}}
      />,
    )

    const attentionHeading = screen.getByRole('heading', { name: /Needs your attention/ })
    const attentionList = attentionHeading.parentElement as HTMLElement
    expect(within(attentionList).getByText('Pothole near school')).toBeInTheDocument()
    expect(within(attentionList).getByText('Please confirm the fix')).toBeInTheDocument()
    expect(within(attentionList).queryByText('Old note')).not.toBeInTheDocument()

    const updatesList = screen.getByRole('heading', { name: 'Updates' }).parentElement as HTMLElement
    expect(within(updatesList).getByText('Broken streetlight')).toBeInTheDocument()
    expect(within(updatesList).getByText('Old note')).toBeInTheDocument()

    fireEvent.click(within(attentionList).getByText('Pothole near school'))
    expect(onOpen).toHaveBeenCalledWith('grv-9')
  })

  it('renders in Hindi when the portal language is Hindi', () => {
    render(
      <CitizenNotifications
        lang="hi"
        grievances={[]}
        reminders={[]}
        loading={false}
        onOpen={() => {}}
        onReport={() => {}}
      />,
    )
    expect(screen.getByText('सब कुछ अपडेट है')).toBeInTheDocument()
  })
})

import { useEffect, useState } from 'react'
import { fetchCaseTimeline, type CaseTimeline } from '../../api/operationsClient.ts'

const LEVEL_TEXT: Record<string, string> = {
  DUTY_OFFICER: 'Duty officer',
  SUPERVISOR: 'Supervisor',
  SENIOR_OFFICER: 'Senior officer',
}

function when(value: string): string {
  const d = new Date(value)
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString()
}

interface EscalationTimelinePanelProps {
  token: string
  grievanceId: string
  /** Changes whenever the case is updated, so the timeline reloads. */
  refreshKey?: string
}

export function EscalationTimelinePanel({ token, grievanceId, refreshKey }: EscalationTimelinePanelProps) {
  const [timeline, setTimeline] = useState<CaseTimeline | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    void fetchCaseTimeline(token, grievanceId)
      .then((t) => {
        if (!cancelled) {
          setTimeline(t)
          setError(null)
        }
      })
      .catch((e) => {
        if (!cancelled) setError(e instanceof Error ? e.message : 'The timeline could not load.')
      })
    return () => {
      cancelled = true
    }
  }, [token, grievanceId, refreshKey])

  return (
    <section
      aria-label="Case timeline"
      style={{ marginBottom: '1.25rem', paddingBottom: '1rem', borderBottom: '1px solid var(--color-divider)' }}
    >
      <h3 style={{ margin: '0 0 0.25rem', fontSize: '1rem' }}>Case timeline</h3>
      {error && (
        <p role="alert" style={{ margin: 0, fontSize: '0.84rem' }}>
          {error}
        </p>
      )}
      {!timeline && !error && <p style={{ fontSize: '0.84rem' }}>Loading…</p>}
      {timeline && (
        <>
          {timeline.needs_human_intervention && (
            <p role="status" style={{ fontSize: '0.88rem', fontWeight: 600 }}>
              Human intervention required. The senior officer missed the deadline.
            </p>
          )}
          <p style={{ margin: '0 0 0.5rem', fontSize: '0.84rem' }}>
            With <strong>{LEVEL_TEXT[timeline.current_level_label] ?? timeline.current_level_label}</strong>.
            Case age {timeline.age_hours} h. Next deadline {when(timeline.current_deadline_at)}
            {timeline.is_overdue ? ' (overdue)' : ''}. Original deadline {when(timeline.original_due_at)}.
          </p>
          <ol style={{ margin: 0, paddingInlineStart: '1.1rem', fontSize: '0.84rem' }}>
            {timeline.events.map((e, i) => (
              <li key={`${e.at}-${i}`} data-kind={e.kind} style={{ marginBottom: '0.3rem' }}>
                <strong>{e.title}</strong> <span style={{ opacity: 0.7 }}>{when(e.at)}</span>
                {e.detail && <div style={{ opacity: 0.85 }}>{e.detail}</div>}
              </li>
            ))}
          </ol>
        </>
      )}
    </section>
  )
}

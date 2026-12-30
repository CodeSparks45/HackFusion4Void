/** Shared status helpers for the citizen portal screens. */

export type StatusBucket = 'active' | 'resolved' | 'action'

/** RESOLVED means "officer says fixed, waiting for the citizen to confirm", so it needs action. */
export function classifyBucket(status?: string): StatusBucket {
  const s = (status ?? '').toUpperCase()
  if (s === 'RESOLVED') return 'action'
  if (s === 'CLOSED' || s === 'AUTO_RESOLVED' || s === 'REJECTED') return 'resolved'
  return 'active'
}

/** 0 = submitted, 1 = in review, 2 = assigned / in progress, 3 = resolved. */
export function getTimelineStepIndex(status?: string): number {
  const s = (status ?? '').toUpperCase()
  if (s === 'RESOLVED' || s === 'CLOSED' || s === 'AUTO_RESOLVED') return 3
  if (s.includes('PROGRESS') || s.includes('ASSIGN') || s.includes('REOPEN') || s === 'DISPUTED') return 2
  if (s.includes('REVIEW') || s.includes('TRIAGE') || s.includes('HUMAN')) return 1
  return 0
}

export function formatDate(iso?: string | null): string | null {
  if (!iso) return null
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) return null
  return parsed.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: '2-digit' })
}

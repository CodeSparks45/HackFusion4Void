import type { Row } from '../../api/adminClient.ts'

export type AdminMainSection =
  | 'Overview'
  | 'Reviews & Comms'
  | 'Officer & User Management'
  | 'Grievance Operations'
  | 'AI Intelligence & Control'
  | 'Security & Audit'
  | 'Configuration & Analytics'
  | 'Operations & AI'

export const safeText = (v: unknown): string => {
  if (v === null || v === undefined || v === '') return '—'
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

export const idOf = (r: Row, key: string): string => String(r[key] ?? r.id ?? '')

export function isSensitiveField(fieldName: string): boolean {
  return /password|token|secret|api_key|hash|authorization/i.test(fieldName)
}

export function exportCsv(filename: string, rows: Row[], cols: string[]): void {
  const safeCols = cols.filter((c) => !isSensitiveField(c))
  const cell = (v: unknown) =>
    `"${safeText(v).replace(/^[=+\-@]/, "'$&").replace(/"/g, '""')}"`
  const body = [
    safeCols,
    ...rows.map((r) => safeCols.map((c) => r[c])),
  ]
    .map((line) => line.map(cell).join(','))
    .join('\n')
  const url = URL.createObjectURL(new Blob([body], { type: 'text/csv' }))
  Object.assign(document.createElement('a'), { href: url, download: `${filename}.csv` }).click()
  URL.revokeObjectURL(url)
}

export function formatIsoDate(value: unknown): string {
  if (!value) return '—'
  const d = new Date(String(value))
  return Number.isNaN(d.getTime()) ? String(value) : d.toLocaleString()
}

/** One source of truth for the retrieval mode shown anywhere in the admin UI. */
export function ragStatus(diag: Row | null): { label: string; tone: 'ok' | 'warn' | 'muted'; reason: string } {
  const mode = String(diag?.retrieval_mode ?? '').toUpperCase()
  const reason = mode ? mode.replaceAll('_', ' ').toLowerCase() : 'diagnostics not available'
  if (!mode) return { label: 'Unknown', tone: 'muted', reason }
  if (mode.includes('KEYWORD')) return { label: 'Keyword fallback', tone: 'warn', reason }
  if (mode.includes('HYBRID')) return { label: 'Hybrid', tone: 'ok', reason }
  if (mode.includes('VECTOR')) return { label: 'Vector', tone: 'ok', reason }
  return { label: 'Other', tone: 'muted', reason }
}

/** Display only: a "*_FAILED" action recorded as SUCCESS is shown as a warning. */
export function auditOutcome(row: Row): { label: string; className: string; title: string } {
  const outcome = String(row.outcome ?? '')
  if (outcome === 'DENIED' || outcome === 'FAILURE') return { label: outcome, className: 'ad-badge-danger', title: '' }
  if (outcome === 'SUCCESS' && /_FAIL(ED|URE)$/.test(String(row.action))) {
    return { label: 'WARNING', className: 'ad-badge-warn', title: 'Recorded as SUCCESS, but the action reports a failed check' }
  }
  return { label: safeText(row.outcome), className: '', title: '' }
}

export function grievanceLabel(g: Row, categories: Row[]): string {
  const category = categories.find((c) => String(c.category_id) === String(g.category_id))
  return [
    `${String(g.grievance_id).slice(0, 8)}…`,
    String(category?.category ?? g.category_id ?? 'No category'),
    g.title ? String(g.title) : '',
    String(g.status ?? ''),
  ]
    .filter(Boolean)
    .join(' · ')
}
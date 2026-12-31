import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  dispatchMockEscalation,
  fetchOfficerDashboard,
  fetchOfficerHandover,
  fetchOfficerPins,
  fetchOperationalGrievanceDetail,
  fetchOperationalGrievances,
  fetchSlaAlerts,
  pinOfficerGrievance,
  unpinOfficerGrievance,
  type OfficerDashboardMetrics,
} from '../../api/operationsClient.ts'
import type {
  OperationalGrievanceDetail,
  OperationalGrievanceListItem,
  SlaAlertItem,
} from '../../types/operations.ts'
import { LanguageSelector, ToastProvider } from '../ui/index.ts'
import { OfficerGrievanceDetailPanel } from './OfficerGrievanceDetailPanel.tsx'
import { OfficerIdCard } from './OfficerIdCard.tsx'
import {
  fetchRoutingNotifications,
  markRoutingNotificationRead,
  type SystemNotificationItem,
} from '../../api/routingClient.ts'
import { SilentCitizenPanel } from '../SilentCitizenPanel.tsx'
import './officer.css'
import './OfficerPortal.css'

const DONE = ['RESOLVED', 'CLOSED', 'REJECTED']
const LANES = [
  { id: 'late', name: 'Overdue', max: 0 },
  { id: 'today', name: 'Next 24 hours', max: 24 },
  { id: 'soon', name: '1 to 3 days', max: 72 },
  { id: 'later', name: 'Later', max: Infinity },
] as const

const VIEWS = ['Desk', 'All cases', 'Disputed', 'Pinned', 'Handover', 'Notifications', 'Profile'] as const
type View = (typeof VIEWS)[number]

const hoursLeft = (iso: string, now: number) => (Date.parse(iso) - now) / 36e5

function clock(hours: number) {
  if (Number.isNaN(hours)) return 'No due date'
  const a = Math.abs(hours)
  const text =
    a >= 48 ? `${Math.floor(a / 24)}d` : a >= 1 ? `${Math.floor(a)}h` : `${Math.ceil(a * 60)}m`
  return hours < 0 ? `${text} over` : `${text} left`
}

function smartScore(c: OperationalGrievanceListItem, now: number): number {
  const prioWeight: Record<string, number> = { CRITICAL: 40, HIGH: 30, MEDIUM: 15, LOW: 5 }
  const h = hoursLeft(c.sla_due_at, now)
  const slaScore = Number.isNaN(h) ? 0 : h < 0 ? 50 : h < 24 ? 35 : h < 72 ? 15 : 0
  const disputeBonus = c.status === 'DISPUTED' ? 20 : 0
  const reopenBonus = Math.min(c.reopened_count * 10, 20)
  return (prioWeight[c.priority] ?? 0) + slaScore + disputeBonus + reopenBonus
}

function readStorageArray(key: string): string[] {
  try {
    const parsed = JSON.parse(localStorage.getItem(key) ?? '[]')
    return Array.isArray(parsed) ? parsed : []
  } catch {
    return []
  }
}

function writeStorageArray(key: string, value: string[]) {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    /* storage unavailable */
  }
}

function displayNameFromEmail(email: string): string {
  const local = email.split('@')[0] ?? 'Officer'
  const cleaned = local.replace(/[._-]+/g, ' ').trim()
  if (!cleaned) return 'Officer'
  return cleaned
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

function initialsFromName(name: string): string {
  const parts = name.trim().split(/\s+/)
  return ((parts[0]?.[0] ?? 'O') + (parts[1]?.[0] ?? '')).toUpperCase()
}

export function OfficerPortal({
  token,
  userEmail,
  role = 'OFFICER',
  onSignOut,
}: {
  token: string
  userEmail: string
  role?: 'OFFICER' | 'ADMIN'
  onSignOut: () => void
}) {
  const [cases, setCases] = useState<OperationalGrievanceListItem[]>([])
  const [alerts, setAlerts] = useState<SlaAlertItem[]>([])
  const [serverNotifs, setServerNotifs] = useState<SystemNotificationItem[]>([])
  const [dashboard, setDashboard] = useState<OfficerDashboardMetrics | null>(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [view, setView] = useState<View>('Desk')
  const [layoutMode, setLayoutMode] = useState<'grid' | 'table'>('table')
  const [density, setDensity] = useState<'comfortable' | 'compact'>(() => {
    try {
      return localStorage.getItem('ofc-density') === 'compact' ? 'compact' : 'comfortable'
    } catch {
      return 'comfortable'
    }
  })
  const [query, setQuery] = useState('')
  const [priorityFilter, setPriorityFilter] = useState('ALL')
  const [statusFilter, setStatusFilter] = useState('ALL')
  const [categoryFilter, setCategoryFilter] = useState('ALL')
  const [riskFilter, setRiskFilter] = useState('ALL')
  const [reopenedOnly, setReopenedOnly] = useState(false)
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [sortBy, setSortBy] = useState<'smart' | 'sla' | 'priority' | 'created' | 'updated'>('smart')
  const [page, setPage] = useState(0)
  const [pins, setPins] = useState<string[]>(() => readStorageArray('ofc-pins'))
  const [readAlertIds, setReadAlertIds] = useState<string[]>(() => readStorageArray('ofc-read-alerts'))
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [now, setNow] = useState(() => Date.now())
  const [openId, setOpenId] = useState<string | null>(null)
  const [detail, setDetail] = useState<OperationalGrievanceDetail | null>(null)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [confirm, setConfirm] = useState(false)
  const [mobileNavOpen, setMobileNavOpen] = useState(false)
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [paletteQuery, setPaletteQuery] = useState('')
  const [exporting, setExporting] = useState(false)
  const [lastUpdated, setLastUpdated] = useState<string>('')
  const search = useRef<HTMLInputElement>(null)
  const request = useRef('')

  const officerName = useMemo(() => displayNameFromEmail(userEmail), [userEmail])
  const officerInitials = useMemo(() => initialsFromName(officerName), [officerName])

  const changeDensity = (next: 'comfortable' | 'compact') => {
    setDensity(next)
    try {
      localStorage.setItem('ofc-density', next)
    } catch {
      /* storage unavailable */
    }
  }

  const load = useCallback(
    async (silent = false) => {
      if (silent) setRefreshing(true)
      try {
        const [queue, sla, dashRes, pinRes, notifRes] = await Promise.all([
          fetchOperationalGrievances(token, 'OFFICER'),
          fetchSlaAlerts(token),
          fetchOfficerDashboard(token).catch(() => null),
          fetchOfficerPins(token).catch(() => null),
          fetchRoutingNotifications(token).catch(() => ({ items: [] as SystemNotificationItem[], unread_count: 0 })),
        ])
        setCases(queue.items)
        setAlerts(sla.items)
        setServerNotifs(Array.isArray(notifRes.items) ? notifRes.items : [])
        if (dashRes) setDashboard(dashRes)
        if (pinRes) {
          setPins(pinRes.grievance_ids)
          writeStorageArray('ofc-pins', pinRes.grievance_ids)
        }
        setError('')
        setLastUpdated(new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }))
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Could not load your cases.')
      } finally {
        setNow(Date.now())
        setLoading(false)
        setRefreshing(false)
      }
    },
    [token],
  )

  const open = useCallback(
    async (id: string) => {
      request.current = id
      setOpenId(id)
      setDetail(null)
      setDetailError(null)
      setConfirm(false)
      try {
        const d = await fetchOperationalGrievanceDetail(token, 'OFFICER', id)
        if (request.current === id) setDetail(d)
      } catch (err) {
        if (request.current === id) {
          setDetailError(err instanceof Error ? err.message : 'Could not open the case.')
        }
      }
    },
    [token],
  )

  const close = () => {
    request.current = ''
    setOpenId(null)
  }

  useEffect(() => {
    void Promise.resolve().then(() => load())
    const id = setInterval(() => void load(true), 60000)
    return () => clearInterval(id)
  }, [load])

  const alertFor = useCallback(
    (id: string) => alerts.find((a) => a.grievance_id === id),
    [alerts],
  )

  const titleOf = useCallback(
    (c: OperationalGrievanceListItem) =>
      alertFor(c.grievance_id)?.title ?? `${c.policy_category}: ${c.policy_subcategory}`,
    [alertFor],
  )

  const riskOf = useCallback(
    (c: OperationalGrievanceListItem) => {
      const a = alertFor(c.grievance_id)
      if (a) return a.risk_level
      const h = hoursLeft(c.sla_due_at, now)
      if (DONE.includes(c.status)) return 'NORMAL'
      if (h < 0) return 'BREACHED'
      if (h < 24) return 'AT_RISK'
      return 'NORMAL'
    },
    [alertFor, now],
  )

  const categories = useMemo(
    () => Array.from(new Set(cases.map((c) => c.policy_category).filter(Boolean))).sort(),
    [cases],
  )

  const departments = useMemo(
    () => Array.from(new Set(cases.map((c) => c.policy_department_name).filter(Boolean))),
    [cases],
  )

  const byDue = useMemo(() => {
    const prioRank: Record<string, number> = { CRITICAL: 4, HIGH: 3, MEDIUM: 2, LOW: 1 }
    return [...cases].sort((a, b) => {
      if (sortBy === 'smart') return smartScore(b, now) - smartScore(a, now)
      if (sortBy === 'priority') return (prioRank[b.priority] ?? 0) - (prioRank[a.priority] ?? 0)
      if (sortBy === 'created') return Date.parse(b.created_at) - Date.parse(a.created_at)
      if (sortBy === 'updated') return Date.parse(b.updated_at) - Date.parse(a.updated_at)
      return Date.parse(a.sla_due_at) - Date.parse(b.sla_due_at)
    })
  }, [cases, sortBy, now])

  const active = useMemo(() => byDue.filter((c) => !DONE.includes(c.status)), [byDue])

  const q = query.trim().toLowerCase()
  const match = useCallback(
    (c: OperationalGrievanceListItem) => {
      if (priorityFilter !== 'ALL' && c.priority !== priorityFilter) return false
      if (statusFilter !== 'ALL' && c.status !== statusFilter) return false
      if (categoryFilter !== 'ALL' && c.policy_category !== categoryFilter) return false
      if (riskFilter !== 'ALL' && riskOf(c) !== riskFilter) return false
      if (reopenedOnly && c.reopened_count <= 0) return false
      if (dateFrom) {
        const fromMs = Date.parse(`${dateFrom}T00:00:00`)
        if (Date.parse(c.created_at) < fromMs) return false
      }
      if (dateTo) {
        const toMs = Date.parse(`${dateTo}T23:59:59`)
        if (Date.parse(c.created_at) > toMs) return false
      }
      if (!q) return true
      return `${titleOf(c)} ${c.grievance_id} ${c.policy_category} ${
        alertFor(c.grievance_id)?.broad_location_taluka ?? ''
      }`
        .toLowerCase()
        .includes(q)
    },
    [priorityFilter, statusFilter, categoryFilter, riskFilter, reopenedOnly, riskOf, dateFrom, dateTo, q, titleOf, alertFor],
  )

  const baseForView =
    view === 'All cases'
      ? byDue
      : view === 'Disputed'
        ? byDue.filter((c) => c.status === 'DISPUTED')
        : view === 'Pinned'
          ? byDue.filter((c) => pins.includes(c.grievance_id))
          : active

  const shown = baseForView.filter(match)
  const pageSize = 18
  const pagedShown = view === 'Desk' ? shown : shown.slice(page * pageSize, (page + 1) * pageSize)

  const next = useMemo(() => {
    if (!active.length) return undefined
    return [...active].sort((a, b) => smartScore(b, now) - smartScore(a, now))[0]
  }, [active, now])

  const overdueCases = active.filter((c) => hoursLeft(c.sla_due_at, now) < 0)
  const dueSoonCases = active.filter((c) => {
    const h = hoursLeft(c.sla_due_at, now)
    return h >= 0 && h < 24
  })
  const reopenedCases = cases.filter((c) => c.reopened_count > 0)
  const late = dashboard ? dashboard.overdue_count : overdueCases.length
  const disputedCases = cases.filter((c) => c.status === 'DISPUTED')
  const disputed = dashboard ? dashboard.disputed_count : disputedCases.length
  const pinnedCases = byDue.filter((c) => pins.includes(c.grievance_id))
  const current = openId ? alertFor(openId) : undefined

  const recentActivity = useMemo(() => {
    return [...cases]
      .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))
      .slice(0, 6)
      .map((c) => ({
        id: c.grievance_id,
        title: titleOf(c),
        status: c.status,
        updatedAt: c.updated_at,
        reopened: c.reopened_count,
      }))
  }, [cases, titleOf])

  const notifications = useMemo(() => {
    const list: Array<{
      id: string
      serverNotifId?: string
      serverRead?: boolean
      grievanceId: string
      kind: 'BREACHED' | 'AT_RISK' | 'DISPUTED' | 'REOPENED' | 'ADMIN'
      title: string
      detail: string
      time: string
    }> = []
    for (const sn of serverNotifs) {
      if (!sn.grievance_id) continue
      list.push({
        id: `srv-${sn.notification_id}`,
        serverNotifId: sn.notification_id,
        serverRead: sn.is_read,
        grievanceId: sn.grievance_id,
        kind:
          sn.notification_type === 'CITIZEN_DISPUTE'
            ? 'DISPUTED'
            : sn.notification_type === 'ADMIN_MESSAGE_TO_OFFICER' || sn.notification_type === 'REPAIR_REVIEW_DECISION'
              ? 'ADMIN'
              : 'REOPENED',
        title: sn.title,
        detail: sn.message,
        time: sn.created_at,
      })
    }
    for (const a of alerts) {
      if (a.risk_level === 'BREACHED' || a.risk_level === 'HIGH_BREACH_RISK' || a.risk_level === 'AT_RISK') {
        list.push({
          id: `sla-${a.grievance_id}`,
          grievanceId: a.grievance_id,
          kind: a.risk_level === 'BREACHED' ? 'BREACHED' : 'AT_RISK',
          title: a.risk_level === 'BREACHED' ? 'SLA Breached' : 'SLA Approaching',
          detail: `${a.title} — ${a.recommended_action}`,
          time: a.sla_due_at,
        })
      }
    }
    for (const c of cases) {
      if (c.status === 'DISPUTED') {
        list.push({
          id: `disp-${c.grievance_id}`,
          grievanceId: c.grievance_id,
          kind: 'DISPUTED',
          title: 'Citizen Dispute Pending',
          detail: `${titleOf(c)} requires reinvestigation.`,
          time: c.updated_at,
        })
      } else if (c.reopened_count > 0 && !DONE.includes(c.status)) {
        list.push({
          id: `reopen-${c.grievance_id}`,
          grievanceId: c.grievance_id,
          kind: 'REOPENED',
          title: 'Case Reopened',
          detail: `${titleOf(c)} (reopened ${c.reopened_count}×).`,
          time: c.updated_at,
        })
      }
    }
    return list
  }, [alerts, cases, serverNotifs, titleOf])

  const unreadCount = notifications.filter(
    (n) => (n.serverNotifId ? !n.serverRead && !readAlertIds.includes(n.id) : !readAlertIds.includes(n.id)),
  ).length

  const markRead = (ids: string[]) => {
    const serverIds = notifications
      .filter((n) => ids.includes(n.id) && n.serverNotifId && !n.serverRead)
      .map((n) => n.serverNotifId!)
    for (const sid of serverIds) {
      void markRoutingNotificationRead(token, sid).catch(() => {})
    }
    if (serverIds.length > 0) {
      setServerNotifs((prev) =>
        prev.map((sn) => (serverIds.includes(sn.notification_id) ? { ...sn, is_read: true } : sn)),
      )
    }
    setReadAlertIds((prev) => {
      const nextIds = Array.from(new Set([...prev, ...ids]))
      writeStorageArray('ofc-read-alerts', nextIds)
      return nextIds
    })
  }

  const attentionItems = useMemo(() => {
    const items: Array<{
      item: OperationalGrievanceListItem
      reason: string
      severity: 'critical' | 'warn' | 'info'
      recommendEscalate: boolean
    }> = []
    for (const c of active) {
      const h = hoursLeft(c.sla_due_at, now)
      const alert = alertFor(c.grievance_id)
      const recommendEscalate =
        Boolean(alert) &&
        (alert?.risk_level === 'BREACHED' || alert?.risk_level === 'HIGH_BREACH_RISK') &&
        !alert?.has_active_escalation

      if (h < 0) {
        items.push({ item: c, reason: 'Overdue SLA deadline', severity: 'critical', recommendEscalate })
      } else if (c.status === 'DISPUTED') {
        items.push({ item: c, reason: 'Citizen dispute pending review', severity: 'warn', recommendEscalate })
      } else if (h >= 0 && h < 24) {
        items.push({ item: c, reason: 'Due within 24 hours', severity: 'warn', recommendEscalate })
      } else if (c.reopened_count > 0) {
        items.push({ item: c, reason: `Reopened ${c.reopened_count}×`, severity: 'info', recommendEscalate })
      }
      if (items.length >= 6) break
    }
    return items
  }, [active, now, alertFor])

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setPaletteOpen((prev) => !prev)
        setPaletteQuery('')
        return
      }
      if (e.key === 'Escape') {
        setPaletteOpen(false)
        close()
        setMobileNavOpen(false)
        return
      }
      const target = e.target as HTMLElement
      if (/INPUT|TEXTAREA|SELECT/.test(target.tagName) || e.ctrlKey || e.metaKey) return
      if (e.key === '/') {
        e.preventDefault()
        search.current?.focus()
      }
      if (e.key === 'j' || e.key === 'k') {
        const list = [...document.querySelectorAll<HTMLButtonElement>('.ofc-case')]
        const i = list.indexOf(document.activeElement as HTMLButtonElement)
        list[Math.max(0, Math.min(list.length - 1, i + (e.key === 'j' ? 1 : -1)))]?.focus()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  function selectView(nextView: View) {
    setView(nextView)
    setPage(0)
    setSelectedIds([])
    setMobileNavOpen(false)
  }

  function togglePin(id: string) {
    const isPinned = pins.includes(id)
    const list = isPinned ? pins.filter((p) => p !== id) : [...pins, id]
    setPins(list)
    writeStorageArray('ofc-pins', list)
    void (isPinned ? unpinOfficerGrievance(token, id) : pinOfficerGrievance(token, id))
      .then((res) => {
        setPins(res.grievance_ids)
        writeStorageArray('ofc-pins', res.grievance_ids)
      })
      .catch(() => {
        /* keep optimistic fallback */
      })
  }

  async function bulkPin(pin: boolean) {
    const targets = selectedIds
    if (!targets.length) return
    const nextPins = pin
      ? Array.from(new Set([...pins, ...targets]))
      : pins.filter((id) => !targets.includes(id))
    setPins(nextPins)
    writeStorageArray('ofc-pins', nextPins)
    setSelectedIds([])
    setNotice(`${pin ? 'Pinned' : 'Unpinned'} ${targets.length} selected case(s).`)
    await Promise.allSettled(
      targets.map((id) => (pin ? pinOfficerGrievance(token, id) : unpinOfficerGrievance(token, id))),
    )
  }

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const allVisibleSelected =
    pagedShown.length > 0 && pagedShown.every((c) => selectedIds.includes(c.grievance_id))

  const toggleSelectAllVisible = () => {
    if (allVisibleSelected) {
      setSelectedIds((prev) => prev.filter((id) => !pagedShown.some((c) => c.grievance_id === id)))
    } else {
      setSelectedIds((prev) => Array.from(new Set([...prev, ...pagedShown.map((c) => c.grievance_id)])))
    }
  }

  async function escalate() {
    if (!openId) return
    setConfirm(false)
    try {
      await dispatchMockEscalation(token, openId)
      setNotice('Mock escalation recorded. The case status is unchanged.')
      await load(true)
    } catch (err) {
      setNotice(err instanceof Error ? err.message : 'Escalation failed.')
    }
  }

  async function exportCsv(mode: 'handover' | 'filtered' | 'selected') {
    setExporting(true)
    try {
      const cell = (v: unknown) =>
        `"${String(v ?? '').replace(/^[=+\-@]/, "'$&").replace(/"/g, '""')}"`
      let rows: (string | number | boolean | null)[][]
      if (mode === 'filtered' || mode === 'selected') {
        const list = mode === 'selected' ? cases.filter((c) => selectedIds.includes(c.grievance_id)) : shown
        rows = [
          ['ID', 'Title', 'Category', 'Department', 'Status', 'Priority', 'SLA Risk', 'Due', 'Updated'],
          ...list.map((c) => [
            c.grievance_id,
            titleOf(c),
            c.policy_category,
            c.policy_department_name,
            c.status,
            c.priority,
            riskOf(c),
            c.sla_due_at,
            c.updated_at,
          ]),
        ]
      } else {
        try {
          const ho = await fetchOfficerHandover(token)
          rows = [
            ['Officer', ho.officer_email, 'Generated', ho.generated_at, 'Pending', ho.pending_count, 'Overdue', ho.overdue_count],
            ['ID', 'Title', 'Department', 'Category', 'Priority', 'Status', 'Due', 'Overdue', 'Acknowledged', 'Latest Note'],
            ...ho.items.map((i) => [
              i.grievance_id, i.title, i.department_id, i.category, i.priority, i.status, i.sla_due_at, i.is_overdue, i.acknowledged, i.latest_note_excerpt ?? '',
            ]),
          ]
        } catch {
          rows = [
            ['ID', 'Title', 'Status', 'Priority', 'Due'],
            ...active.map((c) => [c.grievance_id, titleOf(c), c.status, c.priority, c.sla_due_at]),
          ]
        }
      }
      const url = URL.createObjectURL(
        new Blob([rows.map((r) => r.map(cell).join(',')).join('\n')], { type: 'text/csv' }),
      )
      Object.assign(document.createElement('a'), {
        href: url,
        download:
          mode === 'selected'
            ? 'officer-selected-cases.csv'
            : mode === 'filtered'
              ? 'officer-filtered-cases.csv'
              : 'shift-handover.csv',
      }).click()
      URL.revokeObjectURL(url)
      setNotice('CSV report downloaded.')
    } catch {
      setNotice('Could not generate CSV export.')
    } finally {
      setExporting(false)
    }
  }

  const card = (c: OperationalGrievanceListItem) => {
    const left = hoursLeft(c.sla_due_at, now)
    const finished = DONE.includes(c.status)
    return (
      <li key={c.grievance_id}>
        <button
          type="button"
          className="ofc-case"
          data-priority={c.priority}
          onClick={() => void open(c.grievance_id)}
        >
          <span className={`ofc-time ${!finished && left < 0 ? 'is-late' : ''}`}>
            {finished ? c.status : clock(left)}
          </span>
          <strong>{titleOf(c)}</strong>
          <span>
            {c.priority} priority · {c.status.replaceAll('_', ' ').toLowerCase()}
          </span>
          {(c.policy_sensitive || c.policy_identity_hiding) && <em>Protected case</em>}
          {c.reopened_count > 0 && <em>Reopened {c.reopened_count}×</em>}
        </button>
        <button
          type="button"
          className="ofc-pin"
          aria-pressed={pins.includes(c.grievance_id)}
          aria-label={pins.includes(c.grievance_id) ? `Unpin ${titleOf(c)}` : `Pin ${titleOf(c)}`}
          onClick={() => togglePin(c.grievance_id)}
        >
          ★
        </button>
      </li>
    )
  }

  const navBadge = (v: View): number | null => {
    if (v === 'Desk') return active.length > 0 ? active.length : null
    if (v === 'All cases') return cases.length > 0 ? cases.length : null
    if (v === 'Disputed') return disputed > 0 ? disputed : null
    if (v === 'Pinned') return pinnedCases.length > 0 ? pinnedCases.length : null
    if (v === 'Notifications') return unreadCount > 0 ? unreadCount : null
    return null
  }

  const greetingHour = new Date(now).getHours()
  const greeting =
    greetingHour < 12 ? 'Good morning' : greetingHour < 17 ? 'Good afternoon' : 'Good evening'

  return (
    <ToastProvider>
      <div className="ofc" data-density={density}>
        {mobileNavOpen && (
          <div className="ofc-nav-backdrop" onClick={() => setMobileNavOpen(false)} />
        )}

        <aside
          className={`ofc-sidebar ${mobileNavOpen ? 'is-open' : ''}`}
          aria-label="Officer navigation"
        >
          <div className="ofc-brand">
            <span className="ofc-brand-mark" aria-hidden="true">H</span>
            <div>
              <strong>HackFusion</strong>
              <span>Officer Operations</span>
            </div>
          </div>

          <nav className="ofc-nav">
            {VIEWS.map((v) => {
              const badge = navBadge(v)
              return (
                <button
                  key={v}
                  type="button"
                  aria-current={v === view ? 'page' : undefined}
                  onClick={() => selectView(v)}
                >
                  <span>{v}</span>
                  {badge !== null && <span className="ofc-nav-badge">{badge}</span>}
                </button>
              )
            })}
          </nav>

          <div className="ofc-sidebar-foot">
            <div className="ofc-user-card">
              <span className="ofc-avatar" aria-hidden="true">{officerInitials}</span>
              <div className="ofc-user-meta">
                <strong>{officerName}</strong>
                <span title={userEmail}>{userEmail}</span>
              </div>
            </div>
            <button type="button" className="ofc-signout-btn" onClick={onSignOut}>
              Sign out
            </button>
          </div>
        </aside>

        <div className="ofc-body">
          <header className="ofc-bar">
            <button
              type="button"
              className="ofc-menu-btn"
              aria-label="Open navigation menu"
              onClick={() => setMobileNavOpen(true)}
            >
              ☰
            </button>
            <div className="ofc-bar-title">
              <strong>{view}</strong>
              {lastUpdated && <span>Updated {lastUpdated}</span>}
            </div>
            <input
              ref={search}
              type="search"
              className="ofc-search"
              aria-label="Search cases"
              placeholder="Search cases by ID, title, or category ( / )"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value)
                setPage(0)
              }}
            />
            <LanguageSelector variant="select" />
            <button
              type="button"
              className="ofc-btn"
              aria-label={`Notifications (${unreadCount} unread)`}
              onClick={() => selectView('Notifications')}
            >
              Alerts{unreadCount > 0 ? ` (${unreadCount})` : ''}
            </button>
            <button
              type="button"
              className="ofc-btn"
              disabled={refreshing}
              onClick={() => void load(true)}
            >
              {refreshing ? 'Refreshing…' : 'Refresh'}
            </button>
            <button type="button" className="ofc-btn ofc-btn-signout-top" onClick={onSignOut}>
              Sign out
            </button>
          </header>

          <main className="ofc-main">
            {error && (
              <div role="alert" className="ofc-alert is-error">
                <span>{error}</span>
                <button type="button" onClick={() => void load()}>Retry</button>
              </div>
            )}
            {notice && (
              <div role="status" className="ofc-alert is-info">
                <span>{notice}</span>
                <button type="button" onClick={() => setNotice('')}>Dismiss</button>
              </div>
            )}

            {view === 'Desk' && (
              <>
                <section className="ofc-hero">
                  <div className="ofc-welcome">
                    <span className="ofc-eyebrow">Officer Desk</span>
                    <h1>
                      {greeting}, {officerName}.
                    </h1>
                    <p className="ofc-lead">
                      {loading
                        ? 'Loading your current grievance workload…'
                        : `${active.length} open case${active.length === 1 ? '' : 's'}, ${late} overdue, and ${disputed} disputed in your queue.`}
                    </p>
                    <div className="ofc-actions">
                      <button type="button" className="ofc-btn ofc-btn-primary" onClick={() => selectView('All cases')}>
                        View all cases
                      </button>
                      <button type="button" className="ofc-btn" onClick={() => selectView('Handover')}>
                        Handover report
                      </button>
                      <button
                        type="button"
                        className="ofc-btn"
                        disabled={!active.length || exporting}
                        onClick={() => void exportCsv('handover')}
                      >
                        {exporting ? 'Preparing CSV…' : 'Download handover CSV'}
                      </button>
                    </div>
                  </div>

                  {next ? (
                    <div className="ofc-next">
                      <span>Work on this next · Smart priority</span>
                      <b>{clock(hoursLeft(next.sla_due_at, now))}</b>
                      <strong>{titleOf(next)}</strong>
                      <p>{alertFor(next.grievance_id)?.recommended_action ?? next.policy_department_name}</p>
                      <button type="button" onClick={() => void open(next.grievance_id)}>
                        Open case
                      </button>
                    </div>
                  ) : (
                    <OfficerIdCard
                      name={officerName}
                      email={userEmail}
                      department={departments[0] ?? 'Grievance Operations'}
                      role={role}
                    />
                  )}
                </section>

                <section className="ofc-metrics ofc-metrics-8" aria-label="Officer workload summary">
                  <button type="button" className="ofc-metric" onClick={() => { setReopenedOnly(false); selectView('All cases') }}>
                    <span>Assigned</span>
                    <b>{dashboard ? dashboard.assigned_total : cases.length}</b>
                  </button>
                  <button type="button" className="ofc-metric" onClick={() => selectView('Desk')}>
                    <span>Open</span>
                    <b>{active.length}</b>
                  </button>
                  <button type="button" className="ofc-metric" onClick={() => { setReopenedOnly(false); setStatusFilter('IN_PROGRESS'); selectView('All cases') }}>
                    <span>In progress</span>
                    <b>{dashboard ? dashboard.in_progress_count : active.filter((c) => c.status === 'IN_PROGRESS').length}</b>
                  </button>
                  <button type="button" className="ofc-metric is-warn" onClick={() => selectView('Desk')}>
                    <span>Due &lt; 24h</span>
                    <b>{dashboard ? dashboard.due_within_24h_count : dueSoonCases.length}</b>
                  </button>
                  <button type="button" className="ofc-metric is-late" onClick={() => selectView('Desk')}>
                    <span>Overdue</span>
                    <b>{late}</b>
                  </button>
                  <button type="button" className="ofc-metric" onClick={() => { setReopenedOnly(false); setStatusFilter('RESOLVED'); selectView('All cases') }}>
                    <span>Resolved</span>
                    <b>{dashboard ? dashboard.resolved_count : cases.filter((c) => c.status === 'RESOLVED').length}</b>
                  </button>
                  <button type="button" className="ofc-metric" onClick={() => selectView('Disputed')}>
                    <span>Disputed</span>
                    <b>{disputed}</b>
                  </button>
                  <button type="button" className="ofc-metric is-warn" onClick={() => { setReopenedOnly(true); setStatusFilter('ALL'); selectView('All cases') }}>
                    <span>Reopened</span>
                    <b>{reopenedCases.length}</b>
                  </button>
                </section>

                <section className="ofc-section" aria-label="Needs your attention">
                  <div className="ofc-section-head">
                    <h2>Needs your attention</h2>
                    <span className="ofc-muted">{attentionItems.length} item(s)</span>
                  </div>
                  {attentionItems.length === 0 ? (
                    <div className="ofc-empty-compact">
                      <strong>You&apos;re all caught up.</strong>
                      <span className="ofc-muted">No overdue, due-soon, disputed, or reopened cases right now.</span>
                    </div>
                  ) : (
                    <ul className="ofc-attn-list">
                      {attentionItems.map(({ item, reason, severity, recommendEscalate }) => (
                        <li key={item.grievance_id} className={`ofc-attn-item is-${severity}`}>
                          <div className="ofc-attn-main">
                            <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap', alignItems: 'center' }}>
                              <span className="ofc-reason-pill">{reason}</span>
                              {recommendEscalate && (
                                <span className="ofc-chip is-late">Escalation recommended</span>
                              )}
                            </div>
                            <strong>{titleOf(item)}</strong>
                            <span className="ofc-muted">
                              {item.grievance_id.slice(0, 10)} · {item.policy_department_name} · {item.priority}
                            </span>
                          </div>
                          <div className="ofc-attn-right">
                            <span className={`ofc-time ${hoursLeft(item.sla_due_at, now) < 0 ? 'is-late' : ''}`}>
                              {clock(hoursLeft(item.sla_due_at, now))}
                            </span>
                            <button type="button" className="ofc-btn" onClick={() => void open(item.grievance_id)}>
                              Open case
                            </button>
                          </div>
                        </li>
                      ))}
                    </ul>
                  )}
                </section>

                <section className="ofc-section" aria-label="SLA deadline monitoring">
                  <div className="ofc-section-head">
                    <h2>SLA deadline monitoring</h2>
                    <span className="ofc-muted">Sorted by authoritative due date</span>
                  </div>
                  <div className="ofc-lanes">
                    {LANES.map((lane, i) => {
                      const min = i ? LANES[i - 1].max : -Infinity
                      const items = shown.filter((c) => {
                        const h = hoursLeft(c.sla_due_at, now)
                        return Number.isNaN(h)
                          ? lane.id === 'later'
                          : h >= min && (h < lane.max || lane.max === Infinity)
                      })
                      return (
                        <section key={lane.id} className={`ofc-lane ofc-${lane.id}`} aria-label={lane.name}>
                          <h3>
                            {lane.name} <span>{items.length}</span>
                          </h3>
                          <ul>{items.map(card)}</ul>
                          {!items.length && !loading && <p className="ofc-muted">No cases in this window.</p>}
                        </section>
                      )
                    })}
                  </div>
                </section>

                <div className="ofc-lower-grid">
                  <section className="ofc-section">
                    <div className="ofc-section-head">
                      <h2>Recent case activity</h2>
                      <button type="button" className="ofc-link" onClick={() => selectView('All cases')}>
                        All cases →
                      </button>
                    </div>
                    {recentActivity.length === 0 ? (
                      <p className="ofc-muted">No recent case updates yet.</p>
                    ) : (
                      <ul className="ofc-compact-list">
                        {recentActivity.map((act) => (
                          <li key={act.id}>
                            <button type="button" onClick={() => void open(act.id)}>
                              <strong>{act.title}</strong>
                              <span>
                                {act.status.replaceAll('_', ' ')} · {new Date(act.updatedAt).toLocaleDateString()}
                              </span>
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>

                  <section className="ofc-section">
                    <div className="ofc-section-head">
                      <h2>Pinned &amp; disputed</h2>
                      <button type="button" className="ofc-link" onClick={() => selectView('Pinned')}>
                        View pinned →
                      </button>
                    </div>
                    {pinnedCases.length === 0 && disputedCases.length === 0 ? (
                      <p className="ofc-muted">No pinned or disputed cases right now. Click ★ on any case to pin it.</p>
                    ) : (
                      <ul className="ofc-compact-list">
                        {[...pinnedCases, ...disputedCases.filter((d) => !pins.includes(d.grievance_id))]
                          .slice(0, 6)
                          .map((c) => (
                            <li key={c.grievance_id}>
                              <button type="button" onClick={() => void open(c.grievance_id)}>
                                <strong>{titleOf(c)}</strong>
                                <span>
                                  {pins.includes(c.grievance_id) ? '★ ' : ''}
                                  {c.status.replaceAll('_', ' ')} · {clock(hoursLeft(c.sla_due_at, now))}
                                </span>
                              </button>
                            </li>
                          ))}
                      </ul>
                    )}
                  </section>
                </div>
              </>
            )}

            {(view === 'All cases' || view === 'Disputed' || view === 'Pinned') && (
              <>
                <div className="ofc-filters" aria-label="Queue filters">
                  <select
                    aria-label="Filter by priority"
                    value={priorityFilter}
                    onChange={(e) => {
                      setPriorityFilter(e.target.value)
                      setPage(0)
                    }}
                  >
                    <option value="ALL">All priorities</option>
                    <option value="CRITICAL">CRITICAL</option>
                    <option value="HIGH">HIGH</option>
                    <option value="MEDIUM">MEDIUM</option>
                    <option value="LOW">LOW</option>
                  </select>
                  <select
                    aria-label="Filter by status"
                    value={statusFilter}
                    onChange={(e) => {
                      setStatusFilter(e.target.value)
                      setPage(0)
                    }}
                  >
                    <option value="ALL">All statuses</option>
                    <option value="ASSIGNED">ASSIGNED</option>
                    <option value="IN_PROGRESS">IN_PROGRESS</option>
                    <option value="RESOLVED">RESOLVED</option>
                    <option value="DISPUTED">DISPUTED</option>
                    <option value="REOPENED">REOPENED</option>
                  </select>
                  <select
                    aria-label="Filter by category"
                    value={categoryFilter}
                    onChange={(e) => {
                      setCategoryFilter(e.target.value)
                      setPage(0)
                    }}
                  >
                    <option value="ALL">All categories</option>
                    {categories.map((cat) => (
                      <option key={cat} value={cat}>{cat}</option>
                    ))}
                  </select>
                  <select
                    aria-label="Filter by SLA risk"
                    value={riskFilter}
                    onChange={(e) => {
                      setRiskFilter(e.target.value)
                      setPage(0)
                    }}
                  >
                    <option value="ALL">All SLA risks</option>
                    <option value="BREACHED">BREACHED</option>
                    <option value="HIGH_BREACH_RISK">HIGH_BREACH_RISK</option>
                    <option value="AT_RISK">AT_RISK</option>
                    <option value="NORMAL">NORMAL</option>
                  </select>
                  <button
                    type="button"
                    className={`ofc-btn ${reopenedOnly ? 'ofc-btn-primary' : ''}`}
                    aria-pressed={reopenedOnly}
                    onClick={() => {
                      setReopenedOnly((prev) => !prev)
                      setPage(0)
                    }}
                  >
                    Reopened only ({reopenedCases.length})
                  </button>
                  <input
                    type="date"
                    aria-label="From date"
                    value={dateFrom}
                    onChange={(e) => {
                      setDateFrom(e.target.value)
                      setPage(0)
                    }}
                    style={{ border: '1px solid var(--line)', borderRadius: 999, padding: '0.35rem 0.7rem', background: '#fff', fontSize: '0.82rem' }}
                  />
                  <input
                    type="date"
                    aria-label="To date"
                    value={dateTo}
                    onChange={(e) => {
                      setDateTo(e.target.value)
                      setPage(0)
                    }}
                    style={{ border: '1px solid var(--line)', borderRadius: 999, padding: '0.35rem 0.7rem', background: '#fff', fontSize: '0.82rem' }}
                  />
                  <select
                    aria-label="Sort cases"
                    value={sortBy}
                    onChange={(e) => setSortBy(e.target.value as 'smart' | 'sla' | 'priority' | 'created' | 'updated')}
                  >
                    <option value="smart">Sort: Smart priority</option>
                    <option value="sla">Sort: SLA deadline</option>
                    <option value="priority">Sort: Priority</option>
                    <option value="created">Sort: Newest</option>
                    <option value="updated">Sort: Last updated</option>
                  </select>
                  <div className="ofc-view-toggle" role="group" aria-label="Layout toggle">
                    <button type="button" aria-pressed={layoutMode === 'table'} onClick={() => setLayoutMode('table')}>Table</button>
                    <button type="button" aria-pressed={layoutMode === 'grid'} onClick={() => setLayoutMode('grid')}>Cards</button>
                  </div>
                  <button type="button" className="ofc-btn" disabled={!shown.length || exporting} onClick={() => void exportCsv('filtered')}>
                    Export CSV
                  </button>
                  {(priorityFilter !== 'ALL' || statusFilter !== 'ALL' || categoryFilter !== 'ALL' || riskFilter !== 'ALL' || reopenedOnly || dateFrom || dateTo || query) && (
                    <button
                      type="button"
                      className="ofc-btn"
                      onClick={() => {
                        setPriorityFilter('ALL')
                        setStatusFilter('ALL')
                        setCategoryFilter('ALL')
                        setRiskFilter('ALL')
                        setReopenedOnly(false)
                        setDateFrom('')
                        setDateTo('')
                        setQuery('')
                        setPage(0)
                      }}
                    >
                      Clear
                    </button>
                  )}
                </div>

                {selectedIds.length > 0 && (
                  <div className="ofc-alert is-info" role="region" aria-label="Bulk actions">
                    <span><strong>{selectedIds.length}</strong> case(s) selected</span>
                    <div className="ofc-actions">
                      <button type="button" onClick={() => void bulkPin(true)}>Pin selected</button>
                      <button type="button" onClick={() => void bulkPin(false)}>Unpin selected</button>
                      <button type="button" onClick={() => void exportCsv('selected')}>Export selected CSV</button>
                      <button type="button" onClick={() => setSelectedIds([])}>Clear selection</button>
                    </div>
                  </div>
                )}

                {!loading && cases.length === 0 ? (
                  <div className="ofc-empty" role="status">
                    <strong>No grievances are currently assigned to you.</strong>
                    <p className="ofc-muted">
                      Cases assigned to your department account by an Administrator will appear here automatically.
                    </p>
                  </div>
                ) : shown.length === 0 && !loading ? (
                  <p className="ofc-muted">No cases match this view and filter.</p>
                ) : layoutMode === 'table' ? (
                  <div className="ofc-panel ofc-table-scroll">
                    <table className="ofc-table">
                      <thead>
                        <tr>
                          <th>
                            <input
                              type="checkbox"
                              aria-label="Select all visible cases"
                              checked={allVisibleSelected}
                              onChange={toggleSelectAllVisible}
                            />
                          </th>
                          <th>Pin</th>
                          <th>ID</th>
                          <th>Title &amp; Category</th>
                          <th>Priority</th>
                          <th>Status</th>
                          <th>SLA Risk</th>
                          <th>Due</th>
                          <th />
                        </tr>
                      </thead>
                      <tbody>
                        {pagedShown.map((c) => {
                          const left = hoursLeft(c.sla_due_at, now)
                          const rk = riskOf(c)
                          return (
                            <tr key={c.grievance_id}>
                              <td>
                                <input
                                  type="checkbox"
                                  aria-label={`Select ${c.grievance_id}`}
                                  checked={selectedIds.includes(c.grievance_id)}
                                  onChange={() => toggleSelect(c.grievance_id)}
                                />
                              </td>
                              <td>
                                <button
                                  type="button"
                                  className="ofc-pin-inline"
                                  aria-pressed={pins.includes(c.grievance_id)}
                                  onClick={() => togglePin(c.grievance_id)}
                                >
                                  ★
                                </button>
                              </td>
                              <td><code>{c.grievance_id.slice(0, 10)}</code></td>
                              <td>
                                <strong>{titleOf(c)}</strong>
                                <div className="ofc-muted">
                                  {c.policy_category}
                                  {c.reopened_count > 0 && ` · Reopened ${c.reopened_count}×`}
                                </div>
                              </td>
                              <td><span className="ofc-chip">{c.priority}</span></td>
                              <td>{c.status.replaceAll('_', ' ')}</td>
                              <td>
                                <span className={`ofc-chip ${rk === 'BREACHED' ? 'is-late' : rk !== 'NORMAL' ? 'is-warn' : ''}`}>
                                  {rk.replaceAll('_', ' ')}
                                </span>
                              </td>
                              <td className={!DONE.includes(c.status) && left < 0 ? 'ofc-late-text' : ''}>
                                {DONE.includes(c.status) ? 'Done' : clock(left)}
                              </td>
                              <td>
                                <button type="button" className="ofc-btn" onClick={() => void open(c.grievance_id)}>
                                  Open
                                </button>
                              </td>
                            </tr>
                          )
                        })}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <ul className="ofc-grid">{pagedShown.map(card)}</ul>
                )}

                {shown.length > pageSize && (
                  <div className="ofc-actions" style={{ marginTop: '1rem' }}>
                    <button type="button" className="ofc-btn" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>
                      Previous
                    </button>
                    <span className="ofc-muted">
                      Page {page + 1} of {Math.ceil(shown.length / pageSize)} ({shown.length} total)
                    </span>
                    <button
                      type="button"
                      className="ofc-btn"
                      disabled={(page + 1) * pageSize >= shown.length}
                      onClick={() => setPage((p) => p + 1)}
                    >
                      Next
                    </button>
                  </div>
                )}
              </>
            )}

            {view === 'Handover' && (
              <section className="ofc-panel" aria-label="Officer handover report">
                <div className="ofc-section-head">
                  <div>
                    <h2 style={{ margin: 0 }}>Shift Handover Report</h2>
                    <p className="ofc-muted" style={{ margin: '0.2rem 0 0' }}>
                      Live snapshot of unresolved workload for {userEmail}. Export as CSV for shift transitions.
                    </p>
                  </div>
                  <button type="button" className="ofc-btn ofc-btn-primary" disabled={exporting} onClick={() => void exportCsv('handover')}>
                    {exporting ? 'Preparing CSV…' : 'Download handover CSV'}
                  </button>
                </div>
                <div className="ofc-ho-stats">
                  <div><span>Total assigned</span><b>{cases.length}</b></div>
                  <div><span>Unresolved</span><b>{active.length}</b></div>
                  <div><span>Overdue</span><b>{overdueCases.length}</b></div>
                  <div><span>Due &lt; 24h</span><b>{dueSoonCases.length}</b></div>
                  <div><span>Disputed</span><b>{disputedCases.length}</b></div>
                </div>
                {active.length === 0 ? (
                  <p className="ofc-muted" style={{ marginTop: '1rem' }}>No unresolved cases to hand over.</p>
                ) : (
                  <div className="ofc-table-scroll" style={{ marginTop: '1rem' }}>
                    <table className="ofc-table">
                      <thead>
                        <tr><th>ID</th><th>Title</th><th>Status</th><th>Priority</th><th>SLA</th><th /></tr>
                      </thead>
                      <tbody>
                        {active.map((c) => (
                          <tr key={c.grievance_id}>
                            <td><code>{c.grievance_id.slice(0, 10)}</code></td>
                            <td>{titleOf(c)}</td>
                            <td>{c.status.replaceAll('_', ' ')}</td>
                            <td>{c.priority}</td>
                            <td className={hoursLeft(c.sla_due_at, now) < 0 ? 'ofc-late-text' : ''}>
                              {clock(hoursLeft(c.sla_due_at, now))}
                            </td>
                            <td>
                              <button type="button" className="ofc-btn" onClick={() => void open(c.grievance_id)}>Open</button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>
            )}

            {view === 'Notifications' && (
              <>
                <SilentCitizenPanel token={token} role="OFFICER" />
                <section className="ofc-panel" aria-label="Officer notifications">
                <div className="ofc-section-head">
                  <div>
                    <h2 style={{ margin: 0 }}>Operational Alerts &amp; Notifications</h2>
                    <p className="ofc-muted" style={{ margin: '0.2rem 0 0' }}>
                      Derived live from authoritative SLA alerts, disputes, and reopened cases. Read state is saved locally.
                    </p>
                  </div>
                  {notifications.length > 0 && (
                    <button
                      type="button"
                      className="ofc-btn"
                      onClick={() => markRead(notifications.map((n) => n.id))}
                    >
                      Mark all read
                    </button>
                  )}
                </div>
                {notifications.length === 0 ? (
                  <p className="ofc-muted">No active operational alerts right now.</p>
                ) : (
                  <ul className="ofc-attn-list">
                    {notifications.map((n) => {
                      const isRead = n.serverNotifId ? Boolean(n.serverRead) || readAlertIds.includes(n.id) : readAlertIds.includes(n.id)
                      return (
                        <li
                          key={n.id}
                          className={`ofc-attn-item ${n.kind === 'BREACHED' ? 'is-critical' : n.kind === 'AT_RISK' || n.kind === 'DISPUTED' ? 'is-warn' : 'is-info'}`}
                          style={{ opacity: isRead ? 0.68 : 1 }}
                        >
                          <div className="ofc-attn-main">
                            <span className="ofc-reason-pill">{n.title}</span>
                            <strong>{n.detail}</strong>
                            <span className="ofc-muted">{new Date(n.time).toLocaleString()}</span>
                          </div>
                          <div className="ofc-attn-right">
                            {!isRead && (
                              <button type="button" className="ofc-btn" onClick={() => markRead([n.id])}>
                                Mark read
                              </button>
                            )}
                            <button
                              type="button"
                              className="ofc-btn ofc-btn-primary"
                              onClick={() => {
                                markRead([n.id])
                                void open(n.grievanceId)
                              }}
                            >
                              Open case
                            </button>
                          </div>
                        </li>
                      )
                    })}
                  </ul>
                )}
              </section>
              </>
            )}

            {view === 'Profile' && (
              <section className="ofc-panel" style={{ maxWidth: 680 }} aria-label="Officer profile">
                <h2 style={{ marginTop: 0 }}>Officer Profile &amp; Preferences</h2>
                <p className="ofc-muted">
                  Role, department, and clearance are managed by your system Administrator.
                </p>
                <dl className="ofc-profile-grid">
                  <dt>Display Name</dt><dd>{officerName}</dd>
                  <dt>Official Email</dt><dd>{userEmail}</dd>
                  <dt>Role</dt><dd><span className="ofc-chip">{role}</span></dd>
                  <dt>Active Department(s)</dt><dd>{departments.length > 0 ? departments.join(', ') : 'Assigned via Admin directory'}</dd>
                  <dt>Capacity Status</dt><dd>{dashboard ? dashboard.capacity_status : 'Normal'}</dd>
                  <dt>Preferred Language</dt><dd><LanguageSelector variant="select" /></dd>
                  <dt>Display Density</dt>
                  <dd>
                    <div className="ofc-view-toggle" role="group" aria-label="Display density">
                      <button
                        type="button"
                        aria-pressed={density === 'comfortable'}
                        onClick={() => changeDensity('comfortable')}
                      >
                        Comfortable
                      </button>
                      <button
                        type="button"
                        aria-pressed={density === 'compact'}
                        onClick={() => changeDensity('compact')}
                      >
                        Compact
                      </button>
                    </div>
                  </dd>
                  <dt>Session Refresh</dt><dd>Auto-refreshes every 60 seconds</dd>
                </dl>
                <div className="ofc-actions" style={{ marginTop: '1rem' }}>
                  <button type="button" className="ofc-signout-btn" style={{ width: 'auto' }} onClick={onSignOut}>
                    Sign out of session
                  </button>
                </div>
              </section>
            )}

            <p className="ofc-muted ofc-shortcuts">
              Shortcuts: <code>/</code> to search · <code>Ctrl+K</code> command palette · <code>J</code>/<code>K</code> to move · <code>Enter</code> to open · <code>Esc</code> to close. Refreshes every minute.
            </p>
          </main>
        </div>

        {openId && (
          <div className="ofc-shade" onClick={close}>
            <aside role="dialog" aria-label="Case workspace" onClick={(e) => e.stopPropagation()}>
              {current && (
                <div className="ofc-advice">
                  <p>
                    <strong>{current.risk_level.replaceAll('_', ' ')}</strong> {current.recommended_action}
                  </p>
                  {current.has_active_escalation ? (
                    <span>Already escalated</span>
                  ) : confirm ? (
                    <button type="button" onClick={() => void escalate()}>
                      Confirm mock escalation
                    </button>
                  ) : (
                    <button type="button" onClick={() => setConfirm(true)}>
                      Escalate (mock)
                    </button>
                  )}
                </div>
              )}
              <OfficerGrievanceDetailPanel
                key={detail?.grievance_id ?? openId}
                token={token}
                role="OFFICER"
                detail={detail}
                loading={!detail && !detailError}
                error={detailError}
                onClose={close}
                onUpdated={(d) => {
                  setDetail(d)
                  void load(true)
                }}
                onOpenRecommendation={() => {}}
                onOpenCommunication={() => {}}
                onOpenWorkflow={() => {}}
                onOpenAutomation={() => {}}
              />
            </aside>
          </div>
        )}

        {paletteOpen && (
          <div
            className="ofc-shade"
            style={{ alignItems: 'flex-start', justifyContent: 'center', paddingTop: '12vh' }}
            onClick={() => setPaletteOpen(false)}
          >
            <div
              role="dialog"
              aria-label="Command palette"
              className="ofc-panel"
              style={{ width: 'min(520px, 92vw)', display: 'grid', gap: '0.65rem' }}
              onClick={(e) => e.stopPropagation()}
            >
              <input
                autoFocus
                type="search"
                className="ofc-search"
                placeholder="Jump to view or search case ID…"
                value={paletteQuery}
                onChange={(e) => setPaletteQuery(e.target.value)}
              />
              <ul className="ofc-compact-list">
                {VIEWS.filter((v) => v.toLowerCase().includes(paletteQuery.trim().toLowerCase())).map((v) => (
                  <li key={v}>
                    <button
                      type="button"
                      onClick={() => {
                        selectView(v)
                        setPaletteOpen(false)
                      }}
                    >
                      <strong>Go to {v}</strong>
                      <span>View</span>
                    </button>
                  </li>
                ))}
                {paletteQuery.trim().length > 1 &&
                  cases
                    .filter((c) => `${titleOf(c)} ${c.grievance_id}`.toLowerCase().includes(paletteQuery.trim().toLowerCase()))
                    .slice(0, 5)
                    .map((c) => (
                      <li key={c.grievance_id}>
                        <button
                          type="button"
                          onClick={() => {
                            setPaletteOpen(false)
                            void open(c.grievance_id)
                          }}
                        >
                          <strong>{titleOf(c)}</strong>
                          <span>{c.grievance_id.slice(0, 10)}</span>
                        </button>
                      </li>
                    ))}
              </ul>
            </div>
          </div>
        )}
      </div>
    </ToastProvider>
  )
}
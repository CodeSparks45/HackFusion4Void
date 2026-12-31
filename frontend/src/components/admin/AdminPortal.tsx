import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import {
  createUser,
  fetchHealthStatus,
  getAdminGrievanceDetail,
  getKnowledgeDiagnostics,
  list,
  listAdminGrievances,
  listAuditLogs,
  type Row,
} from '../../api/adminClient.ts'
import {
  fetchObservabilitySummary,
  fetchRepairReviewQueue,
  fetchSlaAlerts,
  type RepairVerification,
} from '../../api/operationsClient.ts'
import {
  fetchRoutingNotifications,
  markAllRoutingNotificationsRead,
  markRoutingNotificationRead,
  type SystemNotificationItem,
} from '../../api/routingClient.ts'
import type { ObservabilitySummaryResponse, SlaAlertItem } from '../../types/operations.ts'
import { OperationsWorkspace } from '../OperationsWorkspace.tsx'
import { AdminAiControlSection } from './AdminAiControlSection.tsx'
import { AdminConfigAnalyticsSection } from './AdminConfigAnalyticsSection.tsx'
import { AdminGrievanceOpsSection } from './AdminGrievanceOpsSection.tsx'
import { AdminOfficersSection } from './AdminOfficersSection.tsx'
import { AdminOverviewSection } from './AdminOverviewSection.tsx'
import { AdminSecurityAuditSection } from './AdminSecurityAuditSection.tsx'
import {
  AdminCaseActionPanel,
  AdminUpdatesInboxSection,
  formatNotifBadge,
} from './AdminUpdatesInboxSection.tsx'
import {
  GrievanceRoutingInspector,
  WardHotspotAndExceptionsPanel,
} from '../routing/AutonomousRoutingWidgets.tsx'
import { SilentCitizenPanel } from '../SilentCitizenPanel.tsx'
import { TaskDependencyPanel } from '../routing/TaskDependencyPanel.tsx'
import { exportCsv, formatIsoDate, isSensitiveField, ragStatus, safeText, type AdminMainSection } from './adminUtils.ts'
import { NavIcon } from './adminIcons.tsx'
import './admin.css'

const NAV_SECTIONS: { id: AdminMainSection; short: string }[] = [
  { id: 'Overview', short: 'Overview' },
  { id: 'Reviews & Comms', short: 'Reviews & Comms' },
  { id: 'Officer & User Management', short: 'Officers & Users' },
  { id: 'Grievance Operations', short: 'Grievances' },
  { id: 'AI Intelligence & Control', short: 'AI Intelligence' },
  { id: 'Security & Audit', short: 'Security & Audit' },
  { id: 'Configuration & Analytics', short: 'Config & Analytics' },
  { id: 'Operations & AI', short: 'Operations Console' },
]

export function AdminPortal({
  token,
  userEmail,
  onSignOut,
}: {
  token: string
  userEmail: string
  onSignOut: () => void
}) {
  const [section, setSection] = useState<AdminMainSection>('Overview')
  const [visitKey, setVisitKey] = useState(0)
  const [globalQuery, setGlobalQuery] = useState('')
  const [grievances, setGrievances] = useState<Row[]>([])
  const [totalGrievances, setTotalGrievances] = useState(0)
  const [departments, setDepartments] = useState<Row[]>([])
  const [categories, setCategories] = useState<Row[]>([])
  const [users, setUsers] = useState<Row[]>([])
  const [slaAlerts, setSlaAlerts] = useState<SlaAlertItem[]>([])
  const [auditLogs, setAuditLogs] = useState<Row[]>([])
  const [health, setHealth] = useState<Row | null>(null)
  const [kbDiag, setKbDiag] = useState<Row | null>(null)
  const [obsSummary, setObsSummary] = useState<ObservabilitySummaryResponse | null>(null)
  const [routingNotifs, setRoutingNotifs] = useState<SystemNotificationItem[]>([])
  const [unreadNotifCount, setUnreadNotifCount] = useState(0)
  const [repairReviews, setRepairReviews] = useState<RepairVerification[]>([])
  const [lastPollAt, setLastPollAt] = useState('')
  const [coordGrievanceId, setCoordGrievanceId] = useState<string | null>(null)
  const knownUnreadIdsRef = useRef<Set<string> | null>(null)

  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState('')
  const [toast, setToast] = useState('')
  const [lastUpdated, setLastUpdated] = useState<string>('')
  const [autoRefreshSec, setAutoRefreshSec] = useState<0 | 30 | 60>(0)
  const [sidebarOpen, setSidebarOpen] = useState(() => {
    try {
      return window.localStorage.getItem('hf-admin-sidebar') !== 'collapsed'
    } catch {
      return true
    }
  })
  const [compactMode, setCompactMode] = useState(false)
  const [notificationsOpen, setNotificationsOpen] = useState(false)
  const [commandOpen, setCommandOpen] = useState(false)
  const [commandQuery, setCommandQuery] = useState('')
  const [drawerTab, setDrawerTab] = useState<'fields' | 'json'>('fields')

  // + New Officer modal state (works from ANY page)
  const [createModalOpen, setCreateModalOpen] = useState(false)
  const [newRole, setNewRole] = useState<'OFFICER' | 'ADMIN'>('OFFICER')
  const [creatingOfficer, setCreatingOfficer] = useState(false)
  const [createErr, setCreateErr] = useState('')

  const [bookmarks, setBookmarks] = useState<string[]>(() => {
    try {
      const saved = window.localStorage.getItem('hf-admin-bookmarks')
      return saved ? (JSON.parse(saved) as string[]) : []
    } catch {
      return []
    }
  })

  const [grievanceFilter, setGrievanceFilter] = useState<
    { status?: string; department_id?: string; sensitive?: boolean } | undefined
  >(undefined)
  const [drawerRecord, setDrawerRecord] = useState<Row | null>(null)
  const searchRef = useRef<HTMLInputElement>(null)

  const navigateSection = useCallback((next: AdminMainSection) => {
    setSection(next)
    setVisitKey((k) => k + 1)
  }, [])

  const showToast = useCallback((message: string) => {
    setToast(message)
    window.setTimeout(() => setToast(''), 3200)
  }, [])

  const loadLiveAlerts = useCallback(async () => {
    try {
      const [nRes, rRes] = await Promise.all([
        fetchRoutingNotifications(token).catch(() => ({ items: [] as SystemNotificationItem[], unread_count: 0 })),
        fetchRepairReviewQueue(token).catch(() => ({ items: [] as RepairVerification[] })),
      ])
      const items = Array.isArray(nRes.items) ? nRes.items : []
      const unread = typeof nRes.unread_count === 'number'
        ? nRes.unread_count
        : items.filter((n) => !n.is_read).length
      const unreadIds = new Set(items.filter((n) => !n.is_read).map((n) => n.notification_id))
      if (knownUnreadIdsRef.current !== null) {
        const fresh = items.find((n) => !n.is_read && !knownUnreadIdsRef.current!.has(n.notification_id))
        if (fresh) {
          showToast(`New alert: ${fresh.title}`)
        }
      }
      knownUnreadIdsRef.current = unreadIds
      setRoutingNotifs(items)
      setUnreadNotifCount(unread)
      setRepairReviews(Array.isArray(rRes.items) ? rRes.items : [])
      setLastPollAt(new Date().toLocaleTimeString())
    } catch {
      /* non-fatal live polling */
    }
  }, [token, showToast])

  const loadAll = useCallback(async (isSilent = false) => {
    if (isSilent) setRefreshing(true)
    else setLoading(true)
    setError('')
    try {
      const [gRes, dRes, cRes, uRes, sRes, aRes, hRes, kRes, oRes] = await Promise.all([
        listAdminGrievances(token, { limit: 100 }),
        list(token, 'departments', 100),
        list(token, 'categories', 100),
        list(token, 'admin/users', 100),
        fetchSlaAlerts(token).catch(() => ({ items: [] as SlaAlertItem[] })),
        listAuditLogs(token, { limit: 50 }).catch(() => ({ items: [] as Row[] })),
        fetchHealthStatus().catch(() => null),
        getKnowledgeDiagnostics(token).catch(() => null),
        fetchObservabilitySummary(token).catch(() => null),
      ])
      setGrievances(gRes.items)
      setTotalGrievances(gRes.total)
      setDepartments(dRes)
      setCategories(cRes)
      setUsers(uRes)
      setSlaAlerts(sRes.items)
      setAuditLogs(aRes.items)
      setHealth(hRes)
      setKbDiag(kRes)
      setObsSummary(oRes)
      setLastUpdated(new Date().toLocaleTimeString())
      if (!isSilent) setVisitKey((k) => k + 1)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load Admin governance data.')
    } finally {
      setLoading(false)
      setRefreshing(false)
    }
  }, [token])

  useEffect(() => {
    void Promise.resolve().then(() => loadAll())
  }, [loadAll])

  useEffect(() => {
    void Promise.resolve().then(() => loadLiveAlerts())
    const id = window.setInterval(() => void loadLiveAlerts(), 15000)
    return () => window.clearInterval(id)
  }, [loadLiveAlerts])

  const handleMarkNotifRead = useCallback(async (notificationId: string) => {
    try {
      await markRoutingNotificationRead(token, notificationId)
      setRoutingNotifs((prev) =>
        prev.map((n) => (n.notification_id === notificationId ? { ...n, is_read: true } : n)),
      )
      setUnreadNotifCount((prev) => Math.max(0, prev - 1))
      knownUnreadIdsRef.current?.delete(notificationId)
    } catch {
      /* ignore */
    }
  }, [token])

  const handleMarkAllNotifsRead = useCallback(async () => {
    try {
      await markAllRoutingNotificationsRead(token)
      setRoutingNotifs((prev) => prev.map((n) => ({ ...n, is_read: true })))
      setUnreadNotifCount(0)
      knownUnreadIdsRef.current = new Set()
      showToast('All notifications marked read.')
    } catch {
      /* ignore */
    }
  }, [token, showToast])

  useEffect(() => {
    if (!autoRefreshSec) return
    const id = window.setInterval(() => void loadAll(true), autoRefreshSec * 1000)
    return () => window.clearInterval(id)
  }, [autoRefreshSec, loadAll])

  useEffect(() => {
    try {
      window.localStorage.setItem('hf-admin-sidebar', sidebarOpen ? 'open' : 'collapsed')
    } catch {
      /* ignore */
    }
  }, [sidebarOpen])

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setCommandOpen((o) => !o)
        return
      }
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'b') {
        e.preventDefault()
        setSidebarOpen((o) => !o)
        return
      }
      if (
        e.key === '/' &&
        document.activeElement?.tagName !== 'INPUT' &&
        document.activeElement?.tagName !== 'TEXTAREA'
      ) {
        e.preventDefault()
        searchRef.current?.focus()
      }
      if (e.key === 'Escape') {
        setCommandOpen(false)
        setNotificationsOpen(false)
        setDrawerRecord(null)
        setCreateModalOpen(false)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])

  async function handleCreateOfficerSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    const form = e.currentTarget
    const f = new FormData(form)
    setCreatingOfficer(true)
    setCreateErr('')
    try {
      const isOfficer = newRole === 'OFFICER'
      const email = String(f.get('email') ?? '').trim()
      await createUser(token, {
        full_name: String(f.get('full_name') ?? '').trim(),
        email,
        password: String(f.get('password') ?? ''),
        role: newRole,
        department_id: isOfficer ? String(f.get('department_id') ?? '') : null,
        can_handle_sensitive: isOfficer && f.get('sensitive') === 'on',
      })
      form.reset()
      setCreateModalOpen(false)
      showToast(`${newRole} account (${email}) saved securely to database.`)
      await loadAll(true)
      navigateSection('Officer & User Management')
    } catch (ex) {
      setCreateErr(ex instanceof Error ? ex.message : 'Could not save account.')
    } finally {
      setCreatingOfficer(false)
    }
  }

  const openGrievanceDetail = useCallback(async (grievanceId: string) => {
    try {
      const detail = await getAdminGrievanceDetail(token, grievanceId)
      setDrawerTab('fields')
      setDrawerRecord(detail)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load grievance detail.')
    }
  }, [token])

  const toggleBookmark = (id: string) => {
    setBookmarks((prev) => {
      const next = prev.includes(id) ? prev.filter((x) => x !== id) : [id, ...prev].slice(0, 12)
      try {
        window.localStorage.setItem('hf-admin-bookmarks', JSON.stringify(next))
      } catch {
        /* ignore */
      }
      return next
    })
    showToast(bookmarks.includes(id) ? 'Removed from pinned cases.' : 'Pinned case for quick access.')
  }

  const counts = useMemo(() => {
    const activeOfficers = users.filter((u) => u.role === 'OFFICER' && u.is_active).length
    const sensitive = grievances.filter(
      (g) => Boolean(g.policy_sensitive) || Boolean(g.policy_identity_hiding),
    ).length
    const disputed = grievances.filter((g) => String(g.status) === 'DISPUTED').length
    const unassigned = grievances.filter(
      (g) => !g.assigned_officer_user_id && !['RESOLVED', 'CLOSED', 'REJECTED'].includes(String(g.status)),
    ).length
    const breached = slaAlerts.filter((a) => a.risk_level === 'BREACHED').length
    const atRisk = slaAlerts.filter(
      (a) => a.risk_level === 'HIGH_BREACH_RISK' || a.risk_level === 'AT_RISK',
    ).length
    const deniedAudits = auditLogs.filter((a) => a.outcome === 'DENIED' || a.outcome === 'FAILURE').length
    return { activeOfficers, sensitive, disputed, unassigned, breached, atRisk, deniedAudits }
  }, [users, grievances, slaAlerts, auditLogs])

  const notificationCount =
    unreadNotifCount + repairReviews.length + counts.breached + counts.disputed + counts.deniedAudits

  const filteredCommands = useMemo(() => {
    const q = commandQuery.trim().toLowerCase()
    const navItems = NAV_SECTIONS.map((s) => ({
      label: `Go to ${s.id}`,
      action: () => navigateSection(s.id),
    }))
    const quickItems = [
      { label: '+ Create New Officer / Admin', action: () => setCreateModalOpen(true) },
      { label: 'Refresh All Live Data', action: () => void loadAll(true) },
      {
        label: 'Export Grievances CSV',
        action: () => {
          exportCsv('admin-grievances', grievances, [
            'grievance_id',
            'category_id',
            'department_id',
            'priority',
            'status',
            'assigned_officer_user_id',
            'policy_sensitive',
            'created_at',
          ])
          showToast('Exported grievances CSV.')
        },
      },
      { label: 'Toggle Compact Density', action: () => setCompactMode((c) => !c) },
      { label: 'Print Current View', action: () => window.print() },
    ]
    return [...navItems, ...quickItems].filter((item) => !q || item.label.toLowerCase().includes(q))
  }, [commandQuery, grievances, loadAll, navigateSection, showToast])

  const copyText = (text: string, label: string) => {
    void navigator.clipboard?.writeText(text).catch(() => {})
    showToast(`${label} copied.`)
  }

  return (
    <div
      className="ad"
      data-sidebar={sidebarOpen ? 'open' : 'collapsed'}
      data-compact={compactMode ? 'true' : 'false'}
    >
      <button
        type="button"
        className="ad-side-toggle"
        aria-label={sidebarOpen ? 'Collapse sidebar' : 'Expand sidebar'}
        aria-expanded={sidebarOpen}
        title={`${sidebarOpen ? 'Collapse' : 'Expand'} sidebar (Ctrl+B)`}
        onClick={() => setSidebarOpen((o) => !o)}
      >
        {sidebarOpen ? '‹' : '›'}
      </button>
      <aside aria-label="Admin Portal navigation">
          <div className="ad-brand">
            <span>HackFusion 4.0</span>
            <strong>Admin Control Center</strong>
          </div>

          {NAV_SECTIONS.map((s) => {
            const badge =
              s.id === 'Reviews & Comms' && unreadNotifCount + repairReviews.length > 0
                ? unreadNotifCount + repairReviews.length
                : s.id === 'Grievance Operations' && counts.disputed + counts.unassigned > 0
                  ? counts.disputed + counts.unassigned
                  : s.id === 'Officer & User Management'
                    ? counts.activeOfficers
                    : s.id === 'Security & Audit' && counts.deniedAudits > 0
                      ? counts.deniedAudits
                      : s.id === 'Overview' && counts.breached > 0
                        ? counts.breached
                        : null

            return (
              <button
                key={s.id}
                type="button"
                aria-current={s.id === section ? 'page' : undefined}
                onClick={() => navigateSection(s.id)}
                className="ad-nav-btn"
                title={sidebarOpen ? undefined : s.short}
                aria-label={s.short}
              >
                <NavIcon section={s.id} />
                <span className="ad-nav-label">{s.short}</span>
                {badge !== null && <span className="ad-badge">{badge}</span>}
              </button>
            )
          })}

          <div className="ad-sys-card">
            <div className="ad-sys-title">System Status</div>
            <div className="ad-sys-row" title={`API: ${safeText(health?.status ?? 'Checking')}`}>
              <i className={health?.status === 'ok' ? 'ad-dot-ok' : 'ad-dot-warn'} />
              <span>API: {safeText(health?.status ?? 'Checking')}</span>
            </div>
            <div className="ad-sys-row" title={safeText(kbDiag?.retrieval_mode)}>
              <i className={`ad-dot-${ragStatus(kbDiag).tone}`} />
              <span>RAG: {ragStatus(kbDiag).label}</span>
            </div>
            <div className="ad-sys-row">
              <i className={obsSummary?.langfuse_enabled ? 'ad-dot-ok' : 'ad-dot-muted'} />
              <span>Langfuse: {obsSummary ? (obsSummary.langfuse_enabled ? 'On' : 'Off') : '—'}</span>
            </div>
          </div>
      </aside>

      <main>
        <header>
          {section !== 'Operations & AI' && (
            <input
              ref={searchRef}
              type="search"
              className="ad-header-search"
              aria-label="Global admin search"
              placeholder={`Search ${NAV_SECTIONS.find((s) => s.id === section)?.short ?? ''}… (Press /)`}
              value={globalQuery}
              onChange={(e) => setGlobalQuery(e.target.value)}
            />
          )}

          <div className="ad-header-meta">
            <button type="button" onClick={() => setCommandOpen(true)}>Ctrl K</button>
            <select
              aria-label="Auto refresh interval"
              title="Automatically re-fetch live backend data in background"
              value={autoRefreshSec}
              onChange={(e) => setAutoRefreshSec(Number(e.target.value) as 0 | 30 | 60)}
            >
              <option value={0}>Auto: Off</option>
              <option value={30}>Auto: 30s</option>
              <option value={60}>Auto: 60s</option>
            </select>
            <button type="button" aria-label="Notifications" onClick={() => setNotificationsOpen((o) => !o)}>
              Alerts {notificationCount > 0 ? `(${notificationCount})` : ''}
            </button>
            <button type="button" onClick={() => void loadAll(true)} disabled={refreshing || loading}>
              {refreshing || loading ? '…' : 'Refresh'}
            </button>
            <span className="ad-badge" title={userEmail}>ADMIN</span>
            <button type="button" className="ad-btn-danger" onClick={onSignOut}>
              Sign Out
            </button>
          </div>
        </header>

        <div className="ad-bar" style={{ marginBottom: '0.75rem' }}>
          <span className="ad-badge">Total: {totalGrievances}</span>
          <span className={`ad-badge ${counts.breached > 0 ? 'ad-badge-danger' : ''}`}>
            SLA Breached: {counts.breached}
          </span>
          <span className={`ad-badge ${counts.atRisk > 0 ? 'ad-badge-warn' : ''}`}>
            At Risk: {counts.atRisk}
          </span>
          <span className={`ad-badge ${counts.disputed > 0 ? 'ad-badge-warn' : ''}`}>
            Disputed: {counts.disputed}
          </span>
          <span className="ad-badge">Sensitive: {counts.sensitive}</span>
          <span className="ad-badge">Unassigned: {counts.unassigned}</span>
          <span className="ad-badge">Active Officers: {counts.activeOfficers}</span>
          {lastUpdated && <span className="ad-note" style={{ marginInlineStart: 'auto' }}>Updated {lastUpdated}</span>}
        </div>

        {toast && <div className="ad-success" role="status">{toast}</div>}
        {error && (
          <div className="ad-error" role="alert">
            {error}{' '}
            <button type="button" onClick={() => void loadAll()}>Retry</button>
          </div>
        )}

        <div className="ad-title-row">
          <h1>{section}</h1>
          <div className="ad-bar" style={{ marginBottom: 0 }}>
          {section === 'Officer & User Management' && (
              <button type="button" className="ad-btn-primary ad-shiny-tab" onClick={() => setCreateModalOpen(true)}>
                + New Officer
              </button>
            )}
            <button type="button" onClick={() => setCompactMode((c) => !c)}>
              {compactMode ? 'Comfort' : 'Compact'}
            </button>
            {section === 'Overview' && (
              <button
                type="button"
                onClick={() => {
                  exportCsv('admin-grievances-snapshot', grievances, [
                    'grievance_id',
                    'title',
                    'department_id',
                    'category_id',
                    'priority',
                    'status',
                    'assigned_officer_user_id',
                    'policy_sensitive',
                    'created_at',
                  ])
                  showToast('Snapshot CSV exported.')
                }}
              >
                Export CSV
              </button>
            )}
          </div>
        </div>

        {notificationsOpen && (
          <div className="ad-card ad-stage-enter" role="region" aria-label="Admin Alerts Center">
            <div className="ad-bar" style={{ marginBottom: '0.5rem' }}>
              <h3 style={{ margin: 0, marginRight: 'auto' }}>
                Live Alerts Center ({unreadNotifCount} unread · {repairReviews.length} senior review)
              </h3>
              <button type="button" onClick={() => { navigateSection('Reviews & Comms'); setNotificationsOpen(false) }}>
                Open Full Inbox
              </button>
              <button type="button" disabled={unreadNotifCount === 0} onClick={() => void handleMarkAllNotifsRead()}>
                Mark All Read
              </button>
              <button type="button" onClick={() => setNotificationsOpen(false)}>Close</button>
            </div>
            {routingNotifs.length > 0 && (
              <div style={{ display: 'grid', gap: '0.4rem', marginBottom: '0.65rem', maxHeight: '260px', overflowY: 'auto' }}>
                {routingNotifs.slice(0, 6).map((n) => {
                  const b = formatNotifBadge(n.notification_type)
                  return (
                    <div
                      key={n.notification_id}
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        gap: '0.5rem',
                        flexWrap: 'wrap',
                        padding: '0.45rem 0.6rem',
                        border: n.is_read ? '1px solid #e5e7eb' : '1px solid #18181b',
                        borderRadius: '6px',
                        background: n.is_read ? '#fff' : '#f8fafc',
                        fontSize: '0.82rem',
                      }}
                    >
                      <div style={{ minWidth: 0 }}>
                        <span className={b.className}>{b.label}</span>{' '}
                        <strong>{n.title}</strong>
                        <div className="ad-note">{n.message}</div>
                      </div>
                      <div className="ad-bar" style={{ marginBottom: 0 }}>
                        {n.grievance_id && (
                          <button
                            type="button"
                            className="ad-btn-primary"
                            onClick={() => {
                              setCoordGrievanceId(n.grievance_id)
                              navigateSection('Reviews & Comms')
                              setNotificationsOpen(false)
                            }}
                          >
                            Handle
                          </button>
                        )}
                        {!n.is_read && (
                          <button type="button" onClick={() => void handleMarkNotifRead(n.notification_id)}>
                            Read
                          </button>
                        )}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
            <div className="ad-bar" style={{ marginBottom: 0 }}>
              <button
                type="button"
                className="ad-btn-primary"
                onClick={() => {
                  setGrievanceFilter({ status: 'DISPUTED' })
                  navigateSection('Grievance Operations')
                  setNotificationsOpen(false)
                }}
              >
                Review Disputed ({counts.disputed})
              </button>
              <button
                type="button"
                onClick={() => {
                  setGrievanceFilter({ sensitive: true })
                  navigateSection('Grievance Operations')
                  setNotificationsOpen(false)
                }}
              >
                Review Sensitive ({counts.sensitive})
              </button>
              <button
                type="button"
                onClick={() => {
                  navigateSection('Security & Audit')
                  setNotificationsOpen(false)
                }}
              >
                Audit Logs ({counts.deniedAudits})
              </button>
            </div>
          </div>
        )}

        <div key={`${section}-${visitKey}`} className="ad-stage-enter">
          {section === 'Overview' && (
            <>
              <AdminOverviewSection
                token={token}
                grievances={grievances}
                totalGrievances={totalGrievances}
                departments={departments}
                categories={categories}
                users={users}
                slaAlerts={slaAlerts}
                auditLogs={auditLogs}
                loading={loading}
                error={error}
                globalQuery={globalQuery}
                onRefresh={() => loadAll(false)}
                onOpenGrievanceFilter={(f) => {
                  setGrievanceFilter(f)
                  navigateSection('Grievance Operations')
                }}
                onSelectGrievance={(gid) => void openGrievanceDetail(gid)}
                onSelectRecord={setDrawerRecord}
              />
              <WardHotspotAndExceptionsPanel
                token={token}
                onSelectGrievance={(gid) => void openGrievanceDetail(gid)}
                onRefreshParent={() => void loadAll(true)}
              />
              <SilentCitizenPanel token={token} role="ADMIN" />
            </>
          )}

          {section === 'Reviews & Comms' && (
            <AdminUpdatesInboxSection
              token={token}
              notifications={routingNotifs}
              unreadCount={unreadNotifCount}
              repairReviews={repairReviews}
              grievances={grievances}
              users={users}
              initialGrievanceId={coordGrievanceId}
              lastPollAt={lastPollAt}
              onMarkRead={handleMarkNotifRead}
              onMarkAllRead={handleMarkAllNotifsRead}
              onRefreshAll={async () => {
                await Promise.all([loadAll(true), loadLiveAlerts()])
              }}
              onOpenGrievance={(gid) => void openGrievanceDetail(gid)}
              onToast={showToast}
            />
          )}

          {section === 'Officer & User Management' && (
            <AdminOfficersSection
              token={token}
              currentAdminEmail={userEmail}
              users={users}
              departments={departments}
              grievances={grievances}
              globalQuery={globalQuery}
              onRefresh={() => loadAll(true)}
            />
          )}

          {section === 'Grievance Operations' && (
            <AdminGrievanceOpsSection
              token={token}
              grievances={grievances}
              departments={departments}
              categories={categories}
              users={users}
              slaAlerts={slaAlerts}
              auditLogs={auditLogs}
              globalQuery={globalQuery}
              initialFilter={grievanceFilter}
              onRefresh={() => loadAll(true)}
              onSelectGrievance={(gid) => void openGrievanceDetail(gid)}
            />
          )}

          {section === 'AI Intelligence & Control' && (
            <AdminAiControlSection
              token={token}
              categories={categories}
              refreshSignal={lastUpdated}
              grievances={grievances}
              departments={departments}
              auditLogs={auditLogs}
              onSelectGrievance={(gid) => void openGrievanceDetail(gid)}
            />
          )}

          {section === 'Security & Audit' && (
            <AdminSecurityAuditSection
              token={token}
              refreshSignal={lastUpdated}
              grievances={grievances}
              globalQuery={globalQuery}
            />
          )}

          {section === 'Configuration & Analytics' && (
            <AdminConfigAnalyticsSection
              token={token}
              grievances={grievances}
              departments={departments}
              slaAlerts={slaAlerts}
              auditLogs={auditLogs}
              refreshSignal={lastUpdated}
              onSelectGrievance={(gid) => void openGrievanceDetail(gid)}
              onPolicyChanged={() => void loadAll(true)}
            />
          )}

          {section === 'Operations & AI' && (
            <div className="ad-ops-embed">
              <OperationsWorkspace
                token={token}
                userEmail={userEmail}
                role="ADMIN"
                onSignOut={onSignOut}
                embedded
              />
            </div>
          )}
        </div>

        {/* Dedicated Create Officer / Admin Modal triggered by + New Officer button */}
        {createModalOpen && (
          <div className="ad-modal-backdrop" role="dialog" aria-modal="true" aria-label="Create Officer Account">
            <div className="ad-modal ad-stage-enter" style={{ width: 'min(560px, 100%)' }}>
              <div className="ad-bar" style={{ justifyContent: 'space-between', marginBottom: '0.35rem' }}>
                <h3 style={{ margin: 0 }}>Create Officer / Admin Account</h3>
                <button type="button" onClick={() => setCreateModalOpen(false)}>Close</button>
              </div>
              <p className="ad-note" style={{ margin: 0 }}>
                Credentials are saved securely to the database (password hashed server-side).
              </p>

              {createErr && <div className="ad-error" style={{ marginTop: '0.75rem' }}>{createErr}</div>}

              <form onSubmit={(e) => void handleCreateOfficerSubmit(e)} className="ad-officer-modal-grid">
                <label>
                  <span>Full Name</span>
                  <input name="full_name" placeholder="e.g. Rajesh Deshmukh" minLength={2} required />
                </label>
                <label>
                  <span>Official Email</span>
                  <input name="email" type="email" placeholder="officer@gov.in" required />
                </label>
                <label>
                  <span>Password (min 12 chars)</span>
                  <input
                    name="password"
                    type="password"
                    placeholder="Minimum 12 characters"
                    minLength={12}
                    autoComplete="new-password"
                    required
                  />
                </label>
                <label>
                  <span>Role</span>
                  <select value={newRole} onChange={(e) => setNewRole(e.target.value as 'OFFICER' | 'ADMIN')}>
                    <option value="OFFICER">OFFICER</option>
                    <option value="ADMIN">ADMIN</option>
                  </select>
                </label>
                {newRole === 'OFFICER' && (
                  <label className="ad-span-2">
                    <span>Assigned Department</span>
                    <select name="department_id" required>
                      <option value="">Select department…</option>
                      {departments.map((d) => (
                        <option key={String(d.department_id)} value={String(d.department_id)}>
                          {String(d.department_name ?? d.name ?? d.department_id)}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {newRole === 'OFFICER' && (
                  <label className="ad-span-2" style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                    <input type="checkbox" name="sensitive" />
                    <span>Allow handling of Sensitive &amp; Identity-Hiding grievances</span>
                  </label>
                )}
                <div className="ad-span-2 ad-bar" style={{ marginTop: '0.5rem', marginBottom: 0 }}>
                  <button type="submit" className="ad-btn-primary ad-shiny-tab" disabled={creatingOfficer}>
                    {creatingOfficer ? 'Saving to Database…' : `Save ${newRole} Account`}
                  </button>
                  <button type="button" onClick={() => setCreateModalOpen(false)}>Cancel</button>
                </div>
              </form>
            </div>
          </div>
        )}

        {drawerRecord && (
          <div className="ad-drawer ad-stage-enter" role="dialog" aria-label="Record details">
            <div className="ad-bar" style={{ justifyContent: 'space-between' }}>
              <h3 style={{ margin: 0 }}>Record Details</h3>
              <button type="button" onClick={() => setDrawerRecord(null)}>Close</button>
            </div>
            <div className="ad-bar">
              {Boolean(drawerRecord.grievance_id) && (
                <>
                  <button
                    type="button"
                    className="ad-btn-primary"
                    onClick={() => copyText(String(drawerRecord.grievance_id), 'Grievance ID')}
                  >
                    Copy ID
                  </button>
                  <button type="button" onClick={() => toggleBookmark(String(drawerRecord.grievance_id))}>
                    {bookmarks.includes(String(drawerRecord.grievance_id)) ? 'Unpin' : 'Pin Case'}
                  </button>
                </>
              )}
              <button type="button" onClick={() => setDrawerTab(drawerTab === 'fields' ? 'json' : 'fields')}>
                {drawerTab === 'fields' ? 'Raw JSON' : 'Formatted'}
              </button>
            </div>
            {drawerTab === 'fields' ? (
              <>
                <dl>
                  {Object.entries(drawerRecord)
                    .filter(([k]) => !isSensitiveField(k))
                    .map(([k, v]) => (
                      <div key={k}>
                        <dt>{k.replaceAll('_', ' ')}</dt>
                        <dd>{k.endsWith('_at') ? formatIsoDate(v) : safeText(v)}</dd>
                      </div>
                    ))}
                </dl>
                {Boolean(drawerRecord.grievance_id) && (
                  <AdminCaseActionPanel
                    token={token}
                    grievanceId={String(drawerRecord.grievance_id)}
                    grievanceStatus={String(drawerRecord.status ?? '')}
                    departmentId={drawerRecord.department_id ? String(drawerRecord.department_id) : undefined}
                    officers={users.filter((u) => u.role === 'OFFICER' && u.is_active)}
                    onChanged={() => {
                      void loadAll(true)
                      void loadLiveAlerts()
                      void openGrievanceDetail(String(drawerRecord.grievance_id))
                    }}
                    onToast={showToast}
                  />
                )}
                {Boolean(drawerRecord.grievance_id) && (
                  <GrievanceRoutingInspector
                    token={token}
                    grievanceId={String(drawerRecord.grievance_id)}
                    canSimulate
                    onChanged={() => {
                      void loadAll(true)
                      void openGrievanceDetail(String(drawerRecord.grievance_id))
                    }}
                  />
                )}
                {Boolean(drawerRecord.grievance_id) && (
                  <TaskDependencyPanel
                    token={token}
                    grievanceId={String(drawerRecord.grievance_id)}
                    role="ADMIN"
                    onChanged={() => void loadAll(true)}
                  />
                )}
              </>
            ) : (
              <pre style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontSize: '0.78rem' }}>
                {JSON.stringify(
                  Object.fromEntries(Object.entries(drawerRecord).filter(([k]) => !isSensitiveField(k))),
                  null,
                  2,
                )}
              </pre>
            )}
          </div>
        )}

        {commandOpen && (
          <div className="ad-modal-backdrop" role="dialog" aria-modal="true" aria-label="Quick Jump">
            <div className="ad-modal ad-stage-enter">
              <div className="ad-bar" style={{ justifyContent: 'space-between' }}>
                <h3 style={{ margin: 0 }}>Quick Jump</h3>
                <button type="button" onClick={() => setCommandOpen(false)}>Esc</button>
              </div>
              <input
                autoFocus
                style={{ width: '100%', marginBottom: '0.75rem' }}
                placeholder="Type a section or action…"
                value={commandQuery}
                onChange={(e) => setCommandQuery(e.target.value)}
              />
              <div style={{ display: 'grid', gap: '0.4rem', maxHeight: '280px', overflowY: 'auto' }}>
                {filteredCommands.map((cmd) => (
                  <button
                    key={cmd.label}
                    type="button"
                    style={{ textAlign: 'start' }}
                    onClick={() => {
                      cmd.action()
                      setCommandOpen(false)
                      setCommandQuery('')
                    }}
                  >
                    {cmd.label}
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}
      </main>
    </div>
  )
}
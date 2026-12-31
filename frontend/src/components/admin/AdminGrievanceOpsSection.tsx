import { useState } from 'react'
import { type Row } from '../../api/adminClient.ts'
import { adjudicateDisputedGrievance, adminAssignGrievance } from '../../api/operationsClient.ts'
import type { AdminAdjudicateAction, SlaAlertItem } from '../../types/operations.ts'
import { exportCsv, formatIsoDate, grievanceLabel, safeText } from './adminUtils.ts'

interface AdminGrievanceOpsSectionProps {
  token: string
  grievances: Row[]
  departments: Row[]
  categories: Row[]
  users: Row[]
  slaAlerts: SlaAlertItem[]
  auditLogs: Row[]
  globalQuery: string
  initialFilter?: { status?: string; department_id?: string; sensitive?: boolean }
  onRefresh: () => Promise<void>
  onSelectGrievance: (grievanceId: string) => void
}

type OpsTab = 'grievances' | 'assign' | 'departments' | 'categories' | 'disputes' | 'escalations'

export function AdminGrievanceOpsSection({
  token,
  grievances,
  departments,
  categories,
  users,
  slaAlerts,
  auditLogs,
  globalQuery,
  initialFilter,
  onRefresh,
  onSelectGrievance,
}: AdminGrievanceOpsSectionProps) {
  const [tab, setTab] = useState<OpsTab>('grievances')
  const [statusFilter, setStatusFilter] = useState(initialFilter?.status ?? '')
  const [deptFilter, setDeptFilter] = useState(initialFilter?.department_id ?? '')
  const [sensitiveOnly, setSensitiveOnly] = useState(Boolean(initialFilter?.sensitive))
  const [sortBy, setSortBy] = useState<'created_at' | 'priority' | 'status'>('created_at')
  const [page, setPage] = useState(0)
  const pageSize = 15

  // Feature 14: Grievance Assignment
  const [assignGrievanceId, setAssignGrievanceId] = useState('')
  const [assignOfficerId, setAssignOfficerId] = useState('')
  const [assignReason, setAssignReason] = useState('')
  const [confirmAssign, setConfirmAssign] = useState(false)

  // Feature 17: Dispute Adjudication
  const [adjudicateTarget, setAdjudicateTarget] = useState<{
    grievanceId: string
    action: AdminAdjudicateAction
  } | null>(null)
  const [citizenSummary, setCitizenSummary] = useState('')
  const [rejectionReason, setRejectionReason] = useState('')

  // Feature 15/18 filters
  const [deptDetail, setDeptDetail] = useState<Row | null>(null)
  const [escDeptFilter, setEscDeptFilter] = useState('')

  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')

  const deptName = (deptId: unknown) => {
    const match = departments.find((d) => String(d.department_id) === String(deptId))
    return match ? String(match.department_name ?? match.name ?? deptId) : safeText(deptId)
  }

  const officerName = (officerId: unknown) => {
    if (!officerId) return 'Unassigned'
    const match = users.find((u) => String(u.user_id) === String(officerId))
    return match ? String(match.full_name ?? match.email) : String(officerId).slice(0, 10)
  }

  const officers = users.filter((u) => u.role === 'OFFICER' && u.is_active)

  const filteredGrievances = grievances
    .filter((g) => {
      if (statusFilter && String(g.status) !== statusFilter) return false
      if (deptFilter && String(g.department_id) !== deptFilter) return false
      if (sensitiveOnly && !g.policy_sensitive) return false
      if (globalQuery && !JSON.stringify(g).toLowerCase().includes(globalQuery.toLowerCase())) return false
      return true
    })
    .sort((a, b) => String(b[sortBy] ?? '').localeCompare(String(a[sortBy] ?? '')))

  const pagedGrievances = filteredGrievances.slice(page * pageSize, (page + 1) * pageSize)
  const disputedGrievances = grievances.filter((g) => String(g.status) === 'DISPUTED')

  const escalationEvents = auditLogs.filter(
    (a) =>
      String(a.action).includes('ESCALATION') &&
      (!escDeptFilter || String(a.metadata_json ?? '').includes(escDeptFilter)),
  )

  const selectedAssignGrievance = grievances.find((g) => String(g.grievance_id) === assignGrievanceId)
  const deptEligibleOfficers = selectedAssignGrievance
    ? officers.filter((o) => String(o.department_id) === String(selectedAssignGrievance.department_id))
    : officers

  async function executeAssign() {
    if (!assignGrievanceId || !assignOfficerId || assignReason.trim().length < 5) {
      setErr('Select a grievance, officer, and enter a reason (min 5 chars).')
      return
    }
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      await adminAssignGrievance(token, assignGrievanceId, {
        officer_user_id: assignOfficerId,
        department_id: selectedAssignGrievance ? String(selectedAssignGrievance.department_id) : null,
        assignment_reason: assignReason.trim(),
      })
      setMsg(`Assigned grievance ${assignGrievanceId} to ${officerName(assignOfficerId)}.`)
      setConfirmAssign(false)
      setAssignReason('')
      await onRefresh()
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : 'Assignment failed.')
    } finally {
      setBusy(false)
    }
  }

  async function executeAdjudication() {
    if (!adjudicateTarget) return
    if (citizenSummary.trim().length < 5) {
      setErr('Citizen resolution summary must be at least 5 characters.')
      return
    }
    if (adjudicateTarget.action === 'REJECT' && rejectionReason.trim().length < 5) {
      setErr('Rejection reason is mandatory (min 5 characters).')
      return
    }
    setBusy(true)
    setErr('')
    setMsg('')
    try {
      await adjudicateDisputedGrievance(token, adjudicateTarget.grievanceId, {
        action: adjudicateTarget.action,
        citizen_summary: citizenSummary.trim(),
        rejection_reason: adjudicateTarget.action === 'REJECT' ? rejectionReason.trim() : undefined,
      })
      setMsg(`Dispute ${adjudicateTarget.grievanceId} adjudicated (${adjudicateTarget.action}).`)
      setAdjudicateTarget(null)
      setCitizenSummary('')
      setRejectionReason('')
      await onRefresh()
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : 'Adjudication failed.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <div className="ad-subtabs" role="tablist" aria-label="Grievance Operations tabs">
        {(
          [
            ['grievances', 'All Grievances'],
            ['assign', 'Assign / Reassign'],
            ['departments', 'Department Directory'],
            ['categories', 'Categories & SLA'],
            ['disputes', `Disputes & Appeals (${disputedGrievances.length})`],
            ['escalations', 'Escalations'],
          ] as [OpsTab, string][]
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            onClick={() => setTab(id)}
          >
            {label}
          </button>
        ))}
      </div>

      {msg && <div className="ad-success">{msg}</div>}
      {err && (
        <div className="ad-error" role="alert">
          {err}
        </div>
      )}

      {tab === 'grievances' && (
        <div className="ad-card">
          <div className="ad-bar">
            <select aria-label="Filter status" value={statusFilter} onChange={(e) => { setStatusFilter(e.target.value); setPage(0) }}>
              <option value="">All statuses</option>
              {['SUBMITTED', 'UNDER_HUMAN_REVIEW', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'DISPUTED', 'REOPENED', 'CLOSED', 'REJECTED'].map((s) => (
                <option key={s} value={s}>{s}</option>
              ))}
            </select>
            <select aria-label="Filter department" value={deptFilter} onChange={(e) => { setDeptFilter(e.target.value); setPage(0) }}>
              <option value="">All departments</option>
              {departments.map((d) => (
                <option key={String(d.department_id)} value={String(d.department_id)}>
                  {String(d.department_name ?? d.name ?? d.department_id)}
                </option>
              ))}
            </select>
            <select aria-label="Sort by" value={sortBy} onChange={(e) => setSortBy(e.target.value as 'created_at' | 'priority' | 'status')}>
              <option value="created_at">Sort: Created Date</option>
              <option value="priority">Sort: Priority</option>
              <option value="status">Sort: Status</option>
            </select>
            <label className="ad-note">
              <input type="checkbox" checked={sensitiveOnly} onChange={(e) => setSensitiveOnly(e.target.checked)} /> Sensitive only
            </label>
            <button
              type="button"
              disabled={filteredGrievances.length === 0}
              onClick={() =>
                exportCsv('grievances-governance', filteredGrievances, [
                  'grievance_id',
                  'category_id',
                  'department_id',
                  'priority',
                  'status',
                  'assigned_officer_user_id',
                  'policy_sensitive',
                  'sla_due_at',
                  'created_at',
                ])
              }
            >
              Export CSV
            </button>
          </div>
          {pagedGrievances.length === 0 ? (
            <p className="ad-note">No grievances match the selected filters.</p>
          ) : (
            <div className="ad-table">
              <table>
                <thead>
                  <tr>
                    <th>Grievance ID</th>
                    <th>Category</th>
                    <th>Department</th>
                    <th>Priority</th>
                    <th>Status</th>
                    <th>Assigned Officer</th>
                    <th>Sensitive</th>
                    <th>Created</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {pagedGrievances.map((g) => (
                    <tr key={String(g.grievance_id)}>
                      <td>{String(g.grievance_id).slice(0, 10)}…</td>
                      <td>{safeText(g.category_id)}</td>
                      <td>{deptName(g.department_id)}</td>
                      <td>{safeText(g.priority)}</td>
                      <td>{safeText(g.status)}</td>
                      <td>
                        {g.status === 'ASSIGNED' && !g.assigned_officer_user_id ? (
                          <button
                            type="button"
                            className="ad-badge ad-badge-warn"
                            title="Status is ASSIGNED but no officer is set"
                            onClick={() => {
                              setAssignGrievanceId(String(g.grievance_id))
                              setAssignOfficerId('')
                              setTab('assign')
                            }}
                          >
                            Needs officer
                          </button>
                        ) : (
                          officerName(g.assigned_officer_user_id)
                        )}
                      </td>
                      <td>{g.policy_sensitive ? 'Yes' : 'No'}</td>
                      <td>{formatIsoDate(g.created_at)}</td>
                      <td>
                        <button type="button" onClick={() => onSelectGrievance(String(g.grievance_id))}>
                          View
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="ad-bar" style={{ marginTop: '0.75rem' }}>
            <button type="button" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>Previous</button>
            <span className="ad-note">Page {page + 1} of {Math.max(1, Math.ceil(filteredGrievances.length / pageSize))}</span>
            <button type="button" disabled={(page + 1) * pageSize >= filteredGrievances.length} onClick={() => setPage((p) => p + 1)}>Next</button>
          </div>
        </div>
      )}

      {tab === 'assign' && (
        <div className="ad-card">
          <h2>Grievance-to-Officer Assignment & Reassignment</h2>
          <p className="ad-note" style={{ marginBottom: '0.85rem' }}>
            Assigns a specific grievance to an eligible department officer (distinct from Officer home-department reassignment).
          </p>
          <div className="ad-form">
            <select aria-label="Select grievance" value={assignGrievanceId} onChange={(e) => { setAssignGrievanceId(e.target.value); setAssignOfficerId('') }}>
              <option value="">Select grievance…</option>
              {grievances.map((g) => (
                <option key={String(g.grievance_id)} value={String(g.grievance_id)}>
                  {grievanceLabel(g, categories)}
                </option>
              ))}
            </select>
            <select aria-label="Select department officer" value={assignOfficerId} onChange={(e) => setAssignOfficerId(e.target.value)}>
              <option value="">Select officer…</option>
              {deptEligibleOfficers.map((o) => (
                <option key={String(o.user_id)} value={String(o.user_id)}>
                  {String(o.full_name ?? o.email)} ({deptName(o.department_id)})
                </option>
              ))}
            </select>
            <input
              aria-label="Assignment reason"
              placeholder="Assignment reason (min 5 chars)"
              value={assignReason}
              onChange={(e) => setAssignReason(e.target.value)}
            />
            <button type="button" className="ad-btn-primary" onClick={() => setConfirmAssign(true)} disabled={!assignGrievanceId || !assignOfficerId}>
              Review & Assign
            </button>
          </div>
          {selectedAssignGrievance && (
            <p className="ad-note">
              Current assignment: <strong>{officerName(selectedAssignGrievance.assigned_officer_user_id)}</strong> in{' '}
              <strong>{deptName(selectedAssignGrievance.department_id)}</strong>.
            </p>
          )}
        </div>
      )}

      {tab === 'departments' && (
        <div className="ad-card">
          <h2>Department Directory</h2>
          <p className="ad-note" style={{ marginBottom: '0.85rem' }}>
            Read-only master directory. Departments cannot be created or edited here.
          </p>
          <div className="ad-table">
            <table>
              <thead>
                <tr>
                  <th>Department ID</th>
                  <th>Department Name</th>
                  <th>Officers</th>
                  <th>Active Grievances</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {departments.map((d) => {
                  const did = String(d.department_id)
                  const offCount = users.filter((u) => u.role === 'OFFICER' && String(u.department_id) === did).length
                  const gCount = grievances.filter((g) => String(g.department_id) === did).length
                  return (
                    <tr key={did}>
                      <td>{did}</td>
                      <td>{String(d.department_name ?? d.name ?? did)}</td>
                      <td>{offCount}</td>
                      <td>{gCount}</td>
                      <td>
                        <button type="button" onClick={() => setDeptDetail(d)}>Details</button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === 'categories' && (
        <div className="ad-card">
          <h2>Category & SLA Configuration Governance</h2>
          <p className="ad-note" style={{ marginBottom: '0.85rem' }}>
            Read-only view from Category Master. Categories and SLAs cannot be edited here.
          </p>
          <div className="ad-table">
            <table>
              <thead>
                <tr>
                  <th>Category ID</th>
                  <th>Category</th>
                  <th>Department</th>
                  <th>Default Priority</th>
                  <th>SLA (Days)</th>
                  <th>Sensitive</th>
                </tr>
              </thead>
              <tbody>
                {categories.map((c) => (
                  <tr key={String(c.category_id)}>
                    <td>{String(c.category_id)}</td>
                    <td>{safeText(c.category)}</td>
                    <td>{deptName(c.responsible_department_id ?? c.department_id)}</td>
                    <td>{safeText(c.default_priority)}</td>
                    <td>{safeText(c.sla_days)}</td>
                    <td>{c.sensitive ? 'Yes' : 'No'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === 'disputes' && (
        <div className="ad-card">
          <h2>Dispute & Appeal Adjudication</h2>
          {disputedGrievances.length === 0 ? (
            <p className="ad-note">No grievances are currently in DISPUTED status.</p>
          ) : (
            <div className="ad-table">
              <table>
                <thead>
                  <tr>
                    <th>Grievance ID</th>
                    <th>Title</th>
                    <th>Department</th>
                    <th>Priority</th>
                    <th>Adjudicate</th>
                  </tr>
                </thead>
                <tbody>
                  {disputedGrievances.map((g) => {
                    const gid = String(g.grievance_id)
                    return (
                      <tr key={gid}>
                        <td>
                          <button type="button" onClick={() => onSelectGrievance(gid)}>{gid.slice(0, 10)}…</button>
                        </td>
                        <td>{safeText(g.title)}</td>
                        <td>{deptName(g.department_id)}</td>
                        <td>{safeText(g.priority)}</td>
                        <td>
                          <div className="ad-bar" style={{ marginBottom: 0 }}>
                            <button type="button" onClick={() => setAdjudicateTarget({ grievanceId: gid, action: 'REOPEN' })}>Reopen</button>
                            <button type="button" className="ad-btn-primary" onClick={() => setAdjudicateTarget({ grievanceId: gid, action: 'CLOSE' })}>Close</button>
                            <button type="button" className="ad-btn-danger" onClick={() => setAdjudicateTarget({ grievanceId: gid, action: 'REJECT' })}>Reject</button>
                          </div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {tab === 'escalations' && (
        <div className="ad-card">
          <div className="ad-bar">
            <h2 style={{ marginRight: 'auto' }}>Escalation Management</h2>
            <select aria-label="Filter escalation dept" value={escDeptFilter} onChange={(e) => setEscDeptFilter(e.target.value)}>
              <option value="">All departments</option>
              {departments.map((d) => (
                <option key={String(d.department_id)} value={String(d.department_id)}>
                  {String(d.department_name ?? d.name ?? d.department_id)}
                </option>
              ))}
            </select>
          </div>
          <p className="ad-note" style={{ marginBottom: '0.75rem' }}>
            Active SLA escalations ({slaAlerts.filter((a) => Boolean((a as unknown as Record<string, unknown>).already_escalated)).length}) & escalation audit events ({escalationEvents.length}).
          </p>
          <div className="ad-table">
            <table>
              <thead>
                <tr>
                  <th>Timestamp</th>
                  <th>Grievance ID</th>
                  <th>Action</th>
                  <th>Outcome</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {escalationEvents.map((ev) => (
                  <tr key={String(ev.audit_id)}>
                    <td>{formatIsoDate(ev.created_at)}</td>
                    <td>{safeText(ev.resource_id)}</td>
                    <td>{safeText(ev.action)}</td>
                    <td>{safeText(ev.outcome)}</td>
                    <td>
                      {Boolean(ev.resource_id) && (
                        <button type="button" onClick={() => onSelectGrievance(String(ev.resource_id))}>Inspect</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {deptDetail && (
        <div className="ad-drawer" role="dialog" aria-label="Department detail">
          <button type="button" onClick={() => setDeptDetail(null)}>Close</button>
          <h3 style={{ marginTop: '0.85rem' }}>{String(deptDetail.department_name ?? deptDetail.name)}</h3>
          <p className="ad-note">Department ID: {String(deptDetail.department_id)}</p>
          <button
            type="button"
            className="ad-btn-primary"
            onClick={() => {
              setDeptFilter(String(deptDetail.department_id))
              setDeptDetail(null)
              setTab('grievances')
            }}
          >
            Open Department Grievances
          </button>
        </div>
      )}

      {confirmAssign && (
        <div className="ad-modal-backdrop" role="dialog" aria-modal="true" aria-label="Confirm Grievance Assignment">
          <div className="ad-modal">
            <h3>Confirm Grievance Assignment</h3>
            <p className="ad-note">
              Assign <code>{assignGrievanceId}</code> to <strong>{officerName(assignOfficerId)}</strong>?
            </p>
            <div className="ad-bar" style={{ marginTop: '1rem', marginBottom: 0 }}>
              <button type="button" className="ad-btn-primary" disabled={busy} onClick={() => void executeAssign()}>Confirm</button>
              <button type="button" onClick={() => setConfirmAssign(false)}>Cancel</button>
            </div>
          </div>
        </div>
      )}

      {adjudicateTarget && (
        <div className="ad-modal-backdrop" role="dialog" aria-modal="true" aria-label="Adjudicate Dispute">
          <div className="ad-modal">
            <h3>Confirm Dispute Adjudication ({adjudicateTarget.action})</h3>
            <div className="ad-form" style={{ flexDirection: 'column', alignItems: 'stretch' }}>
              <textarea
                aria-label="Citizen resolution summary"
                placeholder="Citizen resolution summary (min 5 chars)"
                value={citizenSummary}
                onChange={(e) => setCitizenSummary(e.target.value)}
                rows={3}
              />
              {adjudicateTarget.action === 'REJECT' && (
                <textarea
                  aria-label="Mandatory rejection reason"
                  placeholder="Mandatory rejection reason (min 5 chars)"
                  value={rejectionReason}
                  onChange={(e) => setRejectionReason(e.target.value)}
                  rows={2}
                />
              )}
            </div>
            <div className="ad-bar" style={{ marginBottom: 0 }}>
              <button type="button" className="ad-btn-primary" disabled={busy} onClick={() => void executeAdjudication()}>Confirm</button>
              <button type="button" onClick={() => setAdjudicateTarget(null)}>Cancel</button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
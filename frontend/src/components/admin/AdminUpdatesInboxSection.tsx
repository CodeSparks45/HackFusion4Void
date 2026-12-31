import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  adminResolveGrievance,
  listAdminCaseNotes,
  sendAdminCaseMessage,
  type CaseCoordinationNote,
  type Row,
} from '../../api/adminClient.ts'
import {
  adminAssignGrievance,
  reviewRepairVerification,
  type RepairVerification,
} from '../../api/operationsClient.ts'
import type { SystemNotificationItem } from '../../api/routingClient.ts'
import { formatIsoDate, safeText } from './adminUtils.ts'

const SENIOR_REVIEW_TYPES = new Set([
  'SENIOR_REVIEW_REQUESTED',
  'REPAIR_SENIOR_REVIEW_NEEDED',
  'RECOMMENDATION_REVIEW_NEEDED',
  'RECOMMENDATION_REVIEWED',
  'MANUAL_ESCALATION_ALERT',
  'HUMAN_INTERVENTION_REQUIRED',
  'SLA_ESCALATION',
])

const LIFECYCLE_TYPES = new Set([
  'ADMIN_ASSIGNMENT_ALERT',
  'MANUAL_ASSIGNMENT',
  'AI_ASSIGNMENT',
  'GRIEVANCE_IN_PROGRESS',
  'GRIEVANCE_RESOLVED',
  'CITIZEN_CONFIRMATION',
  'CITIZEN_DISPUTE',
  'ADMIN_ADJUDICATION',
  'ADMIN_RESOLVED',
])

const MESSAGE_TYPES = new Set(['OFFICER_MESSAGE_TO_ADMIN', 'ADMIN_MESSAGE_TO_OFFICER'])

export function formatNotifBadge(type: string): { label: string; className: string } {
  switch (type) {
    case 'SENIOR_REVIEW_REQUESTED':
    case 'REPAIR_SENIOR_REVIEW_NEEDED':
    case 'HUMAN_INTERVENTION_REQUIRED':
      return { label: 'SENIOR REVIEW', className: 'ad-badge ad-badge-danger' }
    case 'CITIZEN_DISPUTE':
    case 'MANUAL_ESCALATION_ALERT':
    case 'SLA_ESCALATION':
      return { label: type.replaceAll('_', ' '), className: 'ad-badge ad-badge-danger' }
    case 'RECOMMENDATION_REVIEW_NEEDED':
    case 'RECOMMENDATION_REVIEWED':
    case 'OFFICER_MESSAGE_TO_ADMIN':
      return { label: type.replaceAll('_', ' '), className: 'ad-badge ad-badge-warn' }
    case 'GRIEVANCE_RESOLVED':
    case 'CITIZEN_CONFIRMATION':
    case 'ADMIN_RESOLVED':
      return { label: type.replaceAll('_', ' '), className: 'ad-badge' }
    default:
      return { label: type.replaceAll('_', ' '), className: 'ad-badge' }
  }
}

export function AdminCaseActionPanel({
  token,
  grievanceId,
  grievanceStatus,
  departmentId,
  officers,
  onChanged,
  onToast,
}: {
  token: string
  grievanceId: string
  grievanceStatus?: string
  departmentId?: string
  officers: Row[]
  onChanged: () => void
  onToast: (msg: string) => void
}) {
  const [notes, setNotes] = useState<CaseCoordinationNote[]>([])
  const [loading, setLoading] = useState(true)
  const [message, setMessage] = useState('')
  const [noteType, setNoteType] = useState<'CLARIFICATION_REQUEST' | 'INTERNAL_NOTE' | 'DISPUTE_FINDING'>(
    'CLARIFICATION_REQUEST',
  )
  const [resolveSummary, setResolveSummary] = useState('')
  const [citizenSummary, setCitizenSummary] = useState('')
  const [reassignOfficerId, setReassignOfficerId] = useState('')
  const [reassignReason, setReassignReason] = useState('')
  const [busy, setBusy] = useState('')
  const [err, setErr] = useState('')
  const [ok, setOk] = useState('')

  const loadNotes = useCallback(async () => {
    setLoading(true)
    try {
      const res = await listAdminCaseNotes(token, grievanceId)
      setNotes(Array.isArray(res.items) ? res.items : [])
    } catch {
      setNotes([])
    } finally {
      setLoading(false)
    }
  }, [token, grievanceId])

  useEffect(() => {
    void loadNotes()
  }, [loadNotes])

  const eligibleOfficers = useMemo(
    () =>
      departmentId
        ? officers.filter((o) => String(o.department_id) === String(departmentId))
        : officers,
    [officers, departmentId],
  )

  const canResolve = !['RESOLVED', 'CLOSED', 'REJECTED'].includes(String(grievanceStatus ?? ''))

  async function handleSend() {
    if (message.trim().length < 3) {
      setErr('Message must be at least 3 characters.')
      return
    }
    setBusy('msg')
    setErr('')
    setOk('')
    try {
      await sendAdminCaseMessage(token, grievanceId, {
        note_type: noteType,
        content: message.trim(),
      })
      setMessage('')
      setOk('Message sent to the assigned officer.')
      onToast('Instruction sent to officer.')
      await loadNotes()
      onChanged()
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : 'Could not send message.')
    } finally {
      setBusy('')
    }
  }

  async function handleResolve() {
    if (resolveSummary.trim().length < 5) {
      setErr('Resolution summary must be at least 5 characters.')
      return
    }
    setBusy('resolve')
    setErr('')
    setOk('')
    try {
      await adminResolveGrievance(token, grievanceId, {
        resolution_summary: resolveSummary.trim(),
        citizen_summary: citizenSummary.trim() || undefined,
      })
      setResolveSummary('')
      setCitizenSummary('')
      setOk('Case marked RESOLVED by Admin and officer notified.')
      onToast('Case resolved by Admin.')
      onChanged()
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : 'Could not resolve grievance.')
    } finally {
      setBusy('')
    }
  }

  async function handleReassign() {
    if (!reassignOfficerId || reassignReason.trim().length < 5) {
      setErr('Select an officer and enter a reassignment reason (min 5 chars).')
      return
    }
    setBusy('assign')
    setErr('')
    setOk('')
    try {
      await adminAssignGrievance(token, grievanceId, {
        officer_user_id: reassignOfficerId,
        department_id: departmentId ?? null,
        assignment_reason: reassignReason.trim(),
      })
      setReassignReason('')
      setOk('Officer reassigned and notified.')
      onToast('Officer reassigned.')
      onChanged()
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : 'Reassignment failed.')
    } finally {
      setBusy('')
    }
  }

  return (
    <div style={{ marginTop: '1rem', borderTop: '1px solid #e5e7eb', paddingTop: '0.85rem', display: 'grid', gap: '0.85rem' }}>
      <h4 style={{ margin: 0 }}>Officer Communication &amp; Admin Action</h4>
      {ok && <div className="ad-success">{ok}</div>}
      {err && <div className="ad-error" role="alert">{err}</div>}

      {/* 1. Send message / guidance to officer */}
      <div style={{ display: 'grid', gap: '0.45rem' }}>
        <div className="ad-note" style={{ fontWeight: 600 }}>Message / Instructions to Officer</div>
        <select
          aria-label="Message type"
          value={noteType}
          onChange={(e) => setNoteType(e.target.value as typeof noteType)}
        >
          <option value="CLARIFICATION_REQUEST">Instruction / Clarification Request</option>
          <option value="DISPUTE_FINDING">Senior Review Finding</option>
          <option value="INTERNAL_NOTE">Internal Staff Note</option>
        </select>
        <textarea
          rows={2}
          placeholder="Tell the officer how to proceed, ask for site evidence, or share senior review direction…"
          value={message}
          onChange={(e) => setMessage(e.target.value)}
        />
        <div>
          <button
            type="button"
            className="ad-btn-primary"
            disabled={busy !== '' || message.trim().length < 3}
            onClick={() => void handleSend()}
          >
            {busy === 'msg' ? 'Sending…' : 'Send to Officer'}
          </button>
        </div>
      </div>

      {/* 2. Thread */}
      <div>
        <div className="ad-note" style={{ fontWeight: 600, marginBottom: '0.35rem' }}>
          Coordination Thread ({notes.length})
        </div>
        {loading ? (
          <p className="ad-note">Loading thread…</p>
        ) : notes.length === 0 ? (
          <p className="ad-note">No messages or officer notes recorded yet on this case.</p>
        ) : (
          <div style={{ display: 'grid', gap: '0.4rem', maxHeight: '220px', overflowY: 'auto' }}>
            {notes.map((n) => (
              <div
                key={n.note_id}
                style={{
                  border: '1px solid #e5e7eb',
                  borderRadius: '6px',
                  padding: '0.5rem 0.65rem',
                  background: n.author_role === 'ADMIN' ? '#f0fdf4' : '#fafafa',
                  fontSize: '0.82rem',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', flexWrap: 'wrap' }}>
                  <span>
                    <span className="ad-badge">{n.author_role ?? 'STAFF'}</span>{' '}
                    <strong>{n.author_name ?? n.author_email ?? 'Staff'}</strong>{' '}
                    <span className="ad-note">· {n.note_type}</span>
                  </span>
                  <span className="ad-note">{formatIsoDate(n.created_at)}</span>
                </div>
                <div style={{ marginTop: '0.25rem', whiteSpace: 'pre-wrap' }}>{n.content}</div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* 3. Reassign quickly */}
      {canResolve && eligibleOfficers.length > 0 && (
        <div style={{ display: 'grid', gap: '0.4rem', borderTop: '1px dashed #d4d4d8', paddingTop: '0.65rem' }}>
          <div className="ad-note" style={{ fontWeight: 600 }}>Reassign Case</div>
          <select
            aria-label="Reassign to officer"
            value={reassignOfficerId}
            onChange={(e) => setReassignOfficerId(e.target.value)}
          >
            <option value="">Select department officer…</option>
            {eligibleOfficers.map((o) => (
              <option key={String(o.user_id)} value={String(o.user_id)}>
                {String(o.full_name ?? o.email)} ({String(o.department_id)})
              </option>
            ))}
          </select>
          <input
            placeholder="Reason for reassignment (min 5 chars)"
            value={reassignReason}
            onChange={(e) => setReassignReason(e.target.value)}
          />
          <div>
            <button
              type="button"
              disabled={busy !== '' || !reassignOfficerId || reassignReason.trim().length < 5}
              onClick={() => void handleReassign()}
            >
              {busy === 'assign' ? 'Assigning…' : 'Assign / Reassign Officer'}
            </button>
          </div>
        </div>
      )}

      {/* 4. Direct Admin Resolve */}
      {canResolve && (
        <div style={{ display: 'grid', gap: '0.4rem', borderTop: '1px dashed #d4d4d8', paddingTop: '0.65rem' }}>
          <div className="ad-note" style={{ fontWeight: 600 }}>Resolve Directly (Admin Override)</div>
          <textarea
            rows={2}
            placeholder="Official resolution summary (min 5 chars)…"
            value={resolveSummary}
            onChange={(e) => setResolveSummary(e.target.value)}
          />
          <input
            placeholder="Optional citizen-facing summary"
            value={citizenSummary}
            onChange={(e) => setCitizenSummary(e.target.value)}
          />
          <div>
            <button
              type="button"
              className="ad-btn-primary"
              disabled={busy !== '' || resolveSummary.trim().length < 5}
              onClick={() => void handleResolve()}
            >
              {busy === 'resolve' ? 'Resolving…' : 'Mark Resolved as Admin'}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

interface AdminUpdatesInboxSectionProps {
  token: string
  notifications: SystemNotificationItem[]
  unreadCount: number
  repairReviews: RepairVerification[]
  grievances: Row[]
  users: Row[]
  initialGrievanceId?: string | null
  lastPollAt: string
  onMarkRead: (notificationId: string) => Promise<void>
  onMarkAllRead: () => Promise<void>
  onRefreshAll: () => Promise<void>
  onOpenGrievance: (grievanceId: string) => void
  onToast: (msg: string) => void
}

type InboxTab = 'updates' | 'reviews' | 'coordinate'
type FeedFilter = 'all' | 'unread' | 'senior' | 'lifecycle' | 'messages'

export function AdminUpdatesInboxSection({
  token,
  notifications,
  unreadCount,
  repairReviews,
  grievances,
  users,
  initialGrievanceId,
  lastPollAt,
  onMarkRead,
  onMarkAllRead,
  onRefreshAll,
  onOpenGrievance,
  onToast,
}: AdminUpdatesInboxSectionProps) {
  const [tab, setTab] = useState<InboxTab>(initialGrievanceId ? 'coordinate' : 'updates')
  const [feedFilter, setFeedFilter] = useState<FeedFilter>('all')
  const [selectedGid, setSelectedGid] = useState<string>(
    initialGrievanceId || String(grievances[0]?.grievance_id ?? ''),
  )
  const [reviewNotes, setReviewNotes] = useState<Record<string, string>>({})
  const [busyId, setBusyId] = useState('')
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')

  useEffect(() => {
    if (initialGrievanceId) {
      setSelectedGid(initialGrievanceId)
      setTab('coordinate')
    }
  }, [initialGrievanceId])

  const officers = useMemo(
    () => users.filter((u) => u.role === 'OFFICER' && u.is_active),
    [users],
  )

  const filteredNotifications = useMemo(() => {
    return notifications.filter((n) => {
      if (feedFilter === 'unread') return !n.is_read
      if (feedFilter === 'senior') return SENIOR_REVIEW_TYPES.has(n.notification_type)
      if (feedFilter === 'lifecycle') return LIFECYCLE_TYPES.has(n.notification_type)
      if (feedFilter === 'messages') return MESSAGE_TYPES.has(n.notification_type)
      return true
    })
  }, [notifications, feedFilter])

  const selectedGrievance = grievances.find((g) => String(g.grievance_id) === selectedGid)

  async function handleRepairDecision(
    verification: RepairVerification,
    decision: 'ACCEPTED' | 'MORE_EVIDENCE_REQUESTED',
  ) {
    const note = (reviewNotes[verification.verification_id] ?? '').trim()
    if (note.length < 5) {
      setErr('Enter a short review reason (min 5 characters) before submitting.')
      return
    }
    setBusyId(verification.verification_id)
    setErr('')
    setMsg('')
    try {
      await reviewRepairVerification(token, verification.verification_id, decision, note)
      setReviewNotes((prev) => ({ ...prev, [verification.verification_id]: '' }))
      setMsg(
        `Repair verification for ${verification.grievance_id.slice(0, 8)} marked ${decision}. Officer notified.`,
      )
      onToast(`Repair proof ${decision === 'ACCEPTED' ? 'accepted' : 'sent back for evidence'}.`)
      await onRefreshAll()
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : 'Could not record senior review.')
    } finally {
      setBusyId('')
    }
  }

  return (
    <div>
      <div className="ad-bar" style={{ justifyContent: 'space-between', marginBottom: '0.75rem' }}>
        <div className="ad-subtabs" role="tablist" aria-label="Reviews and Communications tabs" style={{ marginBottom: 0 }}>
          <button type="button" role="tab" aria-selected={tab === 'updates'} onClick={() => setTab('updates')}>
            Live Updates ({unreadCount} unread)
          </button>
          <button type="button" role="tab" aria-selected={tab === 'reviews'} onClick={() => setTab('reviews')}>
            Senior Repair Reviews ({repairReviews.length})
          </button>
          <button type="button" role="tab" aria-selected={tab === 'coordinate'} onClick={() => setTab('coordinate')}>
            Officer Coordination
          </button>
        </div>
        <span className="ad-note">
          Auto-updates every 15s{lastPollAt ? ` · Last check ${lastPollAt}` : ''}
        </span>
      </div>

      {msg && <div className="ad-success">{msg}</div>}
      {err && <div className="ad-error" role="alert">{err}</div>}

      {tab === 'updates' && (
        <div className="ad-card">
          <div className="ad-bar" style={{ justifyContent: 'space-between' }}>
            <div className="ad-bar" style={{ marginBottom: 0 }}>
              {(
                [
                  ['all', `All (${notifications.length})`],
                  ['unread', `Unread (${unreadCount})`],
                  ['senior', 'Senior Review'],
                  ['lifecycle', 'Assignments & Resolution'],
                  ['messages', 'Officer Messages'],
                ] as [FeedFilter, string][]
              ).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  className={feedFilter === id ? 'ad-btn-primary' : ''}
                  onClick={() => setFeedFilter(id)}
                >
                  {label}
                </button>
              ))}
            </div>
            <button
              type="button"
              disabled={unreadCount === 0}
              onClick={() => void onMarkAllRead()}
            >
              Mark All Read
            </button>
          </div>

          {filteredNotifications.length === 0 ? (
            <p className="ad-note">No notifications match this filter yet.</p>
          ) : (
            <div style={{ display: 'grid', gap: '0.55rem' }}>
              {filteredNotifications.map((n) => {
                const badge = formatNotifBadge(n.notification_type)
                return (
                  <div
                    key={n.notification_id}
                    style={{
                      border: n.is_read ? '1px solid #e5e7eb' : '1px solid #18181b',
                      borderRadius: '8px',
                      padding: '0.7rem 0.85rem',
                      background: n.is_read ? '#fff' : '#f8fafc',
                      display: 'grid',
                      gap: '0.35rem',
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', flexWrap: 'wrap' }}>
                        {!n.is_read && <span className="ad-dot-warn" aria-label="Unread" />}
                        <span className={badge.className}>{badge.label}</span>
                        <strong>{n.title}</strong>
                      </div>
                      <span className="ad-note">{formatIsoDate(n.created_at)}</span>
                    </div>
                    <div style={{ fontSize: '0.86rem', color: '#334155' }}>{n.message}</div>
                    <div className="ad-bar" style={{ marginBottom: 0 }}>
                      {n.grievance_id && (
                        <>
                          <button
                            type="button"
                            className="ad-btn-primary"
                            onClick={() => onOpenGrievance(n.grievance_id!)}
                          >
                            Open Case Details
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedGid(n.grievance_id!)
                              setTab('coordinate')
                            }}
                          >
                            Reply / Resolve
                          </button>
                        </>
                      )}
                      {!n.is_read && (
                        <button type="button" onClick={() => void onMarkRead(n.notification_id)}>
                          Mark Read
                        </button>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </div>
      )}

      {tab === 'reviews' && (
        <div className="ad-card">
          <h3 style={{ marginTop: 0 }}>Pending Senior Repair Evidence Reviews</h3>
          <p className="ad-note">
            Cases where repair photos were flagged suspicious or uncertain are held until a senior officer or Admin approves them or asks for new evidence.
          </p>
          {repairReviews.length === 0 ? (
            <p className="ad-note">No repair evidence is waiting for senior review right now.</p>
          ) : (
            <div style={{ display: 'grid', gap: '0.75rem' }}>
              {repairReviews.map((rv) => (
                <div
                  key={rv.verification_id}
                  style={{ border: '1px solid #d4d4d8', borderRadius: '8px', padding: '0.8rem', display: 'grid', gap: '0.45rem' }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.4rem' }}>
                    <div>
                      <span className="ad-badge ad-badge-danger">{rv.status}</span>{' '}
                      <strong>Case {rv.grievance_id.slice(0, 8)}…</strong>
                    </div>
                    <span className="ad-note">{formatIsoDate(rv.created_at)}</span>
                  </div>
                  <div style={{ fontSize: '0.86rem' }}>{rv.summary}</div>
                  {rv.hold_reason && (
                    <div className="ad-note" style={{ color: '#b45309' }}>Hold reason: {rv.hold_reason}</div>
                  )}
                  <ul style={{ margin: '0.15rem 0', paddingInlineStart: '1.1rem', fontSize: '0.82rem' }}>
                    {rv.checks.map((c) => (
                      <li key={c.check}>
                        <strong>[{c.outcome}] {c.label}:</strong> {c.detail}
                      </li>
                    ))}
                  </ul>
                  <textarea
                    rows={2}
                    placeholder="Admin review note (min 5 chars, sent directly to the officer)…"
                    value={reviewNotes[rv.verification_id] ?? ''}
                    onChange={(e) =>
                      setReviewNotes((prev) => ({ ...prev, [rv.verification_id]: e.target.value }))
                    }
                  />
                  <div className="ad-bar" style={{ marginBottom: 0 }}>
                    <button
                      type="button"
                      className="ad-btn-primary"
                      disabled={busyId === rv.verification_id}
                      onClick={() => void handleRepairDecision(rv, 'ACCEPTED')}
                    >
                      Accept Repair Proof
                    </button>
                    <button
                      type="button"
                      disabled={busyId === rv.verification_id}
                      onClick={() => void handleRepairDecision(rv, 'MORE_EVIDENCE_REQUESTED')}
                    >
                      Request More Evidence
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedGid(rv.grievance_id)
                        setTab('coordinate')
                      }}
                    >
                      Message Officer
                    </button>
                    <button type="button" onClick={() => onOpenGrievance(rv.grievance_id)}>
                      Open Case
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {tab === 'coordinate' && (
        <div className="ad-card">
          <div className="ad-bar" style={{ justifyContent: 'space-between' }}>
            <h3 style={{ margin: 0 }}>Officer Coordination &amp; Direct Resolution</h3>
            <select
              aria-label="Select grievance for coordination"
              value={selectedGid}
              onChange={(e) => setSelectedGid(e.target.value)}
            >
              <option value="">Select a grievance…</option>
              {grievances.map((g) => (
                <option key={String(g.grievance_id)} value={String(g.grievance_id)}>
                  {String(g.grievance_id).slice(0, 8)}… · {safeText(g.status)} · {safeText(g.department_id)}
                  {g.title ? ` · ${String(g.title).slice(0, 40)}` : ''}
                </option>
              ))}
            </select>
          </div>
          {!selectedGid ? (
            <p className="ad-note">Choose a grievance above to view its full thread, message the officer, reassign, or resolve.</p>
          ) : (
            <AdminCaseActionPanel
              token={token}
              grievanceId={selectedGid}
              grievanceStatus={selectedGrievance ? String(selectedGrievance.status) : undefined}
              departmentId={selectedGrievance ? String(selectedGrievance.department_id) : undefined}
              officers={officers}
              onChanged={() => void onRefreshAll()}
              onToast={onToast}
            />
          )}
        </div>
      )}
    </div>
  )
}

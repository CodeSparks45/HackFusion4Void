import { useEffect, useState } from 'react'
import { fetchHealthStatus, getKnowledgeDiagnostics, type Row } from '../../api/adminClient.ts'
import { fetchObservabilitySummary } from '../../api/operationsClient.ts'
import type { ObservabilitySummaryResponse, SlaAlertItem } from '../../types/operations.ts'
import { AdminDirectRuleEditor } from './AdminDirectRuleEditor.tsx'
import { exportCsv, ragStatus, safeText } from './adminUtils.ts'

interface AdminConfigAnalyticsSectionProps {
  token: string
  grievances: Row[]
  departments: Row[]
  slaAlerts: SlaAlertItem[]
  auditLogs: Row[]
  refreshSignal: string
  onSelectGrievance: (grievanceId: string) => void
  onPolicyChanged?: () => void
}

type ConfigTab = 'config' | 'analytics' | 'demo'
type Tone = 'ok' | 'warn' | 'danger' | 'muted'

function HealthCard({ name, value, reason, tone }: { name: string; value: string; reason: string; tone: Tone }) {
  return (
    <div className="ad-health">
      <span className="ad-health-name">
        <i className={`ad-dot-${tone}`} />
        {name}
      </span>
      <b>{value}</b>
      <span>{reason}</span>
    </div>
  )
}

function Breakdown({ title, rows }: { title: string; rows: [string, number][] }) {
  const max = Math.max(1, ...rows.map(([, n]) => n))
  return (
    <div className="ad-fx-panel">
      <h3>{title}</h3>
      {rows.length === 0 ? (
        <p className="ad-note">Not enough data yet.</p>
      ) : (
        <div className="ad-fx-dept-bars">
          {rows.map(([label, n]) => (
            <div key={label} className="ad-fx-dept-row">
              <span className="ad-fx-dept-name" title={label}>{label}</span>
              <span className="ad-fx-dept-track">
                <span className="ad-fx-dept-fill" style={{ width: `${(n / max) * 100}%` }} />
              </span>
              <b>{n}</b>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export function AdminConfigAnalyticsSection({
  token,
  grievances,
  departments,
  slaAlerts,
  auditLogs,
  refreshSignal,
  onSelectGrievance,
  onPolicyChanged,
}: AdminConfigAnalyticsSectionProps) {
  const [tab, setTab] = useState<ConfigTab>('config')
  const [health, setHealth] = useState<Row | null>(null)
  const [kbDiag, setKbDiag] = useState<Row | null>(null)
  const [obs, setObs] = useState<ObservabilitySummaryResponse | null>(null)
  const [checkedAt, setCheckedAt] = useState('')
  const [reportDept, setReportDept] = useState('')
  const [reportFrom, setReportFrom] = useState('')
  const [reportTo, setReportTo] = useState('')

  useEffect(() => {
    void Promise.all([
      fetchHealthStatus().then(setHealth).catch(() => setHealth(null)),
      getKnowledgeDiagnostics(token).then(setKbDiag).catch(() => setKbDiag(null)),
      fetchObservabilitySummary(token).then(setObs).catch(() => setObs(null)),
    ]).then(() => setCheckedAt(new Date().toLocaleTimeString()))
  }, [token, refreshSignal])

  const reportRows = grievances.filter((g) => {
    if (reportDept && String(g.department_id) !== reportDept) return false
    if (reportFrom && String(g.created_at ?? '') < reportFrom) return false
    if (reportTo && String(g.created_at ?? '') > `${reportTo}T23:59:59`) return false
    return true
  })

  const countBy = (label: (g: Row) => string): [string, number][] => {
    const counts = new Map<string, number>()
    for (const g of reportRows) counts.set(label(g), (counts.get(label(g)) ?? 0) + 1)
    return [...counts.entries()].sort((a, b) => b[1] - a[1])
  }
  const deptLabel = (g: Row) => {
    const d = departments.find((x) => String(x.department_id) === String(g.department_id))
    return String(d?.department_name ?? d?.name ?? safeText(g.department_id))
  }

  const reportIds = new Set(reportRows.map((g) => String(g.grievance_id)))
  const slaRows = slaAlerts.filter((a) => reportIds.has(a.grievance_id))
  const resolutionHours = reportRows.flatMap((g) => {
    const end = Date.parse(String(g.resolved_at ?? g.closed_at ?? ''))
    const start = Date.parse(String(g.created_at ?? ''))
    return Number.isNaN(end) || Number.isNaN(start) ? [] : [(end - start) / 3_600_000]
  })

  const rag = ragStatus(kbDiag)
  const lastModel = auditLogs.find((a) => a.model_name)
  const obsData = (obs ?? {}) as unknown as Record<string, unknown>

  const routineCase = grievances.find((g) => !g.policy_sensitive && !g.policy_identity_hiding)
  const sensitiveCase = grievances.find((g) => Boolean(g.policy_sensitive) || Boolean(g.policy_identity_hiding))
  const slaCase = grievances.find((g) => slaAlerts.some((a) => a.grievance_id === String(g.grievance_id))) ?? grievances[0]
  const scenarios: [string, string, Row | undefined][] = [
    ['A', 'Routine grievance (policy-gated automation)', routineCase],
    ['B', 'Sensitive grievance (mandatory human review)', sensitiveCase],
    ['C', 'Duplicate grouping / proactive SLA escalation', slaCase],
  ]

  return (
    <div>
      <div className="ad-subtabs" role="tablist" aria-label="Configuration & Analytics tabs">
        {(
          [
            ['config', 'System & Governance'],
            ['analytics', 'Analytics & Reports'],
            ['demo', 'Demo Mode'],
          ] as [ConfigTab, string][]
        ).map(([id, label]) => (
          <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => setTab(id)}>
            {label}
          </button>
        ))}
      </div>

      {tab === 'config' && (
        <>
          <AdminDirectRuleEditor
            token={token}
            refreshSignal={refreshSignal}
            onPolicyChanged={onPolicyChanged}
          />
          <div className="ad-card">
            <h2>System health</h2>
            <p className="ad-note">Environment status is read-only. Last checked {checkedAt || '…'}.</p>
          <div className="ad-health-grid">
            <HealthCard
              name="Backend"
              value={health ? safeText(health.status) : 'Unreachable'}
              reason={`Environment: ${safeText(health?.environment)}`}
              tone={health?.status === 'ok' ? 'ok' : 'danger'}
            />
            <HealthCard
              name="Database"
              value={health?.database ? safeText(health.database) : 'Not reported'}
              reason={health?.database ? 'From the health check' : 'Health check has no database field'}
              tone="muted"
            />
            <HealthCard name="RAG retrieval" value={rag.label} reason={rag.reason} tone={rag.tone} />
            <HealthCard
              name="AI model"
              value={lastModel ? String(lastModel.model_name) : 'No calls seen'}
              reason="Last model in recent audit log"
              tone="muted"
            />
            <HealthCard
              name="Langfuse"
              value={obs ? (obs.langfuse_enabled ? 'Enabled' : 'Disabled') : 'Unknown'}
              reason="AI tracing"
              tone={obs?.langfuse_enabled ? 'ok' : 'muted'}
            />
            <HealthCard name="Webhooks" value="Mock only" reason="No real messages are sent" tone="warn" />
          </div>

          <h2>Governance policies</h2>
          <div className="ad-grid-2">
            <div className="ad-fx-panel">
              <h3>Human review</h3>
              <p className="ad-note">Mandatory for AI recommendations and citizen communications.</p>
            </div>
            <div className="ad-fx-panel">
              <h3>Sensitive cases</h3>
              <p className="ad-note">Sensitive and identity-hiding grievances are never auto-closed or auto-rejected.</p>
            </div>
          </div>
          <div className="ad-fx-panel">
            <h3>SLA thresholds (% of SLA time used)</h3>
            <div className="ad-threshold" role="img" aria-label="At risk from 70%, high breach risk from 90%, breached above 100%">
              <span style={{ flex: 70, background: '#16a34a' }} />
              <span style={{ flex: 20, background: '#f59e0b' }} />
              <span style={{ flex: 10, background: '#ea580c' }} />
              <span style={{ flex: 15, background: '#dc2626' }} />
            </div>
            <p className="ad-note">Normal below 70% · At risk from 70% · High breach risk from 90% · Breached above 100%</p>
          </div>
        </div>
        </>
      )}

      {tab === 'analytics' && (
        <div className="ad-card">
          <div className="ad-form">
            <select aria-label="Report department" value={reportDept} onChange={(e) => setReportDept(e.target.value)}>
              <option value="">All departments</option>
              {departments.map((d) => (
                <option key={String(d.department_id)} value={String(d.department_id)}>
                  {String(d.department_name ?? d.name ?? d.department_id)}
                </option>
              ))}
            </select>
            <input type="date" aria-label="Report from" value={reportFrom} onChange={(e) => setReportFrom(e.target.value)} />
            <input type="date" aria-label="Report to" value={reportTo} onChange={(e) => setReportTo(e.target.value)} />
            <button
              type="button"
              className="ad-btn-primary"
              disabled={reportRows.length === 0}
              onClick={() =>
                exportCsv('hackfusion-analytics-report', reportRows, [
                  'grievance_id', 'category_id', 'department_id', 'priority', 'status',
                  'policy_sensitive', 'sla_due_at', 'created_at',
                ])
              }
            >
              Export CSV ({reportRows.length})
            </button>
          </div>
          <div className="ad-kpis">
            <div className="ad-kpi-box"><b>{reportRows.length}</b><span>Filtered grievances</span></div>
            <div className="ad-kpi-box">
              <b>{reportRows.filter((g) => ['RESOLVED', 'CLOSED'].includes(String(g.status))).length}</b>
              <span>Resolved / closed</span>
            </div>
            <div className="ad-kpi-box">
              <b>
                {resolutionHours.length
                  ? `${(resolutionHours.reduce((a, b) => a + b, 0) / resolutionHours.length).toFixed(1)}h`
                  : '—'}
              </b>
              <span>{resolutionHours.length ? 'Average resolution time' : 'Resolution time: not enough data yet'}</span>
            </div>
            <div className="ad-kpi-box">
              <b>{typeof obsData.success_rate === 'number' ? `${(obsData.success_rate * 100).toFixed(0)}%` : '—'}</b>
              <span>AI gateway success rate</span>
            </div>
            <div className="ad-kpi-box">
              <b>{obsData.total_calls !== undefined ? String(obsData.total_calls) : '—'}</b>
              <span>Observed AI calls</span>
            </div>
          </div>
          <div className="ad-grid-2">
            <Breakdown title="By department" rows={countBy(deptLabel)} />
            <Breakdown title="By status" rows={countBy((g) => safeText(g.status))} />
            <Breakdown title="By priority" rows={countBy((g) => safeText(g.priority))} />
            <Breakdown
              title="SLA position now"
              rows={['NORMAL', 'AT_RISK', 'HIGH_BREACH_RISK', 'BREACHED']
                .map((level): [string, number] => [level, slaRows.filter((a) => a.risk_level === level).length])
                .filter(([, n]) => n > 0)}
            />
          </div>
          <p className="ad-note">SLA trend: not enough data yet (no daily SLA history is available).</p>
        </div>
      )}

      {tab === 'demo' && (
        <div className="ad-card">
          <h2>Demo scenarios (live database records)</h2>
          <div className="ad-grid-2">
            {scenarios.map(([key, title, row]) => (
              <div key={key} className="ad-fx-panel">
                <span className="ad-badge">Scenario {key}</span>
                <h3>{title}</h3>
                <p className="ad-note">
                  {row ? `${String(row.grievance_id).slice(0, 8)}… ${row.title ? `· ${String(row.title)}` : ''}` : 'No matching case loaded.'}
                </p>
                {row && (
                  <button type="button" className="ad-btn-primary" onClick={() => onSelectGrievance(String(row.grievance_id))}>
                    Inspect
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
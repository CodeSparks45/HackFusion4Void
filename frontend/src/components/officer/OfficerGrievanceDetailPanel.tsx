import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ApiClientError } from '../../api/intakeClient.ts'
import {
  acknowledgeGrievance,
  adminAssignGrievance,
  createOfficerCaseNote,
  evidenceDownloadUrl,
  fetchGrievanceAck,
  fetchGrievanceEvidence,
  fetchOfficerCaseNotes,
  generateOfficerAiSummary,
  queryOfficerKnowledgeRag,
  requestOfficerSeniorReview,
  transitionOfficerGrievance,
  uploadGrievanceEvidence,
  type GrievanceEvidenceRecord,
  type OfficerAcknowledgmentRecord,
  type OfficerAiSummary,
  type OfficerCaseNoteRecord,
} from '../../api/operationsClient.ts'
import { formatLocaleDateTime } from '../../i18n/format.ts'
import type {
  OfficerTransitionTargetStatus,
  OperationalGrievanceDetail,
} from '../../types/operations.ts'
import { AutomationPanel } from '../AutomationPanel.tsx'
import { CommunicationPanel } from '../CommunicationPanel.tsx'
import {
  ResolutionRecommendationPanel,
  type CaseContextSummary,
} from '../ResolutionRecommendationPanel.tsx'
import { EscalationTimelinePanel } from './EscalationTimelinePanel.tsx'
import { RepairProofPanel } from './RepairProofPanel.tsx'
import { WorkflowOrchestrationPanel } from '../WorkflowOrchestrationPanel.tsx'
import { TaskDependencyPanel } from '../routing/TaskDependencyPanel.tsx'
import {
  Button,
  CollapsibleSection,
  CopyButton,
  Input,
  Modal,
  Select,
  Skeleton,
  StatusIndicator,
  Textarea,
  useToast,
} from '../ui/index.ts'

interface OfficerGrievanceDetailPanelProps {
  token: string
  role: 'OFFICER' | 'ADMIN'
  detail: OperationalGrievanceDetail | null
  loading: boolean
  error: string | null
  onClose: () => void
  onUpdated: (updated: OperationalGrievanceDetail) => void
  onOpenRecommendation: (summary: CaseContextSummary) => void
  onOpenCommunication: (summary: CaseContextSummary) => void
  onOpenWorkflow: (summary: CaseContextSummary) => void
  onOpenAutomation: (summary: CaseContextSummary) => void
}

type InvestigationWorkspaceTab =
  | 'details'
  | 'ai'
  | 'workflow'
  | 'communication'
  | 'automation'
  | 'tasks'

export function OfficerGrievanceDetailPanel({
  token,
  role,
  detail,
  loading,
  error,
  onClose,
  onUpdated,
}: OfficerGrievanceDetailPanelProps) {
  const { t, i18n } = useTranslation([
    'officer',
    'ai',
    'admin',
    'common',
    'validation',
    'notifications',
  ])
  const currentLocale = i18n.resolvedLanguage ?? i18n.language ?? 'en'
  const { pushToast } = useToast()
  const [activeWorkspace, setActiveWorkspace] =
    useState<InvestigationWorkspaceTab>('details')

  // Officer transition form
  const [targetStatus, setTargetStatus] = useState<OfficerTransitionTargetStatus>('IN_PROGRESS')
  const [resolutionSummary, setResolutionSummary] = useState('')
  const [citizenSummary, setCitizenSummary] = useState('')
  const [internalNote, setInternalNote] = useState('')
  const [confirmTransitionOpen, setConfirmTransitionOpen] = useState(false)
  const [transitionBusy, setTransitionBusy] = useState(false)
  const transitionGuardRef = useRef(false)

  // Admin assign form
  const [assignOfficerId, setAssignOfficerId] = useState('')
  const [assignDeptId, setAssignDeptId] = useState('')
  const [assignReason, setAssignReason] = useState('')
  const [confirmAssignOpen, setConfirmAssignOpen] = useState(false)
  const [assignBusy, setAssignBusy] = useState(false)
  const assignGuardRef = useRef(false)

  // Phase 4.16 Officer Workspace: Acknowledge, Notes, Evidence, AI Summary & RAG Q&A
  const [ackRecord, setAckRecord] = useState<OfficerAcknowledgmentRecord | null>(null)
  const [ackBusy, setAckBusy] = useState(false)
  const [caseNotes, setCaseNotes] = useState<OfficerCaseNoteRecord[]>([])
  const [noteType, setNoteType] = useState<OfficerCaseNoteRecord['note_type']>('INTERNAL_NOTE')
  const [noteContent, setNoteContent] = useState('')
  const [noteBusy, setNoteBusy] = useState(false)
  const [evidenceList, setEvidenceList] = useState<GrievanceEvidenceRecord[]>([])
  const [evBusy, setEvBusy] = useState(false)
  const [evDesc, setEvDesc] = useState('')
  const [aiSummary, setAiSummary] = useState<OfficerAiSummary | null>(null)
  const [aiSumBusy, setAiSumBusy] = useState(false)
  const [ragQuestion, setRagQuestion] = useState('')
  const [ragAnswer, setRagAnswer] = useState<Awaited<ReturnType<typeof queryOfficerKnowledgeRag>> | null>(null)
  const [ragBusy, setRagBusy] = useState(false)
  const [seniorReason, setSeniorReason] = useState('')
  const [seniorBusy, setSeniorBusy] = useState(false)

  useEffect(() => {
    if (role !== 'OFFICER' || !detail?.grievance_id) return
    const gid = detail.grievance_id
    void fetchGrievanceAck(token, gid).then(setAckRecord).catch(() => setAckRecord(null))
    void fetchOfficerCaseNotes(token, gid).then((r) => setCaseNotes(r.items)).catch(() => setCaseNotes([]))
    void fetchGrievanceEvidence(token, gid).then((r) => setEvidenceList(r.items)).catch(() => setEvidenceList([]))
  }, [role, token, detail?.grievance_id])

  const [actionError, setActionError] = useState<string | null>(null)

  const caseSummary: CaseContextSummary | null = detail
    ? {
        grievance_id: detail.grievance_id,
        title: `${detail.policy_category} — ${detail.policy_subcategory}`,
        department_id: detail.department_id,
        status: detail.status,
        priority: detail.priority,
      }
    : null

  function validateTransition(): boolean {
    setActionError(null)
    if (targetStatus === 'RESOLVED' && resolutionSummary.trim().length < 5) {
      setActionError(t('validation:resolutionSummaryMin'))
      return false
    }
    if (citizenSummary.trim() && citizenSummary.trim().length < 5) {
      setActionError(t('validation:citizenSummaryMin'))
      return false
    }
    if (internalNote.trim() && internalNote.trim().length < 3) {
      setActionError(t('validation:internalNoteMin'))
      return false
    }
    return true
  }

  async function executeTransition() {
    if (!detail || transitionGuardRef.current || transitionBusy) return
    transitionGuardRef.current = true
    setTransitionBusy(true)
    setActionError(null)
    try {
      const updated = await transitionOfficerGrievance(token, detail.grievance_id, {
        target_status: targetStatus,
        resolution_summary:
          targetStatus === 'RESOLVED' ? resolutionSummary.trim() : resolutionSummary.trim() || null,
        citizen_summary: citizenSummary.trim() || null,
        internal_note: internalNote.trim() || null,
      })
      setConfirmTransitionOpen(false)
      setResolutionSummary('')
      setCitizenSummary('')
      setInternalNote('')
      pushToast({
        title: t('notifications:statusUpdatedTitle', { status: updated.status }),
        description: t('notifications:statusUpdatedDesc', { id: updated.grievance_id }),
        tone: 'success',
      })
      onUpdated(updated)
    } catch (err) {
      const msg =
        err instanceof ApiClientError ? err.message : t('notifications:genericNetworkError')
      setActionError(msg)
      pushToast({ title: t('notifications:statusUpdateFailed'), description: msg, tone: 'error' })
    } finally {
      setTransitionBusy(false)
      transitionGuardRef.current = false
    }
  }

  function validateAssign(): boolean {
    setActionError(null)
    if (!assignOfficerId.trim()) {
      setActionError(t('validation:officerIdRequired'))
      return false
    }
    if (assignReason.trim().length < 5) {
      setActionError(t('validation:assignReasonMin'))
      return false
    }
    return true
  }

  async function executeAssign() {
    if (!detail || assignGuardRef.current || assignBusy) return
    assignGuardRef.current = true
    setAssignBusy(true)
    setActionError(null)
    try {
      const updated = await adminAssignGrievance(token, detail.grievance_id, {
        officer_user_id: assignOfficerId.trim(),
        department_id: assignDeptId.trim() || null,
        assignment_reason: assignReason.trim(),
      })
      setConfirmAssignOpen(false)
      setAssignOfficerId('')
      setAssignDeptId('')
      setAssignReason('')
      pushToast({
        title: t('notifications:grievanceAssignedTitle'),
        description: t('notifications:grievanceAssignedDesc', { id: updated.grievance_id }),
        tone: 'success',
      })
      onUpdated(updated)
    } catch (err) {
      const msg =
        err instanceof ApiClientError ? err.message : t('notifications:genericNetworkError')
      setActionError(msg)
      pushToast({ title: t('notifications:assignmentFailed'), description: msg, tone: 'error' })
    } finally {
      setAssignBusy(false)
      assignGuardRef.current = false
    }
  }

  if (!loading && !error && !detail) {
    return null
  }

  return (
    <section
      aria-label="Grievance history"
      style={{
        marginTop: '1.75rem',
        paddingTop: '1.5rem',
        borderTop: '1px solid var(--color-border-strong)',
      }}
    >
      <div className="ops-toolbar">
        <div>
          <h2 style={{ margin: 0, fontSize: '1.2rem' }}>{t('officer:detailHeading')}</h2>
          {detail && (
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', marginTop: '0.35rem', flexWrap: 'wrap' }}>
              <code>{detail.grievance_id}</code>
              <CopyButton
                value={detail.grievance_id}
                label={t('common:copyId')}
                copiedLabel={t('common:copied')}
              />
              <StatusIndicator status={detail.status} />
            </div>
          )}
        </div>
        <Button variant="secondary" size="sm" onClick={onClose}>
          {t('common:close')}
        </Button>
      </div>

      {loading && (
        <div aria-busy="true" style={{ display: 'grid', gap: '0.65rem' }}>
          <Skeleton height="28px" width="50%" />
          <Skeleton height="90px" />
        </div>
      )}

      {!loading && error && (
        <div
          role="alert"
          style={{
            padding: '0.75rem 0.9rem',
            border: '1px solid var(--color-danger-border)',
            borderRadius: 'var(--radius-input)',
            color: 'var(--color-danger)',
            fontSize: '0.88rem',
          }}
        >
          {error}
        </div>
      )}

      {!loading && !error && detail && (
        <>
          <div className="ops-workspace-tabs" role="tablist" aria-label="Case investigation workspaces">
            <button
              type="button"
              role="tab"
              aria-selected={activeWorkspace === 'details'}
              className={`ops-workspace-tab ${activeWorkspace === 'details' ? 'active' : ''}`}
              onClick={() => setActiveWorkspace('details')}
            >
              Details &amp; Actions
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeWorkspace === 'ai'}
              className={`ops-workspace-tab ${activeWorkspace === 'ai' ? 'active' : ''}`}
              onClick={() => setActiveWorkspace('ai')}
            >
              {t('ai:tabAiInvestigation')}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeWorkspace === 'workflow'}
              className={`ops-workspace-tab ${activeWorkspace === 'workflow' ? 'active' : ''}`}
              onClick={() => setActiveWorkspace('workflow')}
            >
              {t('ai:tabWorkflow')}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeWorkspace === 'communication'}
              className={`ops-workspace-tab ${activeWorkspace === 'communication' ? 'active' : ''}`}
              onClick={() => setActiveWorkspace('communication')}
            >
              {t('ai:tabCommunication')}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeWorkspace === 'automation'}
              className={`ops-workspace-tab ${activeWorkspace === 'automation' ? 'active' : ''}`}
              onClick={() => setActiveWorkspace('automation')}
            >
              {t('ai:tabAutomation')}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeWorkspace === 'tasks'}
              className={`ops-workspace-tab ${activeWorkspace === 'tasks' ? 'active' : ''}`}
              onClick={() => setActiveWorkspace('tasks')}
            >
              Department tasks
            </button>
          </div>

          {activeWorkspace === 'tasks' && (
            <div aria-label="Department Tasks Workspace">
              <TaskDependencyPanel
                key={`inline-tasks-${detail.grievance_id}`}
                token={token}
                grievanceId={detail.grievance_id}
                role={role === 'ADMIN' ? 'ADMIN' : 'OFFICER'}
              />
            </div>
          )}

          {activeWorkspace === 'ai' && caseSummary && (
            <div aria-label="AI Investigation Workspace">
              <div className="ops-advisory-bar">
                <div>
                  <strong>{t('ai:advisoryAiTitle')}</strong> —{' '}
                  {t('ai:advisoryAiBody', {
                    id: detail.grievance_id,
                    status: detail.status,
                    priority: detail.priority,
                  })}
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setActiveWorkspace('details')}
                >
                  {t('officer:returnToDetails')}
                </Button>
              </div>
              <ResolutionRecommendationPanel
                key={`inline-rec-${detail.grievance_id}`}
                token={token}
                role={role}
                caseSummary={caseSummary}
                onClose={() => setActiveWorkspace('details')}
              />

              {role === 'OFFICER' && (
                <div style={{ marginTop: '1.25rem', borderTop: '1px solid var(--color-divider)', paddingTop: '1rem' }}>
                  <h3 style={{ margin: '0 0 0.5rem', fontSize: '1rem' }}>AI Grievance Summary (Advisory)</h3>
                  <Button
                    variant="secondary"
                    disabled={aiSumBusy}
                    onClick={() => {
                      setAiSumBusy(true)
                      void generateOfficerAiSummary(token, detail.grievance_id)
                        .then(setAiSummary)
                        .catch((err) => setActionError(err instanceof Error ? err.message : 'AI summary failed.'))
                        .finally(() => setAiSumBusy(false))
                    }}
                  >
                    {aiSumBusy ? 'Summarizing…' : 'Generate AI Summary'}
                  </Button>
                  {aiSummary && (
                    <div style={{ marginTop: '0.65rem', padding: '0.75rem', border: '1px solid var(--color-divider)', borderRadius: 'var(--radius-input)' }}>
                      <p style={{ margin: '0 0 0.35rem', fontSize: '0.84rem' }}>
                        <strong>AI-Generated ({aiSummary.available ? aiSummary.model_name : 'Unavailable'}):</strong>{' '}
                        {aiSummary.concise_summary}
                      </p>
                      {aiSummary.important_facts.length > 0 && (
                        <ul style={{ margin: '0.25rem 0', paddingInlineStart: '1.2rem', fontSize: '0.82rem' }}>
                          {aiSummary.important_facts.map((f, idx) => <li key={idx}>{f}</li>)}
                        </ul>
                      )}
                      {aiSummary.missing_information.length > 0 && (
                        <p className="muted small" style={{ margin: '0.25rem 0 0' }}>
                          Missing info: {aiSummary.missing_information.join('; ')}
                        </p>
                      )}
                    </div>
                  )}

                  <h3 style={{ margin: '1rem 0 0.5rem', fontSize: '1rem' }}>AI Knowledge Assistant (RAG)</h3>
                  <div className="stack">
                    <Input
                      label="Ask policy or SOP question"
                      value={ragQuestion}
                      onChange={(e) => setRagQuestion(e.target.value)}
                      placeholder="e.g., What procedure and evidence apply to this grievance?"
                    />
                    <div>
                      <Button
                        variant="secondary"
                        disabled={ragBusy || ragQuestion.trim().length < 2}
                        onClick={() => {
                          setRagBusy(true)
                          void queryOfficerKnowledgeRag(token, ragQuestion.trim(), detail.department_id)
                            .then(setRagAnswer)
                            .catch((err) => setActionError(err instanceof Error ? err.message : 'RAG query failed.'))
                            .finally(() => setRagBusy(false))
                        }}
                      >
                        {ragBusy ? 'Searching Knowledge…' : 'Ask Knowledge Assistant'}
                      </Button>
                    </div>
                    {ragAnswer && (
                      <div style={{ padding: '0.75rem', border: '1px solid var(--color-divider)', borderRadius: 'var(--radius-input)', fontSize: '0.84rem' }}>
                        <p style={{ margin: '0 0 0.35rem' }}>
                          <strong>{ragAnswer.insufficient_evidence ? 'Insufficient Evidence:' : 'Policy Guidance:'}</strong>{' '}
                          {ragAnswer.answer}
                        </p>
                        <p className="muted small" style={{ margin: 0 }}>
                          Mode: {ragAnswer.retrieval_mode} · Citations: {ragAnswer.cited_chunk_ids.length > 0 ? ragAnswer.cited_chunk_ids.join(', ') : 'None'}
                        </p>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          {activeWorkspace === 'workflow' && caseSummary && (
            <div aria-label="Workflow Workspace">
              <div className="ops-advisory-bar">
                <div>
                  <strong>{t('ai:workflowBannerTitle')}</strong> —{' '}
                  {t('ai:workflowBannerBody', { id: detail.grievance_id })}
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setActiveWorkspace('details')}
                >
                  {t('officer:returnToDetails')}
                </Button>
              </div>
              <WorkflowOrchestrationPanel
                key={`inline-wf-${detail.grievance_id}`}
                token={token}
                role={role}
                caseSummary={caseSummary}
                onClose={() => setActiveWorkspace('details')}
                onOpenRecommendation={() => setActiveWorkspace('ai')}
                onOpenCommunication={() => setActiveWorkspace('communication')}
              />
            </div>
          )}

          {activeWorkspace === 'communication' && caseSummary && (
            <div aria-label="Communication Workspace">
              <div className="ops-advisory-bar">
                <div>
                  <strong>{t('ai:commBannerTitle')}</strong> —{' '}
                  {t('ai:commBannerBody', { id: detail.grievance_id })}
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setActiveWorkspace('details')}
                >
                  {t('officer:returnToDetails')}
                </Button>
              </div>
              <CommunicationPanel
                key={`inline-comm-${detail.grievance_id}`}
                token={token}
                role={role}
                caseSummary={caseSummary}
                onClose={() => setActiveWorkspace('details')}
              />
            </div>
          )}

          {activeWorkspace === 'automation' && caseSummary && (
            <div aria-label="Automation Workspace">
              <div className="ops-advisory-bar">
                <div>
                  <strong>{t('ai:autoBannerTitle')}</strong> —{' '}
                  {t('ai:autoBannerBody', { id: detail.grievance_id })}
                </div>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => setActiveWorkspace('details')}
                >
                  {t('officer:returnToDetails')}
                </Button>
              </div>
              <AutomationPanel
                key={`inline-auto-${detail.grievance_id}`}
                token={token}
                role={role}
                caseSummary={caseSummary}
                onClose={() => setActiveWorkspace('details')}
              />
            </div>
          )}

          {activeWorkspace === 'details' && (
            <div className="ops-detail-grid">
              {/* Left column: Confirmed Backend Grievance Record + AI/Workflow Launchers */}
              <div className="ops-detail-col">
                <h3 style={{ margin: '0 0 0.65rem', fontSize: '1rem' }}>
                  {t('officer:confirmedRecordHeading')}
                </h3>
                <table className="ops-kv-table">
                  <tbody>
                    <tr>
                      <th>{t('officer:categoryLabel')}</th>
                      <td>
                        {detail.policy_category} — {detail.policy_subcategory}
                      </td>
                    </tr>
                    <tr>
                      <th>{t('officer:departmentLabel')}</th>
                      <td>
                        {detail.policy_department_name} (<code>{detail.department_id}</code>)
                      </td>
                    </tr>
                    <tr>
                      <th>{t('officer:priorityLabel')}</th>
                      <td>{detail.priority}</td>
                    </tr>
                    <tr>
                      <th>{t('officer:latestResolutionLabel')}</th>
                      <td>{detail.resolution_summary ?? t('common:notAvailable')}</td>
                    </tr>
                  </tbody>
                </table>

                {caseSummary && (
                  <div style={{ marginTop: '1.25rem' }}>
                    <h3 style={{ margin: '0 0 0.55rem', fontSize: '0.95rem' }}>
                      {t('ai:aiToolsHeading')}
                    </h3>
                    <div className="ops-actions-row">
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => setActiveWorkspace('ai')}
                      >
                        {t('ai:openAiInvestigation')}
                      </Button>
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => setActiveWorkspace('communication')}
                      >
                        {t('officer:communicate')}
                      </Button>
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => setActiveWorkspace('workflow')}
                      >
                        {t('officer:workflow')}
                      </Button>
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => setActiveWorkspace('automation')}
                      >
                        {t('officer:automation')}
                      </Button>
                    </div>
                  </div>
                )}

                {(() => {
                  const historyEntries = detail.history
                  return (
                    <div style={{ marginTop: '1.25rem' }}>
                      <CollapsibleSection
                        title={t('officer:historyHeading', { count: historyEntries.length })}
                        defaultOpen
                      >
                        {historyEntries.length === 0 ? (
                          <p style={{ margin: 0, color: 'var(--color-text-secondary)', fontSize: '0.86rem' }}>
                            {t('officer:noHistory')}
                          </p>
                        ) : (
                          <ol className="ops-timeline">
                            {historyEntries.map((h) => (
                              <li key={h.history_id} className="ops-tl-item">
                                <span className="ops-tl-dot" aria-hidden="true" />
                                <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.45rem', alignItems: 'center' }}>
                                  <span style={{ fontSize: '0.82rem', fontWeight: 600 }}>
                                    {h.from_status ?? 'INITIAL'} → {h.to_status}
                                  </span>
                                  <span style={{ fontSize: '0.78rem', color: 'var(--color-text-secondary)' }}>
                                    {h.actor_type} · {formatLocaleDateTime(h.created_at, currentLocale)}
                                  </span>
                                </div>
                                <p style={{ margin: '0.25rem 0 0', fontSize: '0.86rem' }}>
                                  {h.citizen_summary}
                                </p>
                                {h.internal_note && (
                                  <p style={{ margin: '0.2rem 0 0', fontSize: '0.82rem', color: 'var(--color-text-secondary)' }}>
                                    Internal note: {h.internal_note}
                                  </p>
                                )}
                                {h.outcome_summary && (
                                  <p style={{ margin: '0.2rem 0 0', fontSize: '0.82rem', color: 'var(--color-text-secondary)' }}>
                                    Outcome: {h.outcome_summary}
                                  </p>
                                )}
                              </li>
                            ))}
                          </ol>
                        )}
                      </CollapsibleSection>
                    </div>
                  )
                })()}
              </div>

              {/* Right column: Workflow State Guidance & Role-gated Backend Actions */}
              <div className="ops-detail-col">
                <div className="ops-guidance-box">
                  <h4>{t('officer:workflowOversightHeading')}</h4>
                  <div>{t('officer:workflowOversightLine', { status: detail.status })}</div>
                  <ul>
                    {role === 'OFFICER' ? (
                      <>
                        <li>
                          <strong>IN_PROGRESS:</strong> Marks field or desk investigation active and
                          logs optional internal/citizen notes.
                        </li>
                        <li>
                          <strong>RESOLVED:</strong> Records verified resolution summary in the
                          authoritative grievance audit log.
                        </li>
                      </>
                    ) : (
                      <>
                        <li>
                          <strong>Assign / Reassign:</strong> Updates responsible officer and
                          records an assignment audit entry.
                        </li>
                        <li>
                          <strong>Disputed Cases:</strong> Use the Disputed Cases tab for formal
                          reopen, close, or reject adjudication.
                        </li>
                      </>
                    )}
                  </ul>
                </div>

                {actionError && (
              <div
                role="alert"
                style={{
                  padding: '0.7rem 0.85rem',
                  border: '1px solid var(--color-danger-border)',
                  borderRadius: 'var(--radius-input)',
                  color: 'var(--color-danger)',
                  fontSize: '0.86rem',
                  marginBottom: '1rem',
                }}
              >
                {actionError}
              </div>
            )}

            {role === 'OFFICER' && (
              <div style={{ marginBottom: '1.5rem' }}>
                <div style={{ marginBottom: '1.25rem', paddingBottom: '1rem', borderBottom: '1px solid var(--color-divider)' }}>
                  <h3 style={{ margin: '0 0 0.45rem', fontSize: '1rem' }}>Case Acknowledgment</h3>
                  {ackRecord ? (
                    <p className="muted small" style={{ margin: 0 }}>
                      Acknowledged on {new Date(ackRecord.acknowledged_at).toLocaleString()}
                      {ackRecord.note ? ` — "${ackRecord.note}"` : ''}
                    </p>
                  ) : (
                    <Button
                      variant="secondary"
                      disabled={ackBusy}
                      onClick={() => {
                        setAckBusy(true)
                        void acknowledgeGrievance(token, detail.grievance_id)
                          .then((rec) => {
                            setAckRecord(rec)
                            pushToast({ title: 'Case acknowledged', tone: 'success' })
                          })
                          .catch((err) => setActionError(err instanceof Error ? err.message : 'Acknowledgment failed.'))
                          .finally(() => setAckBusy(false))
                      }}
                    >
                      {ackBusy ? 'Acknowledging…' : 'Acknowledge Case'}
                    </Button>
                  )}
                </div>

                <div style={{ marginBottom: '1.25rem', paddingBottom: '1rem', borderBottom: '1px solid var(--color-divider)' }}>
                  <h3 style={{ margin: '0 0 0.5rem', fontSize: '1rem' }}>Investigation Notes & Clarification</h3>
                  <div className="stack">
                    <Select
                      label="Note Type"
                      value={noteType}
                      onChange={(e) => setNoteType(e.target.value as OfficerCaseNoteRecord['note_type'])}
                      options={[
                        { value: 'INTERNAL_NOTE', label: 'Internal Investigation Note (Staff Only)' },
                        { value: 'CLARIFICATION_REQUEST', label: 'Clarification Request Record' },
                        { value: 'DISPUTE_FINDING', label: 'Dispute Investigation Finding' },
                      ]}
                    />
                    <Textarea
                      label="Note Content (min 3 chars)"
                      rows={2}
                      value={noteContent}
                      onChange={(e) => setNoteContent(e.target.value)}
                      placeholder="Record field findings, clarification details, or dispute investigation notes…"
                    />
                    <div>
                      <Button
                        variant="secondary"
                        disabled={noteBusy || noteContent.trim().length < 3}
                        onClick={() => {
                          setNoteBusy(true)
                          void createOfficerCaseNote(token, detail.grievance_id, noteType, noteContent.trim())
                            .then((created) => {
                              setCaseNotes((prev) => [created, ...prev])
                              setNoteContent('')
                              pushToast({ title: 'Investigation note saved', tone: 'success' })
                            })
                            .catch((err) => setActionError(err instanceof Error ? err.message : 'Could not save note.'))
                            .finally(() => setNoteBusy(false))
                        }}
                      >
                        {noteBusy ? 'Saving…' : 'Save Note'}
                      </Button>
                    </div>
                    {caseNotes.length > 0 && (
                      <ul style={{ margin: '0.35rem 0 0', paddingInlineStart: '1.1rem', fontSize: '0.84rem' }}>
                        {caseNotes.map((n) => (
                          <li key={n.note_id} style={{ marginBottom: '0.35rem' }}>
                            <strong>
                              [{n.author_role ?? 'OFFICER'} · {n.note_type}]
                            </strong>{' '}
                            {n.author_name ? <span>({n.author_name}) </span> : null}
                            {n.content}{' '}
                            <span className="muted small">({new Date(n.created_at).toLocaleString()})</span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>

                <div style={{ marginBottom: '1.25rem', paddingBottom: '1rem', borderBottom: '1px solid var(--color-divider)' }}>
                  <h3 style={{ margin: '0 0 0.5rem', fontSize: '1rem' }}>Request Senior / Admin Review</h3>
                  <p className="muted small" style={{ margin: '0 0 0.5rem' }}>
                    Notify the Admin Portal immediately if this case needs supervisor approval, reassignment, or policy guidance.
                  </p>
                  <div className="stack">
                    <Textarea
                      label="Reason for Senior Review (min 5 chars)"
                      rows={2}
                      value={seniorReason}
                      onChange={(e) => setSeniorReason(e.target.value)}
                      placeholder="Explain the blocker, disputed evidence, or decision needed from Admin…"
                    />
                    <div>
                      <Button
                        variant="secondary"
                        disabled={seniorBusy || seniorReason.trim().length < 5}
                        onClick={() => {
                          setSeniorBusy(true)
                          setActionError(null)
                          void requestOfficerSeniorReview(token, detail.grievance_id, seniorReason.trim())
                            .then((created) => {
                              setCaseNotes((prev) => [created, ...prev])
                              setSeniorReason('')
                              pushToast({ title: 'Senior review request sent to Admin', tone: 'success' })
                            })
                            .catch((err) => setActionError(err instanceof Error ? err.message : 'Could not request senior review.'))
                            .finally(() => setSeniorBusy(false))
                        }}
                      >
                        {seniorBusy ? 'Sending…' : 'Send for Senior Review'}
                      </Button>
                    </div>
                  </div>
                </div>

                <div style={{ marginBottom: '1.25rem', paddingBottom: '1rem', borderBottom: '1px solid var(--color-divider)' }}>
                  <h3 style={{ margin: '0 0 0.5rem', fontSize: '1rem' }}>Evidence Attachments</h3>
                  <div className="stack">
                    <Input
                      label="Evidence Description (optional)"
                      value={evDesc}
                      onChange={(e) => setEvDesc(e.target.value)}
                      placeholder="e.g., Site inspection photo or repair log"
                    />
                    <input
                      type="file"
                      aria-label="Upload evidence file"
                      accept=".pdf,.png,.jpg,.jpeg,.txt,.csv,.md"
                      disabled={evBusy}
                      onChange={(e) => {
                        const file = e.target.files?.[0]
                        if (!file) return
                        setEvBusy(true)
                        void uploadGrievanceEvidence(token, detail.grievance_id, file, evDesc)
                          .then((rec) => {
                            setEvidenceList((prev) => [rec, ...prev])
                            setEvDesc('')
                            pushToast({ title: 'Evidence uploaded', tone: 'success' })
                          })
                          .catch((err) => setActionError(err instanceof Error ? err.message : 'Upload failed.'))
                          .finally(() => {
                            setEvBusy(false)
                            e.target.value = ''
                          })
                      }}
                    />
                    {evidenceList.length > 0 && (
                      <ul style={{ margin: '0.25rem 0 0', paddingInlineStart: '1.1rem', fontSize: '0.84rem' }}>
                        {evidenceList.map((ev) => (
                          <li key={ev.evidence_id}>
                            <a href={evidenceDownloadUrl(detail.grievance_id, ev.evidence_id)} target="_blank" rel="noreferrer">
                              {ev.original_filename}
                            </a>{' '}
                            ({Math.ceil(ev.size_bytes / 1024)} KB)
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                </div>

                <EscalationTimelinePanel
                  token={token}
                  grievanceId={detail.grievance_id}
                  refreshKey={`${detail.status}-${detail.status_history?.length ?? 0}`}
                />

                {role === 'OFFICER' && (
                  <RepairProofPanel
                    token={token}
                    grievanceId={detail.grievance_id}
                    evidence={evidenceList}
                    onEvidenceAdded={(rec) => setEvidenceList((prev) => [rec, ...prev])}
                  />
                )}

                <h3 style={{ margin: '0 0 0.65rem', fontSize: '1rem' }}>
                  {t('officer:updateStatusHeading')}
                </h3>
                <div className="stack">
                  <Select
                    label={t('officer:targetStatusLabel')}
                    value={targetStatus}
                    onChange={(e) =>
                      setTargetStatus(e.target.value as OfficerTransitionTargetStatus)
                    }
                    options={[
                      { value: 'IN_PROGRESS', label: 'IN_PROGRESS — Work Started' },
                      { value: 'RESOLVED', label: 'RESOLVED — Record Resolution' },
                    ]}
                  />
                  {targetStatus === 'RESOLVED' && (
                    <Textarea
                      label="Resolution Summary (required, min 5 chars)"
                      rows={3}
                      value={resolutionSummary}
                      onChange={(e) => setResolutionSummary(e.target.value)}
                      placeholder="Describe verified field resolution…"
                    />
                  )}
                  <Textarea
                    label="Citizen Summary (optional, min 5 chars)"
                    rows={2}
                    value={citizenSummary}
                    onChange={(e) => setCitizenSummary(e.target.value)}
                    placeholder="Clear update visible to the citizen…"
                  />
                  <Input
                    label="Internal Note (optional, min 3 chars)"
                    value={internalNote}
                    onChange={(e) => setInternalNote(e.target.value)}
                    placeholder="Staff-only operational note…"
                  />
                  <div>
                    <Button
                      variant="primary"
                      onClick={() => {
                        if (validateTransition()) {
                          setConfirmTransitionOpen(true)
                        }
                      }}
                    >
                      Submit Status Update
                    </Button>
                  </div>
                </div>
              </div>
            )}

            {role === 'ADMIN' && (
              <div>
                <h3 style={{ margin: '0 0 0.65rem', fontSize: '1rem' }}>
                  Assign / Reassign Officer
                </h3>
                <div className="stack">
                  <Input
                    label="Officer User ID"
                    value={assignOfficerId}
                    onChange={(e) => setAssignOfficerId(e.target.value)}
                    placeholder="e.g., u-off-001"
                    required
                  />
                  <Input
                    label="Department ID (optional)"
                    value={assignDeptId}
                    onChange={(e) => setAssignDeptId(e.target.value)}
                    placeholder="e.g., D002"
                  />
                  <Textarea
                    label="Assignment Reason (required, min 5 chars)"
                    rows={2}
                    value={assignReason}
                    onChange={(e) => setAssignReason(e.target.value)}
                    placeholder="Reason for officer assignment or reassignment…"
                    required
                  />
                  <div>
                    <Button
                      variant="primary"
                      onClick={() => {
                        if (validateAssign()) {
                          setConfirmAssignOpen(true)
                        }
                      }}
                    >
                      Assign Officer
                    </Button>
                  </div>
                </div>
              </div>
            )}
              </div>
            </div>
          )}
        </>
      )}

      <Modal
        open={confirmTransitionOpen}
        title={`Confirm Status Transition to ${targetStatus}`}
        description="This updates the authoritative grievance lifecycle and records an audit entry."
        confirmLabel={`Confirm ${targetStatus}`}
        busy={transitionBusy}
        onConfirm={() => void executeTransition()}
        onClose={() => setConfirmTransitionOpen(false)}
      />

      <Modal
        open={confirmAssignOpen}
        title="Confirm Officer Assignment"
        description={`Assign grievance ${detail?.grievance_id ?? ''} to officer ${assignOfficerId}.`}
        confirmLabel="Confirm Assignment"
        busy={assignBusy}
        onConfirm={() => void executeAssign()}
        onClose={() => setConfirmAssignOpen(false)}
      />
    </section>
  )
}

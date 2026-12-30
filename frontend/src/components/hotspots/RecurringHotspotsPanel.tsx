import { useCallback, useEffect, useState } from 'react'
import {
  fetchHotspotComparison,
  fetchHotspotsAnalysis,
  fetchInspectionProposals,
  generateInspectionProposals,
  recordInspectionOutcome,
  reviewInspectionProposal,
  type HotspotAnalysisResponse,
  type HotspotClusterItem,
  type HotspotCompareResponse,
  type InspectionProposalResponse,
  type OutcomeStatus,
  type PatternType,
  type ReviewDecision,
} from '../../api/hotspotsClient.ts'

const PATTERN_BADGE: Record<PatternType, { label: string; bg: string; fg: string; border: string }> = {
  CROSS_CATEGORY_HOTSPOT: { label: 'Cross-Dept Recurring', bg: '#fef2f2', fg: '#991b1b', border: '#fecaca' },
  RECURRING_HOTSPOT: { label: 'Recurring', bg: '#fff7ed', fg: '#9a3412', border: '#fed7aa' },
  SINGLE_INCIDENT_BURST: { label: 'One-Time Burst', bg: '#eff6ff', fg: '#1e40af', border: '#bfdbfe' },
  UNCERTAIN_GROUPING: { label: 'Needs Review', bg: '#fefce8', fg: '#854d0e', border: '#fef08a' },
  ONGOING_UNRESOLVED: { label: 'Isolated', bg: '#f8fafc', fg: '#475569', border: '#e2e8f0' },
}

const STATUS_LABEL: Record<string, { text: string; bg: string; fg: string }> = {
  PROPOSED: { text: 'Pending Review', bg: '#eff6ff', fg: '#1d4ed8' },
  MODIFIED: { text: 'Revised (Pending)', bg: '#fefce8', fg: '#854d0e' },
  APPROVED: { text: 'Approved', bg: '#ecfdf5', fg: '#065f46' },
  REJECTED: { text: 'Rejected', bg: '#fef2f2', fg: '#991b1b' },
}

const INITIAL_VISIBLE_COUNT = 5

export function RecurringHotspotsPanel({
  token,
  role,
}: {
  token: string
  role: 'OFFICER' | 'ADMIN'
}) {
  const [analysis, setAnalysis] = useState<HotspotAnalysisResponse | null>(null)
  const [comparison, setComparison] = useState<HotspotCompareResponse | null>(null)
  const [proposals, setProposals] = useState<InspectionProposalResponse[]>([])
  const [patternFilter, setPatternFilter] = useState<PatternType | ''>('')
  const [includeSynthetic, setIncludeSynthetic] = useState(true)
  const [showAll, setShowAll] = useState(false)
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const [reviewingProp, setReviewingProp] = useState<InspectionProposalResponse | null>(null)
  const [reviewDecision, setReviewDecision] = useState<ReviewDecision>('APPROVE')
  const [reviewComment, setReviewComment] = useState('')

  const [outcomeProp, setOutcomeProp] = useState<InspectionProposalResponse | null>(null)
  const [findings, setFindings] = useState('')
  const [assetId, setAssetId] = useState('')
  const [repairVerified, setRepairVerified] = useState(false)
  const [repairRec, setRepairRec] = useState('')
  const [completionStatus, setCompletionStatus] = useState<OutcomeStatus>('COMPLETED')

  const loadAll = useCallback(async () => {
    setError('')
    try {
      const [aRes, cRes, pRes] = await Promise.all([
        fetchHotspotsAnalysis(token, { patternType: patternFilter, includeSynthetic, limit: 25 }),
        fetchHotspotComparison(token),
        fetchInspectionProposals(token),
      ])
      setAnalysis(aRes && Array.isArray(aRes.items) ? aRes : null)
      setComparison(
        cRes &&
          cRes.single_incident_example &&
          cRes.recurring_hotspot_example &&
          Array.isArray(cRes.comparison_explanation)
          ? cRes
          : null,
      )
      setProposals(Array.isArray(pRes) ? pRes : [])
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load recurring hotspot analysis.')
    } finally {
      setLoading(false)
    }
  }, [token, patternFilter, includeSynthetic])

  useEffect(() => {
    let active = true
    ;(async () => {
      if (active) await loadAll()
    })()
    return () => {
      active = false
    }
  }, [loadAll])

  async function handleGenerateProposals(hotspotId?: string) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const res = await generateInspectionProposals(token, { hotspotId, includeSynthetic })
      setNotice(
        res.created_count > 0
          ? `Created ${res.created_count} inspection proposal(s) for review.`
          : 'Proposals are already up to date — no duplicates created.',
      )
      await loadAll()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to generate proposals.')
    } finally {
      setBusy(false)
    }
  }

  async function handleSubmitReview() {
    if (!reviewingProp) return
    if (reviewComment.trim().length < 3) {
      setError('Please write a short reason (at least 3 characters).')
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await reviewInspectionProposal(token, reviewingProp.proposal_id, {
        decision: reviewDecision,
        expected_version: reviewingProp.version,
        review_comment: reviewComment.trim(),
        ...(reviewDecision === 'MODIFY' ? { revised_scope: { note: reviewComment.trim() } } : {}),
      })
      setNotice(
        reviewDecision === 'APPROVE'
          ? 'Proposal approved and logged.'
          : reviewDecision === 'REJECT'
            ? 'Proposal rejected and logged.'
            : 'Proposal updated for review.',
      )
      setReviewingProp(null)
      setReviewComment('')
      await loadAll()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Review failed.')
    } finally {
      setBusy(false)
    }
  }

  async function handleRecordOutcome() {
    if (!outcomeProp) return
    if (findings.trim().length < 5) {
      setError('Please enter what the field team found (at least 5 characters).')
      return
    }
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await recordInspectionOutcome(token, outcomeProp.proposal_id, {
        findings: findings.trim(),
        asset_id: assetId.trim() || null,
        repair_verified: repairVerified,
        repair_recommendations: repairRec.trim() || null,
        completion_status: completionStatus,
      })
      setNotice('Inspection result saved.')
      setOutcomeProp(null)
      setFindings('')
      setAssetId('')
      setRepairVerified(false)
      setRepairRec('')
      await loadAll()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save outcome.')
    } finally {
      setBusy(false)
    }
  }

  const allItems = analysis?.items ?? []
  const visibleItems = showAll ? allItems : allItems.slice(0, INITIAL_VISIBLE_COUNT)
  const recurringCount =
    (analysis?.summary?.recurring_hotspots ?? 0) + (analysis?.summary?.cross_category_hotspots ?? 0)
  const burstCount = analysis?.summary?.single_incident_bursts ?? 0
  const pendingProposals = proposals.filter((p) => p.status === 'PROPOSED' || p.status === 'MODIFIED').length

  return (
    <section
      aria-label="Recurring Hotspots and Root Causes"
      style={{ display: 'grid', gap: '1rem', marginBottom: '1.5rem' }}
    >
      {/* Header + 3 simple numbers */}
      <div
        style={{
          background: '#fff',
          border: '1px solid #e2e8f0',
          borderRadius: 14,
          padding: '1.1rem 1.25rem',
          display: 'grid',
          gap: '0.85rem',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.75rem', flexWrap: 'wrap' }}>
          <div>
            <h2 style={{ margin: 0, fontSize: '1.15rem', color: '#0f2942' }}>
              Recurring Problem Areas
            </h2>
            <p style={{ margin: '0.2rem 0 0', fontSize: '0.84rem', color: '#64748b' }}>
              Spots areas where the same issue keeps returning after earlier fixes — {role === 'ADMIN' ? 'Admin' : 'Officer'} review required before any inspection.
            </p>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleGenerateProposals()}
            style={{
              padding: '0.5rem 0.95rem',
              borderRadius: 8,
              border: 'none',
              background: '#0f2942',
              color: '#fff',
              fontSize: '0.82rem',
              fontWeight: 600,
              cursor: busy ? 'not-allowed' : 'pointer',
            }}
          >
            Generate Inspection Proposals
          </button>
        </div>

        {/* 3 crisp KPI chips */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '0.6rem' }}>
          <StatCard label="Recurring areas" value={recurringCount} accent="#b45309" bg="#fffbeb" />
          <StatCard label="One-time bursts (skipped)" value={burstCount} accent="#1d4ed8" bg="#eff6ff" />
          <StatCard label="Pending inspections" value={pendingProposals} accent="#0f2942" bg="#f1f5f9" />
        </div>

        {/* Simple filter row */}
        <div style={{ display: 'flex', gap: '1rem', alignItems: 'center', flexWrap: 'wrap' }}>
          <label style={{ fontSize: '0.82rem', color: '#334155', display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
            Show:
            <select
              aria-label="Filter by pattern"
              value={patternFilter}
              onChange={(e) => {
                setPatternFilter(e.target.value as PatternType | '')
                setShowAll(false)
              }}
              style={{ padding: '0.32rem 0.55rem', borderRadius: 6, border: '1px solid #cbd5e1', fontSize: '0.82rem', background: '#fff' }}
            >
              <option value="">All areas</option>
              <option value="CROSS_CATEGORY_HOTSPOT">Cross-department (e.g. Water + Roads)</option>
              <option value="RECURRING_HOTSPOT">Recurring same-issue</option>
              <option value="SINGLE_INCIDENT_BURST">One-time bursts</option>
              <option value="UNCERTAIN_GROUPING">Needs review</option>
            </select>
          </label>
          <label style={{ fontSize: '0.82rem', color: '#475569', display: 'flex', alignItems: 'center', gap: '0.35rem' }}>
            <input
              type="checkbox"
              checked={includeSynthetic}
              onChange={(e) => setIncludeSynthetic(e.target.checked)}
            />
            Include demo history data
          </label>
        </div>

        {error && (
          <div role="alert" style={{ padding: '0.55rem 0.85rem', borderRadius: 8, background: '#fef2f2', border: '1px solid #fecaca', color: '#991b1b', fontSize: '0.82rem' }}>
            {error}
          </div>
        )}
        {notice && (
          <div role="status" style={{ padding: '0.55rem 0.85rem', borderRadius: 8, background: '#ecfdf5', border: '1px solid #a7f3d0', color: '#065f46', fontSize: '0.82rem' }}>
            {notice}
          </div>
        )}
      </div>

      {/* Quick Demo Check */}
      {comparison && (
        <div style={{ background: '#fff', border: '1px solid #e2e8f0', borderRadius: 14, padding: '1rem 1.25rem' }}>
          <h3 style={{ margin: '0 0 0.65rem', fontSize: '0.96rem', color: '#0f2942' }}>
            Demo Check: Single-Incident Burst vs Recurring Problem
          </h3>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(250px, 1fr))', gap: '0.75rem' }}>
            <CompareBox
              item={comparison.single_incident_example}
              tag="NOT Recurring"
              accent="#1d4ed8"
              bg="#eff6ff"
              summary={`${comparison.single_incident_example.total_reports} reports in a short window → 1 event`}
            />
            <CompareBox
              item={comparison.recurring_hotspot_example}
              tag="Recurring Problem"
              accent="#991b1b"
              bg="#fef2f2"
              summary={`${comparison.recurring_hotspot_example.total_reports} reports → ${comparison.recurring_hotspot_example.distinct_episodes} separate events (${comparison.recurring_hotspot_example.post_repair_recurrences} after earlier fixes)`}
            />
          </div>
          <p style={{ margin: '0.6rem 0 0', fontSize: '0.8rem', color: '#475569' }}>
            {comparison.comparison_explanation[comparison.comparison_explanation.length - 1]}
          </p>
        </div>
      )}

      {/* Clean Top Hotspot Cards */}
      <div style={{ display: 'grid', gap: '0.65rem' }}>
        {loading && <div style={{ fontSize: '0.86rem', color: '#64748b' }}>Analyzing areas…</div>}
        {!loading && allItems.length === 0 && (
          <div style={{ fontSize: '0.85rem', color: '#64748b', background: '#fff', padding: '1rem', borderRadius: 12, border: '1px solid #e2e8f0' }}>
            No repeated problem areas match this filter.
          </div>
        )}

        {visibleItems.map((item) => {
          const badge = PATTERN_BADGE[item.pattern_type] ?? PATTERN_BADGE.ONGOING_UNRESOLVED
          const isOpen = expandedId === item.hotspot_id
          const domainLabel = item.domain_label ?? item.categories[0] ?? 'General'

          return (
            <div
              key={item.hotspot_id}
              style={{
                background: '#fff',
                border: '1px solid #e2e8f0',
                borderLeft: `4px solid ${badge.fg}`,
                borderRadius: 12,
                padding: '0.9rem 1.1rem',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.75rem', flexWrap: 'wrap' }}>
                <div style={{ display: 'grid', gap: '0.25rem' }}>
                  <div style={{ display: 'flex', gap: '0.45rem', alignItems: 'center', flexWrap: 'wrap' }}>
                    <strong style={{ fontSize: '0.98rem', color: '#0f172a' }}>
                      {item.taluka} · {item.locality}
                    </strong>
                    <span style={{ fontSize: '0.73rem', fontWeight: 600, padding: '0.12rem 0.5rem', borderRadius: 999, background: '#f1f5f9', color: '#0f2942' }}>
                      {domainLabel}
                    </span>
                    <span style={{ fontSize: '0.72rem', fontWeight: 700, padding: '0.12rem 0.5rem', borderRadius: 999, background: badge.bg, color: badge.fg, border: `1px solid ${badge.border}` }}>
                      {badge.label}
                    </span>
                    {item.has_synthetic_demo_data && (
                      <span style={{ fontSize: '0.68rem', padding: '0.1rem 0.4rem', borderRadius: 6, background: '#fef9c3', color: '#854d0e', fontWeight: 600 }}>
                        Demo data
                      </span>
                    )}
                  </div>

                  <div style={{ fontSize: '0.84rem', color: '#334155' }}>
                    {item.total_reports} complaints · <strong>{item.distinct_episodes} separate events</strong>
                    {item.post_repair_recurrences > 0
                      ? ` · ${item.post_repair_recurrences} returned after earlier fix`
                      : ''}
                  </div>

                  <div style={{ fontSize: '0.75rem', color: '#64748b' }}>
                    Score <strong>{item.severity_score}/100</strong> · {item.confidence_band} confidence · Trend: {item.trend.toLowerCase().replace('_', ' ')} · {item.first_seen_date} to {item.last_seen_date}
                  </div>
                </div>

                <div style={{ display: 'flex', gap: '0.45rem', flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    onClick={() => setExpandedId(isOpen ? null : item.hotspot_id)}
                    style={{ padding: '0.38rem 0.75rem', borderRadius: 7, border: '1px solid #cbd5e1', background: '#fff', fontSize: '0.78rem', fontWeight: 500, cursor: 'pointer' }}
                  >
                    {isOpen ? 'Hide details' : 'Inspect evidence'}
                  </button>
                  {item.is_recurring && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleGenerateProposals(item.hotspot_id)}
                      style={{ padding: '0.38rem 0.75rem', borderRadius: 7, border: '1px solid #0f2942', background: '#0f2942', color: '#fff', fontSize: '0.78rem', fontWeight: 600, cursor: 'pointer' }}
                    >
                      Propose inspection
                    </button>
                  )}
                </div>
              </div>

              {isOpen && (
                <div style={{ marginTop: '0.85rem', paddingTop: '0.85rem', borderTop: '1px solid #f1f5f9', display: 'grid', gap: '0.7rem', fontSize: '0.82rem' }}>
                  <div style={{ background: '#f8fafc', padding: '0.7rem 0.9rem', borderRadius: 8 }}>
                    <strong style={{ color: '#0f2942' }}>Possible cause:</strong> {item.hypothesis.possible_root_cause}
                    <div style={{ marginTop: '0.35rem', color: '#475569' }}>
                      <strong>Other possibilities:</strong> {item.hypothesis.alternative_explanations.slice(0, 2).join(' · ')}
                    </div>
                  </div>

                  {item.uncertainty_notes.length > 0 && (
                    <div style={{ background: '#fefce8', padding: '0.6rem 0.85rem', borderRadius: 8, color: '#713f12', fontSize: '0.79rem' }}>
                      <strong>Why this might be uncertain:</strong>
                      <ul style={{ margin: '0.2rem 0 0', paddingLeft: '1.1rem' }}>
                        {item.uncertainty_notes.slice(0, 3).map((u) => (
                          <li key={u}>{u}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  <div>
                    <strong style={{ color: '#0f2942' }}>Timeline ({item.timeline.length} events):</strong>
                    <div style={{ display: 'grid', gap: '0.28rem', marginTop: '0.3rem' }}>
                      {item.timeline.slice(0, 6).map((ep) => (
                        <div key={ep.episode_number} style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem', flexWrap: 'wrap', padding: '0.35rem 0.6rem', background: '#f8fafc', borderRadius: 6 }}>
                          <span>
                            <strong>#{ep.episode_number}</strong> · {ep.episode_start_date} · {ep.category}
                            {ep.report_count > 1 ? ` (${ep.report_count} reports)` : ''}
                            {ep.gap_days_after_previous_resolution !== null ? ` · +${ep.gap_days_after_previous_resolution}d after fix` : ''}
                          </span>
                          <span style={{ color: '#64748b', fontSize: '0.76rem' }}>
                            {ep.latest_resolution_date
                              ? ep.repair_verified
                                ? 'Verified fix'
                                : 'Closed (unverified)'
                              : 'Open'}
                          </span>
                        </div>
                      ))}
                      {item.timeline.length > 6 && (
                        <div style={{ fontSize: '0.75rem', color: '#64748b', paddingLeft: '0.4rem' }}>
                          + {item.timeline.length - 6} more events
                        </div>
                      )}
                    </div>
                  </div>

                  <details>
                    <summary style={{ cursor: 'pointer', fontWeight: 600, color: '#0f2942', fontSize: '0.79rem' }}>
                      Show cited case IDs ({item.cited_cases.length})
                    </summary>
                    <div style={{ overflowX: 'auto', marginTop: '0.4rem' }}>
                      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.76rem' }}>
                        <thead>
                          <tr style={{ textAlign: 'left', borderBottom: '1px solid #e2e8f0', color: '#64748b' }}>
                            <th style={{ padding: '0.25rem' }}>Case ID</th>
                            <th style={{ padding: '0.25rem' }}>Date</th>
                            <th style={{ padding: '0.25rem' }}>Status</th>
                            <th style={{ padding: '0.25rem' }}>Source</th>
                            <th style={{ padding: '0.25rem' }}>Dept</th>
                          </tr>
                        </thead>
                        <tbody>
                          {item.cited_cases.map((c) => (
                            <tr key={`${c.case_id}-${c.submission_date}`} style={{ borderBottom: '1px solid #f1f5f9' }}>
                              <td style={{ padding: '0.25rem', fontFamily: 'monospace' }}>
                                {c.redacted ? 'REDACTED-SENSITIVE' : c.case_id}
                              </td>
                              <td style={{ padding: '0.25rem' }}>{c.submission_date}</td>
                              <td style={{ padding: '0.25rem' }}>{c.resolution_date ? `Closed ${c.resolution_date}` : 'Open'}</td>
                              <td style={{ padding: '0.25rem' }}>{c.source === 'SYNTHETIC_DEMO' ? 'Demo' : 'Live'}</td>
                              <td style={{ padding: '0.25rem' }}>{c.department_id}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </details>
                </div>
              )}
            </div>
          )
        })}

        {allItems.length > INITIAL_VISIBLE_COUNT && (
          <button
            type="button"
            onClick={() => setShowAll((v) => !v)}
            style={{
              justifySelf: 'center',
              padding: '0.4rem 1rem',
              borderRadius: 999,
              border: '1px solid #cbd5e1',
              background: '#fff',
              color: '#0f2942',
              fontSize: '0.8rem',
              fontWeight: 600,
              cursor: 'pointer',
            }}
          >
            {showAll ? 'Show fewer' : `Show all ${allItems.length} areas`}
          </button>
        )}
      </div>

      {/* Inspection Proposals (Compact) */}
      <div style={{ background: '#fff', border: '1px solid #e2e8f0', borderRadius: 14, padding: '1rem 1.25rem' }}>
        <h3 style={{ margin: '0 0 0.6rem', fontSize: '0.96rem', color: '#0f2942' }}>
          Preventive Inspection Proposals ({proposals.length})
        </h3>
        {proposals.length === 0 ? (
          <div style={{ fontSize: '0.82rem', color: '#64748b' }}>
            Click &ldquo;Propose inspection&rdquo; on any recurring area to create one for review.
          </div>
        ) : (
          <div style={{ display: 'grid', gap: '0.5rem' }}>
            {proposals.map((prop) => {
              const st = STATUS_LABEL[prop.status] ?? { text: prop.status, bg: '#f1f5f9', fg: '#334155' }
              return (
                <div key={prop.proposal_id} style={{ border: '1px solid #e2e8f0', borderRadius: 10, padding: '0.7rem 0.9rem', display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.75rem', flexWrap: 'wrap', fontSize: '0.82rem' }}>
                  <div style={{ display: 'grid', gap: '0.2rem', flex: '1 1 280px' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', flexWrap: 'wrap' }}>
                      <strong>{prop.taluka} · {prop.locality}</strong>
                      <span style={{ fontSize: '0.7rem', fontWeight: 700, padding: '0.1rem 0.45rem', borderRadius: 999, background: st.bg, color: st.fg }}>
                        {st.text}
                      </span>
                      <span style={{ fontSize: '0.72rem', color: '#64748b' }}>
                        {prop.target_departments.join(', ')}
                      </span>
                    </div>
                    <span style={{ color: '#475569', fontSize: '0.79rem' }}>{prop.recommended_action}</span>
                    {prop.outcomes.length > 0 && (
                      <span style={{ fontSize: '0.75rem', color: '#065f46' }}>
                        Result: {prop.outcomes[0].completion_status} — {prop.outcomes[0].findings}
                        {prop.outcomes[0].asset_id ? ` (Asset: ${prop.outcomes[0].asset_id})` : ''}
                      </span>
                    )}
                  </div>
                  <div style={{ display: 'flex', gap: '0.4rem' }}>
                    {(prop.status === 'PROPOSED' || prop.status === 'MODIFIED') && (
                      <button
                        type="button"
                        onClick={() => {
                          setReviewingProp(prop)
                          setReviewDecision('APPROVE')
                          setReviewComment('')
                        }}
                        style={{ padding: '0.35rem 0.7rem', borderRadius: 6, border: 'none', background: '#0f2942', color: '#fff', fontSize: '0.76rem', fontWeight: 600, cursor: 'pointer' }}
                      >
                        Review Proposal
                      </button>
                    )}
                    {prop.status === 'APPROVED' && (
                      <button
                        type="button"
                        onClick={() => {
                          setOutcomeProp(prop)
                          setFindings('')
                          setAssetId('')
                          setRepairVerified(false)
                        }}
                        style={{ padding: '0.35rem 0.7rem', borderRadius: 6, border: '1px solid #065f46', background: '#ecfdf5', color: '#065f46', fontSize: '0.76rem', fontWeight: 600, cursor: 'pointer' }}
                      >
                        Record Outcome
                      </button>
                    )}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>

      {/* Review dialog */}
      {reviewingProp && (
        <div role="dialog" aria-label="Review inspection proposal" style={{ background: '#f8fafc', border: '2px solid #0f2942', borderRadius: 12, padding: '1rem', display: 'grid', gap: '0.6rem' }}>
          <strong style={{ color: '#0f2942' }}>
            Review: {reviewingProp.taluka} · {reviewingProp.locality}
          </strong>
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            {(['APPROVE', 'MODIFY', 'REJECT'] as ReviewDecision[]).map((d) => (
              <button
                key={d}
                type="button"
                onClick={() => setReviewDecision(d)}
                style={{
                  padding: '0.35rem 0.75rem',
                  borderRadius: 6,
                  border: '1px solid #0f2942',
                  background: reviewDecision === d ? '#0f2942' : '#fff',
                  color: reviewDecision === d ? '#fff' : '#0f2942',
                  fontSize: '0.78rem',
                  fontWeight: 600,
                  cursor: 'pointer',
                }}
              >
                {d === 'APPROVE' ? 'Approve' : d === 'MODIFY' ? 'Modify' : 'Reject'}
              </button>
            ))}
          </div>
          <textarea
            aria-label="Review comment"
            rows={2}
            placeholder="Write a short reason for your decision…"
            value={reviewComment}
            onChange={(e) => setReviewComment(e.target.value)}
            style={{ padding: '0.5rem', borderRadius: 6, border: '1px solid #cbd5e1', fontSize: '0.82rem' }}
          />
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            <button type="button" disabled={busy} onClick={() => void handleSubmitReview()} style={{ padding: '0.4rem 0.9rem', borderRadius: 6, background: '#0f2942', color: '#fff', border: 'none', fontSize: '0.8rem', cursor: 'pointer' }}>
              Submit Decision
            </button>
            <button type="button" onClick={() => setReviewingProp(null)} style={{ padding: '0.4rem 0.9rem', borderRadius: 6, background: '#fff', border: '1px solid #cbd5e1', fontSize: '0.8rem', cursor: 'pointer' }}>
              Cancel
            </button>
          </div>
        </div>
      )}

      {/* Outcome dialog */}
      {outcomeProp && (
        <div role="dialog" aria-label="Record inspection outcome" style={{ background: '#f0fdf4', border: '2px solid #065f46', borderRadius: 12, padding: '1rem', display: 'grid', gap: '0.55rem' }}>
          <strong style={{ color: '#065f46' }}>
            Record Inspection Result: {outcomeProp.taluka} · {outcomeProp.locality}
          </strong>
          <textarea
            aria-label="Inspection findings"
            rows={2}
            placeholder="What did the team find on site?"
            value={findings}
            onChange={(e) => setFindings(e.target.value)}
            style={{ padding: '0.5rem', borderRadius: 6, border: '1px solid #86efac', fontSize: '0.82rem' }}
          />
          <div style={{ display: 'flex', gap: '0.6rem', flexWrap: 'wrap', alignItems: 'center' }}>
            <input
              aria-label="Asset ID"
              placeholder="Asset ID (optional, e.g. PIPE-04)"
              value={assetId}
              onChange={(e) => setAssetId(e.target.value)}
              style={{ padding: '0.38rem 0.6rem', borderRadius: 6, border: '1px solid #86efac', fontSize: '0.8rem' }}
            />
            <select
              aria-label="Completion status"
              value={completionStatus}
              onChange={(e) => setCompletionStatus(e.target.value as OutcomeStatus)}
              style={{ padding: '0.38rem 0.6rem', borderRadius: 6, border: '1px solid #86efac', fontSize: '0.8rem' }}
            >
              <option value="COMPLETED">Completed</option>
              <option value="IN_PROGRESS">In Progress</option>
              <option value="SCHEDULED">Scheduled</option>
              <option value="NO_FAULT_FOUND">No Fault Found</option>
            </select>
            <label style={{ fontSize: '0.8rem', display: 'flex', alignItems: 'center', gap: '0.3rem' }}>
              <input type="checkbox" checked={repairVerified} onChange={(e) => setRepairVerified(e.target.checked)} />
              Repair verified on site
            </label>
          </div>
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            <button type="button" disabled={busy} onClick={() => void handleRecordOutcome()} style={{ padding: '0.4rem 0.9rem', borderRadius: 6, background: '#065f46', color: '#fff', border: 'none', fontSize: '0.8rem', cursor: 'pointer' }}>
              Save Outcome
            </button>
            <button type="button" onClick={() => setOutcomeProp(null)} style={{ padding: '0.4rem 0.9rem', borderRadius: 6, background: '#fff', border: '1px solid #86efac', fontSize: '0.8rem', cursor: 'pointer' }}>
              Cancel
            </button>
          </div>
        </div>
      )}
    </section>
  )
}

function StatCard({ label, value, accent, bg }: { label: string; value: number; accent: string; bg: string }) {
  return (
    <div style={{ background: bg, borderRadius: 10, padding: '0.6rem 0.85rem', display: 'grid', gap: '0.1rem' }}>
      <span style={{ fontSize: '1.25rem', fontWeight: 700, color: accent }}>{value}</span>
      <span style={{ fontSize: '0.75rem', color: '#475569' }}>{label}</span>
    </div>
  )
}

function CompareBox({
  item,
  tag,
  accent,
  bg,
  summary,
}: {
  item: HotspotClusterItem
  tag: string
  accent: string
  bg: string
  summary: string
}) {
  return (
    <div style={{ background: bg, borderLeft: `4px solid ${accent}`, borderRadius: 10, padding: '0.75rem 0.9rem' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.4rem' }}>
        <strong style={{ fontSize: '0.9rem', color: '#0f172a' }}>{item.taluka} · {item.locality}</strong>
        <span style={{ fontSize: '0.7rem', fontWeight: 700, color: accent }}>{tag}</span>
      </div>
      <div style={{ fontSize: '0.8rem', color: '#334155', marginTop: '0.3rem' }}>{summary}</div>
      <div style={{ fontSize: '0.73rem', color: '#64748b', marginTop: '0.2rem' }}>
        {item.first_seen_date} → {item.last_seen_date}
      </div>
    </div>
  )
}

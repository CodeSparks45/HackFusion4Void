import { useMemo, useState } from 'react'
import type { CitizenDictionary } from '../../i18n/citizenStrings.ts'
import type { CitizenGrievanceSummary } from '../../types/operations.ts'
import { Button, EmptyState, ErrorState, Skeleton, StatusIndicator } from '../ui/index.ts'

import { CitizenHowItWorks } from './CitizenHowItWorks.tsx'
import { COPY, type DashboardLang } from './citizenDashboardCopy.ts'
import { classifyBucket, formatDate, getTimelineStepIndex } from './citizenStatus.ts'

type StatusFilter = 'all' | 'active' | 'resolved' | 'action'

interface CitizenHomeProps {
  t: CitizenDictionary
  lang: DashboardLang
  userName: string
  grievances: CitizenGrievanceSummary[]
  loading: boolean
  error: string | null
  onRetry: () => void
  onStartRegister: (presetCategory?: string) => void
  onOpenTracking: (grievanceId?: string) => void
  onConfirmResolution?: (grievanceId: string) => void
  onReopenGrievance?: (grievanceId: string) => void
}

export function CitizenHome({
  t,
  lang,
  grievances,
  loading,
  error,
  onRetry,
  onStartRegister,
  onOpenTracking,
  onConfirmResolution,
  onReopenGrievance,
}: CitizenHomeProps) {
  const copy = COPY[lang] ?? COPY.en
  const [filter, setFilter] = useState<StatusFilter>('all')
  const [nowMs] = useState(() => Date.now())

  const counts = useMemo(() => {
    return grievances.reduce(
      (acc, item) => {
        const b = classifyBucket(item.status)
        acc[b] += 1
        return acc
      },
      { active: 0, resolved: 0, action: 0 },
    )
  }, [grievances])

  const filteredGrievances = useMemo(() => {
    if (filter === 'all') return grievances
    return grievances.filter((item) => classifyBucket(item.status) === filter)
  }, [grievances, filter])

  const featuredItem = useMemo(() => {
    return (
      grievances.find((g) => (g.status ?? '').toUpperCase() === 'RESOLVED') ??
      grievances.find((g) => classifyBucket(g.status) === 'active') ??
      grievances[0] ??
      null
    )
  }, [grievances])

  const actionNeededItem = useMemo(
    () => grievances.find((g) => (g.status ?? '').toUpperCase() === 'RESOLVED'),
    [grievances],
  )

  const getNextStepText = (status?: string) => {
    const s = (status ?? '').toUpperCase()
    if (s === 'DISPUTED') return copy.nextSteps.disputed
    if (s === 'RESOLVED') return copy.nextSteps.resolved
    if (s.includes('REVIEW') || s.includes('TRIAGE') || s === 'SUBMITTED') return copy.nextSteps.review
    return copy.nextSteps.active
  }

  return (
    <div className="cz-dashboard">
      {/* 1. High-contrast Emergency Notice */}
      <div className="cz-emergency-banner" role="alert">
        <div>
          <strong>{copy.emergencyTitle}</strong>{' '}
          <span>{copy.emergencyDesc}</span>
        </div>
        <a href="tel:112" className="cz-emergency-call">
          {copy.call112}
        </a>
      </div>

      {/* 2. Clean 4-Card Summary Strip (no misleading sparklines) */}
      <section className="cz-stats-row" aria-label="Grievance summary">
        <button
          type="button"
          className="cz-stat-card"
          aria-pressed={filter === 'all'}
          onClick={() => setFilter('all')}
        >
          <span className="cz-stat-label">{copy.totalLabel}</span>
          <strong className="cz-stat-value">{loading ? '—' : grievances.length}</strong>
          <span className="cz-stat-sub">{copy.recentTitle}</span>
        </button>

        <button
          type="button"
          className="cz-stat-card"
          aria-pressed={filter === 'active'}
          onClick={() => setFilter(filter === 'active' ? 'all' : 'active')}
        >
          <span className="cz-stat-label">{copy.activeLabel}</span>
          <strong className="cz-stat-value">{loading ? '—' : counts.active}</strong>
          <span className="cz-stat-sub">{copy.activeSub}</span>
        </button>

        <button
          type="button"
          className="cz-stat-card"
          aria-pressed={filter === 'resolved'}
          onClick={() => setFilter(filter === 'resolved' ? 'all' : 'resolved')}
        >
          <span className="cz-stat-label">{copy.resolvedLabel}</span>
          <strong className="cz-stat-value">{loading ? '—' : counts.resolved}</strong>
          <span className="cz-stat-sub">{copy.resolvedSub}</span>
        </button>

        <button
          type="button"
          className="cz-stat-card"
          aria-pressed={filter === 'action'}
          onClick={() => setFilter(filter === 'action' ? 'all' : 'action')}
        >
          <span className="cz-stat-label">{copy.actionLabel}</span>
          <strong className="cz-stat-value">{loading ? '—' : counts.action}</strong>
          <span className="cz-stat-sub">{copy.actionSub}</span>
        </button>
      </section>

      {/* 3. Main Column + Narrow Right Column */}
      <div className="cz-content-grid">
        <div className="cz-main-col">
          {/* Action Needed Callout */}
          {actionNeededItem && (
            <section className="cz-action-card" aria-label={copy.actionNeededTitle}>
              <div>
                <h2 className="cz-action-title">
                  {copy.actionNeededTitle}: {actionNeededItem.title}
                </h2>
                <p className="cz-action-desc">
                  <code>{actionNeededItem.grievance_id}</code> · {copy.actionNeededQuestion}
                </p>
              </div>
              <div className="cz-action-btns">
                <button
                  type="button"
                  className="cz-btn-primary"
                  onClick={() =>
                    onConfirmResolution
                      ? onConfirmResolution(actionNeededItem.grievance_id)
                      : onOpenTracking(actionNeededItem.grievance_id)
                  }
                >
                  {copy.confirmBtn}
                </button>
                <button
                  type="button"
                  className="cz-btn-outline"
                  onClick={() =>
                    onReopenGrievance
                      ? onReopenGrievance(actionNeededItem.grievance_id)
                      : onOpenTracking(actionNeededItem.grievance_id)
                  }
                >
                  {copy.reopenBtn}
                </button>
              </div>
            </section>
          )}

          {/* Featured Active Grievance Hero Card */}
          {!loading && !error && featuredItem && (
            <section className="cz-card cz-featured-card" aria-label={copy.featuredHeading}>
              <div className="cz-card-head">
                <span className="cz-featured-eyebrow">{copy.featuredHeading}</span>
                <StatusIndicator status={featuredItem.status} />
              </div>

              <h2 className="cz-featured-title">{featuredItem.title}</h2>
              <p className="cz-meta" style={{ margin: '0.2rem 0 0.9rem' }}>
                <code>{featuredItem.grievance_id}</code> · {featuredItem.policy_category} ·{' '}
                {formatDate(featuredItem.created_at)}
              </p>

              <div className="cz-inline-timeline" aria-label="Status timeline">
                {copy.timelineSteps.map((stepLabel, idx) => (
                  <span
                    key={stepLabel}
                    className={`cz-step-pill ${idx <= getTimelineStepIndex(featuredItem.status) ? 'is-done' : ''}`}
                  >
                    <span className="cz-step-dot" aria-hidden="true" />
                    <span>{stepLabel}</span>
                  </span>
                ))}
              </div>

              <div className="cz-next-step-box">
                <strong>{copy.nextStepLabel}:</strong> {getNextStepText(featuredItem.status)}
              </div>

              <div className="cz-featured-actions">
                <button
                  type="button"
                  className="cz-btn-primary"
                  onClick={() => onOpenTracking(featuredItem.grievance_id)}
                >
                  {copy.viewTimeline}
                </button>
                <button
                  type="button"
                  className="cz-btn-outline"
                  onClick={() => onOpenTracking(featuredItem.grievance_id)}
                >
                  {copy.trackAll}
                </button>
              </div>
            </section>
          )}

          {/* Main Grievance List */}
          <section className="cz-card" aria-labelledby="cz-recent-heading">
            <div className="cz-card-head">
              <h2 id="cz-recent-heading" className="cz-card-title">
                {copy.recentTitle}
              </h2>
              {filter !== 'all' && (
                <button
                  type="button"
                  className="cz-btn-outline"
                  onClick={() => setFilter('all')}
                >
                  {copy.filterClear}
                </button>
              )}
            </div>

            {loading && (
              <div aria-busy="true" style={{ display: 'grid', gap: '0.75rem' }}>
                <Skeleton height="64px" />
                <Skeleton height="64px" />
              </div>
            )}

            {!loading && error && (
              <ErrorState title={t.recentErrorTitle} message={error} onRetry={onRetry} />
            )}

            {!loading && !error && filteredGrievances.length === 0 && (
              <>
                <EmptyState
                  title={t.recentEmptyTitle}
                  description={t.recentEmptyDesc}
                  actionLabel={t.registerPrimary}
                  onAction={() => onStartRegister()}
                />
                {grievances.length === 0 && <CitizenHowItWorks lang={lang} />}
              </>
            )}

            {!loading && !error && filteredGrievances.length > 0 && (
              <ul className="cz-list">
                {filteredGrievances.map((item) => {
                  const slaIso = (item as { sla_due_at?: string | null }).sla_due_at ?? null
                  const slaDate = formatDate(slaIso)
                  const isOverdue =
                    Boolean(slaIso) &&
                    new Date(slaIso as string).getTime() < nowMs &&
                    classifyBucket(item.status) === 'active'
                  const stepIdx = getTimelineStepIndex(item.status)

                  return (
                    <li key={item.grievance_id} className="cz-g-item">
                      <div className="cz-g-top">
                        <div>
                          <h3 className="cz-g-title">{item.title}</h3>
                          <div className="cz-meta">
                            <code>{item.grievance_id}</code> · {item.policy_category} ·{' '}
                            {formatDate(item.created_at)}
                            {slaDate && (
                              <>
                                {' '}
                                · {copy.expectedSla}: <strong>{slaDate}</strong>
                              </>
                            )}
                            {isOverdue && (
                              <span className="cz-badge-overdue">{copy.overdue}</span>
                            )}
                          </div>
                        </div>
                        <StatusIndicator status={item.status} />
                      </div>

                      <div className="cz-inline-timeline" aria-label="Status timeline">
                        {copy.timelineSteps.map((stepLabel, idx) => (
                          <span
                            key={stepLabel}
                            className={`cz-step-pill ${idx <= stepIdx ? 'is-done' : ''}`}
                          >
                            <span className="cz-step-dot" aria-hidden="true" />
                            <span>{stepLabel}</span>
                          </span>
                        ))}
                      </div>

                      <div className="cz-g-footer">
                        <span className="cz-meta">{item.policy_category}</span>
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => onOpenTracking(item.grievance_id)}
                        >
                          {copy.viewDetails}
                        </Button>
                      </div>
                    </li>
                  )
                })}
              </ul>
            )}
          </section>
        </div>

        {/* Right Column: Quick Report, Recent Activity & Trust Strip */}
        <aside className="cz-right-col" aria-label="Quick actions and activity">
          <section className="cz-card">
            <h2 className="cz-card-title" style={{ marginBottom: '0.75rem' }}>
              {copy.categoriesTitle}
            </h2>
            <div className="cz-cat-grid">
              {copy.categories.map((cat) => (
                <button
                  key={cat.key}
                  type="button"
                  className="cz-cat-tile"
                  onClick={() => onStartRegister(cat.key)}
                >
                  <span>{cat.label}</span>
                </button>
              ))}
            </div>
          </section>

          <section className="cz-card">
            <h2 className="cz-card-title" style={{ marginBottom: '0.75rem' }}>
              {copy.notificationsTitle}
            </h2>
            {grievances.length === 0 ? (
              <p className="cz-meta" style={{ margin: 0 }}>
                {copy.noNotifs}
              </p>
            ) : (
              <ul className="cz-activity">
                {grievances.slice(0, 4).map((g) => (
                  <li key={g.grievance_id}>
                    <button
                      type="button"
                      className="cz-activity-item"
                      onClick={() => onOpenTracking(g.grievance_id)}
                    >
                      <span className="cz-activity-title">{g.title}</span>
                      <span className="cz-activity-meta">
                        <StatusIndicator status={g.status} />
                        <time dateTime={g.created_at}>{formatDate(g.created_at)}</time>
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="cz-card cz-trust-card" aria-label={copy.trustTitle}>
            <h2 className="cz-card-title" style={{ marginBottom: '0.6rem', fontSize: '0.92rem' }}>
              {copy.trustTitle}
            </h2>
            <ul className="cz-trust-list">
              {copy.trustItems.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          </section>
        </aside>
      </div>
    </div>
  )
}
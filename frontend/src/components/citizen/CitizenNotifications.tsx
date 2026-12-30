import { useMemo } from 'react'
import type { CitizenReminderNotification } from '../../api/followupClient.ts'
import type { CitizenGrievanceSummary } from '../../types/operations.ts'
import { EmptyState, Skeleton, StatusIndicator } from '../ui/index.ts'
import type { DashboardLang } from './citizenDashboardCopy.ts'
import { POLISH } from './citizenPolishCopy.ts'
import { classifyBucket, formatDate } from './citizenStatus.ts'

interface CitizenNotificationsProps {
  lang: DashboardLang
  grievances: CitizenGrievanceSummary[]
  reminders: CitizenReminderNotification[]
  loading: boolean
  onOpen: (grievanceId: string) => void
  onReport: () => void
}

interface FeedItem {
  key: string
  grievanceId: string | null
  title: string
  detail: string
  status?: string
  when: string | null
  attention: boolean
}

function timeOf(iso?: string | null): number {
  const t = iso ? new Date(iso).getTime() : 0
  return Number.isNaN(t) ? 0 : t
}

/** Everything a citizen needs to act on first, then the history of updates, newest first. */
export function CitizenNotifications({
  lang,
  grievances,
  reminders,
  loading,
  onOpen,
  onReport,
}: CitizenNotificationsProps) {
  const copy = POLISH[lang] ?? POLISH.en

  const { attention, updates } = useMemo(() => {
    const attentionItems: FeedItem[] = []
    const updateItems: FeedItem[] = []

    for (const r of reminders) {
      const item: FeedItem = {
        key: `rem-${r.notification_id}`,
        grievanceId: r.grievance_id,
        title: r.title,
        detail: r.message,
        when: r.created_at,
        attention: !r.is_read,
      }
      ;(r.is_read ? updateItems : attentionItems).push(item)
    }

    for (const g of grievances) {
      const needsConfirm = classifyBucket(g.status) === 'action'
      const item: FeedItem = {
        key: `grv-${g.grievance_id}`,
        grievanceId: g.grievance_id,
        title: g.title,
        detail: needsConfirm ? copy.confirmPrompt : g.policy_department_name || g.policy_category,
        status: g.status,
        when: g.created_at,
        attention: needsConfirm,
      }
      ;(needsConfirm ? attentionItems : updateItems).push(item)
    }

    const newestFirst = (a: FeedItem, b: FeedItem) => timeOf(b.when) - timeOf(a.when)
    return {
      attention: attentionItems.sort(newestFirst),
      updates: updateItems.sort(newestFirst),
    }
  }, [grievances, reminders, copy.confirmPrompt])

  const renderItem = (item: FeedItem) => {
    const body = (
      <>
        <span className="cz-feed-main">
          <strong className="cz-feed-title">{item.title}</strong>
          <span className="cz-feed-detail">{item.detail}</span>
          <span className="cz-feed-meta">
            {item.status && <StatusIndicator status={item.status} />}
            {item.when && <time dateTime={item.when}>{formatDate(item.when)}</time>}
          </span>
        </span>
        {item.grievanceId && <span className="cz-feed-open">{copy.openCase}</span>}
      </>
    )
    return (
      <li key={item.key}>
        {item.grievanceId ? (
          <button
            type="button"
            className={`cz-feed-item ${item.attention ? 'is-attention' : ''}`}
            onClick={() => onOpen(item.grievanceId as string)}
          >
            {body}
          </button>
        ) : (
          <div className={`cz-feed-item ${item.attention ? 'is-attention' : ''}`}>{body}</div>
        )}
      </li>
    )
  }

  return (
    <section className="cz-page" aria-labelledby="cz-notif-h">
      <header className="cz-page-head">
        <h2 id="cz-notif-h" className="cz-page-title">
          {copy.notifTitle}
        </h2>
        <p className="cz-page-lead">{copy.notifLead}</p>
      </header>

      {loading && (
        <div aria-busy="true" style={{ display: 'grid', gap: '0.75rem' }}>
          <Skeleton height="72px" />
          <Skeleton height="72px" />
        </div>
      )}

      {!loading && attention.length === 0 && updates.length === 0 && (
        <EmptyState
          title={copy.notifEmptyTitle}
          description={copy.notifEmptyBody}
          actionLabel={copy.notifEmptyCta}
          onAction={onReport}
        />
      )}

      {!loading && attention.length > 0 && (
        <div className="cz-feed-group">
          <h3 className="cz-feed-heading">
            {copy.needsAttention} <span className="cz-feed-count">{attention.length}</span>
          </h3>
          <ul className="cz-feed">{attention.map(renderItem)}</ul>
        </div>
      )}

      {!loading && updates.length > 0 && (
        <div className="cz-feed-group">
          <h3 className="cz-feed-heading">{copy.updates}</h3>
          <ul className="cz-feed">{updates.map(renderItem)}</ul>
        </div>
      )}
    </section>
  )
}

import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { fetchMyReminders, type CitizenReminderNotification } from '../../api/followupClient.ts'
import { fetchMyGrievances } from '../../api/intakeClient.ts'
import {
  CITIZEN_STRINGS,
  type CitizenDictionary,
  type CitizenUiLang,
} from '../../i18n/citizenStrings.ts'
import type { SubmittedGrievanceReceipt } from '../../types/intake.ts'
import type { CitizenGrievanceSummary } from '../../types/operations.ts'
import { CitizenAssistant } from './CitizenAssistant.tsx'
import { LanguageSelector } from '../ui/index.ts'
import { CitizenGrievanceTracking } from './CitizenGrievanceTracking.tsx'
import { CitizenHome } from './CitizenHome.tsx'
import { CitizenNotifications } from './CitizenNotifications.tsx'
import type { DashboardLang } from './citizenDashboardCopy.ts'
import { POLISH } from './citizenPolishCopy.ts'
import { classifyBucket } from './citizenStatus.ts'
import { CitizenSubmissionResult } from './CitizenSubmissionResult.tsx'
import './citizen.css'
import './citizen-polish.css'

type CitizenView =
  | 'home'
  | 'register'
  | 'result'
  | 'track'
  | 'conversational'
  | 'notifications'
  | 'profile'

interface CitizenPortalProps {
  token: string
  userEmail: string
  userName?: string
  onSignOut: () => void
}

export function CitizenPortal({
  token,
  userEmail,
  userName,
  onSignOut,
}: CitizenPortalProps) {
  const { t: tr, i18n } = useTranslation([
    'common',
    'citizen',
    'grievance',
    'tracking',
    'validation',
  ])

  const [view, setView] = useState<CitizenView>('home')
  const [grievances, setGrievances] = useState<CitizenGrievanceSummary[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [receipt, setReceipt] = useState<SubmittedGrievanceReceipt | null>(null)
  const [trackingId, setTrackingId] = useState<string | null>(null)
  const [searchText, setSearchText] = useState('')
  const [preset, setPreset] = useState('')
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false)
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false)
  const [reminders, setReminders] = useState<CitizenReminderNotification[]>([])

  const currentLocale = i18n.resolvedLanguage ?? i18n.language ?? 'en'
  const dashLang: DashboardLang =
    currentLocale === 'hi' ||
    currentLocale === 'mr' ||
    currentLocale === 'hi-Latn' ||
    currentLocale === 'gu' ||
    currentLocale === 'ur'
      ? currentLocale
      : 'en'

  const lang: CitizenUiLang =
    dashLang === 'hi' || dashLang === 'mr'
      ? dashLang
      : dashLang === 'hi-Latn'
        ? 'hi'
        : 'en'

  const fallbackName = useMemo(() => {
    const local = userEmail.split('@')[0]?.replace(/[._-]+/g, ' ').trim()
    if (!local) return tr('citizen:defaultCitizenName', { defaultValue: 'Citizen' })
    return local
      .split(/\s+/)
      .slice(0, 2)
      .map((p) => p.charAt(0).toUpperCase() + p.slice(1))
      .join(' ')
  }, [userEmail, tr])

  const displayName = userName?.trim() || fallbackName
  const avatarLetter = displayName.charAt(0).toUpperCase() || 'C'

  const t: CitizenDictionary = useMemo(() => {
    const base = CITIZEN_STRINGS[lang]
    if (currentLocale === 'en') {
      return base
    }
    return {
      ...base,
      portalTitle: tr('citizen:portalTitle'),
      signOut: tr('common:signOut'),
      navHome: tr('citizen:navHome'),
      navRegister: tr('citizen:navRegister', { defaultValue: 'Write in a form' }),
      navTrack: tr('citizen:navTrack'),
      navConversational: tr('citizen:navConversational', { defaultValue: 'Tell us by chat' }),
      homeHeading: tr('citizen:homeHeading'),
      homeIntro: tr('citizen:homeSubtitle'),
      registerPrimary: tr('citizen:quickRegister'),
      trackSecondary: tr('citizen:quickTrack'),
      recentHeading: tr('citizen:recentHeading'),
      recentEmptyTitle: tr('citizen:noGrievancesTitle'),
      recentEmptyDesc: tr('citizen:noGrievancesDesc'),
      recentErrorTitle: tr('citizen:loadErrorTitle'),
      retry: tr('common:retry'),
      stepLabels: [
        tr('grievance:step1'),
        tr('grievance:step2'),
        tr('grievance:step3'),
        tr('grievance:step4'),
      ],
      step1Error: tr('validation:selectCategory'),
      titleLabel: tr('grievance:shortTitleLabel'),
      descLabel: tr('grievance:complaintDetailsLabel'),
      talukaLabel: tr('grievance:talukaLabel'),
      localityLabel: tr('grievance:localityLabel'),
      step3Heading: tr('grievance:voiceEvidenceHeading'),
      submitGrievance: tr('grievance:confirmSubmitBtn'),
      submitting: tr('grievance:submittingBtn'),
      back: tr('grievance:previousStep'),
      next: tr('grievance:nextStep'),
      resultHeading: tr('grievance:submittedHeading'),
      resultSubheading: tr('grievance:submittedDesc'),
      trackingIdLabel: tr('grievance:grievanceIdLabel'),
      submittedAtLabel: tr('grievance:createdAtLabel'),
      departmentLabel: tr('grievance:departmentLabel'),
      copyId: tr('common:copyId'),
      copiedId: tr('common:copied'),
      trackThisGrievance: tr('grievance:trackThisGrievance'),
      returnHome: tr('grievance:backToHome'),
      trackingHeading: tr('tracking:heading'),
      trackingSearchPlaceholder: tr('tracking:grievanceIdPlaceholder'),
      trackingSearchBtn: tr('tracking:trackButton'),
      trackingNotFoundTitle: tr('tracking:notFoundTitle'),
      trackingNotFoundDesc: tr('tracking:notFoundDesc'),
      trackingTimelineHeading: tr('tracking:timelineHeading'),
    }
  }, [lang, currentLocale, tr])

  const loadGrievances = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const items = await fetchMyGrievances(token)
      setGrievances(items)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load grievances.')
    } finally {
      setLoading(false)
    }
  }, [token])

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const items = await fetchMyGrievances(token)
        if (!cancelled) {
          setGrievances(items)
          setError(null)
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Unable to load grievances.')
        }
      } finally {
        if (!cancelled) {
          setLoading(false)
        }
      }
    })()
    return () => {
      cancelled = true
    }
  }, [token])

  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const res = await fetchMyReminders(token)
        if (!cancelled) setReminders(Array.isArray(res?.notifications) ? res.notifications : [])
      } catch {
        // Reminders are an extra; the portal works without them.
        if (!cancelled) setReminders([])
      }
    })()
    return () => {
      cancelled = true
    }
  }, [token])

  function handleQuickSearch(e: FormEvent) {
    e.preventDefault()
    const id = searchText.trim()
    if (!id) return
    setTrackingId(id)
    setView('track')
  }

  const activeNav = view === 'result' || view === 'register' ? 'conversational' : view
  const polish = POLISH[dashLang] ?? POLISH.en

  const reportLabel = { en: 'Report an issue', hi: 'शिकायत दर्ज करें', mr: 'तक्रार नोंदवा' }[lang]
  const notificationsLabel = tr('citizen:navNotifications', { defaultValue: 'Notifications' })
  const profileLabel = tr('citizen:navProfile', { defaultValue: 'Profile' })

  // Things that need the citizen: a fix waiting for their confirmation, or an unread reminder.
  const attentionCount =
    grievances.filter((g) => classifyBucket(g.status) === 'action').length +
    reminders.filter((r) => !r.is_read).length

  const profileCounts = {
    filed: grievances.length,
    open: grievances.filter((g) => classifyBucket(g.status) !== 'resolved').length,
    fixed: grievances.filter((g) => classifyBucket(g.status) === 'resolved').length,
  }

  const navItems: { id: CitizenView; label: string; icon: string; badge?: number }[] = [
    {
      id: 'home',
      label: tr('citizen:navHome', { defaultValue: 'Home' }),
      icon: 'M3 10.5L12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1v-9.5z',
    },
    {
      id: 'conversational',
      label: reportLabel,
      icon: 'M4 5h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H8l-4 3V6a1 1 0 0 1 1-1z',
    },
    {
      id: 'track',
      label: tr('citizen:navTrack', { defaultValue: 'Track' }),
      icon: 'M12 21s7-4.5 7-10a7 7 0 1 0-14 0c0 5.5 7 10 7 10zm0-7a3 3 0 1 0 0-6 3 3 0 0 0 0 6z',
    },
    {
      id: 'notifications',
      label: notificationsLabel,
      icon: 'M18 8a6 6 0 1 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9zm-4.27 12a2 2 0 0 1-3.46 0',
      badge: attentionCount,
    },
    {
      id: 'profile',
      label: profileLabel,
      icon: 'M20 21a8 8 0 1 0-16 0M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8z',
    },
  ]

  const bellPath = 'M18 8a6 6 0 1 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9zm-4.27 12a2 2 0 0 1-3.46 0'

  return (
    <div className={`cz-app ${sidebarCollapsed ? 'is-collapsed' : ''}`} dir={dashLang === 'ur' ? 'rtl' : 'ltr'}>
      {/* Mobile drawer backdrop */}
      <div
        className={`cz-drawer-backdrop ${mobileDrawerOpen ? 'is-open' : ''}`}
        onClick={() => setMobileDrawerOpen(false)}
        aria-hidden="true"
      />

      {/* Collapsible desktop sidebar + mobile drawer */}
      <aside
        className={`cz-sidebar ${mobileDrawerOpen ? 'is-drawer-open' : ''}`}
        aria-label={tr('citizen:navigationLabel', { defaultValue: 'Citizen navigation' })}
      >
        <div className="cz-sidebar-top">
          <div className="cz-brand-row">
            <div className="cz-brand">
              <span className="cz-logo-badge" aria-hidden="true">
                <svg className="cz-logo-mark" viewBox="0 0 36 20" fill="currentColor">
                  <path d="M2 18L10 2l6 10 6-10 8 16h-6l-2-5-6 5-6-5-2 5H2z" />
                </svg>
              </span>
              <div className="cz-brand-text">
                <h1 className="cz-brand-title">HackFusion</h1>
                <div className="cz-brand-sub">
                  {tr('citizen:portalTitle', { defaultValue: 'Citizen Portal' })}
                </div>
              </div>
            </div>

            <button
              type="button"
              className="cz-collapse-btn"
              aria-label={
                sidebarCollapsed
                  ? tr('common:expandSidebar', { defaultValue: 'Expand sidebar' })
                  : tr('common:collapseSidebar', { defaultValue: 'Collapse sidebar' })
              }
              onClick={() => setSidebarCollapsed((c) => !c)}
            >
              <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d={sidebarCollapsed ? "M9 6l6 6-6 6" : "M15 6l-6 6 6 6"} /></svg>
            </button>
          </div>

          <nav className="cz-nav-group">
            {navItems.map((item) => (
              <button
                key={item.id}
                type="button"
                className="cz-nav-item"
                title={item.label}
                aria-current={activeNav === item.id ? 'page' : undefined}
                onClick={() => {
                  setView(item.id)
                  setMobileDrawerOpen(false)
                }}
              >
                <span className="cz-nav-left">
                  <svg
                    className="cz-nav-icon"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <path d={item.icon} />
                  </svg>
                  <span className="cz-nav-label">{item.label}</span>
                </span>
                {item.badge !== undefined && item.badge > 0 && (
                  <span className="cz-nav-badge">{item.badge}</span>
                )}
              </button>
            ))}
          </nav>
        </div>

        <div className="cz-sidebar-footer">
          <div className="cz-user-chip">
            <span className="cz-avatar" aria-hidden="true">
              {avatarLetter}
            </span>
            <div className="cz-user-meta">
              <div className="cz-user-name">{displayName}</div>
              <div className="cz-user-email">{userEmail}</div>
            </div>
          </div>
          <button type="button" className="cz-signout-btn" onClick={onSignOut}>
            <span className="cz-signout-label">{tr('common:signOut', { defaultValue: 'Sign Out' })}</span>
          </button>
        </div>
      </aside>

      {/* Main content column */}
      <div className="cz-main">
        <header className="cz-topbar">
          <div className="cz-topbar-left">
            <button
              type="button"
              className="cz-mobile-menu-btn"
              aria-label={tr('common:openMenu', { defaultValue: 'Open menu' })}
              onClick={() => setMobileDrawerOpen(true)}
            >
              <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round"><path d="M4 7h16M4 12h16M4 17h16" /></svg>
            </button>
            <div className="cz-topbar-greeting">
              <h1>{tr('citizen:greeting', { name: displayName, defaultValue: `Namaste, ${displayName}` })}</h1>
              <p>
                {tr('citizen:homeSubtitle', {
                  defaultValue: 'Track and manage your civic grievances in one place.',
                })}
              </p>
            </div>
          </div>

          <div className="cz-topbar-actions">
            <button
              type="button"
              className="db-tab report-btn"
              onClick={() => {
                setPreset('')
                setView('conversational')
              }}
            >
              {reportLabel}
            </button>

            <form className="cz-search-form" onSubmit={handleQuickSearch}>
              <input
                type="search"
                className="cz-search-input"
                aria-label={tr('tracking:grievanceIdPlaceholder', { defaultValue: 'Search grievance ID...' })}
                placeholder={tr('tracking:grievanceIdPlaceholder', { defaultValue: 'Search grievance ID...' })}
                value={searchText}
                onChange={(e) => setSearchText(e.target.value)}
              />
              <button type="submit" className="cz-search-btn">
                {tr('tracking:trackButton', { defaultValue: 'Track' })}
              </button>
            </form>

            <LanguageSelector variant="select" />

            <button
              type="button"
              className="cz-icon-btn"
              aria-label={notificationsLabel}
              onClick={() => setView('notifications')}
            >
              <svg
                viewBox="0 0 24 24"
                width="18"
                height="18"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d={bellPath} />
              </svg>
              {attentionCount > 0 && <span className="cz-bell-dot">{attentionCount}</span>}
            </button>

            <button
              type="button"
              className="cz-icon-btn"
              aria-label={profileLabel}
              onClick={() => setView('profile')}
            >
              <span className="cz-avatar" style={{ width: '30px', height: '30px' }}>
                {avatarLetter}
              </span>
            </button>
          </div>
        </header>

        <main className="cz-content-wrap">
          {view === 'home' && (
            <CitizenHome
              t={t}
              lang={dashLang}
              userName={displayName}
              grievances={grievances}
              loading={loading}
              error={error}
              onRetry={() => void loadGrievances()}
              onStartRegister={(c) => {
                setPreset(c ?? '')
                setView('register')
              }}
              onOpenTracking={(id) => {
                setTrackingId(id ?? null)
                setView('track')
              }}
            />
          )}

          {view === 'result' && receipt && (
            <CitizenSubmissionResult
              t={t}
              receipt={receipt}
              onTrack={(id) => {
                setTrackingId(id)
                setView('track')
              }}
              onReturnHome={() => setView('home')}
            />
          )}

          {view === 'track' && (
            <CitizenGrievanceTracking
              token={token}
              userName={displayName}
              t={t}
              initialGrievanceId={trackingId}
              onReport={() => {
                setPreset('')
                setView('register')
              }}
            />
          )}

          {(view === 'conversational' || view === 'register') && (
            <CitizenAssistant
              preset={preset}
              token={token}
              userEmail={userEmail}
              userName={displayName}
              lang={lang}
              grievances={grievances}
              onOpen={(id) => {
                setTrackingId(id)
                setView('track')
              }}
              onSubmitted={(next) => {
                setReceipt(next)
                setTrackingId(next.grievance_id)
                void loadGrievances()
                setView('result')
              }}
            />
          )}

          {view === 'notifications' && (
            <CitizenNotifications
              lang={dashLang}
              grievances={grievances}
              reminders={reminders}
              loading={loading}
              onOpen={(id) => {
                setTrackingId(id)
                setView('track')
              }}
              onReport={() => {
                setPreset('')
                setView('conversational')
              }}
            />
          )}

          {view === 'profile' && (
            <section className="cz-page" aria-labelledby="cz-profile-h">
              <header className="cz-page-head">
                <h2 id="cz-profile-h" className="cz-page-title">
                  {polish.profileTitle}
                </h2>
                <p className="cz-page-lead">{polish.profileLead}</p>
              </header>

              <div className="cz-profile-id">
                <span className="cz-avatar cz-avatar-lg" aria-hidden="true">
                  {avatarLetter}
                </span>
                <dl className="cz-profile-fields">
                  <div>
                    <dt>{polish.nameLabel}</dt>
                    <dd>{displayName}</dd>
                  </div>
                  <div>
                    <dt>{polish.emailLabel}</dt>
                    <dd>{userEmail}</dd>
                  </div>
                </dl>
              </div>

              <dl className="cz-profile-stats">
                <div>
                  <dt>{polish.statFiled}</dt>
                  <dd>{profileCounts.filed}</dd>
                </div>
                <div>
                  <dt>{polish.statOpen}</dt>
                  <dd>{profileCounts.open}</dd>
                </div>
                <div>
                  <dt>{polish.statFixed}</dt>
                  <dd>{profileCounts.fixed}</dd>
                </div>
              </dl>

              <p className="cz-page-lead">{polish.privacyNote}</p>

              <div>
                <button type="button" className="cz-signout-btn" onClick={onSignOut}>
                  {tr('common:signOut', { defaultValue: 'Sign Out' })}
                </button>
              </div>
            </section>
          )}
        </main>
      </div>
    </div>
  )
}

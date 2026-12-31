import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import './i18n/index.ts'
import './App.css'
import { subscribeSessionExpired, subscribeSessionUpdate } from './api/authSession.ts'
import { logoutSession, restoreSession } from './api/intakeClient.ts'
import { AuthExperiencePage } from './components/auth/AuthExperiencePage.tsx'
import { RoleSelectionPage } from './components/auth/RoleSelectionPage.tsx'
import { CitizenPortal } from './components/citizen/CitizenPortal.tsx'
import { IntroSplash } from './components/landing/IntroSplash.tsx'
import { LandingPage } from './components/landing/LandingPage.tsx'
import { OfficerPortal as OperationsWorkspace } from './components/officer/OfficerPortal.tsx'
import type { AuthTokenResponse } from './types/intake.ts'
import { AdminPortal } from './components/admin/AdminPortal.tsx'

type AppRoute =
  | '/'
  | '/select-role'
  | '/login'
  | '/register'
  | '/official-login'
  | '/citizen'
  | '/officer'
  | '/admin'

const PROTECTED_ROUTES: ReadonlySet<AppRoute> = new Set(['/citizen', '/officer', '/admin'])
const INTRO_SEEN_KEY = 'mazi_takrar_intro_seen'

function hasSeenIntroInTab(): boolean {
  if (typeof window === 'undefined') return true
  try {
    return window.sessionStorage.getItem(INTRO_SEEN_KEY) === '1'
  } catch {
    return false
  }
}

function markIntroSeenInTab(): void {
  if (typeof window === 'undefined') return
  try {
    window.sessionStorage.setItem(INTRO_SEEN_KEY, '1')
  } catch {
    // Ignore storage unavailability (e.g. restricted private browsing).
  }
}

function resolveRoute(pathname: string): AppRoute {
  if (pathname === '/select-role') return '/select-role'
  if (pathname === '/login') return '/login'
  if (pathname === '/register') return '/register'
  if (pathname === '/official-login') return '/official-login'
  if (pathname === '/citizen') return '/citizen'
  if (pathname === '/officer') return '/officer'
  if (pathname === '/admin') return '/admin'
  return '/'
}

function defaultRouteForRole(role: string): AppRoute {
  if (role === 'CITIZEN') return '/citizen'
  if (role === 'OFFICER') return '/officer'
  if (role === 'ADMIN') return '/admin'
  return '/'
}

export function App() {
  const { t } = useTranslation('common')
  const [session, setSession] = useState<AuthTokenResponse | null>(null)
  const [sessionChecking, setSessionChecking] = useState(true)
  const [route, setRoute] = useState<AppRoute>(() =>
    typeof window !== 'undefined' ? resolveRoute(window.location.pathname) : '/',
  )
  const [showIntro, setShowIntro] = useState<boolean>(
    () =>
      typeof window !== 'undefined' &&
      resolveRoute(window.location.pathname) === '/' &&
      !hasSeenIntroInTab(),
  )

  useEffect(() => {
    let active = true
    restoreSession().then((restored) => {
      if (!active) return
      if (restored) {
        setSession(restored)
      }
      setSessionChecking(false)
    })
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    const unsubUpdate = subscribeSessionUpdate((nextSession) => {
      setSession(nextSession)
      setSessionChecking(false)
    })
    const unsubExpired = subscribeSessionExpired(() => {
      setSession(null)
      setSessionChecking(false)
    })
    return () => {
      unsubUpdate()
      unsubExpired()
    }
  }, [])

  useEffect(() => {
    if (typeof window === 'undefined') return
    const onPopState = () => setRoute(resolveRoute(window.location.pathname))
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [])

  function handleIntroDone() {
    markIntroSeenInTab()
    setShowIntro(false)
  }

  function navigateTo(next: AppRoute, options?: { replace?: boolean }) {
    if (showIntro && next !== '/') {
      handleIntroDone()
    }
    setRoute(next)
    if (typeof window !== 'undefined' && window.location.pathname !== next) {
      if (options?.replace) {
        window.history.replaceState(null, '', next)
      } else {
        window.history.pushState(null, '', next)
      }
    }
  }

  const effectiveRoute: AppRoute = !session
    ? !sessionChecking && PROTECTED_ROUTES.has(route)
      ? '/login'
      : route
    : defaultRouteForRole(session.user.role) !== '/'
      ? defaultRouteForRole(session.user.role)
      : route

  useEffect(() => {
    if (typeof window !== 'undefined' && window.location.pathname !== effectiveRoute) {
      window.history.replaceState(null, '', effectiveRoute)
    }
  }, [effectiveRoute, route])

  function handleAuthenticated(nextSession: AuthTokenResponse) {
    setSession(nextSession)
    setSessionChecking(false)
    navigateTo(defaultRouteForRole(nextSession.user.role))
  }

  function handleSignOut() {
    void logoutSession()
    setSession(null)
    navigateTo('/login')
  }

  if (!session) {
    if (sessionChecking && PROTECTED_ROUTES.has(route)) {
      return (
        <main className="app-shell">
          <div style={{ padding: '2rem', textAlign: 'center' }} role="status">
            Restoring session…
          </div>
        </main>
      )
    }
    if (effectiveRoute === '/select-role') {
      return (
        <RoleSelectionPage
          onSelectCitizenLogin={() => navigateTo('/login')}
          onSelectCitizenRegister={() => navigateTo('/register')}
          onSelectOfficialLogin={() => navigateTo('/official-login')}
          onNavigateHome={() => navigateTo('/')}
        />
      )
    }
    if (
      effectiveRoute === '/login' ||
      effectiveRoute === '/register' ||
      effectiveRoute === '/official-login'
    ) {
      return (
        <AuthExperiencePage
          mode={
            effectiveRoute === '/official-login'
              ? 'official'
              : effectiveRoute === '/register'
                ? 'register'
                : 'login'
          }
          onSwitchMode={(nextMode) => navigateTo(nextMode === 'register' ? '/register' : '/login')}
          onSelectRole={() => navigateTo('/select-role')}
          onNavigateHome={() => navigateTo('/')}
          onAuthenticated={handleAuthenticated}
        />
      )
    }
    return (
      <>
        <LandingPage
          onAuthenticated={handleAuthenticated}
          onNavigateAuth={(mode) => navigateTo(mode === 'register' ? '/register' : '/select-role')}
        />
        {showIntro && effectiveRoute === '/' && <IntroSplash onDone={handleIntroDone} />}
      </>
    )
  }

  const role = session.user.role
  return (
    <main className="app-shell">
      {role === 'CITIZEN' ? (
        <CitizenPortal
          token={session.access_token}
          userEmail={session.user.email}
          onSignOut={handleSignOut}
        />
      ) : role === 'OFFICER' ? (
     <OperationsWorkspace
       token={session.access_token}
       userEmail={session.user.email}
       role={role}
       onSignOut={handleSignOut}
     />
   ) : role === 'ADMIN' ? (
     <AdminPortal
       token={session.access_token}
       userEmail={session.user.email}
       onSignOut={handleSignOut}
     />
      ) : (
        <section className="card auth-shell" role="alert">
          <h2>{t('unsupportedRoleTitle')}</h2>
          <p className="muted">{t('unsupportedRoleDesc')}</p>
          <button
            type="button"
            className="btn secondary"
            style={{ marginTop: '0.75rem' }}
            onClick={handleSignOut}
          >
            {t('signOut')}
          </button>
        </section>
      )}
    </main>
  )
}

export default App

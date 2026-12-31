import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import '../../i18n/index.ts'
import {
  ApiClientError,
  loginCitizen,
  logoutSession,
  registerCitizen,
} from '../../api/intakeClient.ts'
import type { AuthTokenResponse } from '../../types/intake.ts'
import { LanguageSelector } from '../ui/index.ts'
import './authTheme.css'
import { LiquidGreenCanvas } from './LiquidGreenCanvas.tsx'
import { RunawayLoginButton } from './RunawayLoginButton.tsx'
import { AmbientSparkles } from './AmbientSparkles.tsx'

export type AuthExperienceMode = 'login' | 'register' | 'official'

interface AuthExperiencePageProps {
  mode: AuthExperienceMode
  onSwitchMode: (next: 'login' | 'register') => void
  onSelectRole?: () => void
  onNavigateHome: () => void
  onAuthenticated: (session: AuthTokenResponse) => void
}

export function AuthExperiencePage({
  mode,
  onSwitchMode,
  onSelectRole,
  onNavigateHome,
  onAuthenticated,
}: AuthExperiencePageProps) {
  const { t } = useTranslation(['auth', 'common'])
  const prefersReducedMotion = Boolean(useReducedMotion())

  const [email, setEmail] = useState('')
  const [fullName, setFullName] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [busy, setBusy] = useState(false)
  const submitGuardRef = useRef(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [splashCount, setSplashCount] = useState(0)

  const isLoginValid =
    email.trim().includes('@') &&
    email.trim().length >= 5 &&
    password.length >= 8

  const isRegisterValid =
    isLoginValid &&
    fullName.trim().length >= 2 &&
    confirmPassword.length >= 8 &&
    password === confirmPassword

  function handleModeSwitch(targetMode: 'login' | 'register') {
    setError(null)
    setNotice(null)
    setConfirmPassword('')
    setSplashCount((c) => c + 1)
    onSwitchMode(targetMode)
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    if (submitGuardRef.current || busy) return
    submitGuardRef.current = true
    setError(null)
    setNotice(null)

    if (mode === 'register' && password !== confirmPassword) {
      setError('Passwords do not match.')
      submitGuardRef.current = false
      return
    }

    setBusy(true)
    try {
      if (mode === 'register') {
        await registerCitizen(email.trim(), fullName.trim(), password)
        try {
          const loginRes = await loginCitizen(email.trim(), password)
          setNotice(t('auth:accountCreatedNotice'))
          onAuthenticated(loginRes)
        } catch {
          setConfirmPassword('')
          setNotice('Account created successfully. Please sign in with your email and password.')
          onSwitchMode('login')
        }
      } else {
        const loginRes = await loginCitizen(email.trim(), password)
        if (mode === 'official' && loginRes.user.role !== 'ADMIN' && loginRes.user.role !== 'OFFICER') {
          await logoutSession()
          setError(
            'Access denied: Citizen accounts cannot sign in through the Official Portal. Please use Citizen Login.',
          )
          return
        }
        onAuthenticated(loginRes)
        setNotice('Account created. Please sign in with your email and password.')
        onSwitchMode('login')
        return
      }
      const loginRes = await loginCitizen(email.trim(), password)
      if (isMfaChallenge(loginRes)) {
        setMfaChallenge(loginRes)
        setMfaOtpCode('')
        setMfaResendCooldown(loginRes.resend_cooldown_seconds ?? 60)
        const target = loginRes.masked_email ? ` ${loginRes.masked_email}` : ' your email'
        setNotice(
          `We sent a 6-digit login code to${target}. Enter it below (expires in 5 minutes).`,
        )
        return
      }
      if (mode === 'official' && loginRes.user.role !== 'ADMIN' && loginRes.user.role !== 'OFFICER') {
        await logoutSession()
        setError(
          'Access denied: Citizen accounts cannot sign in through the Official Portal. Please use Citizen Login.',
        )
        return
      }
      onAuthenticated(loginRes)
    } catch (err) {
      if (err instanceof ApiClientError) {
        setError(err.message)
      } else {
        setError(t('auth:networkError'))
      }
    } finally {
      setBusy(false)
      submitGuardRef.current = false
    }
  }

  return (
    <div className="hf-auth-page">
      <AmbientSparkles reducedMotion={prefersReducedMotion} />

      <div className="hf-auth-top-bar">
        <a
          href="/"
          className="hf-auth-back-link"
          onClick={(e) => {
            e.preventDefault()
            onNavigateHome()
          }}
        >
          ← Back
        </a>
        <LanguageSelector variant="select" />
      </div>

      {/* Main Card: `is-register` smoothly swaps both panels via translateX */}
      <div className={`hf-auth-card ${mode === 'register' ? 'is-register' : ''}`}>
        <LiquidGreenCanvas
          mode={mode === 'register' ? 'register' : 'login'}
          reducedMotion={prefersReducedMotion}
          splashTrigger={splashCount}
        />

        {/* Lime Panel (Left on Login, Right on Register) */}
        <aside className="hf-auth-visual" aria-label="HackFusion 4.0 Authentication">
          <a
            href="/"
            className="hf-auth-brand-link"
            onClick={(e) => {
              e.preventDefault()
              onNavigateHome()
            }}
          >
            <svg className="hf-auth-logo-mark" viewBox="0 0 36 20" fill="currentColor" aria-hidden="true">
              <path d="M2 18L10 2l6 10 6-10 8 16h-6l-2-5-6 5-6-5-2 5H2z" />
            </svg>
            <span>HackFusion 4.0</span>
          </a>

          <div className="hf-auth-visual-hero">
            <h1 className="hf-auth-visual-title">
              {mode === 'official' ? (
                <>
                  Verify.
                  <br />
                  Investigate.
                  <br />
                  Resolve.
                </>
              ) : mode === 'login' ? (
                <>
                  Spot it.
                  <br />
                  Report it.
                  <br />
                  Resolved.
                </>
              ) : (
                <>
                  Your voice
                  <br />
                  fixes the
                  <br />
                  street.
                </>
              )}
            </h1>
            <p className="hf-auth-visual-copy">
              {mode === 'official'
                ? 'Authorized Officers and Administrators only. Role permissions are verified server-side.'
                : mode === 'login'
                  ? 'Daily civic issues routed by AI agents to the right department in seconds.'
                  : 'Self-registration creates a Citizen account to file and track real-time resolutions.'}
            </p>
          </div>
        </aside>

        {/* Form Panel (Right on Login, Left on Register) */}
        <main className="hf-auth-form-panel">
          <AnimatePresence mode="wait">
            <motion.div
              key={mode}
              className="hf-auth-form-box"
              initial={prefersReducedMotion ? false : { opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={prefersReducedMotion ? undefined : { opacity: 0, y: -8 }}
              transition={{ duration: 0.2 }}
            >
              <h2 className="hf-auth-heading">
                {mode === 'official'
                  ? 'Official Portal Sign In'
                  : mode === 'login'
                    ? t('auth:signInTitle')
                    : t('auth:registerTitle')}
              </h2>
              <p className="hf-auth-sub">
                {mode === 'official'
                  ? 'Authorized Officers and Administrators only.'
                  : t('auth:subtitle')}
              </p>

              {error && (
                <div className="hf-auth-alert" role="alert">
                  {error}
                </div>
              )}

              {notice && (
                <div
                  className="hf-auth-alert"
                  role="status"
                  style={{ background: '#ecfdf5', borderColor: '#a7f3d0', color: '#065f46' }}
                >
                  {notice}
                </div>
              )}

              <form onSubmit={(e) => void handleSubmit(e)}>
                {mode === 'register' && (
                  <div className="hf-auth-field">
                    <label htmlFor="hf-auth-fullname" className="hf-auth-label">
                      {t('auth:fullNameLabel')}
                    </label>
                    <input
                      id="hf-auth-fullname"
                      className="hf-auth-input"
                      type="text"
                      required
                      minLength={2}
                      maxLength={255}
                      placeholder="Asha Kulkarni"
                      value={fullName}
                      onChange={(e) => setFullName(e.target.value)}
                    />
                  </div>
                )}

                <div className="hf-auth-field">
                  <label htmlFor="hf-auth-email" className="hf-auth-label">
                    {t('auth:emailLabel')}
                  </label>
                  <input
                    id="hf-auth-email"
                    className="hf-auth-input"
                    type="email"
                    required
                    autoComplete="email"
                    placeholder="hello@example.com"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                  />
                </div>

                <div className="hf-auth-field">
                  <label htmlFor="hf-auth-password" className="hf-auth-label">
                    {t('auth:passwordLabel')}
                  </label>
                  <div className="hf-auth-input-wrap">
                    <input
                      id="hf-auth-password"
                      className="hf-auth-input"
                      type={showPassword ? 'text' : 'password'}
                      required
                      minLength={8}
                      maxLength={128}
                      autoComplete={mode === 'login' || mode === 'official' ? 'current-password' : 'new-password'}
                      placeholder={t('auth:passwordPlaceholder')}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      style={{ paddingInlineEnd: '4.25rem' }}
                    />
                    <button
                      type="button"
                      className="hf-auth-pass-toggle"
                      aria-label={showPassword ? t('common:hideValue') : t('common:showValue')}
                      onClick={() => setShowPassword((s) => !s)}
                    >
                      {showPassword ? 'Hide' : 'Show'}
                    </button>
                  </div>
                </div>

                {mode === 'register' && (
                  <div className="hf-auth-field">
                    <label htmlFor="hf-auth-confirm-password" className="hf-auth-label">
                      Confirm Password
                    </label>
                    <input
                      id="hf-auth-confirm-password"
                      className="hf-auth-input"
                      type={showPassword ? 'text' : 'password'}
                      required
                      minLength={8}
                      maxLength={128}
                      autoComplete="new-password"
                      placeholder="Re-enter your password"
                      value={confirmPassword}
                      onChange={(e) => setConfirmPassword(e.target.value)}
                    />
                  </div>
                )}

                {mode === 'login' || mode === 'official' ? (
                  <RunawayLoginButton
                    isReady={isLoginValid}
                    busy={busy}
                    label={t('auth:signInTab')}
                    loadingLabel={t('auth:authenticating')}
                    reducedMotion={prefersReducedMotion}
                  />
                ) : (
                  <button
                    type="submit"
                    className={`hf-auth-submit-btn ${isRegisterValid ? 'ready' : ''}`}
                    style={{ width: '100%', marginTop: '0.5rem' }}
                    disabled={busy}
                  >
                    <span>{busy ? t('auth:authenticating') : t('auth:createAccountBtn')}</span>
                    <span className="hf-btn-arrow" aria-hidden="true">→</span>
                  </button>
                )}
              </form>

              <p className="hf-auth-switch-row">
                {mode === 'official' ? (
                  <>
                    <span>Need Citizen access instead?</span>
                    <button
                      type="button"
                      className="hf-auth-switch-btn"
                      onClick={() => (onSelectRole ? onSelectRole() : handleModeSwitch('login'))}
                    >
                      Choose Portal
                    </button>
                  </>
                ) : mode === 'login' ? (
                  <>
                    <span>New to HackFusion?</span>
                    <button
                      type="button"
                      className="hf-auth-switch-btn"
                      onClick={() => handleModeSwitch('register')}
                    >
                      Create an account
                    </button>
                    {onSelectRole && (
                      <button
                        type="button"
                        className="hf-auth-switch-btn"
                        style={{ marginTop: '0.35rem' }}
                        onClick={onSelectRole}
                      >
                        Switch Portal
                      </button>
                    )}
                  </>
                ) : (
                  <>
                    <span>Already have an account?</span>
                    <button
                      type="button"
                      className="hf-auth-switch-btn"
                      onClick={() => handleModeSwitch('login')}
                    >
                      Sign in
                    </button>
                  </>
                )}
              </p>
            </motion.div>
          </AnimatePresence>
        </main>
      </div>
    </div>
  )
}
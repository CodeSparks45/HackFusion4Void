import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import '../../i18n/index.ts'
import {
  ApiClientError,
  isMfaChallenge,
  loginCitizen,
  logoutSession,
  registerCitizen,
  resendMfaEmailOtp,
  resendVerificationOtp,
  verifyEmailOtp,
  verifyMfaChallenge,
  type MfaLoginChallengeResponse,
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
  const [showPassword, setShowPassword] = useState(false)
  const [busy, setBusy] = useState(false)
  const submitGuardRef = useRef(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [splashCount, setSplashCount] = useState(0)

  // Phase 2: Citizen email OTP verification state
  const [awaitingEmailOtp, setAwaitingEmailOtp] = useState(false)
  const [otpCode, setOtpCode] = useState('')
  const [resendCooldown, setResendCooldown] = useState(0)

  // Officer/Admin mandatory Email OTP verification state (every login)
  const [mfaChallenge, setMfaChallenge] = useState<MfaLoginChallengeResponse | null>(null)
  const [mfaOtpCode, setMfaOtpCode] = useState('')
  const [mfaResendCooldown, setMfaResendCooldown] = useState(0)

  useEffect(() => {
    if (mfaResendCooldown <= 0) return
    const timer = window.setInterval(() => {
      setMfaResendCooldown((prev) => (prev > 1 ? prev - 1 : 0))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [mfaResendCooldown])

  useEffect(() => {
    if (resendCooldown <= 0) return
    const timer = window.setInterval(() => {
      setResendCooldown((prev) => (prev > 1 ? prev - 1 : 0))
    }, 1000)
    return () => window.clearInterval(timer)
  }, [resendCooldown])

  const isLoginValid =
    email.trim().includes('@') &&
    email.trim().length >= 5 &&
    password.length >= 8

  const isRegisterValid = isLoginValid && fullName.trim().length >= 2

  function resetMfaState() {
    setMfaChallenge(null)
    setMfaOtpCode('')
    setMfaResendCooldown(0)
  }

  function handleModeSwitch(targetMode: 'login' | 'register') {
    setError(null)
    setNotice(null)
    setAwaitingEmailOtp(false)
    setOtpCode('')
    resetMfaState()
    setSplashCount((c) => c + 1)
    onSwitchMode(targetMode)
  }

  function completeSession(session: AuthTokenResponse) {
    resetMfaState()
    onAuthenticated(session)
  }

  async function handleMfaSubmit(e: FormEvent) {
    e.preventDefault()
    if (!mfaChallenge || submitGuardRef.current || busy) return
    const cleaned = mfaOtpCode.trim()
    if (!/^\d{6}$/.test(cleaned)) {
      setError('Enter the 6-digit verification code sent to your email.')
      return
    }
    submitGuardRef.current = true
    setError(null)
    setNotice(null)
    setBusy(true)
    try {
      const res = await verifyMfaChallenge(mfaChallenge.mfa_challenge_token, {
        otpCode: cleaned,
      })
      completeSession(res)
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : t('auth:networkError'))
    } finally {
      setBusy(false)
      submitGuardRef.current = false
    }
  }

  async function handleMfaResendOtp() {
    if (!mfaChallenge || busy || mfaResendCooldown > 0) return
    setError(null)
    setNotice(null)
    setBusy(true)
    try {
      const res = await resendMfaEmailOtp(mfaChallenge.mfa_challenge_token)
      setNotice(res.message)
      setMfaResendCooldown(res.resend_cooldown_seconds ?? 60)
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : t('auth:networkError'))
    } finally {
      setBusy(false)
    }
  }

  async function handleVerifyOtp(e: FormEvent) {
    e.preventDefault()
    if (submitGuardRef.current || busy) return
    const cleanedOtp = otpCode.trim()
    if (!/^\d{6}$/.test(cleanedOtp)) {
      setError('Enter the 6-digit verification code sent to your email.')
      return
    }
    submitGuardRef.current = true
    setError(null)
    setNotice(null)
    setBusy(true)
    try {
      const res = await verifyEmailOtp(email.trim(), cleanedOtp)
      setNotice(res.message)
      setAwaitingEmailOtp(false)
      setOtpCode('')
      const loginRes = await loginCitizen(email.trim(), password)
      if (isMfaChallenge(loginRes)) {
        setMfaChallenge(loginRes)
        return
      }
      onAuthenticated(loginRes)
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : t('auth:networkError'))
    } finally {
      setBusy(false)
      submitGuardRef.current = false
    }
  }

  async function handleResendOtp() {
    if (busy || resendCooldown > 0) return
    setError(null)
    setNotice(null)
    setBusy(true)
    try {
      const res = await resendVerificationOtp(email.trim())
      setNotice(res.message)
      setResendCooldown(res.resend_cooldown_seconds ?? 60)
    } catch (err) {
      setError(err instanceof ApiClientError ? err.message : t('auth:networkError'))
    } finally {
      setBusy(false)
    }
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault()
    if (submitGuardRef.current || busy) return
    submitGuardRef.current = true
    setError(null)
    setNotice(null)
    setBusy(true)
    try {
      if (mode === 'register') {
        await registerCitizen(email.trim(), fullName.trim(), password)
        setAwaitingEmailOtp(true)
        setOtpCode('')
        setResendCooldown(60)
        setNotice(`We sent a 6-digit verification code to ${email.trim()}. Enter it below (expires in 5 minutes).`)
      } else {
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
      }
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
                {mfaChallenge
                  ? 'Verify Login Code'
                  : awaitingEmailOtp
                    ? 'Verify Your Email'
                    : mode === 'official'
                      ? 'Official Portal Sign In'
                      : mode === 'login'
                        ? t('auth:signInTitle')
                        : t('auth:registerTitle')}
              </h2>
              <p className="hf-auth-sub">
                {mfaChallenge
                  ? `Enter the 6-digit OTP sent to ${mfaChallenge.masked_email ?? 'your email'} to finish signing in.`
                  : awaitingEmailOtp
                    ? 'Enter the 6-digit code sent to your email to activate grievance submission.'
                    : mode === 'official'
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

              {mfaChallenge ? (
                <form onSubmit={(e) => void handleMfaSubmit(e)}>
                  <div className="hf-auth-field">
                    <label htmlFor="hf-auth-mfa-otp" className="hf-auth-label">
                      6-Digit Email OTP
                    </label>
                    <input
                      id="hf-auth-mfa-otp"
                      className="hf-auth-input"
                      type="text"
                      inputMode="numeric"
                      autoComplete="one-time-code"
                      pattern="\d{6}"
                      maxLength={6}
                      required
                      placeholder="123456"
                      value={mfaOtpCode}
                      onChange={(e) => setMfaOtpCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                      style={{ letterSpacing: '0.35em', fontSize: '1.2rem', textAlign: 'center' }}
                    />
                  </div>

                  <button
                    type="submit"
                    className={`hf-auth-submit-btn ${/^\d{6}$/.test(mfaOtpCode) ? 'ready' : ''}`}
                    style={{ width: '100%', marginTop: '0.5rem' }}
                    disabled={busy}
                  >
                    <span>{busy ? 'Verifying…' : 'Verify & Sign In'}</span>
                    <span className="hf-btn-arrow" aria-hidden="true">→</span>
                  </button>

                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '0.85rem', gap: '0.5rem', flexWrap: 'wrap' }}>
                    <button
                      type="button"
                      className="hf-auth-switch-btn"
                      disabled={busy || mfaResendCooldown > 0}
                      onClick={() => void handleMfaResendOtp()}
                    >
                      {mfaResendCooldown > 0 ? `Resend code (${mfaResendCooldown}s)` : 'Resend code'}
                    </button>
                    <button
                      type="button"
                      className="hf-auth-switch-btn"
                      onClick={() => {
                        resetMfaState()
                        setError(null)
                        setNotice(null)
                      }}
                    >
                      Back to sign in
                    </button>
                  </div>
                </form>
              ) : awaitingEmailOtp ? (
                <form onSubmit={(e) => void handleVerifyOtp(e)}>
                  <div className="hf-auth-field">
                    <label htmlFor="hf-auth-otp" className="hf-auth-label">
                      6-Digit Verification Code
                    </label>
                    <input
                      id="hf-auth-otp"
                      className="hf-auth-input"
                      type="text"
                      inputMode="numeric"
                      autoComplete="one-time-code"
                      pattern="\d{6}"
                      maxLength={6}
                      required
                      placeholder="123456"
                      value={otpCode}
                      onChange={(e) => setOtpCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                      style={{ letterSpacing: '0.35em', fontSize: '1.2rem', textAlign: 'center' }}
                    />
                  </div>

                  <button
                    type="submit"
                    className={`hf-auth-submit-btn ${/^\d{6}$/.test(otpCode) ? 'ready' : ''}`}
                    style={{ width: '100%', marginTop: '0.5rem' }}
                    disabled={busy}
                  >
                    <span>{busy ? 'Verifying…' : 'Verify Email'}</span>
                    <span className="hf-btn-arrow" aria-hidden="true">→</span>
                  </button>

                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '0.85rem', gap: '0.5rem', flexWrap: 'wrap' }}>
                    <button
                      type="button"
                      className="hf-auth-switch-btn"
                      disabled={busy || resendCooldown > 0}
                      onClick={() => void handleResendOtp()}
                    >
                      {resendCooldown > 0 ? `Resend code in ${resendCooldown}s` : 'Resend verification code'}
                    </button>
                    <button
                      type="button"
                      className="hf-auth-switch-btn"
                      onClick={() => {
                        setAwaitingEmailOtp(false)
                        setOtpCode('')
                        setError(null)
                        setNotice(null)
                      }}
                    >
                      Change email
                    </button>
                  </div>
                </form>
              ) : (
              <form onSubmit={(e) => void handleSubmit(e)}>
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
                      autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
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
              )}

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
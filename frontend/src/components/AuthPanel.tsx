import { useRef, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import '../i18n/index.ts'
import {
  ApiClientError,
  loginCitizen,
  registerCitizen,
} from '../api/intakeClient.ts'
import type { AuthTokenResponse } from '../types/intake.ts'
import { Button, Input, Tabs } from './ui/index.ts'

interface AuthPanelProps {
  onAuthenticated: (session: AuthTokenResponse) => void
  initialMode?: 'login' | 'register'
  externalNotice?: string | null
}

export function AuthPanel({
  onAuthenticated,
  initialMode = 'login',
  externalNotice = null,
}: AuthPanelProps) {
  const { t } = useTranslation(['auth', 'common'])
  const [mode, setMode] = useState<'login' | 'register'>(initialMode)
  const [email, setEmail] = useState('')
  const [fullName, setFullName] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const submitGuardRef = useRef(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  async function handleSubmit(event: FormEvent) {
    event.preventDefault()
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
        const session = await loginCitizen(email.trim(), password)
        setNotice(t('auth:accountCreatedNotice'))
        onAuthenticated(session)
      } else {
        const session = await loginCitizen(email.trim(), password)
        onAuthenticated(session)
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
    <section
      aria-labelledby="auth-heading"
      style={{
        maxWidth: '420px',
        margin: '0 auto',
        padding: '1.5rem 0',
      }}
    >
      <div style={{ marginBottom: '1.5rem' }}>
        <h2 id="auth-heading" style={{ margin: '0 0 0.4rem', fontSize: '1.5rem' }}>
          {mode === 'login' ? t('auth:signInTitle') : t('auth:registerTitle')}
        </h2>
        <p style={{ margin: 0, color: 'var(--color-text-secondary)', fontSize: '0.92rem' }}>
          {t('auth:subtitle')}
        </p>
      </div>

      <div style={{ marginBottom: '1.25rem' }}>
        <Tabs
          ariaLabel="Authentication mode"
          value={mode}
          onChange={(next) => {
            setMode(next)
            setConfirmPassword('')
            setError(null)
            setNotice(null)
          }}
          items={[
            { id: 'login', label: t('auth:signInTab') },
            { id: 'register', label: t('auth:registerTab') },
          ]}
        />
      </div>

      {error && (
        <div
          role="alert"
          style={{
            padding: '0.75rem 0.9rem',
            border: '1px solid var(--color-danger-border)',
            borderRadius: 'var(--radius-input)',
            color: 'var(--color-danger)',
            fontSize: '0.88rem',
            marginBottom: '1rem',
          }}
        >
          {error}
        </div>
      )}
      {(notice || externalNotice) && (
        <div
          role="status"
          style={{
            padding: '0.75rem 0.9rem',
            border: '1px solid var(--color-border-strong)',
            borderRadius: 'var(--radius-input)',
            color: 'var(--color-text-primary)',
            fontSize: '0.88rem',
            marginBottom: '1rem',
          }}
        >
          {notice ?? externalNotice}
        </div>
      )}

      <form className="stack" onSubmit={(e) => void handleSubmit(e)}>
        {mode === 'register' && (
          <Input
            label={t('auth:fullNameLabel')}
            type="text"
            required
            minLength={2}
            maxLength={255}
            value={fullName}
            onChange={(e) => setFullName(e.target.value)}
            placeholder="Asha Kulkarni"
          />
        )}

        <Input
          label={t('auth:emailLabel')}
          type="email"
          required
          autoComplete="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="citizen@example.org"
        />

        <Input
          label={t('auth:passwordLabel')}
          type="password"
          required
          minLength={8}
          maxLength={128}
          autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          placeholder={t('auth:passwordPlaceholder')}
        />

        {mode === 'register' && (
          <Input
            label="Confirm Password"
            type="password"
            required
            minLength={8}
            maxLength={128}
            autoComplete="new-password"
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            placeholder="Re-enter your password"
          />
        )}

        <Button
          type="submit"
          variant="primary"
          fullWidth
          loading={busy}
          loadingText={t('auth:authenticating')}
        >
          {mode === 'login' ? t('auth:signInTab') : t('auth:createAccountBtn')}
        </Button>
      </form>
    </section>
  )
}

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from '../../App.tsx'
import { AuthExperiencePage } from './AuthExperiencePage.tsx'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('Dedicated Authentication UI (/login & /register)', () => {
  afterEach(() => {
    window.history.replaceState(null, '', '/')
    vi.restoreAllMocks()
  })

  it('renders /login with Runaway Login state feedback, password reveal, and real login API call', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/v1/auth/login') {
        return jsonResponse({
          access_token: 'tok-off',
          token_type: 'bearer',
          expires_in: 1800,
          user: {
            user_id: 'u-off-1',
            email: 'officer@nanded.demo.invalid',
            full_name: 'Officer Demo',
            role: 'OFFICER',
            is_active: true,
          },
        })
      }
      return jsonResponse({}, 404)
    })
    vi.stubGlobal('fetch', fetchMock)

    const onAuth = vi.fn()
    render(
      <AuthExperiencePage
        mode="login"
        onSwitchMode={vi.fn()}
        onNavigateHome={vi.fn()}
        onAuthenticated={onAuth}
      />,
    )

    expect(
      screen.getByText(/Enter a valid email and 8\+ character password to lock the Sign In button\./i),
    ).toBeInTheDocument()

    const passInput = screen.getByLabelText(/Password/i) as HTMLInputElement
    expect(passInput.type).toBe('password')
    fireEvent.click(screen.getByRole('button', { name: /Show input value/i }))
    expect(passInput.type).toBe('text')

    fireEvent.change(screen.getByLabelText(/Email Address/i), {
      target: { value: 'officer@nanded.demo.invalid' },
    })
    fireEvent.change(passInput, { target: { value: 'OfficerPass#123' } })

    expect(screen.getByText(/Credentials look ready — click to sign in\./i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))
    await waitFor(() => expect(onAuth).toHaveBeenCalledTimes(1))
  })

  it('supports /register citizen creation, 6-digit email OTP verification, and login', async () => {
    let registerCalls = 0
    let verifyCalls = 0
    let resendCalls = 0
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/v1/auth/register') {
        registerCalls += 1
        return jsonResponse({ email_verified: false }, 201)
      }
      if (url === '/api/v1/auth/verify-email') {
        verifyCalls += 1
        const body = JSON.parse(String(init?.body ?? '{}')) as { email?: string; otp?: string }
        expect(body.email).toBe('asha@example.org')
        expect(body.otp).toBe('654321')
        return jsonResponse({
          status: 'email_verified',
          message: 'Email verified successfully.',
          email_verified: true,
        })
      }
      if (url === '/api/v1/auth/resend-verification-otp') {
        resendCalls += 1
        return jsonResponse({
          status: 'otp_sent',
          message: 'Resent.',
          resend_cooldown_seconds: 60,
          email_verified: false,
        })
      }
      if (url === '/api/v1/auth/login') {
        return jsonResponse({
          access_token: 'tok-cit',
          token_type: 'bearer',
          expires_in: 1800,
          user: {
            user_id: 'u-cit-1',
            email: 'asha@example.org',
            full_name: 'Asha Kulkarni',
            role: 'CITIZEN',
            is_active: true,
            email_verified: true,
          },
        })
      }
      return jsonResponse({}, 404)
    })
    vi.stubGlobal('fetch', fetchMock)

    const onAuth = vi.fn()
    const onSwitch = vi.fn()
    render(
      <AuthExperiencePage
        mode="register"
        onSwitchMode={onSwitch}
        onNavigateHome={vi.fn()}
        onAuthenticated={onAuth}
      />,
    )

    expect(screen.getByText(/Self-registration creates a Citizen account/i)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/Email Address/i), {
      target: { value: 'asha@example.org' },
    })
    fireEvent.change(screen.getByLabelText(/Full Name/i), {
      target: { value: 'Asha Kulkarni' },
    })
    fireEvent.change(screen.getByLabelText(/Password/i), {
      target: { value: 'CitizenPass#123' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Create Account & Sign In/i }))

    await waitFor(() => expect(registerCalls).toBe(1))
    expect(await screen.findByRole('heading', { name: /Verify Your Email/i })).toBeInTheDocument()
    expect(onAuth).not.toHaveBeenCalled()
    expect(resendCalls).toBe(0)

    fireEvent.change(screen.getByLabelText(/6-Digit Verification Code/i), {
      target: { value: '654321' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Verify Email/i }))

    await waitFor(() => expect(verifyCalls).toBe(1))
    await waitFor(() => expect(onAuth).toHaveBeenCalledTimes(1))
  })

  it('routes /login and /register directly in App', () => {
    window.history.replaceState(null, '', '/login')
    const { unmount } = render(<App />)
    expect(screen.getByText(/Access the civic portal or officer operational workspace/i)).toBeInTheDocument()
    unmount()

    window.history.replaceState(null, '', '/register')
    render(<App />)
    expect(screen.getByText(/Register Citizen/i)).toBeInTheDocument()
  })
})

describe('App URL routing & role guards', () => {
  afterEach(() => {
    window.history.replaceState(null, '', '/')
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('redirects unauthenticated direct /citizen, /officer, and /admin refreshes to /login', async () => {
    for (const protectedPath of ['/citizen', '/officer', '/admin']) {
      window.history.replaceState(null, '', protectedPath)
      const { unmount } = render(<App />)
      await waitFor(() => expect(window.location.pathname).toBe('/login'))
      unmount()
    }
  })

  it.each([
    { role: 'CITIZEN', email: 'citizen@nanded.demo.invalid', expectedPath: '/citizen' },
    { role: 'OFFICER', email: 'officer@nanded.demo.invalid', expectedPath: '/officer' },
    { role: 'ADMIN', email: 'admin@nanded.demo.invalid', expectedPath: '/admin' },
  ])('updates URL to $expectedPath on $role login and returns to /login on sign out', async ({ role, email, expectedPath }) => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url === '/api/v1/auth/login') {
          return jsonResponse({
            access_token: `tok-${role.toLowerCase()}`,
            token_type: 'bearer',
            expires_in: 1800,
            user: {
              user_id: `u-${role.toLowerCase()}`,
              email,
              full_name: `${role} Demo`,
              role,
              is_active: true,
            },
          })
        }
        return jsonResponse({ items: [], total: 0 })
      }),
    )

    window.history.replaceState(null, '', '/login')
    const { unmount } = render(<App />)

    fireEvent.change(screen.getByLabelText(/Email Address/i), {
      target: { value: email },
    })
    fireEvent.change(screen.getByLabelText(/Password/i), {
      target: { value: 'StrongPass#123' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))

    await waitFor(() => expect(window.location.pathname).toBe(expectedPath))

    // Simulate browser back while signed in -> guard keeps URL on role dashboard
    window.history.pushState(null, '', '/login')
    window.dispatchEvent(new PopStateEvent('popstate'))
    await waitFor(() => expect(window.location.pathname).toBe(expectedPath))

    // Sign out -> calls /api/v1/auth/logout and navigates URL back to /login
    fireEvent.click(screen.getAllByRole('button', { name: /Sign Out/i })[0])
    await waitFor(() => expect(window.location.pathname).toBe('/login'))
    unmount()
  })

  it.each([
    { role: 'CITIZEN', email: 'citizen@nanded.demo.invalid', expectedPath: '/citizen' },
    { role: 'OFFICER', email: 'officer@nanded.demo.invalid', expectedPath: '/officer' },
    { role: 'ADMIN', email: 'admin@nanded.demo.invalid', expectedPath: '/admin' },
  ])('restores persistent cookie session on $expectedPath refresh and logs out cleanly', async ({ role, email, expectedPath }) => {
    let logoutCalled = 0
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url === '/api/v1/auth/me') {
          expect(init?.credentials).toBe('include')
          return jsonResponse({
            user_id: `u-${role.toLowerCase()}`,
            email,
            full_name: `${role} Demo`,
            role,
            is_active: true,
          })
        }
        if (url === '/api/v1/auth/logout') {
          expect(init?.credentials).toBe('include')
          logoutCalled += 1
          return jsonResponse({ status: 'logged_out' })
        }
        return jsonResponse({ items: [], total: 0 })
      }),
    )

    window.history.replaceState(null, '', expectedPath)
    const { unmount } = render(<App />)

    await waitFor(() => expect(window.location.pathname).toBe(expectedPath))
    await waitFor(() =>
      expect(screen.getAllByRole('button', { name: /Sign Out/i }).length).toBeGreaterThan(0),
    )

    fireEvent.click(screen.getAllByRole('button', { name: /Sign Out/i })[0])
    await waitFor(() => expect(logoutCalled).toBe(1))
    await waitFor(() => expect(window.location.pathname).toBe('/login'))
    unmount()
  })
})

describe('Role Selection Page & Official Login (/select-role & /official-login)', () => {
  afterEach(() => {
    window.history.replaceState(null, '', '/')
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('navigates from /select-role to /login, /register, and /official-login', async () => {
    window.history.replaceState(null, '', '/select-role')
    const { unmount } = render(<App />)

    expect(screen.getByRole('heading', { name: /Choose Your Portal/i })).toBeInTheDocument()
    expect(
      screen.getByText(/Register grievances, track complaints, and receive live updates/i),
    ).toBeInTheDocument()
    expect(
      screen.getByText(/Authorized government personnel can review, process, and resolve grievances/i),
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Continue as Citizen/i }))
    await waitFor(() => expect(window.location.pathname).toBe('/login'), { timeout: 3000 })
    unmount()

    window.history.replaceState(null, '', '/select-role')
    const { unmount: unmount2 } = render(<App />)
    fireEvent.click(screen.getByRole('button', { name: /New citizen\? Create an account/i }))
    await waitFor(() => expect(window.location.pathname).toBe('/register'), { timeout: 3000 })
    unmount2()

    window.history.replaceState(null, '', '/select-role')
    const { unmount: unmount3 } = render(<App />)
    fireEvent.click(screen.getByRole('button', { name: /Official Login/i }))
    await waitFor(() => expect(window.location.pathname).toBe('/official-login'), { timeout: 3000 })
    expect(screen.getByRole('heading', { name: /Official Portal Sign In/i })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Create an account/i })).not.toBeInTheDocument()
    unmount3()
  }, 15000)

  it('denies CITIZEN on /official-login and routes OFFICER/ADMIN to their dashboards', async () => {
    let logoutCalled = 0
    let activeRole = 'CITIZEN'
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url === '/api/v1/auth/login') {
          return jsonResponse({
            access_token: `tok-${activeRole.toLowerCase()}`,
            token_type: 'bearer',
            expires_in: 1800,
            user: {
              user_id: `u-${activeRole.toLowerCase()}`,
              email: `${activeRole.toLowerCase()}@nanded.demo.invalid`,
              full_name: `${activeRole} Demo`,
              role: activeRole,
              is_active: true,
            },
          })
        }
        if (url === '/api/v1/auth/logout') {
          logoutCalled += 1
          return jsonResponse({ status: 'logged_out' })
        }
        if (url === '/api/v1/auth/me') {
          return jsonResponse({ detail: 'Not authenticated' }, 401)
        }
        return jsonResponse({ items: [], total: 0 })
      }),
    )

    // 1. CITIZEN denied on /official-login
    window.history.replaceState(null, '', '/official-login')
    const { unmount } = render(<App />)
    fireEvent.change(screen.getByLabelText(/Email Address/i), {
      target: { value: 'citizen@nanded.demo.invalid' },
    })
    fireEvent.change(screen.getByLabelText(/Password/i), {
      target: { value: 'StrongPass#123' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))

    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent(
        /Access denied: Citizen accounts cannot sign in through the Official Portal/i,
      ),
    )
    expect(logoutCalled).toBe(1)
    expect(window.location.pathname).toBe('/official-login')
    unmount()

    // 2. OFFICER allowed on /official-login -> /officer
    activeRole = 'OFFICER'
    window.history.replaceState(null, '', '/official-login')
    const { unmount: unmountOff } = render(<App />)
    fireEvent.change(screen.getByLabelText(/Email Address/i), {
      target: { value: 'officer@nanded.demo.invalid' },
    })
    fireEvent.change(screen.getByLabelText(/Password/i), {
      target: { value: 'StrongPass#123' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))
    await waitFor(() => expect(window.location.pathname).toBe('/officer'))
    unmountOff()

    // 3. ADMIN allowed on /official-login -> /admin
    activeRole = 'ADMIN'
    window.history.replaceState(null, '', '/official-login')
    const { unmount: unmountAdm } = render(<App />)
    fireEvent.change(screen.getByLabelText(/Email Address/i), {
      target: { value: 'admin@nanded.demo.invalid' },
    })
    fireEvent.change(screen.getByLabelText(/Password/i), {
      target: { value: 'StrongPass#123' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))
    await waitFor(() => expect(window.location.pathname).toBe('/admin'))
    unmountAdm()
  })
})

describe('Two-Step Auth Phase 3 — Mandatory Officer/Admin TOTP UI', () => {
  afterEach(() => {
    window.history.replaceState(null, '', '/')
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('requires Officer Email OTP on login before issuing session', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url === '/api/v1/auth/login') {
          return jsonResponse({
            mfa_required: true,
            mfa_method: 'email_otp',
            mfa_enrollment_required: false,
            mfa_challenge_token: 'ch-email-token-123456',
            challenge_expires_in: 300,
            resend_cooldown_seconds: 60,
            masked_email: 'of***@test',
            role: 'OFFICER',
          })
        }
        if (url === '/api/v1/auth/mfa/verify') {
          const body = JSON.parse(String(init?.body ?? '{}')) as { otp_code?: string }
          expect(body.otp_code).toBe('654321')
          return jsonResponse({
            access_token: 'tok-off-mfa',
            token_type: 'bearer',
            expires_in: 1800,
            used_backup_code: false,
            user: {
              user_id: 'u-off-1',
              email: 'off@test',
              full_name: 'Officer One',
              role: 'OFFICER',
              is_active: true,
              mfa_enabled: true,
            },
          })
        }
        return jsonResponse({}, 404)
      }),
    )

    const onAuth = vi.fn()
    render(
      <AuthExperiencePage
        mode="official"
        onSwitchMode={vi.fn()}
        onNavigateHome={vi.fn()}
        onAuthenticated={onAuth}
      />,
    )

    fireEvent.change(screen.getByLabelText(/Email Address/i), { target: { value: 'off@test' } })
    fireEvent.change(screen.getByLabelText(/Password/i), { target: { value: 'OfficerPass!123' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))

    expect(await screen.findByRole('heading', { name: /Verify Login Code/i })).toBeInTheDocument()
    expect(screen.getAllByText(/of\*\*\*@test/i).length).toBeGreaterThan(0)
    expect(onAuth).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText(/6-Digit Email OTP/i), { target: { value: '654321' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify & Sign In/i }))

    await waitFor(() => expect(onAuth).toHaveBeenCalledTimes(1))
  })

  it('supports resending Admin login Email OTP after cooldown', async () => {
    let resent = false
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString()
        if (url === '/api/v1/auth/login') {
          return jsonResponse({
            mfa_required: true,
            mfa_method: 'email_otp',
            mfa_enrollment_required: false,
            mfa_challenge_token: 'ch-adm-token-123456',
            challenge_expires_in: 300,
            resend_cooldown_seconds: 0,
            masked_email: 'ad***@test',
            role: 'ADMIN',
          })
        }
        if (url === '/api/v1/auth/mfa/resend') {
          resent = true
          return jsonResponse({
            status: 'otp_sent',
            message: 'A new 6-digit login code has been sent to ad***@test.',
            resend_cooldown_seconds: 60,
            email_verified: false,
          })
        }
        if (url === '/api/v1/auth/mfa/verify') {
          const body = JSON.parse(String(init?.body ?? '{}')) as { otp_code?: string }
          expect(body.otp_code).toBe('112233')
          return jsonResponse({
            access_token: 'tok-adm-mfa',
            token_type: 'bearer',
            expires_in: 1800,
            used_backup_code: false,
            user: {
              user_id: 'u-adm-1',
              email: 'adm@test',
              full_name: 'Admin One',
              role: 'ADMIN',
              is_active: true,
              mfa_enabled: true,
            },
          })
        }
        return jsonResponse({}, 404)
      }),
    )

    const onAuth = vi.fn()
    render(
      <AuthExperiencePage
        mode="official"
        onSwitchMode={vi.fn()}
        onNavigateHome={vi.fn()}
        onAuthenticated={onAuth}
      />,
    )

    fireEvent.change(screen.getByLabelText(/Email Address/i), { target: { value: 'adm@test' } })
    fireEvent.change(screen.getByLabelText(/Password/i), { target: { value: 'AdminStrong!123' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))

    expect(await screen.findByRole('heading', { name: /Verify Login Code/i })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /^Resend code$/i }))
    await waitFor(() => expect(resent).toBe(true))

    fireEvent.change(screen.getByLabelText(/6-Digit Email OTP/i), { target: { value: '112233' } })
    fireEvent.click(screen.getByRole('button', { name: /Verify & Sign In/i }))

    await waitFor(() => expect(onAuth).toHaveBeenCalledTimes(1))
  })
})

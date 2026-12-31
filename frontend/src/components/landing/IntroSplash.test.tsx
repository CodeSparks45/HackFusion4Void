import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from '../../App.tsx'
import { IntroSplash } from './IntroSplash.tsx'

describe('IntroSplash component & App root integration', () => {
  beforeEach(() => {
    window.sessionStorage.clear()
    window.history.replaceState(null, '', '/')
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
    window.sessionStorage.clear()
    window.history.replaceState(null, '', '/')
  })

  it('renders required branding, SVG logo, Skip button, and never renders the forbidden demo card', () => {
    const onDone = vi.fn()
    const { container } = render(<IntroSplash onDone={onDone} />)

    expect(screen.getByText('माझी')).toBeInTheDocument()
    expect(screen.getByText('तक्रार')).toBeInTheDocument()
    expect(screen.getByText('Mazi Takrar')).toBeInTheDocument()
    expect(screen.getByText(/HackFusion 4\.0/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Skip intro/i })).toHaveTextContent('वगळा · Skip')

    const path = container.querySelector(
      'path[d="M2 18L10 2l6 10 6-10 8 16h-6l-2-5-6 5-6-5-2 5H2z"]',
    )
    expect(path).not.toBeNull()
    expect(container.querySelector('#home')).toBeNull()
    expect(container.querySelector('.home-card')).toBeNull()
    expect(screen.queryByText(/Smart civic grievance platform/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/तक्रार करा\. आम्ही सोडवतो\./i)).not.toBeInTheDocument()
    expect(screen.queryByText(/सुरू करा/i)).not.toBeInTheDocument()
  })

  it('triggers wipe at 3900ms, calls onDone at 4500ms, and supports immediate Skip without duplicates', async () => {
    vi.useFakeTimers()
    const onDone = vi.fn()
    const { container } = render(<IntroSplash onDone={onDone} />)

    // Flush fonts.ready promise microtask
    await act(async () => {
      await Promise.resolve()
    })

    await act(async () => {
      vi.advanceTimersByTime(3900)
    })
    expect(container.querySelector('.intro-wipe.is-go')).not.toBeNull()
    expect(onDone).not.toHaveBeenCalled()

    await act(async () => {
      vi.advanceTimersByTime(600)
    })
    expect(onDone).toHaveBeenCalledTimes(1)

    // Subsequent Skip test verifies immediate completion and no duplicate calls
    const onSkipDone = vi.fn()
    render(<IntroSplash onDone={onSkipDone} />)
    await act(async () => {
      await Promise.resolve()
    })
    fireEvent.click(screen.getAllByRole('button', { name: /Skip intro/i })[1])
    expect(onSkipDone).toHaveBeenCalledTimes(1)

    await act(async () => {
      vi.advanceTimersByTime(5000)
    })
    expect(onSkipDone).toHaveBeenCalledTimes(1)
  })

  it('cleans up timers, rAF, and resize listeners on unmount without calling onDone', async () => {
    vi.useFakeTimers()
    const removeSpy = vi.spyOn(window, 'removeEventListener')
    const onDone = vi.fn()
    const { unmount } = render(<IntroSplash onDone={onDone} />)
    await act(async () => {
      await Promise.resolve()
    })
    unmount()

    expect(removeSpy).toHaveBeenCalledWith('resize', expect.any(Function))
    await act(async () => {
      vi.advanceTimersByTime(5000)
    })
    expect(onDone).not.toHaveBeenCalled()
  })

  it('shows IntroSplash on "/" once per tab session, reveals real LandingPage on Skip, and hides on other routes', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ detail: 'Unauthorized' }), { status: 401 })),
    )

    // First visit on "/"
    const { unmount } = render(<App />)
    expect(screen.getByRole('button', { name: /Skip intro/i })).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { name: /Your voice\. Our responsibility\./i }),
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Skip intro/i }))
    expect(screen.queryByRole('button', { name: /Skip intro/i })).not.toBeInTheDocument()
    expect(window.sessionStorage.getItem('mazi_takrar_intro_seen')).toBe('1')
    expect(
      screen.getByRole('heading', { name: /Your voice\. Our responsibility\./i }),
    ).toBeInTheDocument()
    expect(screen.queryByText(/Smart civic grievance platform/i)).not.toBeInTheDocument()
    unmount()

    // Refresh in same tab must not replay splash
    const { unmount: unmountRefresh } = render(<App />)
    expect(screen.queryByRole('button', { name: /Skip intro/i })).not.toBeInTheDocument()
    expect(
      screen.getByRole('heading', { name: /Your voice\. Our responsibility\./i }),
    ).toBeInTheDocument()
    unmountRefresh()

    // Direct routes like /login, /select-role, /register never render IntroSplash even in a fresh tab
    window.sessionStorage.clear()
    for (const path of ['/login', '/select-role', '/register', '/citizen', '/officer', '/admin']) {
      window.history.replaceState(null, '', path)
      const { unmount: u } = render(<App />)
      expect(screen.queryByRole('button', { name: /Skip intro/i })).not.toBeInTheDocument()
      u()
    }
  })
})

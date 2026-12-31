import { type MouseEvent, useCallback, useEffect, useRef, useState } from 'react'
import './IntroSplash.css'

export interface IntroSplashProps {
  onDone: () => void
}

interface Particle {
  x: number
  y: number
  tx: number
  ty: number
  delay: number
  r: number
}

const PARTICLE_COUNT = 140
const LOGO_VIEWBOX_WIDTH = 36
const LOGO_VIEWBOX_HEIGHT = 20
const LOGO_PATH = 'M2 18L10 2l6 10 6-10 8 16h-6l-2-5-6 5-6-5-2 5H2z'

export function IntroSplash({ onDone }: IntroSplashProps) {
  const [logoFormed, setLogoFormed] = useState(false)
  const [word1In, setWord1In] = useState(false)
  const [word2In, setWord2In] = useState(false)
  const [enIn, setEnIn] = useState(false)
  const [barIn, setBarIn] = useState(false)
  const [barRun, setBarRun] = useState(false)
  const [fromIn, setFromIn] = useState(false)
  const [wipeGo, setWipeGo] = useState(false)

  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const logoRef = useRef<SVGSVGElement | null>(null)
  const outlineRef = useRef<SVGPathElement | null>(null)

  const timersRef = useRef<number[]>([])
  const rafRef = useRef<number | null>(null)
  const finishedRef = useRef(false)
  const mountedRef = useRef(false)
  const onDoneRef = useRef(onDone)

  useEffect(() => {
    onDoneRef.current = onDone
  }, [onDone])

  const cleanupResources = useCallback(() => {
    for (const timerId of timersRef.current) {
      window.clearTimeout(timerId)
    }
    timersRef.current = []
    if (rafRef.current !== null) {
      window.cancelAnimationFrame(rafRef.current)
      rafRef.current = null
    }
    const canvas = canvasRef.current
    const ctx = canvas?.getContext('2d') ?? null
    if (ctx && canvas) {
      ctx.clearRect(0, 0, canvas.width, canvas.height)
    }
  }, [])

  const finish = useCallback(() => {
    if (finishedRef.current || !mountedRef.current) return
    finishedRef.current = true
    cleanupResources()
    onDoneRef.current()
  }, [cleanupResources])

  useEffect(() => {
    if (typeof window === 'undefined') return
    mountedRef.current = true
    finishedRef.current = false
    let active = true

    const reducedMotion =
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches

    const canvas = canvasRef.current
    const ctx = canvas?.getContext('2d') ?? null
    let width = 0
    let height = 0
    let dpr = 1
    let particles: Particle[] = []

    const schedule = (ms: number, fn: () => void) => {
      const id = window.setTimeout(() => {
        if (!active || finishedRef.current || !mountedRef.current) return
        fn()
      }, ms)
      timersRef.current.push(id)
    }

    const layoutParticles = () => {
      if (!canvas || !ctx) return
      const logo = logoRef.current
      const outline = outlineRef.current
      dpr = Math.min(window.devicePixelRatio || 1, 2)
      width = canvas.width = Math.max(1, window.innerWidth) * dpr
      height = canvas.height = Math.max(1, window.innerHeight) * dpr

      if (!logo || !outline || typeof outline.getTotalLength !== 'function') {
        particles = []
        return
      }

      let len = 0
      try {
        len = outline.getTotalLength()
      } catch {
        len = 0
      }
      const rect = logo.getBoundingClientRect()
      if (!len || rect.width <= 0 || rect.height <= 0) {
        particles = []
        return
      }

      const nextParticles: Particle[] = []
      for (let i = 0; i < PARTICLE_COUNT; i++) {
        const pt = outline.getPointAtLength((i / PARTICLE_COUNT) * len)
        const tx = (rect.left + (pt.x / LOGO_VIEWBOX_WIDTH) * rect.width) * dpr
        const ty = (rect.top + (pt.y / LOGO_VIEWBOX_HEIGHT) * rect.height) * dpr
        nextParticles.push({
          x: Math.random() * width,
          y: Math.random() * height,
          tx,
          ty,
          delay: Math.random() * 500,
          r: (1.4 + Math.random() * 1.6) * dpr,
        })
      }
      particles = nextParticles
    }

    const onResize = () => {
      if (!active || finishedRef.current || reducedMotion) return
      layoutParticles()
    }
    window.addEventListener('resize', onResize)

    const startAnimation = () => {
      if (!active || finishedRef.current || !mountedRef.current) return

      if (reducedMotion) {
        schedule(900, finish)
        return
      }

      layoutParticles()
      const t0 = performance.now()

      const drawFrame = (now: number) => {
        if (!active || finishedRef.current || !mountedRef.current) {
          rafRef.current = null
          return
        }
        const t = now - t0
        if (ctx) {
          ctx.clearRect(0, 0, width, height)
          ctx.fillStyle = '#111610'
          for (const p of particles) {
            const k = Math.min(Math.max((t - 200 - p.delay) / 1100, 0), 1)
            const eased = 1 - Math.pow(1 - k, 3)
            const wobble = Math.sin((t + p.delay) / 180) * (1 - eased) * 6 * dpr
            const x = p.x + (p.tx - p.x) * eased + wobble
            const y = p.y + (p.ty - p.y) * eased
            ctx.globalAlpha = 0.25 + 0.75 * eased
            ctx.beginPath()
            ctx.arc(x, y, p.r * (1 - 0.4 * eased) + 0.6 * dpr, 0, Math.PI * 2)
            ctx.fill()
          }
          ctx.globalAlpha = 1
        }
        if (t < 4600) {
          rafRef.current = window.requestAnimationFrame(drawFrame)
        } else {
          if (ctx) ctx.clearRect(0, 0, width, height)
          rafRef.current = null
        }
      }

      if (ctx) {
        rafRef.current = window.requestAnimationFrame(drawFrame)
      }

      schedule(1500, () => setLogoFormed(true))
      schedule(1900, () => setWord1In(true))
      schedule(2080, () => setWord2In(true))
      schedule(2450, () => setEnIn(true))
      schedule(2550, () => {
        setBarIn(true)
        setBarRun(true)
      })
      schedule(2700, () => setFromIn(true))
      schedule(3900, () => setWipeGo(true))
      schedule(4500, finish)
    }

    const fontsReady =
      typeof document !== 'undefined' && document.fonts && document.fonts.ready
        ? document.fonts.ready
        : Promise.resolve()

    void fontsReady.then(startAnimation, startAnimation)

    return () => {
      active = false
      mountedRef.current = false
      window.removeEventListener('resize', onResize)
      cleanupResources()
    }
  }, [cleanupResources, finish])

  function handleSkipClick(event: MouseEvent<HTMLButtonElement>) {
    event.stopPropagation()
    finish()
  }

  return (
    <div
      className="intro-stage"
      role="dialog"
      aria-modal="true"
      aria-label="माझी तक्रार, HackFusion 4.0"
      onClick={finish}
    >
      <div className={`intro-wipe ${wipeGo ? 'is-go' : ''}`} aria-hidden="true" />
      <canvas ref={canvasRef} className="intro-fx" aria-hidden="true" />

      <div className="intro-center">
        <svg
          ref={logoRef}
          className={`intro-logo ${logoFormed ? 'is-formed' : ''}`}
          viewBox={`0 0 ${LOGO_VIEWBOX_WIDTH} ${LOGO_VIEWBOX_HEIGHT}`}
          aria-hidden="true"
        >
          <path ref={outlineRef} className="intro-outline" d={LOGO_PATH} />
          <path className="intro-solid" d={LOGO_PATH} />
        </svg>

        <div className="intro-mr">
          <span className={`intro-word ${word1In ? 'is-in' : ''}`}>माझी</span>
          <span className={`intro-word ${word2In ? 'is-in' : ''}`}>तक्रार</span>
        </div>

        <div className={`intro-en ${enIn ? 'is-in' : ''}`}>Mazi Takrar</div>

        <div className={`intro-bar ${barIn ? 'is-in' : ''} ${barRun ? 'is-run' : ''}`}>
          <i className="intro-bar-fill" />
        </div>

        <div className={`intro-from ${fromIn ? 'is-in' : ''}`}>
          from <strong className="intro-from-brand">HackFusion 4.0</strong>
        </div>
      </div>

      <button
        type="button"
        className="intro-skip"
        onClick={handleSkipClick}
        aria-label="Skip intro"
      >
        वगळा · Skip
      </button>
    </div>
  )
}

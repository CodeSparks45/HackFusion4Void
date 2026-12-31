import { useEffect, useMemo, useRef, useState } from 'react'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import {
  analyzeIntakeImages,
  autoTriageComplaint,
  confirmIntakeDraft,
  createTextIntakeDraft,
  fetchCategories,
  fetchIntakeDraft,
  patchIntakeDraft,
  reverseGeocodeCoordinates,
  uploadCitizenEvidence,
  uploadVoiceIntake,
} from '../../api/intakeClient.ts'
import {
  classifySubmissionError,
  clearLocalDraft,
  isLikelyNetworkError,
  listPendingSubmissions,
  loadLocalDraft,
  putPendingSubmission,
  removePendingSubmission,
  saveLocalDraft,
  type PendingSubmissionItem,
} from '../../lib/offlineOutbox.ts'
import type { CitizenUiLang } from '../../i18n/citizenStrings.ts'
import type {
  AutoTriageResponse,
  CategoryOption,
  IntakeDraft,
  IntakeImageAnalysisItem,
  IntakeImageAnalysisResponse,
  SubmittedGrievanceReceipt,
} from '../../types/intake.ts'
import type { CitizenGrievanceSummary } from '../../types/operations.ts'

/** A photo is blocked from submission when the detector is this sure it is AI-generated. */
const AI_IMAGE_BLOCK_THRESHOLD = 0.85

function isBlockingAiImage(item: IntakeImageAnalysisItem): boolean {
  return item.classification === 'LIKELY_AI_GENERATED' && (item.ai_confidence ?? 0) >= AI_IMAGE_BLOCK_THRESHOLD
}

/** Show a warning from this confidence up. Missing camera data alone tops out at 0.62, so it never warns. */
const AI_IMAGE_WARN_THRESHOLD = 0.65

function looksAiGenerated(item: IntakeImageAnalysisItem): boolean {
  return (
    item.classification === 'LIKELY_AI_GENERATED' ||
    item.authenticity_status === 'SUSPECTED_AI_GENERATED' ||
    (item.ai_confidence ?? 0) >= AI_IMAGE_WARN_THRESHOLD
  )
}

function manualTriageMessage(reason: string | null | undefined): string {
  switch (reason) {
    case 'complaint_too_short':
      return 'Add a few more words about the problem so we can fill the form for you.'
    case 'no_categories_configured':
      return 'No categories are set up yet. Please choose one manually.'
    case 'request_failed':
      return 'We could not reach the auto-fill service. Please check your connection or choose a category and title yourself.'
    case 'ai_provider_unavailable':
      return 'Auto-fill is busy right now and your words did not match a known issue. Please choose a category and title yourself.'
    default:
      return 'We could not tell which issue this is from your words. Please choose a category and write a short title.'
  }
}

const ALLOWED_EVIDENCE_TYPES = new Set(['image/jpeg', 'image/png', 'image/webp'])
const MAX_EVIDENCE_BYTES = 5 * 1024 * 1024
const MAX_EVIDENCE_FILES = 5

const TEXT = {
  en: {
    hi: 'What needs fixing',
    ph: 'Describe the problem, or tap the mic and speak',
    next: 'Continue',
    send: 'Confirm & Submit',
    where: 'Where is it?',
    more: 'A few details',
    check: 'Check and submit',
  },
  hi: {
    hi: 'क्या ठीक करना है',
    ph: 'समस्या लिखें, या माइक दबाकर बोलें',
    next: 'आगे बढ़ें',
    send: 'पुष्टि करें और भेजें',
    where: 'समस्या कहाँ है?',
    more: 'कुछ और जानकारी',
    check: 'जाँचें और भेजें',
  },
  mr: {
    hi: 'काय दुरुस्त करायचे आहे',
    ph: 'समस्या लिहा, किंवा माइक दाबून बोला',
    next: 'पुढे जा',
    send: 'पुष्टी करा आणि पाठवा',
    where: 'समस्या कुठे आहे?',
    more: 'थोडी अधिक माहिती',
    check: 'तपासा आणि पाठवा',
  },
}

const QUESTIONS: Record<string, { label: string; options: string[] }> = {
  started: {
    label: 'When did it start?',
    options: ['Today', 'This week', 'This month', 'Longer ago'],
  },
  happening: {
    label: 'Is it still happening right now?',
    options: ['Yes, active now', 'Intermittent', 'Resolved / no longer active'],
  },
  frequency: {
    label: 'How often does it happen?',
    options: ['Continuously', 'Daily', 'Weekly', 'Occasionally', 'First time'],
  },
  severity: {
    label: 'How severe is the impact?',
    options: [
      'Low (inconvenience)',
      'Medium (disrupts routine)',
      'High (major disruption)',
      'Critical (safety hazard)',
    ],
  },
  scope: {
    label: 'Who is affected?',
    options: ['Only my home', 'My lane / building', 'Entire street / society', 'Whole area / ward'],
  },
  blocked: {
    label: 'Is public access, road, or service blocked?',
    options: ['Yes, completely', 'Partially', 'No'],
  },
  risk: {
    label: 'Is there any immediate safety risk?',
    options: ['Yes', 'No', 'Not sure'],
  },
  vulnerable: {
    label: 'Are children, elderly, or hospitals/schools nearby affected?',
    options: ['Yes', 'No'],
  },
  reportedBefore: {
    label: 'Has this been reported before?',
    options: ['No, first report', 'Yes, offline / helpline', 'Yes, online portal'],
  },
  bestTime: {
    label: 'Best time for an officer to inspect?',
    options: ['Morning (8–12)', 'Afternoon (12–4)', 'Evening (4–8)', 'Anytime'],
  },
}

const EMPTY = {
  text: '',
  title: '',
  category: '',
  customCategory: '',
  customFlag: '',
  taluka: '',
  locality: '',
  landmark: '',
  pin: '',
  notes: '',
  quickTags: [] as string[],
  answers: {} as Record<string, string>,
  addr: {
    place: '',
    street: '',
    block: '',
    city: '',
    district: '',
    state: '',
    pin: '',
    country: '',
  },
}
const DEFAULT_CATEGORIES: CategoryOption[] = [
  {
    category_id: 'road',
    category: 'Road',
    subcategory: 'Potholes, broken road & footpath',
    responsible_department: 'Public Works Department (PWD)',
    responsible_department_id: 'pwd',
    sla_days: 7,
    default_priority: 'medium',
    requires_human_review: false,
  },
  {
    category_id: 'water',
    category: 'Water',
    subcategory: 'Leakage, no supply & low pressure',
    responsible_department: 'Water Supply Department',
    responsible_department_id: 'water_supply',
    sla_days: 3,
    default_priority: 'high',
    requires_human_review: false,
  },
  {
    category_id: 'electricity',
    category: 'Electricity',
    subcategory: 'Power cut, wire & transformer',
    responsible_department: 'Electricity Department',
    responsible_department_id: 'electricity',
    sla_days: 2,
    default_priority: 'high',
    requires_human_review: true,
  },
  {
    category_id: 'streetlight',
    category: 'Streetlight',
    subcategory: 'Non-working or flickering lights',
    responsible_department: 'Electrical & Streetlight Wing',
    responsible_department_id: 'streetlight',
    sla_days: 4,
    default_priority: 'medium',
    requires_human_review: false,
  },
  {
    category_id: 'garbage',
    category: 'Garbage',
    subcategory: 'Uncollected waste & overflowing bins',
    responsible_department: 'Solid Waste Management',
    responsible_department_id: 'solid_waste',
    sla_days: 2,
    default_priority: 'medium',
    requires_human_review: false,
  },
  {
    category_id: 'drainage',
    category: 'Drainage',
    subcategory: 'Blocked drain & waterlogging',
    responsible_department: 'Drainage & Sewerage Department',
    responsible_department_id: 'drainage',
    sla_days: 3,
    default_priority: 'high',
    requires_human_review: false,
  },
]

const ADDRESS_FIELDS: {
  key: keyof typeof EMPTY.addr
  label: string
  placeholder: string
  required?: boolean
}[] = [
  { key: 'place', label: 'Exact place / building name', placeholder: 'e.g. Nanded City Main Gate / Building C2' },
  { key: 'street', label: 'Street or road', placeholder: 'e.g. Sinhagad Road / Main Internal Road', required: true },
  { key: 'block', label: 'Block / sector / phase', placeholder: 'e.g. Phase 2, Sector B, Ward 14' },
  { key: 'city', label: 'Village or city', placeholder: 'e.g. Nanded / Pune', required: true },
  { key: 'district', label: 'District', placeholder: 'e.g. Nanded / Pune', required: true },
  { key: 'state', label: 'State', placeholder: 'e.g. Maharashtra', required: true },
  { key: 'pin', label: 'PIN code', placeholder: 'e.g. 431606' },
  { key: 'country', label: 'Country', placeholder: 'e.g. India' },
]

const words = (s: string) =>
  new Set(s.toLowerCase().split(/[^\p{L}\p{M}\p{N}]+/u).filter((w) => w.length > 3))

function makeIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `cz-${crypto.randomUUID()}`
  }
  return `cz-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

type Step = 1 | 2 | 3

interface Props {
  preset: string
  token: string
  userEmail: string
  userName: string
  lang: CitizenUiLang
  grievances: CitizenGrievanceSummary[]
  onOpen: (id: string) => void
  onSubmitted: (receipt: SubmittedGrievanceReceipt) => void
}

export function CitizenAssistant({
  token,
  userEmail,
  userName,
  lang,
  grievances,
  onOpen,
  onSubmitted,
  preset,
}: Props) {
  const t = TEXT[lang]
  const key = `intake-draft:${userEmail}`

  const [form, setForm] = useState<typeof EMPTY>(() => {
    try {
      const savedData = JSON.parse(localStorage.getItem(key) ?? '{}')
      return {
        ...EMPTY,
        ...savedData,
        addr: { ...EMPTY.addr, ...(savedData.addr ?? {}) },
        answers: { ...(savedData.answers ?? {}) },
        quickTags: Array.isArray(savedData.quickTags) ? savedData.quickTags : [],
      }
    } catch {
      return EMPTY
    }
  })

  const [step, setStep] = useState<Step>(1)
  const [saved, setSaved] = useState('')
  const [draft, setDraft] = useState<IntakeDraft | null>(null)
  const [cats, setCats] = useState<CategoryOption[]>([])
  const [suggested, setSuggested] = useState('')
  const [triageBusy, setTriageBusy] = useState(false)
  const [autoTriage, setAutoTriage] = useState<AutoTriageResponse | null>(null)
  const [editing, setEditing] = useState<'title' | 'description' | null>(null)
  const [descriptionEdit, setDescriptionEdit] = useState<string | null>(null)
  const [editAddress, setEditAddress] = useState(false)
  const [manualOverride, setManualOverride] = useState(false)
  const triageRunRef = useRef(0)
  const lastTriagedTextRef = useRef('')
  const [busy, setBusy] = useState(false)
  const [recording, setRecording] = useState(false)
  const [agreed, setAgreed] = useState(false)
  const [msg, setMsg] = useState('')
  const [paused, setPaused] = useState(false)
  const [seconds, setSeconds] = useState(0)
  const [locating, setLocating] = useState(false)
  const [sitePresence, setSitePresence] = useState<'unknown' | 'at_site' | 'manual'>('unknown')
  const [locationSource, setLocationSource] = useState<'GPS_AUTO' | 'MANUAL' | null>(null)
  const [gpsLat, setGpsLat] = useState<number | null>(null)
  const [gpsLon, setGpsLon] = useState<number | null>(null)
  const [gpsAccuracyM, setGpsAccuracyM] = useState<number | null>(null)
  const [gpsError, setGpsError] = useState('')
  const [found, setFound] = useState('')
  const [locationAttribution, setLocationAttribution] = useState('')
  const [stage, setStage] = useState('')
  const [errors, setErrors] = useState<Record<string, string>>({})
  const [locationAccepted, setLocationAccepted] = useState(false)
  const [evidenceFiles, setEvidenceFiles] = useState<File[]>([])
  const [uploadStatus, setUploadStatus] = useState<'idle' | 'uploading' | 'uploaded' | 'error'>('idle')
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [pendingSubmittedGrievance, setPendingSubmittedGrievance] =
    useState<SubmittedGrievanceReceipt | null>(null)
  const [imageAnalysis, setImageAnalysis] = useState<IntakeImageAnalysisResponse | null>(null)
  const [analyzingImages, setAnalyzingImages] = useState(false)
  const [imageError, setImageError] = useState<string | null>(null)
  const [additionalIssues, setAdditionalIssues] = useState<
    Array<{
      id: string
      title: string
      category_id: string
      priority: string
      confidence: number
      needs_review: boolean
      editing?: boolean
    }>
  >([])
  const [isOnline, setIsOnline] = useState<boolean>(
    () => (typeof navigator !== 'undefined' ? navigator.onLine !== false : true),
  )
  const [pendingOutbox, setPendingOutbox] = useState<PendingSubmissionItem[]>([])
  const [retryingKey, setRetryingKey] = useState<string | null>(null)
  const [idempotencyKey, setIdempotencyKey] = useState<string>(() => makeIdempotencyKey())
  const [savedDraftId, setSavedDraftId] = useState<string | null>(null)

  const recorder = useRef<MediaRecorder | null>(null)
  const cancelled = useRef(false)
  const mapEl = useRef<HTMLDivElement>(null)
  const map = useRef<L.Map | null>(null)
  const draftJob = useRef<Promise<IntakeDraft> | null>(null)
  const draftTextRef = useRef('')
  const lookup = useRef(0)
  const placeRef = useRef<(lat: number, lon: number) => Promise<void>>(async () => {})
  const flying = useRef(false)
  const topRef = useRef<HTMLDivElement>(null)
  const detailsRef = useRef<HTMLDetailsElement>(null)
  const fieldRefs = useRef<Record<string, HTMLElement | null>>({})
  const retryingRef = useRef(false)
  const submitInFlightRef = useRef(false)

  const evidencePreviews = useMemo(
    () =>
      evidenceFiles.map((file) => ({
        file,
        url: typeof URL.createObjectURL === 'function' ? URL.createObjectURL(file) : '',
      })),
    [evidenceFiles],
  )

  useEffect(() => {
    return () => {
      if (typeof URL.revokeObjectURL === 'function') {
        evidencePreviews.forEach((e) => {
          if (e.url) URL.revokeObjectURL(e.url)
        })
      }
    }
  }, [evidencePreviews])

  const set = (patch: Partial<typeof EMPTY>) => setForm((f) => ({ ...f, ...patch }))
  const setAddr = (field: keyof typeof EMPTY.addr, value: string) => {
    clearError(field)
    setForm((f) => ({ ...f, addr: { ...f.addr, [field]: value } }))
  }

  function clearError(field: string) {
    setErrors((prev) => {
      if (!prev[field]) return prev
      const next = { ...prev }
      delete next[field]
      return next
    })
  }

  function focusFirstError(newErrors: Record<string, string>) {
    setErrors(newErrors)
    const firstKey = Object.keys(newErrors)[0]
    const el = firstKey ? fieldRefs.current[firstKey] : null
    if (el) {
      el.scrollIntoView?.({ behavior: 'smooth', block: 'center' })
      el.focus?.({ preventScroll: true })
    }
  }

  useEffect(() => {
    fetchCategories(token)
      .then((items) => setCats(items.length > 0 ? items : DEFAULT_CATEGORIES))
      .catch(() => setCats(DEFAULT_CATEGORIES))
  }, [token])

  // Hydrate pending offline submissions & original server draft snapshot from IndexedDB on mount
  useEffect(() => {
    let active = true
    Promise.all([loadLocalDraft(userEmail), listPendingSubmissions(userEmail)])
      .then(async ([localSnap, outbox]) => {
        if (!active) return
        setPendingOutbox(outbox.filter((item) => item.status !== 'SYNCED'))
        if (localSnap) {
          if (localSnap.idempotencyKey) {
            setIdempotencyKey(localSnap.idempotencyKey)
          }
          if (localSnap.draftId) {
            setSavedDraftId(localSnap.draftId)
            try {
              const serverDraft = await fetchIntakeDraft(token, localSnap.draftId)
              if (!active) return
              if (serverDraft.status !== 'CONFIRMED_SUBMITTED' && serverDraft.status !== 'ABANDONED') {
                setDraft(serverDraft)
                draftJob.current = Promise.resolve(serverDraft)
                setSuggested(serverDraft.candidate_category_id ?? '')
              }
            } catch {
              // Keep savedDraftId locally while offline so we do not create duplicate server drafts
            }
          }
        }
      })
      .catch(() => undefined)
    return () => {
      active = false
    }
  }, [token, userEmail])

  useEffect(() => {
    if (!form.text) return
    const id = setTimeout(() => {
      try {
        localStorage.setItem(key, JSON.stringify(form))
        setSaved(new Date().toLocaleTimeString())
      } catch {
        setSaved('')
      }
      void saveLocalDraft({
        userKey: userEmail,
        draftId: draft?.draft_id ?? savedDraftId ?? null,
        messageInput: form.text,
        categoryId: form.category,
        title: form.title,
        description: form.text,
        transcript: '',
        confirmedLanguage: lang,
        taluka: form.taluka,
        locality: form.locality,
        district: form.addr.district,
        stateName: form.addr.state,
        idempotencyKey,
        savedAt: new Date().toISOString(),
      })
    }, 600)
    const warn = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => {
      clearTimeout(id)
      window.removeEventListener('beforeunload', warn)
    }
  }, [form, key, userEmail, draft, savedDraftId, lang, idempotencyKey])

  async function retryPendingItem(item: PendingSubmissionItem) {
    if (retryingRef.current) return
    retryingRef.current = true
    setRetryingKey(item.idempotencyKey)
    setMsg('')
    try {
      await putPendingSubmission({
        ...item,
        status: 'SYNCING',
        attempts: item.attempts + 1,
        updatedAt: new Date().toISOString(),
      })
      const res = await confirmIntakeDraft(token, item.draftId, item.idempotencyKey)
      await removePendingSubmission(item.idempotencyKey)
      await clearLocalDraft(userEmail)
      try {
        localStorage.removeItem(key)
      } catch {
        /* ignore */
      }
      setPendingOutbox((prev) => prev.filter((p) => p.idempotencyKey !== item.idempotencyKey))
      setMsg(
        res.is_idempotent_replay
          ? `Already received! Returning existing grievance ${res.grievance.grievance_id} (no duplicate created).`
          : `Pending submission synced! Grievance ID: ${res.grievance.grievance_id}.`,
      )
      onSubmitted(res.grievance)
    } catch (err) {
      const classified = classifySubmissionError(err)
      const updatedItem: PendingSubmissionItem = {
        ...item,
        status: classified.status,
        attempts: item.attempts + 1,
        lastError: classified.message,
        updatedAt: new Date().toISOString(),
      }
      await putPendingSubmission(updatedItem)
      setPendingOutbox((prev) =>
        prev.map((p) => (p.idempotencyKey === item.idempotencyKey ? updatedItem : p)),
      )
      setMsg(classified.message)
    } finally {
      retryingRef.current = false
      setRetryingKey(null)
    }
  }

  // Track online/offline status & auto-retry only retryable pending submissions on reconnect
  useEffect(() => {
    const onOnline = () => {
      setIsOnline(true)
      setMsg('Back online! Checking pending submissions…')
      void listPendingSubmissions(userEmail).then((items) => {
        const retryable = items.filter(
          (i) => i.status === 'PENDING_SYNC' || i.status === 'RETRYABLE_ERROR',
        )
        setPendingOutbox(items.filter((i) => i.status !== 'SYNCED'))
        if (retryable.length > 0 && !retryingRef.current) {
          void retryPendingItem(retryable[0])
        }
      })
    }
    const onOffline = () => {
      setIsOnline(false)
      setMsg('You are offline. Drafts and pending submissions stay safely saved on this device.')
    }
    window.addEventListener('online', onOnline)
    window.addEventListener('offline', onOffline)
    return () => {
      window.removeEventListener('online', onOnline)
      window.removeEventListener('offline', onOffline)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [userEmail, token])

  useEffect(() => () => {
    recorder.current?.stream.getTracks().forEach((s) => s.stop())
  }, [])

  useEffect(() => {
    if (!recording || paused) return
    const id = setInterval(() => setSeconds((n) => n + 1), 1000)
    return () => clearInterval(id)
  }, [recording, paused])

  useEffect(() => {
    const match = cats.filter(
      (c) => preset && c.category.toLowerCase().includes(preset.toLowerCase()),
    )
    if (match.length === 1) {
      void Promise.resolve().then(() => setForm((f) => ({ ...f, category: match[0].category_id })))
    }
  }, [cats, preset])

  function goToStep(next: Step) {
    setStep(next)
    setMsg('')
    setTimeout(() => topRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' }), 40)
  }

  async function transcribe(file: File) {
    setBusy(true)
    try {
      const res = await uploadVoiceIntake(token, file, file.name, {
        draftId: draft?.draft_id ?? null,
        languageHint: lang,
      })
      setDraft(res)
      draftJob.current = Promise.resolve(res)
      setForm((f) => ({ ...f, text: `${f.text} ${res.transcript_text ?? ''}`.trim() }))
      setMsg('Check the transcript and edit anything that is wrong.')
    } catch (err) {
      setMsg(err instanceof Error ? err.message : 'Voice upload failed.')
    }
    setBusy(false)
  }

  function togglePause() {
    if (paused) recorder.current?.resume()
    else recorder.current?.pause()
    setPaused(!paused)
  }

  async function place(lat: number, lon: number) {
    const id = ++lookup.current
    set({
      pin: `${lat.toFixed(5)}, ${lon.toFixed(5)}`,
      taluka: '',
      locality: '',
      addr: { ...EMPTY.addr },
    })
    setFound('')
    setLocationAttribution('')
    setLocationAccepted(false)
    setLocating(true)
    try {
      const data = await reverseGeocodeCoordinates(
        token,
        lat,
        lon,
        AbortSignal.timeout(8000),
      )
      if (id !== lookup.current) return
      const { locality, taluka, street, block, city, district } = data

      setForm((f) => ({
        ...f,
        locality,
        taluka,
        addr: {
          place: data.place,
          street,
          block,
          city,
          district,
          state: data.state,
          pin: data.postcode,
          country: data.country,
        },
      }))
      setFound(data.display_name ?? '')
      setLocationAttribution(data.attribution || '© OpenStreetMap contributors')
      if (!street || !locality || !taluka) {
        setMsg(
          'Some exact street/area details were unavailable from the map. Please complete them manually below.',
        )
      }
    } catch {
      if (id === lookup.current) {
        setMsg('Could not fetch the address automatically. Enter it manually below.')
      }
    }
    if (id === lookup.current) setLocating(false)
  }
  useEffect(() => {
    placeRef.current = place
  })

  function switchToManualLocation(reason?: string) {
    setSitePresence('manual')
    setLocationSource('MANUAL')
    setGpsLat(null)
    setGpsLon(null)
    setGpsAccuracyM(null)
    setFound('')
    setLocationAttribution('')
    set({ pin: '' })
    if (reason) setGpsError(reason)
  }

  function useMyLocation() {
    setSitePresence('at_site')
    setGpsError('')
    if (!navigator.geolocation) {
      switchToManualLocation(
        'This browser does not support GPS geolocation. Please enter the location manually.',
      )
      return
    }
    setMsg('')
    setLocating(true)
    navigator.geolocation.getCurrentPosition(
      ({ coords }) => {
        const { latitude, longitude, accuracy } = coords
        const validCoords =
          Number.isFinite(latitude) &&
          Number.isFinite(longitude) &&
          latitude >= -90 &&
          latitude <= 90 &&
          longitude >= -180 &&
          longitude <= 180
        if (!validCoords) {
          setLocating(false)
          switchToManualLocation('Invalid GPS coordinates received. Please enter the location manually.')
          return
        }
        setLocationSource('GPS_AUTO')
        setGpsLat(latitude)
        setGpsLon(longitude)
        setGpsAccuracyM(Number.isFinite(accuracy) && accuracy > 0 ? Math.round(accuracy * 10) / 10 : null)

        const m = map.current
        if (m) {
          const target: [number, number] = [latitude, longitude]
          if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
            m.setView(target, 17)
          } else {
            m.setView([20, 0], 2, { animate: false })
            flying.current = true
            m.flyTo(target, 17, { duration: 4.5 })
          }
        }
        void place(latitude, longitude)
      },
      (err) => {
        setLocating(false)
        const reason =
          err.code === 1
            ? 'Location permission was denied. Please enter the address manually.'
            : err.code === 3
              ? 'Location request timed out. You can retry GPS or enter the address manually.'
              : 'Location is currently unavailable. You can retry GPS or enter the address manually.'
        switchToManualLocation(reason)
      },
      { enableHighAccuracy: true, timeout: 10000, maximumAge: 0 },
    )
  }

  useEffect(() => {
    if (step !== 2 || !mapEl.current) return
    const m = L.map(mapEl.current).setView([18.4601, 73.7858], 15)
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '© OpenStreetMap contributors',
    }).addTo(m)
    m.on('click', (e) => void placeRef.current(e.latlng.lat, e.latlng.lng))
    m.on('zoom', () => {
      const z = m.getZoom()
      setStage(z < 4 ? 'World' : z < 7 ? 'Country' : z < 10 ? 'State' : z < 14 ? 'City' : 'Street')
    })
    m.on('moveend', () => setStage(''))
    map.current = m
    return () => {
      m.remove()
      map.current = null
    }
  }, [step])

  useEffect(() => {
    const m = map.current
    if (!m || !form.pin) return
    const [lat, lon] = form.pin.split(',').map(Number)
    const dot = L.marker([lat, lon], {
      draggable: true,
      icon: L.divIcon({ className: 'loc-pin', iconSize: [18, 18] }),
    })
    dot.on('dragend', () => {
      const p = dot.getLatLng()
      void placeRef.current(p.lat, p.lng)
    })
    const drop = () => {
      flying.current = false
      dot.addTo(m)
    }
    if (flying.current) m.once('moveend', drop)
    else {
      drop()
      m.panTo([lat, lon])
    }
    return () => {
      m.off('moveend', drop)
      dot.remove()
    }
  }, [form.pin, step])

  async function toggleMic() {
    if (recording) {
      recorder.current?.stop()
      return
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      const rec = new MediaRecorder(stream)
      const chunks: Blob[] = []
      rec.ondataavailable = (e) => chunks.push(e.data)
      rec.onstop = () => {
        stream.getTracks().forEach((x) => x.stop())
        setRecording(false)
        setPaused(false)
        if (cancelled.current) {
          setMsg('Recording discarded.')
          return
        }
        void transcribe(new File(chunks, 'voice.webm', { type: 'audio/webm' }))
      }
      cancelled.current = false
      setSeconds(0)
      recorder.current = rec
      rec.start()
      setRecording(true)
      setMsg('Recording. Tap stop when you finish.')
    } catch {
      setMsg('Microphone is blocked. Allow it in your browser, or type instead.')
    }
  }

  function ensureDraft(): Promise<IntakeDraft> {
    const trimmed = form.text.trim()
    if (!draftJob.current || (draftTextRef.current && draftTextRef.current !== trimmed && !draft)) {
      draftTextRef.current = trimmed
      const job: Promise<IntakeDraft> = createTextIntakeDraft(token, trimmed, lang).then(
        (d: IntakeDraft) => {
          const guess = (d as { candidate_category_id?: string | null }).candidate_category_id ?? ''
          setDraft(d)
          setSuggested(guess)
          setForm((f) => ({ ...f, category: f.category || guess }))
          return d
        },
      )
      draftJob.current = job
      job.catch((err: unknown) => {
        draftJob.current = null
        setMsg(
          `No category suggestion: ${err instanceof Error ? err.message : 'service unavailable'}. Choose one yourself.`,
        )
      })
    }
    return draftJob.current!
  }

  const runAutoTriageFill = async (force = false) => {
    const trimmed = form.text.trim()
    if (trimmed.length < 5) {
      if (force) {
        focusFirstError({ text: 'Please describe the problem in a few words.' })
      }
      return
    }
    if (!force && lastTriagedTextRef.current === trimmed) return
    const runId = ++triageRunRef.current
    lastTriagedTextRef.current = trimmed
    setTriageBusy(true)
    setErrors((prev) => ({ ...prev, text: '' }))
    try {
      const res = await autoTriageComplaint(token, trimmed, lang)
      if (runId !== triageRunRef.current) return
      setAutoTriage(res)
      setDescriptionEdit(null)
      setEditing(null)
      if (res.auto_filled && res.category_id && res.title) {
        setManualOverride(false)
        setSuggested(res.category_id)
        setForm((f) => ({
          ...f,
          title: res.title ?? f.title,
          category: res.category_id ?? f.category,
        }))
        setAdditionalIssues(
          (res.additional_issues ?? []).map((sec, idx) => ({
            id: `ai-sec-${idx}-${sec.category_id}`,
            title: sec.title,
            category_id: sec.category_id,
            priority: sec.priority,
            confidence: sec.confidence,
            needs_review: sec.needs_review,
            editing: false,
          })),
        )
        setMsg(
          res.source === 'RULES'
            ? 'We filled this in from the words you used. Please check it and click Edit if it is wrong.'
            : `AI prepared your complaint (${Math.round(res.confidence * 100)}% confidence). Review and continue, or click Edit.`,
        )
      } else {
        // Not sure yet: ask a few tap-to-answer questions instead of showing the full manual form.
        setManualOverride(true)
        setAdditionalIssues([])
        setMsg(manualTriageMessage(res.fallback_reason))
      }
    } catch {
      if (runId !== triageRunRef.current) return
      setAutoTriage({
        auto_filled: false,
        title: null,
        category_id: null,
        category: null,
        subcategory: null,
        department_code: null,
        department_name: null,
        priority: null,
        confidence: 0,
        needs_manual_input: true,
        fallback_reason: 'request_failed',
      })
      setManualOverride(true)
      setMsg(manualTriageMessage('request_failed'))
    } finally {
      if (runId === triageRunRef.current) {
        setTriageBusy(false)
      }
    }
  }

  // Typing again clears the old result so the citizen submits the new words.
  useEffect(() => {
    const trimmed = form.text.trim()
    if (autoTriage && lastTriagedTextRef.current !== trimmed) {
      lastTriagedTextRef.current = ''
    }
  }, [form.text, autoTriage])

  function handleStep1Continue() {
    const errs: Record<string, string> = {}
    if (form.text.trim().length < 15) {
      errs.text = 'Please describe the problem in at least 15 characters.'
    }
    if (form.title.trim() && form.title.trim().length < 5) {
      errs.title = 'Short title must be at least 5 characters.'
    }
    if (Object.keys(errs).length > 0) {
      focusFirstError(errs)
      return
    }
    setErrors({})
    setForm((f) => ({ ...f, title: f.title || f.text.trim().slice(0, 70) }))
    void ensureDraft().catch(() => {})
    goToStep(2)
  }

  function handleStep2Continue() {
    const errs: Record<string, string> = {}
    if (!form.addr.street.trim()) errs.street = 'Please enter the street or road name.'
    if (!form.locality.trim()) errs.locality = 'Please enter the area or locality.'
    if (!form.taluka.trim()) errs.taluka = 'Please enter the taluka or tehsil.'
    if (Object.keys(errs).length > 0) {
      focusFirstError(errs)
      return
    }
    setErrors({})
    goToStep(3)
  }

  const cat = cats.find((c) => c.category_id === form.category)
  const addressParts = [
    form.addr.place,
    form.addr.street,
    form.addr.block,
    form.locality,
    form.addr.city,
    form.taluka,
    form.addr.district,
    form.addr.state,
    form.addr.pin,
    form.addr.country,
  ].filter(Boolean)

  const full = [
    form.text.trim(),
    autoTriage?.auto_filled &&
      (descriptionEdit ?? autoTriage.description) &&
      `AI summary: ${descriptionEdit ?? autoTriage.description}`,
    autoTriage?.auto_filled &&
      (autoTriage.also_involves ?? []).length > 0 &&
      `Also involves: ${(autoTriage.also_involves ?? []).map((x) => x.department_name ?? x.category).join(', ')}`,
    form.customCategory.trim() && `Custom category: ${form.customCategory.trim()}`,
    form.quickTags.length > 0 && `Tags: ${form.quickTags.join(', ')}`,
    form.customFlag.trim() && `Citizen note: ${form.customFlag.trim()}`,
    addressParts.length > 0 && `Address: ${addressParts.join(', ')}`,
    form.landmark && `Landmark: ${form.landmark}`,
    form.pin && `Map pin: ${form.pin}`,
    ...Object.entries(QUESTIONS).map(([k, q]) => form.answers[k] && `${q.label} ${form.answers[k]}`),
    form.notes.trim() && `Additional notes: ${form.notes.trim()}`,
  ]
    .filter(Boolean)
    .join('\n')

  const mine = words(form.text)
  const similar = grievances
    .filter((g) => [...words(g.title)].filter((w) => mine.has(w)).length >= 2)
    .slice(0, 3)
  const danger =
    form.answers.risk === 'Yes' ||
    /live wire|electric shock|fire|gas leak|collapse|करंट|आग/i.test(form.text)
  const custom =
    form.category === '__custom__' &&
    form.customCategory.trim().length >= 3 &&
    Boolean(draft?.candidate_category_id)
  const hasAiMappedCategory = Boolean(
    autoTriage?.auto_filled &&
      autoTriage.category_id &&
      form.category === autoTriage.category_id,
  )
  const blockingIssues: string[] = []
  if (form.text.trim().length < 15) {
    blockingIssues.push('Describe the problem in at least 15 characters (Step 1).')
  }
  if (!(Boolean(cat) || hasAiMappedCategory || custom)) {
    blockingIssues.push(
      form.category === '__custom__'
        ? 'Select a listed department category (Step 1) because no server category is mapped yet.'
        : 'Select a category or enter a custom category of at least 3 characters (Step 1).',
    )
  }
  if (form.title.trim().length < 5) {
    blockingIssues.push('Enter a short title of at least 5 characters (Step 1).')
  }
  if (!form.addr.street.trim()) {
    blockingIssues.push('Enter the street or road name (Step 2).')
  }
  if (!form.locality.trim()) {
    blockingIssues.push('Enter the area or locality (Step 2).')
  }
  if (!form.taluka.trim()) {
    blockingIssues.push('Enter the taluka or tehsil (Step 2).')
  }
  if (uploadStatus === 'uploading') {
    blockingIssues.push('Wait for the current photo upload to finish.')
  }
  if (analyzingImages) {
    blockingIssues.push('Wait while we check your photos.')
  }
  const currentPhotoKeys = new Set(evidenceFiles.map((f) => `${f.name}|${f.size}`))
  const blockedAiPhotos = (imageAnalysis?.items ?? []).filter(
    (it) => currentPhotoKeys.has(`${it.filename}|${it.size_bytes}`) && isBlockingAiImage(it),
  )
  if (blockedAiPhotos.length > 0) {
    blockingIssues.push(
      `${blockedAiPhotos.map((it) => it.filename).join(', ')} looks AI-generated. Remove it or replace it with a real photo taken at the site (Step 3).`,
    )
  }
  if (!agreed) {
    blockingIssues.push('Tick the confirmation checkbox above before submitting.')
  }

  const nonBlockingWarnings: string[] = []
  if (autoTriage && (autoTriage.needs_manual_input || autoTriage.confidence < 0.7)) {
    nonBlockingWarnings.push(
      'AI category suggestion had low confidence; please double-check your selected category. You can still submit.',
    )
  }
  if (
    blockedAiPhotos.length === 0 &&
    (imageAnalysis?.items ?? []).some((it) => currentPhotoKeys.has(`${it.filename}|${it.size_bytes}`) && looksAiGenerated(it))
  ) {
    nonBlockingWarnings.push(
      'A photo looks AI-generated. Please avoid attaching AI-generated images and upload a real photo. You can still submit.',
    )
  }

  const ready = blockingIssues.length === 0

  async function uploadEvidenceForGrievance(receipt: SubmittedGrievanceReceipt): Promise<boolean> {
    if (evidenceFiles.length === 0) return true
    setUploadStatus('uploading')
    setUploadError(null)
    try {
      await uploadCitizenEvidence(token, receipt.grievance_id, evidenceFiles)
      setUploadStatus('uploaded')
      return true
    } catch (err) {
      setUploadStatus('error')
      setUploadError(
        err instanceof Error
          ? err.message
          : 'Failed to upload incident photos. You can retry or continue without photos.',
      )
      setPendingSubmittedGrievance(receipt)
      return false
    }
  }

  function finishSubmittedGrievance(receipt: SubmittedGrievanceReceipt) {
    try {
      localStorage.removeItem(key)
    } catch {
      /* ignore */
    }
    setPendingSubmittedGrievance(null)
    onSubmitted(receipt)
  }

  async function submit() {
    if (busy || !ready || submitInFlightRef.current) return
    submitInFlightRef.current = true
    setBusy(true)
    let confirmKey = idempotencyKey
    try {
      if (pendingSubmittedGrievance) {
        const ok = await uploadEvidenceForGrievance(pendingSubmittedGrievance)
        if (ok) finishSubmittedGrievance(pendingSubmittedGrievance)
        setBusy(false)
        return
      }
      const current =
        draft ??
        (await Promise.race([
          ensureDraft(),
          new Promise<never>((_, reject) =>
            setTimeout(
              () =>
                reject(new Error('The server is slow. Your draft is safe, so try Submit again.')),
              45000,
            ),
          ),
        ]))
      setSavedDraftId(current.draft_id)
      // Fallback ids ('road', 'water'...) are not server ids: match the real one by name.
      let categoryId: string | undefined
      if (cat || hasAiMappedCategory) {
        const live = await fetchCategories(token)
        if (cat) {
          categoryId = live.find((c) => c.category.toLowerCase() === cat.category.toLowerCase())?.category_id
        }
        if (live.some((c) => c.category_id === form.category)) categoryId = form.category
        if (!categoryId && live.length === 0 && hasAiMappedCategory && autoTriage?.category_id) {
          categoryId = autoTriage.category_id
        }
        if (!categoryId) throw new Error('This category is not available on the server right now. Your draft is safe.')
      }
      const patched = await patchIntakeDraft(token, current.draft_id, {
        ...(categoryId ? { candidate_category_id: categoryId } : {}),
        title: form.title.trim(),
        complaint_text: full,
        citizen_confirmed_language: lang,
        broad_location_taluka: form.taluka.trim(),
        broad_location_locality: form.locality.trim(),
      })
      const effectiveSource: 'GPS_AUTO' | 'MANUAL' =
        locationSource === 'GPS_AUTO' && gpsLat !== null && gpsLon !== null ? 'GPS_AUTO' : 'MANUAL'
      const confirmedAdditional = additionalIssues
        .filter((it) => it.category_id && it.title.trim().length >= 5)
        .map((it) => ({
          category_id: it.category_id,
          title: it.title.trim(),
          priority: it.priority || undefined,
        }))
      const location = {
        location_source: effectiveSource,
        latitude: effectiveSource === 'GPS_AUTO' ? gpsLat : null,
        longitude: effectiveSource === 'GPS_AUTO' ? gpsLon : null,
        location_accuracy_m: effectiveSource === 'GPS_AUTO' ? gpsAccuracyM : null,
        location_address: addressParts.join(', ') || `${form.locality.trim()}, ${form.taluka.trim()}`,
        reverse_geocoded_address: found || null,
        ...(confirmedAdditional.length > 0 ? { additional_issues: confirmedAdditional } : {}),
      }
      confirmKey = idempotencyKey || `cz-chat-${patched.draft_id}`
      const nowIso = new Date().toISOString()
      const queued: PendingSubmissionItem = {
        idempotencyKey: confirmKey,
        userKey: userEmail,
        draftId: patched.draft_id,
        title: form.title.trim() || 'Pending citizen grievance',
        categoryId: categoryId ?? '',
        taluka: form.taluka.trim(),
        locality: form.locality.trim(),
        status: 'SYNCING',
        attempts: 1,
        lastError: null,
        serverGrievanceId: null,
        isIdempotentReplay: false,
        createdAt: nowIso,
        updatedAt: nowIso,
      }
      // Persist outbox item BEFORE network confirm so disconnects/reloads retain exact key
      await putPendingSubmission(queued)
      setPendingOutbox((prev) => [queued, ...prev.filter((p) => p.idempotencyKey !== confirmKey)])

      let res: Awaited<ReturnType<typeof confirmIntakeDraft>>
      try {
        res = await confirmIntakeDraft(token, patched.draft_id, confirmKey, location)
      } catch (confirmErr) {
        const classified = classifySubmissionError(confirmErr)
        const updated: PendingSubmissionItem = {
          ...queued,
          status: classified.status,
          lastError: classified.message,
          updatedAt: new Date().toISOString(),
        }
        await putPendingSubmission(updated)
        setPendingOutbox((prev) => [updated, ...prev.filter((p) => p.idempotencyKey !== confirmKey)])
        setMsg(classified.message)
        return
      }
      await removePendingSubmission(confirmKey)
      await clearLocalDraft(userEmail)
      setPendingOutbox((prev) => prev.filter((p) => p.idempotencyKey !== confirmKey))
      if (res.is_idempotent_replay) {
        setMsg(
          `Already received! Returning existing grievance ${res.grievance.grievance_id} (no duplicate created).`,
        )
      }
      const uploadedOk = await uploadEvidenceForGrievance(res.grievance)
      if (!uploadedOk) return
      finishSubmittedGrievance(res.grievance)
    } catch (err) {
      if (isLikelyNetworkError(err)) {
        setMsg('You appear to be offline. Your draft is safely saved on this device — reconnect and try Submit again.')
      } else {
        setMsg(err instanceof Error ? err.message : 'Submission failed. Your draft is safe.')
      }
    } finally {
      submitInFlightRef.current = false
      setBusy(false)
    }
  }

  const addressComplete = Boolean(
    form.addr.street.trim() && form.locality.trim() && form.taluka.trim(),
  )

  return (
    <div className={`ai ai-wizard ${step > 1 ? 'is-review' : ''}`} ref={topRef}>
      <div className="ai-main">
      {/* Stepper Header */}
      <div className="ai-stepper" role="navigation" aria-label="Report progress">
        {[
          { n: 1 as Step, label: '1. Describe & Category' },
          { n: 2 as Step, label: '2. Location & Details' },
          { n: 3 as Step, label: '3. Check & Submit' },
        ].map((item) => (
          <button
            key={item.n}
            type="button"
            className={`ai-step-pill ${step === item.n ? 'is-current' : ''} ${step > item.n ? 'is-done' : ''}`}
            onClick={() => {
              if (item.n < step || (item.n === 2 && form.text.trim().length >= 15)) {
                goToStep(item.n)
              }
            }}
          >
            {item.label}
          </button>
        ))}
      </div>

      <h1>
        {t.hi}, {userName}?
      </h1>

      {!isOnline && (
        <p className="ai-danger" role="alert">
          Offline mode — drafts are auto-saved on this device and submissions stay pending until you reconnect.
        </p>
      )}

      {pendingOutbox.length > 0 && (
        <div
          role="status"
          aria-label="Pending offline submissions"
          style={{
            marginBottom: '1rem',
            padding: '0.85rem 1rem',
            borderRadius: 12,
            border: '1px solid #cbd5e1',
            background: '#f8fafc',
            display: 'grid',
            gap: 8,
            textAlign: 'left',
          }}
        >
          <strong style={{ color: '#0f2942' }}>
            Pending Offline Submissions ({pendingOutbox.length}) — Zero duplicates guaranteed on retry:
          </strong>
          {pendingOutbox.map((item) => (
            <div
              key={item.idempotencyKey}
              style={{
                display: 'flex',
                flexWrap: 'wrap',
                justifyContent: 'space-between',
                alignItems: 'center',
                gap: 8,
                fontSize: 13,
              }}
            >
              <div>
                <strong>{item.title}</strong> · Key: <code>{item.idempotencyKey.slice(0, 14)}…</code> · Status:{' '}
                <strong>{item.status}</strong> (attempts: {item.attempts})
                {item.lastError && (
                  <div style={{ fontSize: 12, color: '#991b1b', marginTop: 2 }}>{item.lastError}</div>
                )}
              </div>
              <button
                type="button"
                className="db-tab"
                disabled={retryingKey === item.idempotencyKey}
                onClick={() => void retryPendingItem(item)}
              >
                {retryingKey === item.idempotencyKey ? 'Retrying…' : 'Retry Now'}
              </button>
            </div>
          ))}
        </div>
      )}

      {danger && (
        <p className="ai-danger" role="alert">
          If anyone is in immediate danger, call 112 now. Do not wait for this complaint.
        </p>
      )}

      {msg && (
        <p className="ai-note" role="status">
          {msg} {saved && `Draft saved at ${saved}.`}
        </p>
      )}

      {/* ==================== STEP 1 ==================== */}
      {step === 1 && (
        <div className="ai-step-card">
          <div className="ai-bar">
            <div className="ai-bar-row">
              <textarea
                ref={(el) => {
                  fieldRefs.current.text = el
                }}
                className={errors.text ? 'is-error' : ''}
                aria-label={t.ph}
                rows={3}
                placeholder={t.ph}
                value={form.text}
                onChange={(e) => {
                  clearError('text')
                  set({ text: e.target.value })
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !triageBusy) {
                    e.preventDefault()
                    void runAutoTriageFill(true)
                  }
                }}
              />
              <button
                type="button"
                className="ai-send"
                aria-label="Submit for analysis"
                disabled={busy || recording || form.text.trim().length < 5}
                onClick={() => void runAutoTriageFill(true)}
              >
                <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M12 19V5M5 12l7-7 7 7" />
                </svg>
              </button>
            </div>
            {errors.text && (
              <span className="ai-field-error" role="alert">
                {errors.text}
              </span>
            )}
            <div className="ai-bar-actions">
              {triageBusy && (
                <span className="ai-meta" role="status" aria-live="polite">
                  Reading your complaint…
                </span>
              )}
              {!triageBusy && autoTriage && !autoTriage.auto_filled && (
                <button
                  type="button"
                  className="db-tab"
                  disabled={busy || form.text.trim().length < 5}
                  onClick={() => void runAutoTriageFill(true)}
                >
                  Retry AI auto-fill
                </button>
              )}
              <button
                type="button"
                className="db-tab"
                aria-pressed={recording}
                disabled={busy}
                onClick={toggleMic}
              >
                {recording ? `Stop (${seconds}s)` : 'Speak'}
              </button>
              {recording ? (
                <>
                  <button type="button" className="db-tab" onClick={togglePause}>
                    {paused ? 'Resume' : 'Pause'}
                  </button>
                  <button
                    type="button"
                    className="db-tab"
                    onClick={() => {
                      cancelled.current = true
                      recorder.current?.stop()
                    }}
                  >
                    Cancel
                  </button>
                </>
              ) : (
                <label className="db-tab">
                  Upload audio
                  <input
                    type="file"
                    accept="audio/*"
                    hidden
                    disabled={busy}
                    onChange={(e) => {
                      const file = e.target.files?.[0]
                      e.target.value = ''
                      if (file?.type.startsWith('audio/')) void transcribe(file)
                      else if (file) setMsg('Choose an audio file.')
                    }}
                  />
                </label>
              )}
            </div>
          </div>

          {similar.length > 0 && (
            <section className="ai-subcard">
              <h2>You may have reported this already</h2>
              <div className="ai-chip-row">
                {similar.map((g) => (
                  <button
                    key={g.grievance_id}
                    type="button"
                    className="db-tab"
                    onClick={() => onOpen(g.grievance_id)}
                  >
                    {g.title} ({g.status})
                  </button>
                ))}
              </div>
              <p className="ai-meta">You can still submit a new complaint below.</p>
            </section>
          )}

          {/* AI Summary Card when confident auto-triage succeeded; manual fields on fallback or Edit */}
          {autoTriage?.auto_filled && !manualOverride ? (
            <section className="ai-subcard ai-understood" role="region" aria-label="AI Triage Summary">
              <h2>{autoTriage.source === 'RULES' ? 'Here is what we understood' : 'We filled this in for you'}</h2>
              <dl className="ai-understood-grid">
                <div className="ai-span-full">
                  <dt>Title</dt>
                  <dd className="ai-field-row">
                    {editing === 'title' ? (
                      <input
                        autoFocus
                        aria-label="Title"
                        value={form.title}
                        onChange={(e) => set({ title: e.target.value })}
                        onBlur={() => setEditing(null)}
                      />
                    ) : (
                      <span className="ai-understood-title">{form.title || autoTriage.title}</span>
                    )}
                    <button type="button" className="ai-pencil" aria-label="Edit title" onClick={() => setEditing('title')}>
                      <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 20h9" /><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" /></svg>
                    </button>
                  </dd>
                </div>
                <div className="ai-span-full">
                  <dt>Description</dt>
                  <dd className="ai-field-row">
                    {editing === 'description' ? (
                      <textarea
                        autoFocus
                        rows={3}
                        aria-label="Description"
                        value={descriptionEdit ?? autoTriage.description ?? form.text.trim()}
                        onChange={(e) => setDescriptionEdit(e.target.value)}
                        onBlur={() => setEditing(null)}
                      />
                    ) : (
                      <span>{descriptionEdit ?? autoTriage.description ?? form.text.trim()}</span>
                    )}
                    <button type="button" className="ai-pencil" aria-label="Edit description" onClick={() => setEditing('description')}>
                      <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 20h9" /><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" /></svg>
                    </button>
                  </dd>
                </div>
                <div>
                  <dt>Department</dt>
                  <dd className="ai-field-row">
                    <span>{autoTriage.department_name}</span>
                    <button type="button" className="ai-pencil" aria-label="Edit department" onClick={() => setManualOverride(true)}>
                      <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 20h9" /><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" /></svg>
                    </button>
                  </dd>
                </div>
                <div>
                  <dt>Category</dt>
                  <dd>
                    {autoTriage.category}
                    {autoTriage.subcategory ? `, ${autoTriage.subcategory}` : ''}
                  </dd>
                </div>
                <div>
                  <dt>Priority</dt>
                  <dd>
                    <span className={`ai-priority is-${(autoTriage.priority ?? 'medium').toLowerCase()}`}>
                      {autoTriage.priority}
                    </span>
                  </dd>
                </div>
                <div>
                  <dt>Confidence</dt>
                  <dd>{Math.round(autoTriage.confidence * 100)}%</dd>
                </div>
              </dl>
              {(autoTriage.also_involves ?? []).length > 0 && (
                <p className="ai-also" role="note">
                  This also involves{' '}
                  <strong>
                    {(autoTriage.also_involves ?? []).map((x) => x.department_name ?? x.category).join(' and ')}
                  </strong>
                  . Officers will see it and can bring that team in.
                </p>
              )}
              {autoTriage.source === 'RULES' && (
                <p className="ai-meta">An officer will confirm the department.</p>
              )}

              {(additionalIssues.length > 0 || cats.length > 0) && (
                <div style={{ marginTop: '0.85rem', borderTop: '1px solid rgba(255,255,255,0.12)', paddingTop: '0.65rem' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem' }}>
                    <strong style={{ fontSize: '0.9rem' }}>
                      Additional detected issues ({additionalIssues.length})
                    </strong>
                    {cats.length > 0 && additionalIssues.length < 5 && (
                      <button
                        type="button"
                        className="db-tab"
                        onClick={() =>
                          setAdditionalIssues((prev) => [
                            ...prev,
                            {
                              id: `manual-sec-${Date.now()}-${prev.length}`,
                              title: '',
                              category_id: cats[0]?.category_id ?? '',
                              priority: 'MEDIUM',
                              confidence: 1,
                              needs_review: false,
                              editing: true,
                            },
                          ])
                        }
                      >
                        + Add issue
                      </button>
                    )}
                  </div>
                  {additionalIssues.length > 0 && (
                    <ul className="ai-evidence-list" aria-label="Additional detected issues" style={{ marginTop: '0.5rem' }}>
                      {additionalIssues.map((sec, idx) => {
                        const secCat = cats.find((c) => c.category_id === sec.category_id)
                        const aiMatch = autoTriage.additional_issues?.find((a) => a.category_id === sec.category_id)
                        const deptLabel = secCat?.responsible_department ?? aiMatch?.department_name ?? sec.category_id
                        return (
                          <li key={sec.id} className="ai-evidence-item" style={{ flexDirection: 'column', alignItems: 'stretch', gap: '0.4rem' }}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem' }}>
                              <span>
                                <strong>{sec.title || 'Untitled issue'}</strong> → {deptLabel}{' '}
                                <span className="ai-meta">
                                  ({Math.round(sec.confidence * 100)}%{sec.needs_review ? ' · Needs review' : ''})
                                </span>
                              </span>
                              <span style={{ display: 'flex', gap: '0.5rem' }}>
                                <button
                                  type="button"
                                  className="ai-link-btn"
                                  aria-label={`Edit issue ${idx + 1}`}
                                  onClick={() =>
                                    setAdditionalIssues((prev) =>
                                      prev.map((p) => (p.id === sec.id ? { ...p, editing: !p.editing } : p)),
                                    )
                                  }
                                >
                                  {sec.editing ? 'Done' : 'Edit'}
                                </button>
                                <button
                                  type="button"
                                  className="ai-link-btn"
                                  aria-label={`Remove issue ${idx + 1}`}
                                  onClick={() =>
                                    setAdditionalIssues((prev) => prev.filter((p) => p.id !== sec.id))
                                  }
                                >
                                  Remove
                                </button>
                              </span>
                            </div>
                            {sec.editing && (
                              <div className="ai-stack" style={{ marginTop: '0.25rem' }}>
                                <input
                                  aria-label={`Issue ${idx + 1} title`}
                                  value={sec.title}
                                  placeholder="Issue title (min 5 chars)"
                                  onChange={(e) =>
                                    setAdditionalIssues((prev) =>
                                      prev.map((p) => (p.id === sec.id ? { ...p, title: e.target.value } : p)),
                                    )
                                  }
                                />
                                {cats.length > 0 && (
                                  <select
                                    aria-label={`Issue ${idx + 1} category`}
                                    value={sec.category_id}
                                    onChange={(e) =>
                                      setAdditionalIssues((prev) =>
                                        prev.map((p) =>
                                          p.id === sec.id ? { ...p, category_id: e.target.value } : p,
                                        ),
                                      )
                                    }
                                  >
                                    {cats.map((c) => (
                                      <option key={c.category_id} value={c.category_id}>
                                        {c.category}: {c.subcategory} ({c.responsible_department})
                                      </option>
                                    ))}
                                  </select>
                                )}
                              </div>
                            )}
                          </li>
                        )
                      })}
                    </ul>
                  )}
                </div>
              )}
            </section>
          ) : (autoTriage || manualOverride) ? (
          <section className="ai-subcard">
            <div className="ai-stack">
              <label>
                Category {suggested && form.category === suggested ? '(AI suggestion)' : ''}
                <select
                  value={form.category}
                  onChange={(e) => {
                    const val = e.target.value
                    set({
                      category: val,
                      customCategory: val === '__custom__' ? form.customCategory : '',
                    })
                  }}
                >
                  <option value="">Choose a category</option>
                  {cats.map((c) => (
                    <option key={c.category_id} value={c.category_id}>
                      {c.category}: {c.subcategory}
                    </option>
                  ))}
                  <option value="__custom__">Other (write your own)</option>
                </select>
              </label>

              {form.category === '__custom__' && (
                <label>
                  Write your category
                  <input
                    value={form.customCategory}
                    placeholder="e.g. Stray animals, illegal parking, broken manhole cover"
                    onChange={(e) => set({ customCategory: e.target.value })}
                  />
                </label>
              )}

              {cat && (
                <p className="ai-dept-hint">
                  Assigned department: <strong>{cat.responsible_department}</strong> ({cat.subcategory})
                </p>
              )}

              <label>
                Short title
                <input
                  ref={(el) => {
                    fieldRefs.current.title = el
                  }}
                  className={errors.title ? 'is-error' : ''}
                  value={form.title}
                  placeholder="e.g. Broken streetlight near Gate 2"
                  onChange={(e) => {
                    clearError('title')
                    set({ title: e.target.value })
                  }}
                />
                {errors.title && (
                  <span className="ai-field-error" role="alert">
                    {errors.title}
                  </span>
                )}
              </label>
            </div>
          </section>
          ) : null}


          <section className="ai-subcard">
            <div className="ai-card-head">
              <div>
                <h2>Evidence photos (optional)</h2>
                <p className="ai-meta">
                  Upload up to 5 photos (JPEG, PNG, or WebP) to help officers verify the issue faster.
                </p>
              </div>
              <label className="db-tab ai-upload-btn" htmlFor="citizen-evidence-upload">
                + Add photos ({evidenceFiles.length}/5)
                <input
                  id="citizen-evidence-upload"
                  type="file"
                  accept="image/jpeg,image/png,image/webp"
                  multiple
                  className="ai-file-input"
                  onChange={(e) => {
                    const picked = Array.from(e.target.files ?? [])
                    e.target.value = ''
                    if (picked.length === 0) return
                    const rejectedReasons: string[] = []
                    const validPicked = picked.filter((f) => {
                      if (!ALLOWED_EVIDENCE_TYPES.has(f.type.toLowerCase())) {
                        rejectedReasons.push(`${f.name}: only JPEG, PNG, or WebP images are allowed.`)
                        return false
                      }
                      if (f.size <= 0) {
                        rejectedReasons.push(`${f.name}: empty files cannot be uploaded.`)
                        return false
                      }
                      if (f.size > MAX_EVIDENCE_BYTES) {
                        rejectedReasons.push(`${f.name}: exceeds the 5 MB limit.`)
                        return false
                      }
                      return true
                    })
                    const merged = [...evidenceFiles, ...validPicked]
                    const capped = merged.slice(0, MAX_EVIDENCE_FILES)
                    if (merged.length > MAX_EVIDENCE_FILES) {
                      rejectedReasons.push(
                        'Up to 5 photos can be attached per grievance; extra files were skipped.',
                      )
                    }
                    setImageError(rejectedReasons.length > 0 ? rejectedReasons.join(' ') : null)
                    if (validPicked.length === 0) return
                    setEvidenceFiles(capped)
                    setUploadStatus('idle')
                    setUploadError(null)
                    setAnalyzingImages(true)
                    void analyzeIntakeImages(
                      token,
                      capped,
                      form.text.trim() || form.title.trim() || undefined,
                    )
                      .then((res) => {
                        setImageAnalysis(res)
                      })
                      .catch((err) => {
                        setImageError(
                          err instanceof Error
                            ? err.message
                            : 'Image analysis unavailable; your photos will still be attached.',
                        )
                      })
                      .finally(() => {
                        setAnalyzingImages(false)
                      })
                  }}
                />
              </label>
            </div>

            {imageError && (
              <p className="ai-field-error" role="alert">
                {imageError}
              </p>
            )}

            {evidenceFiles.length > 0 && (
              <ul className="ai-evidence-list" aria-label="Selected evidence photos">
                {evidenceFiles.map((file, idx) => {
                  const previewUrl = evidencePreviews[idx]?.url
                  return (
                    <li key={`${file.name}-${file.size}-${idx}`} className="ai-evidence-item">
                      <span style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
                        {previewUrl && (
                          <img
                            src={previewUrl}
                            alt={`Preview of ${file.name}`}
                            style={{
                              width: 52,
                              height: 52,
                              objectFit: 'cover',
                              borderRadius: 6,
                              flexShrink: 0,
                            }}
                          />
                        )}
                        <span>
                          <strong>{file.name}</strong> ({Math.max(1, Math.round(file.size / 1024))} KB)
                        </span>
                      </span>
                      <button
                        type="button"
                        className="ai-link-btn"
                        aria-label={`Remove ${file.name}`}
                        onClick={() => {
                          const next = evidenceFiles.filter((_, i) => i !== idx)
                          setEvidenceFiles(next)
                          setImageError(null)
                          setUploadStatus('idle')
                          setUploadError(null)
                          if (next.length === 0) {
                            setImageAnalysis(null)
                            return
                          }
                          setAnalyzingImages(true)
                          void analyzeIntakeImages(
                            token,
                            next,
                            form.text.trim() || form.title.trim() || undefined,
                          )
                            .then((res) => setImageAnalysis(res))
                            .catch(() => undefined)
                            .finally(() => setAnalyzingImages(false))
                        }}
                      >
                        Remove
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}

            {analyzingImages && <p className="ai-meta">Analyzing uploaded photos…</p>}

            {imageAnalysis && (
              <ul className="ai-verdicts" aria-label="Photo check results">
                {imageAnalysis.items
                  .filter((item) => currentPhotoKeys.has(`${item.filename}|${item.size_bytes}`))
                  .map((item) => {
                    const aiLook = looksAiGenerated(item)
                    const blocked = isBlockingAiImage(item)
                    return (
                      <li key={`${item.filename}-${item.size_bytes}`} className={`ai-verdict ${aiLook ? 'is-ai' : 'is-real'}`}>
                        <span className="ai-verdict-name">{item.filename}</span>
                        <span className="ai-verdict-badge">
                          {aiLook ? 'Looks AI-generated' : 'Looks like a real photo'}
                        </span>
                        {aiLook && (
                          <p className="ai-verdict-note" role={blocked ? 'alert' : undefined}>
                            {blocked
                              ? 'This photo looks AI-generated. Remove it and upload a real photo taken at the site. You cannot submit until it is removed or replaced.'
                              : 'AI-generated images should not be attached. Please upload a real photo of the problem.'}
                          </p>
                        )}
                      </li>
                    )
                  })}
              </ul>
            )}
          </section>

          {/* Continue Button #1 */}
          <div className="ai-step-footer">
            <span className="ai-meta">
              {saved ? `Draft saved at ${saved}` : 'Draft auto-saves locally'}
            </span>
            <button
              type="button"
              className="ai-go"
              disabled={busy || recording || triageBusy}
              onClick={() => {
                if (!autoTriage && !manualOverride) void runAutoTriageFill(true)
                else handleStep1Continue()
              }}
            >
              {busy ? 'Working…' : !autoTriage && !manualOverride ? 'Analyse my complaint' : t.next}
            </button>
          </div>
        </div>
      )}

      {/* ==================== STEP 2 ==================== */}
      {step === 2 && (
        <div className="ai-step-card">
          <section className="ai-subcard" role="region" aria-label="Incident location consent">
            <h2>{t.where}</h2>
            <p className="ai-meta" style={{ fontWeight: 600 }}>
              Are you currently at the location where this incident happened?
            </p>
            <div className="ai-chip-row" style={{ marginTop: '0.5rem' }}>
              <button
                type="button"
                className={sitePresence === 'at_site' ? 'ai-go' : 'db-tab'}
                disabled={locating}
                onClick={useMyLocation}
              >
                {locating ? 'Acquiring GPS location…' : "Yes, I'm at the location"}
              </button>
              <button
                type="button"
                className={sitePresence === 'manual' ? 'ai-go' : 'db-tab'}
                disabled={locating}
                onClick={() => switchToManualLocation()}
              >
                No, I&apos;m somewhere else
              </button>
            </div>
            {gpsError && (
              <div style={{ marginTop: '0.65rem' }}>
                <p className="ai-field-error" role="alert">{gpsError}</p>
                <button
                  type="button"
                  className="db-tab"
                  style={{ marginTop: '0.35rem' }}
                  disabled={locating}
                  onClick={useMyLocation}
                >
                  Retry GPS
                </button>
              </div>
            )}
            {locationSource === 'GPS_AUTO' && gpsLat !== null && gpsLon !== null && (
              <div className="loc-detected-card" role="region" aria-label="GPS coordinates captured" style={{ marginTop: '0.75rem' }}>
                <div className="loc-detected-head">
                  <strong>GPS location captured ({locationSource})</strong>
                  <span className="ai-meta">
                    {gpsLat.toFixed(5)}, {gpsLon.toFixed(5)}
                    {gpsAccuracyM !== null ? ` (±${gpsAccuracyM} m)` : ''}
                  </span>
                </div>
                {found && (
                  <>
                    <p className="loc-detected-full">{found}</p>
                    <p className="ai-meta">
                      Address data {locationAttribution || '© OpenStreetMap contributors'}
                    </p>
                  </>
                )}
                <div className="ai-chip-row" style={{ marginTop: '0.5rem' }}>
                  <button type="button" className="db-tab" disabled={locating} onClick={useMyLocation}>
                    Retry GPS
                  </button>
                  <button type="button" className="db-tab" onClick={() => switchToManualLocation()}>
                    Enter manually instead
                  </button>
                </div>
              </div>
            )}
          </section>

          <section className="ai-subcard">
            <div className="ai-card-head">
              <div>
                <h2>Pin on Map</h2>
                <p className="ai-meta">
                  Optionally adjust the pin on the map if needed.
                </p>
              </div>
            </div>

            <div className="ai-map-wrap">
              <div ref={mapEl} className="ai-map" />
              {stage && (
                <span className="ai-stage-badge" role="status">
                  {stage}
                </span>
              )}
            </div>

            {/* Directly BELOW the map: fetched exact address summary card */}
            {found && (
              <div className="loc-detected-card" role="region" aria-label="Detected location">
                <div className="loc-detected-head">
                  <strong>Detected location</strong>
                  {form.pin && <span className="ai-meta">Pin: {form.pin}</span>}
                </div>
                <p className="loc-detected-full">{found}</p>
                <div className="loc-detected-grid">
                  <span>
                    <em>Area / Locality:</em> {form.locality || 'Not found — enter below'}
                  </span>
                  <span>
                    <em>Street / Road:</em> {form.addr.street || 'Not found — enter below'}
                  </span>
                  <span>
                    <em>Block / Sector:</em> {form.addr.block || 'Optional'}
                  </span>
                  <span>
                    <em>City / Village:</em> {form.addr.city || 'Not found — enter below'}
                  </span>
                  <span>
                    <em>Taluka:</em> {form.taluka || 'Not found — enter below'}
                  </span>
                  <span>
                    <em>District:</em> {form.addr.district || 'Not found — enter below'}
                  </span>
                </div>
                <button
                  type="button"
                  className={`ai-go ${locationAccepted ? 'is-accepted' : ''}`}
                  onClick={() => {
                    setLocationAccepted(true)
                    setMsg('Location accepted! Complete any missing fields below.')
                    detailsRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
                    window.setTimeout(() => setLocationAccepted(false), 1800)
                  }}
                >
                  {locationAccepted ? '✓ Location Selected' : 'Continue with This Location'}
                </button>
              </div>
            )}
          </section>

          <section className="ai-subcard">
            <div className="ai-card-head">
              <h2>{sitePresence === 'at_site' ? 'Address' : 'Enter Address Manually'}</h2>
              {addressComplete && (
                <button type="button" className="ai-pencil" aria-label="Edit address" onClick={() => setEditAddress((v) => !v)}>
                  <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 20h9" /><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z" /></svg>
                </button>
              )}
            </div>
            {addressComplete && !editAddress && (
              <p className="ai-address-summary">
                {[form.addr.street, form.landmark, form.locality, form.taluka].filter(Boolean).join(', ')}
              </p>
            )}
            <p className="ai-meta" hidden={addressComplete && !editAddress}>
              Fields marked * help route your complaint to the exact ward team.
            </p>
            <div className="ai-form-grid" hidden={addressComplete && !editAddress}>
              {ADDRESS_FIELDS.map(({ key: fieldKey, label, placeholder, required }) => (
                <label key={fieldKey}>
                  {label} {required ? '*' : ''}
                  <input
                    ref={(el) => {
                      if (fieldKey === 'street') fieldRefs.current.street = el
                    }}
                    className={errors[fieldKey] ? 'is-error' : ''}
                    value={form.addr[fieldKey] ?? ''}
                    placeholder={placeholder}
                    onChange={(e) => setAddr(fieldKey, e.target.value)}
                  />
                  {errors[fieldKey] && (
                    <span className="ai-field-error" role="alert">
                      {errors[fieldKey]}
                    </span>
                  )}
                </label>
              ))}
              <label>
                Area or locality *
                <input
                  ref={(el) => {
                    fieldRefs.current.locality = el
                  }}
                  className={errors.locality ? 'is-error' : ''}
                  value={form.locality}
                  placeholder="e.g. Anand Nagar / Nanded City Phase 1"
                  onChange={(e) => {
                    clearError('locality')
                    set({ locality: e.target.value })
                  }}
                />
                {errors.locality && (
                  <span className="ai-field-error" role="alert">
                    {errors.locality}
                  </span>
                )}
              </label>
              <label>
                Taluka or tehsil *
                <input
                  ref={(el) => {
                    fieldRefs.current.taluka = el
                  }}
                  className={errors.taluka ? 'is-error' : ''}
                  value={form.taluka}
                  placeholder="e.g. Nanded / Haveli"
                  onChange={(e) => {
                    clearError('taluka')
                    set({ taluka: e.target.value })
                  }}
                />
                {errors.taluka && (
                  <span className="ai-field-error" role="alert">
                    {errors.taluka}
                  </span>
                )}
              </label>
              <label className="ai-span-full">
                Landmark
                <input
                  value={form.landmark}
                  placeholder="e.g. Opposite water tank, near gate 3 or medical store"
                  onChange={(e) => set({ landmark: e.target.value })}
                />
              </label>
            </div>
          </section>


          {/* Continue Button #2 */}
          <div className="ai-step-footer">
            <button type="button" className="db-tab" onClick={() => goToStep(1)}>
              ← Back
            </button>
            <button type="button" className="ai-go" onClick={handleStep2Continue}>
              Review and submit
            </button>
          </div>
        </div>
      )}

      {/* ==================== STEP 3: CHECK & SUBMIT ==================== */}
      {step === 3 && (
        <div className="ai-step-card">
          <div className="ai-review-head">
            <h2>{t.check}</h2>
            <p className="ai-meta">
              Review every detail below before submitting. An officer will review your complaint and
              you can follow its status under Track.
            </p>
          </div>

          <div className="ai-review-grid">
            <div className="ai-review-box">
              <div className="ai-review-box-head">
                <strong>Issue Summary</strong>
                <button type="button" className="ai-link-btn" onClick={() => goToStep(1)}>
                  Edit
                </button>
              </div>
              <dl className="ai-dl">
                <dt>Title</dt>
                <dd>{form.title || '—'}</dd>
                <dt>Category</dt>
                <dd>
                  {cat
                    ? `${cat.category}: ${cat.subcategory}`
                    : hasAiMappedCategory && autoTriage?.category
                      ? `${autoTriage.category}${autoTriage.subcategory ? `: ${autoTriage.subcategory}` : ''}`
                      : 'Not selected'}
                </dd>
                {form.customCategory.trim() && (
                  <>
                    <dt>Custom type</dt>
                    <dd>{form.customCategory}</dd>
                  </>
                )}
                <dt>Department</dt>
                <dd>
                  {cat?.responsible_department ??
                    (hasAiMappedCategory ? autoTriage?.department_name : null) ??
                    'To be assigned'}
                </dd>
                {additionalIssues.length > 0 && (
                  <>
                    <dt>Additional linked issues</dt>
                    <dd>
                      {additionalIssues
                        .map((sec) => {
                          const sc = cats.find((c) => c.category_id === sec.category_id)
                          return `${sec.title || 'Issue'} (${sc?.responsible_department ?? sec.category_id})`
                        })
                        .join('; ')}
                    </dd>
                  </>
                )}
                <dt>Description</dt>
                <dd className="ai-pre">{form.text.trim()}</dd>
                <dt>Evidence photos</dt>
                <dd>
                  {evidenceFiles.length > 0
                    ? `${evidenceFiles.length} photo${evidenceFiles.length > 1 ? 's' : ''} attached`
                    : 'None'}
                </dd>
                {(form.quickTags.length > 0 || form.customFlag.trim()) && (
                  <>
                    <dt>Flags & note</dt>
                    <dd>
                      {[...form.quickTags, form.customFlag.trim()].filter(Boolean).join(', ')}
                    </dd>
                  </>
                )}
              </dl>
            </div>

            <div className="ai-review-box">
              <div className="ai-review-box-head">
                <strong>Location</strong>
                <button type="button" className="ai-link-btn" onClick={() => goToStep(2)}>
                  Edit
                </button>
              </div>
              <dl className="ai-dl">
                <dt>Area / Locality</dt>
                <dd>{form.locality || '—'}</dd>
                <dt>Street / Road</dt>
                <dd>{form.addr.street || '—'}</dd>
                <dt>Block / Sector</dt>
                <dd>{form.addr.block || '—'}</dd>
                <dt>City / Taluka</dt>
                <dd>{[form.addr.city, form.taluka].filter(Boolean).join(', ') || '—'}</dd>
                <dt>District / State</dt>
                <dd>
                  {[form.addr.district, form.addr.state, form.addr.pin].filter(Boolean).join(', ') ||
                    '—'}
                </dd>
                <dt>Landmark</dt>
                <dd>{form.landmark || '—'}</dd>
                {form.pin && (
                  <>
                    <dt>Map Coordinates</dt>
                    <dd>{form.pin}</dd>
                  </>
                )}
              </dl>
            </div>
          </div>

          <div className="ai-review-box">
            <div className="ai-review-box-head">
              <strong>Civic Details</strong>
              <button type="button" className="ai-link-btn" onClick={() => goToStep(2)}>
                Edit
              </button>
            </div>
            <div className="ai-answers-summary">
              {Object.entries(QUESTIONS).map(([k, q]) =>
                form.answers[k] ? (
                  <div key={k} className="ai-answer-chip">
                    <span>{q.label}</span>
                    <strong>{form.answers[k]}</strong>
                  </div>
                ) : null,
              )}
              {Object.values(form.answers).every((v) => !v) && (
                <p className="ai-meta">No optional details selected.</p>
              )}
            </div>
          </div>

          {blockingIssues.length > 0 && (
            <div className="ai-subcard" role="alert" aria-live="polite">
              <p className="ai-field-error" style={{ margin: 0 }}>
                <strong>Complete required items before submitting:</strong>
              </p>
              <ul className="ai-meta" style={{ margin: '0.35rem 0 0', paddingLeft: '1.2rem' }}>
                {blockingIssues.map((issue) => (
                  <li key={issue}>{issue}</li>
                ))}
              </ul>
            </div>
          )}

          {nonBlockingWarnings.length > 0 && (
            <div className="ai-warn" role="status" aria-live="polite">
              <strong>Advisory notice (does not block submission):</strong>
              <ul style={{ margin: '0.35rem 0 0', paddingLeft: '1.2rem' }}>
                {nonBlockingWarnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </div>
          )}

          <label className="ai-check">
            <input
              type="checkbox"
              checked={agreed}
              onChange={(e) => setAgreed(e.target.checked)}
            />
            I confirm these details are accurate and do not include sensitive personal documents.
          </label>

          {msg && (
            <p className="ai-note" role="alert" style={{ marginBottom: '0.75rem' }}>
              {msg} {saved && `Draft saved at ${saved}.`}
            </p>
          )}
          {uploadStatus === 'uploading' && (
            <p className="ai-meta" role="status">
              Uploading incident photos ({evidenceFiles.length})…
            </p>
          )}
          {uploadStatus === 'error' && uploadError && (
            <div className="ai-subcard" role="alert">
              <p className="ai-field-error">{uploadError}</p>
              {pendingSubmittedGrievance && (
                <div className="ai-chip-row" style={{ marginTop: '0.5rem' }}>
                  <button
                    type="button"
                    className="ai-go"
                    disabled={busy}
                    onClick={() => void submit()}
                  >
                    Retry photo upload
                  </button>
                  <button
                    type="button"
                    className="db-tab"
                    disabled={busy}
                    onClick={() => finishSubmittedGrievance(pendingSubmittedGrievance)}
                  >
                    Continue without photos
                  </button>
                </div>
              )}
            </div>
          )}

          {/* Final Confirm & Submit Button */}
          <div className="ai-step-footer">
            <button type="button" className="db-tab" onClick={() => goToStep(2)}>
              ← Back
            </button>
            <button type="button" className="ai-go" disabled={!ready || busy} onClick={submit}>
              {busy ? 'Submitting…' : t.send}
            </button>
          </div>
        </div>
      )}
      </div>

      <aside className="ai-live" aria-label="Your report so far">
        <h2>Your report</h2>
        <ul className="ai-live-check">
          <li data-done={form.text.trim().length >= 15}>
            <span className="ai-live-mark" aria-hidden="true" />
            Problem described
          </li>
          <li data-done={Boolean(cat || hasAiMappedCategory || custom) && form.title.trim().length >= 5}>
            <span className="ai-live-mark" aria-hidden="true" />
            Department chosen
          </li>
          <li data-done={Boolean(form.addr.street.trim() && form.locality.trim() && form.taluka.trim())}>
            <span className="ai-live-mark" aria-hidden="true" />
            Location added
          </li>
          <li data-done={evidenceFiles.length > 0 && blockedAiPhotos.length === 0}>
            <span className="ai-live-mark" aria-hidden="true" />
            Photo of the problem
          </li>
        </ul>
        <p className="ai-meta">A photo is optional, but it helps officers act faster.</p>
      </aside>
    </div>
  )
}

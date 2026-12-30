import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  ApiClientError,
  fetchCitizenGrievanceCommunications,
  fetchCitizenGrievanceDetail,
  fetchCitizenGrievanceHistory,
  fetchMyGrievances,
  submitCitizenFollowUp,
} from '../../api/intakeClient.ts'
import type { CitizenDictionary } from '../../i18n/citizenStrings.ts'
import { resolveExt1String, type Ext1PolicyKey } from '../../i18n/ext1PolicyStrings.ts'
import type { CitizenGrievanceDetail, CitizenHistoryEntry } from '../../types/intake.ts'
import type { CitizenCommunicationPublic, CitizenGrievanceSummary } from '../../types/operations.ts'
import { CitizenHowItWorks } from './CitizenHowItWorks.tsx'
import { getTimelineStepIndex } from './citizenStatus.ts'
import { CitizenTaskProgress } from './CitizenTaskProgress.tsx'
import './tracking.css'

/* [English, Hindi, Marathi] */
const TEXT = {
  title: ['Track a Grievance', 'शिकायत ट्रैक करें', 'तक्रार ट्रॅक करा'],
  lead: ['Monitor your complaints, follow department actions, and verify resolutions.', 'अपनी शिकायतें देखें, विभाग की कार्रवाई और समाधान पर नज़र रखें।', 'तुमच्या तक्रारी, विभागाची कार्यवाही आणि निराकरण पाहा.'],
  report: ['Report an issue', 'समस्या दर्ज करें', 'समस्या नोंदवा'],
  total: ['Total', 'कुल', 'एकूण'],
  active: ['Active', 'सक्रिय', 'सक्रिय'],
  resolved: ['Resolved', 'हल', 'निराकरण झालेले'],
  action: ['Action required', 'आपकी कार्रवाई चाहिए', 'तुमची कृती हवी'],
  overdue: ['Past due date', 'समय सीमा पार', 'मुदत संपलेली'],
  watched: ['Watched', 'पिन की हुई', 'पिन केलेल्या'],
  search: ['Search by ID, title, category or location', 'ID, शीर्षक, श्रेणी या स्थान खोजें', 'ID, शीर्षक, प्रकार किंवा ठिकाण शोधा'],
  sort: ['Sort', 'क्रम', 'क्रम'],
  recent: ['Recently updated', 'हाल में अपडेट', 'अलीकडे अद्यतनित'],
  oldest: ['Oldest', 'सबसे पुरानी', 'सर्वात जुनी'],
  byStatus: ['Status', 'स्थिति', 'स्थिती'],
  export: ['Export CSV', 'CSV डाउनलोड', 'CSV डाउनलोड'],
  refresh: ['Refresh', 'रीफ़्रेश', 'रीफ्रेश'],
  retry: ['Try again', 'फिर कोशिश करें', 'पुन्हा प्रयत्न करा'],
  loadError: ['Could not load your grievances.', 'शिकायतें लोड नहीं हुईं।', 'तक्रारी लोड झाल्या नाहीत.'],
  none: ['You have not submitted any complaint yet.', 'आपने अभी कोई शिकायत दर्ज नहीं की है।', 'तुम्ही अजून तक्रार नोंदवलेली नाही.'],
  noneHint: ['Once you submit one, its status and official updates appear here.', 'दर्ज करने के बाद स्थिति और आधिकारिक अपडेट यहाँ दिखेंगे।', 'नोंदवल्यावर स्थिती आणि अधिकृत माहिती येथे दिसेल.'],
  noMatch: ['No complaint matches this search or filter.', 'इस खोज या फ़िल्टर से कोई शिकायत नहीं मिली।', 'या शोधाशी जुळणारी तक्रार नाही.'],
  lookup: ['Look up this ID', 'यह ID खोजें', 'हा ID शोधा'],
  submitted: ['Submitted', 'दर्ज', 'नोंदवली'],
  updated: ['Last record', 'आखिरी रिकॉर्ड', 'शेवटची नोंद'],
  view: ['View details', 'विवरण देखें', 'तपशील पाहा'],
  fresh: ['New update', 'नया अपडेट', 'नवीन अपडेट'],
  back: ['Back to my grievances', 'मेरी शिकायतों पर वापस', 'माझ्या तक्रारींकडे परत'],
  notFound: ['No grievance with this ID is available to you.', 'इस ID की कोई शिकायत आपके लिए उपलब्ध नहीं है।', 'या ID ची तक्रार तुम्हाला उपलब्ध नाही.'],
  progress: ['Progress', 'प्रगति', 'प्रगती'],
  assigned: ['Assigned', 'सौंपी गई', 'सोपवली'],
  working: ['In progress', 'काम जारी', 'काम सुरू'],
  noRecord: ['No record', 'रिकॉर्ड नहीं', 'नोंद नाही'],
  accountability: ['Who is responsible', 'ज़िम्मेदार कौन', 'जबाबदार कोण'],
  department: ['Department', 'विभाग', 'विभाग'],
  category: ['Category', 'श्रेणी', 'प्रकार'],
  location: ['Location', 'स्थान', 'ठिकाण'],
  priority: ['Priority', 'प्राथमिकता', 'प्राधान्य'],
  latest: ['Latest recorded action', 'नवीनतम दर्ज कार्रवाई', 'नवीनतम नोंदलेली कृती'],
  unavailable: ['Not available yet', 'अभी उपलब्ध नहीं', 'अजून उपलब्ध नाही'],
  due: ['Due date', 'समय सीमा', 'मुदत'],
  left: ['days left', 'दिन बाकी', 'दिवस बाकी'],
  late: ['days past due', 'दिन देरी', 'दिवस उशीर'],
  silent: ['Days since the last record', 'आखिरी रिकॉर्ड के बाद दिन', 'शेवटच्या नोंदीनंतर दिवस'],
  timeline: ['Activity timeline', 'गतिविधि टाइमलाइन', 'घडामोडी'],
  noHistory: ['No activity has been recorded yet.', 'अभी कोई गतिविधि दर्ज नहीं है।', 'अजून घडामोड नोंदलेली नाही.'],
  partial: ['Some records could not be loaded, so this timeline may be incomplete.', 'कुछ रिकॉर्ड लोड नहीं हुए, टाइमलाइन अधूरी हो सकती है।', 'काही नोंदी लोड झाल्या नाहीत.'],
  record: ['Status record', 'स्थिति रिकॉर्ड', 'स्थिती नोंद'],
  message: ['Official message', 'आधिकारिक संदेश', 'अधिकृत संदेश'],
  approved: ['Officer approved', 'अधिकारी द्वारा स्वीकृत', 'अधिकाऱ्याने मंजूर'],
  complaint: ['Your complaint', 'आपकी शिकायत', 'तुमची तक्रार'],
  resolution: ['Resolution recorded by the department', 'विभाग द्वारा दर्ज समाधान', 'विभागाने नोंदलेले निराकरण'],
  copy: ['Copy ID', 'ID कॉपी करें', 'ID कॉपी करा'],
  watch: ['Pin', 'पिन करें', 'पिन करा'],
  unwatch: ['Unpin', 'पिन हटाएँ', 'पिन काढा'],
  download: ['Download case file', 'केस फ़ाइल डाउनलोड', 'केस फाइल डाउनलोड'],
  print: ['Print', 'प्रिंट', 'प्रिंट'],
  calendar: ['Add due date to calendar', 'कैलेंडर में जोड़ें', 'कॅलेंडरमध्ये जोडा'],
  listen: ['Listen', 'सुनें', 'ऐका'],
  stop: ['Stop', 'रोकें', 'थांबा'],
  letter: ['Draft a follow-up letter', 'अनुस्मारक पत्र बनाएँ', 'स्मरणपत्र तयार करा'],
  letterNote: ['This is a draft. It is not sent automatically. Check it, then submit it to the department yourself.', 'यह मसौदा है, अपने आप नहीं भेजा जाता। जाँचकर विभाग को खुद दें।', 'हा मसुदा आहे, आपोआप पाठवला जात नाही.'],
  copyText: ['Copy letter', 'पत्र कॉपी करें', 'पत्र कॉपी करा'],
  copied: ['Copied', 'कॉपी हो गया', 'कॉपी झाले'],
  copyFail: ['Copy failed. Select the text manually.', 'कॉपी नहीं हुआ।', 'कॉपी झाले नाही.'],
  changed: ['A complaint status changed.', 'एक शिकायत की स्थिति बदली।', 'एका तक्रारीची स्थिती बदलली.'],
}
type Key = keyof typeof TEXT
type Lang = 'en' | 'hi' | 'mr'
type Group = 'resolved' | 'action' | 'active'
type Filter = 'all' | Group | 'overdue' | 'watched'
type Sort = 'recent' | 'oldest' | 'status'

interface Case {
  detail: CitizenGrievanceDetail | null
  history: CitizenHistoryEntry[] | null
  comms: CitizenCommunicationPublic[] | null
  missing: boolean
}

const DAY = 86_400_000
const groupOf = (s: string): Group =>
  /^(AUTO_)?RESOLVED$|^CLOSED$/i.test(s) ? 'resolved' : /AWAITING_CITIZEN|CITIZEN_ACTION|INFO_REQUIRED/i.test(s) ? 'action' : 'active'
const nice = (s: string) => s.replace(/_/g, ' ').toLowerCase().replace(/^\w/, (c) => c.toUpperCase())
const time = (iso?: string | null) => (iso ? new Date(iso).getTime() || 0 : 0)
const daysLate = (due: string | null | undefined, status: string, now: number) =>
  due && time(due) && groupOf(status) !== 'resolved' ? Math.ceil((now - time(due)) / DAY) : null
const effectiveDueAt = (d?: CitizenGrievanceDetail | null) =>
  d?.sla?.sla_due_at ?? d?.policy_state?.effective_sla_due_at ?? d?.sla_due_at ?? null

function read<T>(store: 'localStorage' | 'sessionStorage', key: string, fallback: T): T {
  try {
    return JSON.parse(window[store].getItem(key) ?? 'null') ?? fallback
  } catch {
    return fallback
  }
}
function write(store: 'localStorage' | 'sessionStorage', key: string, value: unknown) {
  try {
    window[store].setItem(key, JSON.stringify(value))
  } catch {
    /* storage blocked: the page still works */
  }
}
function save(name: string, body: string, type: string) {
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob([body], { type }))
  a.download = name
  a.click()
  URL.revokeObjectURL(a.href)
}

async function loadCase(token: string, id: string): Promise<Case> {
  let missing = false
  const [detail, history, comms] = await Promise.all([
    fetchCitizenGrievanceDetail(token, id).catch((e: unknown) => {
      missing = e instanceof ApiClientError && e.status === 404
      return null
    }),
    fetchCitizenGrievanceHistory(token, id).then((r) => r.items, () => null),
    fetchCitizenGrievanceCommunications(token, id).then((r) => r.items, () => null),
  ])
  return { detail, history, comms, missing }
}

function eventsOf(c: Case | undefined) {
  return [
    ...(c?.history ?? []).map((h) => ({ key: `h-${h.history_id}`, at: h.created_at, kind: 'record' as const, status: h.to_status, text: h.citizen_summary, extra: h.outcome_summary, approved: false })),
    ...(c?.comms ?? []).map((m) => ({ key: `c-${m.communication_id}`, at: m.delivered_at ?? m.created_at, kind: 'message' as const, status: '', text: m.message_content, extra: null, approved: Boolean(m.approved_at) })),
  ].sort((a, b) => time(b.at) - time(a.at))
}

interface Props {
  token: string
  userName?: string
  t?: CitizenDictionary
  initialGrievanceId?: string | null
  onReport?: () => void
}

export function CitizenGrievanceTracking({ token, userName, initialGrievanceId, onReport }: Props) {
  const { i18n } = useTranslation()
  const rawLang = i18n?.language ?? 'en'
  const code = rawLang.slice(0, 2)
  const lang: Lang = rawLang === 'hi-Latn' ? 'en' : code === 'hi' || code === 'mr' ? code : 'en'
  const s = (k: Key) => TEXT[k][lang === 'hi' ? 1 : lang === 'mr' ? 2 : 0]
  const ext1 = (k: Ext1PolicyKey, params?: Record<string, string | number>) =>
    resolveExt1String(rawLang, k, params)
  const fmt = (iso?: string | null) =>
    time(iso) ? new Intl.DateTimeFormat(`${lang}-IN`, { dateStyle: 'medium', timeStyle: 'short' }).format(time(iso)) : s('unavailable')

  const [list, setList] = useState<CitizenGrievanceSummary[] | null>(null)
  const [cases, setCases] = useState<Record<string, Case>>({})
  const [failed, setFailed] = useState(false)
  const [notice, setNotice] = useState('')
  const [openId, setOpenId] = useState(initialGrievanceId?.trim() ?? '')
  const [view, setView] = useState(() => read<{ q: string; filter: Filter; sort: Sort }>('sessionStorage', 'trk-view', { q: '', filter: 'all', sort: 'recent' }))
  const [watched, setWatched] = useState<string[]>(() => read('localStorage', 'trk-watched', []))
  const [seen, setSeen] = useState<Record<string, number>>(() => read('localStorage', 'trk-seen', {}))
  const [letter, setLetter] = useState('')
  const [speaking, setSpeaking] = useState(false)
  const [now, setNow] = useState(() => Date.now())
  const [followUpValues, setFollowUpValues] = useState<Record<string, string>>({})
  const [followUpBusy, setFollowUpBusy] = useState(false)
  const [followUpMsg, setFollowUpMsg] = useState<string | null>(null)
  const statuses = useRef<Record<string, string>>({})
  const run = useRef(0)

  const load = useCallback(async () => {
    const mine = ++run.current
    try {
      const items = await fetchMyGrievances(token)
      if (mine !== run.current) return
      const changed = items.some((g) => statuses.current[g.grievance_id] && statuses.current[g.grievance_id] !== g.status)
      statuses.current = Object.fromEntries(items.map((g) => [g.grievance_id, g.status]))
      setList(items)
      setNow(Date.now())
      setFailed(false)
      if (changed) setNotice('changed')
      for (let i = 0; i < items.length; i += 4) {
        const part = await Promise.all(items.slice(i, i + 4).map(async (g) => [g.grievance_id, await loadCase(token, g.grievance_id)] as const))
        if (mine !== run.current) return
        setCases((old) => ({ ...old, ...Object.fromEntries(part) }))
      }
    } catch {
      if (mine === run.current) setFailed(true)
    }
  }, [token])

  useEffect(() => {
    const runRef = run
    void Promise.resolve().then(load)
    const id = setInterval(() => document.visibilityState === 'visible' && void load(), 60_000)
    return () => {
      clearInterval(id)
      runRef.current++
    }
  }, [load])

  // An ID that is not in the list (deep link or manual look up)
  useEffect(() => {
    if (!openId || !list || list.some((g) => g.grievance_id === openId) || cases[openId]) return
    let live = true
    void loadCase(token, openId).then((c) => live && setCases((old) => ({ ...old, [openId]: c })))
    return () => {
      live = false
    }
  }, [openId, list, cases, token])

  useEffect(() => write('sessionStorage', 'trk-view', view), [view])
  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => setNotice(''), 3500)
    return () => window.clearTimeout(timer)
  }, [notice])

  useEffect(() => {
    const tick = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(tick)
  }, [])
  useEffect(() => () => window.speechSynthesis?.cancel(), [])

  const lastAt = (id: string, created?: string) => eventsOf(cases[id])[0]?.at ?? created ?? null

  function open(id: string) {
    window.speechSynthesis?.cancel()
    setSpeaking(false)
    setLetter('')
    setNotice('')
    setOpenId(id)
  }
  function back() {
    if (openId) {
      const next = { ...seen, [openId]: Date.now() }
      setSeen(next)
      write('localStorage', 'trk-seen', next)
    }
    open('')
  }
  function toggleWatch(id: string) {
    const next = watched.includes(id) ? watched.filter((x) => x !== id) : [...watched, id]
    setWatched(next)
    write('localStorage', 'trk-watched', next)
  }
  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text)
      setNotice('copied')
    } catch {
      setNotice('copyFail')
    }
  }

  const all = useMemo(() => list ?? [], [list])
  const inFilter = (g: CitizenGrievanceSummary, f: Filter) =>
    f === 'all' ||
    (f === 'overdue' ? (daysLate(effectiveDueAt(cases[g.grievance_id]?.detail), g.status, now) ?? 0) > 0
      : f === 'watched' ? watched.includes(g.grievance_id)
      : groupOf(g.status) === f)

  const q = view.q.trim().toLowerCase()
  const shown = all
    .filter((g) => {
      const d = cases[g.grievance_id]?.detail
      return inFilter(g, view.filter) && (!q || [g.grievance_id, g.title, g.policy_category, d?.broad_location_locality, d?.broad_location_taluka].join(' ').toLowerCase().includes(q))
    })
    .sort((a, b) =>
      view.sort === 'oldest' ? time(a.created_at) - time(b.created_at)
        : view.sort === 'status' ? a.status.localeCompare(b.status)
        : time(lastAt(b.grievance_id, b.created_at)) - time(lastAt(a.grievance_id, a.created_at)))

  function exportCsv() {
    const cell = (v: string) => `"${(/^[=+\-@]/.test(v) ? `'${v}` : v).replace(/"/g, '""')}"`
    const rows = shown.map((g) => {
      const d = cases[g.grievance_id]?.detail
      return [g.grievance_id, g.title, g.policy_category, g.status, g.created_at, d?.policy_department_name ?? '', effectiveDueAt(d) ?? ''].map(cell).join(',')
    })
    save('my-grievances.csv', `\ufeffID,Title,Category,Status,Submitted,Department,Due\n${rows.join('\n')}`, 'text/csv')
  }

  const banner = notice && (
    <p className="trk-note" role="status">{s(notice as Key)}</p>
  )

  /* ---------------- detail view ---------------- */
  if (openId) {
    const c = cases[openId]
    const d = c?.detail
    const summary = all.find((g) => g.grievance_id === openId)
    const events = eventsOf(c)
    const records = c?.history ?? []
    const dueAt = effectiveDueAt(d)
    const late = d ? daysLate(dueAt, d.status, now) : null
    const last = events[0]?.at
    const has = (re: RegExp) => Boolean(d && (re.test(d.status) || records.some((h) => re.test(h.to_status))))
    const stages: [Key, boolean][] = [
      ['submitted', true],
      ['assigned', has(/ASSIGN/i)],
      ['working', has(/PROGRESS|INVESTIG/i)],
      ['resolved', Boolean(d) && groupOf(d!.status) === 'resolved'],
    ]
    const created = summary?.created_at ?? d?.created_at
    const used = dueAt && created && time(dueAt) > time(created)
      ? Math.min(100, Math.max(0, ((now - time(created)) / (time(dueAt) - time(created))) * 100))
      : null

    const facts = () =>
      d
        ? [
            `ID: ${d.grievance_id}`, `Title: ${d.title}`, `Status: ${nice(d.status)}`, `Category: ${d.policy_category}`,
            `Department: ${d.policy_department_name}`, `Location: ${d.broad_location_locality}, ${d.broad_location_taluka}`,
            created && `Submitted: ${fmt(created)}`, dueAt && `Due: ${fmt(dueAt)}`,
          ].filter(Boolean).join('\n')
        : ''

    function downloadCaseFile() {
      if (!d) return
      const rowsHtml = events
        .map(
          (e) =>
            `<tr><td>${fmt(e.at)}</td><td>${e.status ? nice(e.status) : s(e.kind)}</td><td>${e.text.replace(/</g, '&lt;')}</td></tr>`,
        )
        .join('')
      const stepsHtml = stages
        .map(
          ([k, done]) =>
            `<div class="step ${done ? 'done' : ''}">${done ? '✓' : '○'} ${s(k)}</div>`,
        )
        .join('')
      const html = `<!doctype html><html><head><meta charset="utf-8"><title>Case Dossier — ${d.grievance_id}</title>
<style>
  body{font-family:system-ui,-apple-system,sans-serif;color:#141913;background:#f4f6f4;margin:0;padding:28px}
  .sheet{max-width:820px;margin:0 auto;background:#fff;border:1px solid #e3e7e0;border-radius:16px;overflow:hidden}
  .head{background:#141913;color:#fff;padding:24px 28px;display:flex;justify-content:space-between;align-items:center}
  .badge{background:#c8ff2e;color:#141913;font-weight:800;font-size:12px;padding:6px 12px;border-radius:999px;text-transform:uppercase}
  .body{padding:24px 28px;display:grid;gap:20px}
  .grid{display:grid;grid-template-columns:repeat(2,1fr);gap:12px;background:#f9faf8;padding:14px;border-radius:12px;border:1px solid #e3e7e0;font-size:13px}
  .steps{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
  .step{padding:8px 10px;border-radius:10px;background:#f1f3f0;color:#667063;font-size:12px;font-weight:700;text-align:center}
  .step.done{background:#efffc2;color:#141913;border:1px solid #a6f000}
  table{width:100%;border-collapse:collapse;font-size:13px}
  th,td{text-align:left;padding:9px 10px;border-bottom:1px solid #ecefe9;vertical-align:top}
  th{background:#f9faf8;font-size:12px;color:#5f665c}
  .foot{font-size:11px;color:#667063;border-top:1px solid #ecefe9;padding:14px 28px;background:#f9faf8}
  @media print{body{background:#fff;padding:0}.sheet{border:none}}
</style></head><body><div class="sheet">
<div class="head"><div><div style="font-size:12px;opacity:.75">HackFusion 4.0 Citizen Grievance Dossier</div><h1 style="margin:6px 0 4px;font-size:20px">${d.title.replace(/</g, '&lt;')}</h1><div style="font-family:monospace;font-size:12px;opacity:.8">${d.grievance_id}</div></div><span class="badge">${nice(d.status)}</span></div>
<div class="body">
  <div class="grid">
    <div><strong>Category:</strong> ${d.policy_category}</div>
    <div><strong>Department:</strong> ${d.policy_department_name || s('unavailable')}</div>
    <div><strong>Location:</strong> ${[d.broad_location_locality, d.broad_location_taluka].filter(Boolean).join(', ') || s('unavailable')}</div>
    <div><strong>Priority:</strong> ${d.priority ? nice(d.priority) : s('unavailable')}</div>
    <div><strong>Submitted:</strong> ${fmt(created)}</div>
    <div><strong>Due date (SLA):</strong> ${dueAt ? fmt(dueAt) : s('unavailable')}</div>
  </div>
  <div class="steps">${stepsHtml}</div>
  <div><strong>Complaint Details</strong><p style="white-space:pre-wrap;font-size:13px;line-height:1.5">${d.complaint_text.replace(/</g, '&lt;')}</p></div>
  <div><strong>Activity Timeline</strong><table><thead><tr><th>Date &amp; Time</th><th>Status / Type</th><th>Summary</th></tr></thead><tbody>${rowsHtml || '<tr><td colspan="3">No activity recorded yet.</td></tr>'}</tbody></table></div>
</div>
<div class="foot">Generated on ${new Date().toLocaleString()} from live authenticated portal records. Use Ctrl+P / Save as PDF to archive.</div>
</div></body></html>`
      save(`${d.grievance_id}-dossier.html`, html, 'text/html;charset=utf-8')
    }

    function listen() {
      if (!d || !window.speechSynthesis) return
      window.speechSynthesis.cancel()
      if (speaking) return setSpeaking(false)
      const name = userName?.trim() || 'Citizen'
      const dueNote = dueAt
        ? late !== null && late > 0
          ? ` This complaint is currently ${late} days past its due date. You can also draft a follow-up letter below.`
          : ` The current target due date is ${fmt(dueAt)}.`
        : ''
      const brief =
        groupOf(d.status) === 'resolved'
          ? `Namaste ${name}. Good news regarding "${d.title}". Your complaint under ID ${d.grievance_id} is marked as ${nice(d.status)}.${d.resolution_summary ? ` Summary: ${d.resolution_summary}.` : ''}`
          : `Namaste ${name}. We understand your concern regarding "${d.title}". Your complaint is registered successfully under ID ${d.grievance_id} with status ${nice(d.status)} and is being evaluated by our officers.${events[0]?.text ? ` Latest recorded update: ${events[0].text}.` : ''}${dueNote} You can track live updates anytime in the Track Grievance section.`
      const u = new SpeechSynthesisUtterance(brief)
      u.lang = `${lang}-IN`
      u.onend = () => setSpeaking(false)
      setSpeaking(true)
      window.speechSynthesis.speak(u)
    }

    function calendar() {
      if (!dueAt || !d) return
      const stamp = (v: number) => new Date(v).toISOString().replace(/[-:]|\.\d{3}/g, '')
      const due = time(dueAt)
      const title = `Grievance ${d.grievance_id} due`.replace(/[\\;,]/g, ' ')
      save(
        `${d.grievance_id}.ics`,
        [
          'BEGIN:VCALENDAR',
          'VERSION:2.0',
          'PRODID:-//HackFusion//Citizen//EN',
          'BEGIN:VEVENT',
          `UID:${d.grievance_id}@citizen`,
          `DTSTAMP:${stamp(Date.now())}`,
          `DTSTART:${stamp(due)}`,
          `DTEND:${stamp(due + 1_800_000)}`,
          `SUMMARY:${title}`,
          'END:VEVENT',
          'END:VCALENDAR',
        ].join('\r\n'),
        'text/calendar',
      )
    }

    function draftLetter() {
      if (!d) return
      setLetter(
        `To,\nThe Officer in charge,\n${d.policy_department_name}\n\nSubject: Follow-up on grievance ${d.grievance_id}\n\nRespected Sir/Madam,\n\nMy complaint "${d.title}" is past its due date of ${fmt(dueAt)}. Its current status is ${nice(d.status)}.${last ? ` The last record is dated ${fmt(last)}.` : ''}\n\nI request an update on the action taken and the expected date of resolution.\n\nThank you.\n\nComplaint details:\n${facts()}`,
      )
    }

    return (
      <section className="trk" aria-labelledby="trk-h">
        <button type="button" className="trk-btn trk-hide-print" onClick={back}>← {s('back')}</button>
        {banner}
        {!c && <div className="trk-skel" aria-busy="true" />}
        {c && !d && (
          <div className="trk-card" role="alert">
            <h1 id="trk-h">{openId}</h1>
            <p>{c.missing ? s('notFound') : s('loadError')}</p>
            {!c.missing && (
              <button type="button" className="trk-btn" onClick={() => void loadCase(token, openId).then((n) => setCases((o) => ({ ...o, [openId]: n })))}>{s('retry')}</button>
            )}
          </div>
        )}
        {d && (
          <>
            <header className="trk-card trk-case">
              <div>
                <code>{d.grievance_id}</code>
                <h1 id="trk-h">{d.title}</h1>
                <span className="trk-pill" data-group={groupOf(d.status)}>{nice(d.status)}</span>
              </div>
              <div className="trk-row trk-hide-print">
                <button type="button" className="trk-btn" onClick={() => void copy(d.grievance_id)}>{s('copy')}</button>
                <button type="button" className="trk-btn" aria-pressed={watched.includes(openId)} onClick={() => toggleWatch(openId)}>{s(watched.includes(openId) ? 'unwatch' : 'watch')}</button>
                <button type="button" className="trk-btn" onClick={downloadCaseFile}>{s('download')}</button>
                {'speechSynthesis' in window && (
                  <button type="button" className={`trk-btn ${speaking ? 'trk-speaking' : ''}`} onClick={listen}>
                    {s(speaking ? 'stop' : 'listen')}
                  </button>
                )}
              </div>
            </header>

            <CitizenTaskProgress token={token} grievanceId={openId} lang={lang} />

            {d.linked_tasks && d.linked_tasks.length > 0 && (
              <section className="trk-card" aria-label="Linked department issues">
                <h2>Linked Department Issues ({d.linked_tasks.length})</h2>
                <ul style={{ listStyle: 'none', padding: 0, margin: '0.5rem 0 0', display: 'grid', gap: '0.5rem' }}>
                  {d.linked_tasks.map((lt) => (
                    <li
                      key={lt.subtask_id}
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        gap: '0.75rem',
                        padding: '0.5rem 0.65rem',
                        borderRadius: 6,
                        background: 'rgba(255,255,255,0.04)',
                      }}
                    >
                      <span>
                        <strong>{lt.title}</strong>
                        <span className="trk-muted" style={{ display: 'block', fontSize: '0.84rem' }}>
                          {lt.department_name}
                          {lt.due_at ? ` · Due ${lt.due_at.slice(0, 10)}` : ''}
                        </span>
                      </span>
                      <span className="trk-pill">{nice(lt.status)}</span>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {d.policy_state && d.policy_state.missing_required_fields.length > 0 && (
              <div className="trk-card trk-hide-print" role="region" aria-label={ext1('followUpFormAriaLabel')}>
                <h2>{ext1('followUpHeading', { version: d.policy_state.effective_policy_version_code })}</h2>
                <p className="trk-muted">
                  {ext1('followUpLead')}
                </p>
                <div style={{ display: 'grid', gap: '0.75rem', marginTop: '0.75rem' }}>
                  {d.policy_state.missing_required_fields.map((fld) => (
                    <label key={fld.field_id} style={{ display: 'grid', gap: '0.3rem', fontSize: '0.88rem' }}>
                      <span>
                        <strong>{fld.prompt}</strong>{' '}
                        <span className="trk-muted">({fld.type}{fld.constraint ? `: ${fld.constraint}` : ''})</span>
                      </span>
                      {fld.type === 'boolean' ? (
                        <select
                          aria-label={fld.prompt}
                          value={followUpValues[fld.field_id] ?? ''}
                          onChange={(e) =>
                            setFollowUpValues((prev) => ({ ...prev, [fld.field_id]: e.target.value }))
                          }
                        >
                          <option value="">{ext1('selectPlaceholder')}</option>
                          <option value="true">{ext1('booleanYes')}</option>
                          <option value="false">{ext1('booleanNo')}</option>
                        </select>
                      ) : fld.type === 'enum' ? (
                        <select
                          aria-label={fld.prompt}
                          value={followUpValues[fld.field_id] ?? ''}
                          onChange={(e) =>
                            setFollowUpValues((prev) => ({ ...prev, [fld.field_id]: e.target.value }))
                          }
                        >
                          <option value="">{ext1('selectPlaceholder')}</option>
                          {fld.constraint
                            .split('|')
                            .filter(Boolean)
                            .map((opt) => (
                              <option key={opt} value={opt}>
                                {opt}
                              </option>
                            ))}
                        </select>
                      ) : (
                        <input
                          aria-label={fld.prompt}
                          type={fld.type === 'integer' ? 'number' : 'text'}
                          value={followUpValues[fld.field_id] ?? ''}
                          onChange={(e) =>
                            setFollowUpValues((prev) => ({ ...prev, [fld.field_id]: e.target.value }))
                          }
                        />
                      )}
                    </label>
                  ))}
                  {followUpMsg && <p className="trk-warn" role="status">{followUpMsg}</p>}
                  <div>
                    <button
                      type="button"
                      className="trk-btn"
                      disabled={followUpBusy}
                      onClick={() => {
                        const missing = d.policy_state?.missing_required_fields ?? []
                        const payloadAnswers: Record<string, unknown> = {}
                        for (const fld of missing) {
                          const raw = (followUpValues[fld.field_id] ?? '').trim()
                          if (!raw) continue
                          if (fld.type === 'boolean') {
                            payloadAnswers[fld.field_id] = raw === 'true'
                          } else if (fld.type === 'integer') {
                            payloadAnswers[fld.field_id] = Number(raw)
                          } else {
                            payloadAnswers[fld.field_id] = raw
                          }
                        }
                        if (Object.keys(payloadAnswers).length === 0) {
                          setFollowUpMsg(ext1('followUpMinOneError'))
                          return
                        }
                        setFollowUpBusy(true)
                        setFollowUpMsg(null)
                        const idemKey = `fu-${d.grievance_id}-${Date.now()}`
                        void submitCitizenFollowUp(token, d.grievance_id, payloadAnswers, idemKey)
                          .then(async (res) => {
                            setFollowUpValues({})
                            setFollowUpMsg(
                              res.completed
                                ? ext1('followUpSavedComplete')
                                : ext1('followUpSavedPartial'),
                            )
                            const refreshed = await loadCase(token, d.grievance_id)
                            setCases((old) => ({ ...old, [d.grievance_id]: refreshed }))
                          })
                          .catch((err: unknown) => {
                            setFollowUpMsg(
                              err instanceof Error ? err.message : ext1('followUpSaveFailed'),
                            )
                          })
                          .finally(() => setFollowUpBusy(false))
                      }}
                    >
                      {followUpBusy ? ext1('followUpSaving') : ext1('followUpSubmit')}
                    </button>
                  </div>
                </div>
              </div>
            )}

            {/* Alternating Vertical Glowing Timeline */}
            <div className="trk-card">
              <h2>{s('timeline')}</h2>
              {(!c.history || !c.comms) && <p className="trk-warn">{s('partial')}</p>}
              <ol className="trk-vtimeline">
                {stages.map(([k, done], idx) => {
                  const stageEvents = events.filter((e) =>
                    k === 'submitted'
                      ? /SUBMIT/i.test(e.status) || idx === 0 && records.length === 0
                      : k === 'assigned'
                        ? /ASSIGN/i.test(e.status)
                        : k === 'working'
                          ? /PROGRESS|INVESTIG/i.test(e.status)
                          : groupOf(e.status) === 'resolved',
                  )
                  const latestForStage = stageEvents[0]
                  const isCurrent = done && !stages.slice(idx + 1).some(([, laterDone]) => laterDone)
                  return (
                    <li
                      key={k}
                      className={`trk-vt-item ${idx % 2 === 0 ? 'is-left' : 'is-right'} ${done ? 'is-done' : ''} ${isCurrent ? 'is-current' : ''}`}
                    >
                      <span className="trk-vt-dot" aria-hidden="true" />
                      <div className="trk-vt-card">
                        <div className="trk-row">
                          <strong>{s(k)}</strong>
                          <span className="trk-tag">{done ? (isCurrent ? 'Current' : 'Done') : s('noRecord')}</span>
                        </div>
                        {latestForStage ? (
                          <>
                            <time dateTime={latestForStage.at}>{fmt(latestForStage.at)}</time>
                            <p>{latestForStage.text}</p>
                          </>
                        ) : (
                          <p className="trk-muted">{done ? fmt(created) : 'Waiting for backend update.'}</p>
                        )}
                      </div>
                    </li>
                  )
                })}
              </ol>
            </div>

            {/* Live Due Date Card — directly before Your Complaint */}
            {dueAt && (() => {
              const diffMs = time(dueAt) - now
              const absSec = Math.floor(Math.abs(diffMs) / 1000)
              const dd = Math.floor(absSec / 86400)
              const hh = Math.floor((absSec % 86400) / 3600)
              const mm = Math.floor((absSec % 3600) / 60)
              const ss = absSec % 60
              const isResolved = groupOf(d.status) === 'resolved'
              const isOverdue = !isResolved && (d.sla ? d.sla.is_overdue : diffMs < 0)
              const slaDays = d.sla?.sla_days ?? d.policy_state?.effective_sla_days ?? d.policy_sla_days
              const snapshotLabel = d.sla?.based_on_policy_snapshot
                ? d.sla.policy_version_code
                  ? ext1('slaSnapshotLabel', { version: d.sla.policy_version_code, days: slaDays })
                  : ext1('slaSnapshotNoVersionLabel', { days: slaDays })
                : d.policy_state
                  ? ext1('slaSnapshotLabel', {
                      version: d.policy_state.effective_policy_version_code,
                      days: slaDays,
                    })
                  : ext1('slaLegacyLabel', { days: slaDays })
              return (
                <div className={`trk-card trk-sla-live ${isOverdue ? 'is-overdue' : ''}`}>
                  <div className="trk-row" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
                    <div>
                      <h2 style={{ marginBottom: '0.2rem' }}>{s('due')}</h2>
                      <p className="trk-muted">{fmt(dueAt)}</p>
                      <p className="trk-muted" style={{ fontSize: '0.8rem', marginTop: '0.15rem' }}>
                        {snapshotLabel}
                      </p>
                    </div>
                    <div className="trk-sla-clock" aria-live="polite" aria-label={ext1('slaClockAriaLabel')}>
                      {isResolved ? (
                        <strong>{nice(d.status)}</strong>
                      ) : (
                        <>
                          {ext1(isOverdue ? 'slaOverduePrefix' : 'slaRemainingPrefix')}
                          <strong>{dd}d {String(hh).padStart(2, '0')}h {String(mm).padStart(2, '0')}m {String(ss).padStart(2, '0')}s</strong>
                        </>
                      )}
                    </div>
                  </div>
                  {used !== null && (
                    <div className="trk-sla-track">
                      <div className="trk-sla-fill" style={{ width: `${used}%` }} />
                    </div>
                  )}
                  <div className="trk-row trk-hide-print">
                    <button type="button" className="trk-btn" onClick={calendar}>{s('calendar')}</button>
                    {isOverdue && (
                      <button type="button" className="trk-btn trk-primary" onClick={draftLetter}>{s('letter')}</button>
                    )}
                  </div>
                </div>
              )
            })()}

            {letter && (
              <div className="trk-card trk-hide-print">
                <p className="trk-warn">{s('letterNote')}</p>
                <textarea rows={14} value={letter} aria-label={s('letter')} onChange={(e) => setLetter(e.target.value)} />
                <button type="button" className="trk-btn trk-primary" onClick={() => void copy(letter)}>{s('copyText')}</button>
              </div>
            )}

            <div className="trk-card">
              <h2>{s('complaint')}</h2>
              <p className="trk-pre">{d.complaint_text}</p>
              {d.resolution_summary && (
                <>
                  <h2>{s('resolution')}</h2>
                  <p className="trk-pre">{d.resolution_summary}</p>
                </>
              )}
            </div>
          </>
        )}
      </section>
    )
  }

  /* ---------------- overview ---------------- */
  return (
    <section className="trk" aria-labelledby="trk-h">
      <header className="trk-row trk-head">
        <div>
          <h1 id="trk-h">{s('title')}</h1>
          <p className="trk-muted">{s('lead')}</p>
        </div>
        {onReport && <button type="button" className="trk-btn trk-primary" onClick={onReport}>{s('report')}</button>}
      </header>
      {banner}
      {failed && (
        <div className="trk-card" role="alert">
          <p>{s('loadError')}</p>
          <button type="button" className="trk-btn" onClick={() => void load()}>{s('retry')}</button>
        </div>
      )}
      {!list && !failed && <div className="trk-skel" aria-busy="true" />}
      {list && list.length === 0 && (
        <div className="trk-card trk-empty">
          <h2>{s('none')}</h2>
          <p className="trk-muted">{s('noneHint')}</p>
          {onReport && <button type="button" className="trk-btn trk-primary" onClick={onReport}>{s('report')}</button>}
          <CitizenHowItWorks lang={lang} />
        </div>
      )}
      {list && list.length > 0 && (
        <>
          <div className="trk-stats">
            {(['all', 'active', 'resolved', 'action', 'overdue', 'watched'] as const).map((f) => (
              <button key={f} type="button" aria-pressed={view.filter === f} onClick={() => setView({ ...view, filter: f })}>
                <strong>{all.filter((g) => inFilter(g, f)).length}</strong>
                <span>{s(f === 'all' ? 'total' : f)}</span>
              </button>
            ))}
          </div>
          <div className="trk-row">
            <input type="search" className="trk-search" value={view.q} placeholder={s('search')} aria-label={s('search')} onChange={(e) => setView({ ...view, q: e.target.value })} />
            <select aria-label={s('sort')} value={view.sort} onChange={(e) => setView({ ...view, sort: e.target.value as Sort })}>
              <option value="recent">{s('recent')}</option>
              <option value="oldest">{s('oldest')}</option>
              <option value="status">{s('byStatus')}</option>
            </select>
            <button type="button" className="trk-btn" onClick={() => void load()}>{s('refresh')}</button>
            <button type="button" className="trk-btn" disabled={!shown.length} onClick={exportCsv}>{s('export')}</button>
          </div>
          {shown.length === 0 && (
            <div className="trk-card">
              <p>{s('noMatch')}</p>
              {view.q.trim() && <button type="button" className="trk-btn" onClick={() => open(view.q.trim())}>{s('lookup')}</button>}
            </div>
          )}
          <ul className="trk-grid">
            {shown.map((g) => {
              const d = cases[g.grievance_id]?.detail
              const last = lastAt(g.grievance_id)
              const late = daysLate(effectiveDueAt(d), g.status, now)
              const fresh = seen[g.grievance_id] ? time(last) > seen[g.grievance_id] : false
              return (
                <li key={g.grievance_id}>
                  <button type="button" className="trk-card trk-item" onClick={() => open(g.grievance_id)}>
                    <span className="trk-row">
                      <span className="trk-pill" data-group={groupOf(g.status)}>{nice(g.status)}</span>
                      {fresh && <span className="trk-tag">{s('fresh')}</span>}
                      {(late ?? 0) > 0 && <span className="trk-tag trk-red">{late} {s('late')}</span>}
                    </span>
                    <strong>{g.title}</strong>
                    <span className="trk-rail" aria-hidden="true">
                      {[0, 1, 2, 3].map((i) => (
                        <i key={i} data-on={i <= getTimelineStepIndex(g.status)} />
                      ))}
                    </span>
                    <code>{g.grievance_id}</code>
                    <span>{[g.policy_category, d?.policy_department_name].filter(Boolean).join(', ')}</span>
                    {d && <span>{[d.broad_location_locality, d.broad_location_taluka].filter(Boolean).join(', ')}</span>}
                    <span className="trk-muted">{s('submitted')}: {fmt(g.created_at)}</span>
                    {last && <span className="trk-muted">{s('updated')}: {fmt(last)}</span>}
                    <span className="trk-link">{s('view')}</span>
                  </button>
                </li>
              )
            })}
          </ul>
        </>
      )}
    </section>
  )
}
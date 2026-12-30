import { useEffect, useState } from 'react'
import {
  fetchLatestRepairVerification,
  fetchRepairReviewQueue,
  reviewRepairVerification,
  runRepairVerification,
  uploadRepairPhoto,
  type GrievanceEvidenceRecord,
  type RepairVerification,
  type RepairVerificationCheck,
} from '../../api/operationsClient.ts'
import { Button, Textarea, useToast } from '../ui/index.ts'

interface RepairProofPanelProps {
  token: string
  grievanceId: string
  evidence: GrievanceEvidenceRecord[]
  onEvidenceAdded: (rec: GrievanceEvidenceRecord) => void
}

const GROUPS: Array<{ outcome: RepairVerificationCheck['outcome']; title: string; empty: string }> = [
  { outcome: 'MATCH', title: 'What matched', empty: 'Nothing could be confirmed yet.' },
  { outcome: 'SUSPICIOUS', title: 'What looks suspicious', empty: 'Nothing looked suspicious.' },
  { outcome: 'UNCERTAIN', title: 'What remains uncertain', empty: 'Nothing is left uncertain.' },
]

const STATUS_TEXT: Record<RepairVerification['status'], string> = {
  CONSISTENT: 'Consistent with a real repair',
  NEEDS_MORE_EVIDENCE: 'More evidence needed',
  NEEDS_REVIEW: 'Held for senior review',
}

function stageOf(ev: GrievanceEvidenceRecord): 'BEFORE' | 'AFTER' | null {
  const d = ev.description ?? ''
  if (d.startsWith('[BEFORE]')) return 'BEFORE'
  if (d.startsWith('[AFTER]')) return 'AFTER'
  return null
}

function ResultView({ result }: { result: RepairVerification }) {
  return (
    <div className="repair-result" data-status={result.status}>
      <p>
        <strong>{STATUS_TEXT[result.status]}.</strong> {result.summary}
      </p>
      {result.change_summary && (
        <p>
          <strong>What appears to have changed:</strong> {result.change_summary}
        </p>
      )}
      {GROUPS.map((g) => {
        const items = result.checks.filter((c) => c.outcome === g.outcome)
        return (
          <div key={g.outcome} className="repair-group" data-outcome={g.outcome}>
            <h4 style={{ margin: '0.5rem 0 0.2rem', fontSize: '0.9rem' }}>{g.title}</h4>
            {items.length === 0 ? (
              <p style={{ margin: 0, fontSize: '0.84rem' }}>{g.empty}</p>
            ) : (
              <ul style={{ margin: 0, paddingInlineStart: '1.1rem', fontSize: '0.84rem' }}>
                {items.map((c) => (
                  <li key={c.check}>
                    <strong>{c.label}:</strong> {c.detail}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )
      })}
      {result.review_decision && (
        <p style={{ fontSize: '0.84rem' }}>
          <strong>
            Reviewed: {result.review_decision === 'ACCEPTED' ? 'accepted' : 'more evidence requested'}.
          </strong>{' '}
          {result.review_note}
        </p>
      )}
      {result.holds_resolution && result.hold_reason && (
        <p role="status" style={{ fontSize: '0.84rem' }}>
          {result.hold_reason}
        </p>
      )}
      <p style={{ fontSize: '0.78rem', opacity: 0.8 }}>{result.disclaimer}</p>
    </div>
  )
}

export function RepairProofPanel({ token, grievanceId, evidence, onEvidenceAdded }: RepairProofPanelProps) {
  const { pushToast } = useToast()
  const [result, setResult] = useState<RepairVerification | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [queue, setQueue] = useState<RepairVerification[] | null>(null)
  const [reviewNote, setReviewNote] = useState('')

  useEffect(() => {
    void fetchLatestRepairVerification(token, grievanceId)
      .then(setResult)
      .catch(() => setResult(null))
  }, [token, grievanceId])

  const before = evidence.find((e) => stageOf(e) === 'BEFORE')
  const after = evidence.find((e) => stageOf(e) === 'AFTER')

  const upload = (file: File | undefined, stage: 'BEFORE' | 'AFTER') => {
    if (!file) return
    setBusy(true)
    setError(null)
    void uploadRepairPhoto(token, grievanceId, file, stage)
      .then((rec) => {
        onEvidenceAdded(rec)
        pushToast({ title: `${stage === 'BEFORE' ? 'Before' : 'After'} photo uploaded`, tone: 'success' })
      })
      .catch((e) => setError(e instanceof Error ? e.message : 'Upload failed.'))
      .finally(() => setBusy(false))
  }

  const check = () => {
    setBusy(true)
    setError(null)
    void runRepairVerification(token, grievanceId)
      .then(setResult)
      .catch((e) => setError(e instanceof Error ? e.message : 'The check could not run.'))
      .finally(() => setBusy(false))
  }

  const loadQueue = () => {
    setError(null)
    void fetchRepairReviewQueue(token)
      .then((r) => setQueue(r.items))
      .catch((e) => setError(e instanceof Error ? e.message : 'The queue could not load.'))
  }

  const decide = (v: RepairVerification, decision: 'ACCEPTED' | 'MORE_EVIDENCE_REQUESTED') => {
    if (reviewNote.trim().length < 5) {
      setError('Add a note of at least 5 characters before deciding.')
      return
    }
    setBusy(true)
    setError(null)
    void reviewRepairVerification(token, v.verification_id, decision, reviewNote.trim())
      .then((updated) => {
        setQueue((q) => (q ? q.filter((x) => x.verification_id !== updated.verification_id) : q))
        if (updated.grievance_id === grievanceId) setResult(updated)
        setReviewNote('')
        pushToast({ title: 'Review saved', tone: 'success' })
      })
      .catch((e) => setError(e instanceof Error ? e.message : 'The review could not be saved.'))
      .finally(() => setBusy(false))
  }

  return (
    <section
      aria-label="Repair proof"
      style={{ marginBottom: '1.25rem', paddingBottom: '1rem', borderBottom: '1px solid var(--color-divider)' }}
    >
      <h3 style={{ margin: '0 0 0.25rem', fontSize: '1rem' }}>Repair proof</h3>
      <p style={{ margin: '0 0 0.5rem', fontSize: '0.84rem' }}>
        Upload a before and an after photo taken on site. The check compares them with the complaint, the
        location and the time. It can only flag doubts for a person to review. It never rejects a repair.
      </p>
      <div className="stack">
        <label style={{ fontSize: '0.84rem' }}>
          Before photo {before ? `(${before.original_filename})` : '(none yet)'}
          <input
            type="file"
            aria-label="Upload before photo"
            accept=".jpg,.jpeg,.png"
            disabled={busy}
            onChange={(e) => {
              upload(e.target.files?.[0], 'BEFORE')
              e.target.value = ''
            }}
          />
        </label>
        <label style={{ fontSize: '0.84rem' }}>
          After photo {after ? `(${after.original_filename})` : '(none yet)'}
          <input
            type="file"
            aria-label="Upload after photo"
            accept=".jpg,.jpeg,.png"
            disabled={busy}
            onChange={(e) => {
              upload(e.target.files?.[0], 'AFTER')
              e.target.value = ''
            }}
          />
        </label>
        <div>
          <Button onClick={check} disabled={busy || !after}>
            {busy ? 'Working…' : 'Check repair'}
          </Button>
        </div>
        {error && (
          <p role="alert" style={{ margin: 0, fontSize: '0.84rem' }}>
            {error}
          </p>
        )}
        {result && <ResultView result={result} />}

        <details onToggle={(e) => e.currentTarget.open && queue === null && loadQueue()}>
          <summary>Senior review queue</summary>
          {queue === null ? (
            <p style={{ fontSize: '0.84rem' }}>Loading…</p>
          ) : queue.length === 0 ? (
            <p style={{ fontSize: '0.84rem' }}>No repair checks are waiting for review.</p>
          ) : (
            <>
              <Textarea
                label="Review note (required)"
                value={reviewNote}
                onChange={(e) => setReviewNote(e.target.value)}
              />
              {queue.map((v) => (
                <div key={v.verification_id} style={{ marginTop: '0.75rem' }}>
                  <p style={{ margin: 0, fontSize: '0.84rem' }}>
                    <strong>Complaint {v.grievance_id.slice(0, 8)}</strong>
                  </p>
                  <ResultView result={v} />
                  <Button onClick={() => decide(v, 'ACCEPTED')} disabled={busy}>
                    Accept evidence
                  </Button>{' '}
                  <Button
                    variant="secondary"
                    onClick={() => decide(v, 'MORE_EVIDENCE_REQUESTED')}
                    disabled={busy}
                  >
                    Ask for more evidence
                  </Button>
                </div>
              ))}
            </>
          )}
        </details>
      </div>
    </section>
  )
}

import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import {
  getActivePolicyRules,
  PolicyImportValidationError,
  updatePolicyCategoryRule,
  type PolicyCategoryRuleItem,
  type PolicyRuleDepartmentOption,
  type PolicyRuleFieldOption,
  type PolicyRuleLocalOverrideItem,
  type PolicyValidationErrorItem,
} from '../../api/adminClient.ts'
import { formatIsoDate } from './adminUtils.ts'

interface AdminDirectRuleEditorProps {
  token: string
  refreshSignal?: string
  onPolicyChanged?: () => void
}

function splitEscalationHours(raw: string | null): [string, string] {
  if (!raw || !raw.includes('|')) return ['', '']
  const [sup, sen] = raw.split('|')
  return [(sup ?? '').trim(), (sen ?? '').trim()]
}

export function AdminDirectRuleEditor({
  token,
  refreshSignal,
  onPolicyChanged,
}: AdminDirectRuleEditorProps) {
  const [categories, setCategories] = useState<PolicyCategoryRuleItem[]>([])
  const [availableFields, setAvailableFields] = useState<PolicyRuleFieldOption[]>([])
  const [departments, setDepartments] = useState<PolicyRuleDepartmentOption[]>([])
  const [supportedTalukas, setSupportedTalukas] = useState<string[]>([])
  const [lastUpdatedAt, setLastUpdatedAt] = useState<string | null>(null)

  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [search, setSearch] = useState('')
  const [selectedId, setSelectedId] = useState<string | null>(null)

  // Editable form state synced from selected category
  const [slaDays, setSlaDays] = useState('1')
  const [requiredFields, setRequiredFields] = useState<string[]>([])
  const [evidenceMode, setEvidenceMode] = useState<'' | 'before_after' | 'officer_note'>('')
  const [requireHumanReview, setRequireHumanReview] = useState(true)
  const [autoResolutionAllowed, setAutoResolutionAllowed] = useState(false)
  const [supervisorHours, setSupervisorHours] = useState('')
  const [seniorHours, setSeniorHours] = useState('')
  const [policyNote, setPolicyNote] = useState('')
  const [localOverrides, setLocalOverrides] = useState<PolicyRuleLocalOverrideItem[]>([])

  const [saving, setSaving] = useState(false)
  const [successMsg, setSuccessMsg] = useState('')
  const [errorMsg, setErrorMsg] = useState('')
  const [validationErrors, setValidationErrors] = useState<PolicyValidationErrorItem[]>([])

  const syncFormFromCategory = useCallback((cat: PolicyCategoryRuleItem) => {
    setSlaDays(String(cat.sla_days))
    setRequiredFields([...cat.required_fields])
    setEvidenceMode(
      cat.evidence_mode === 'before_after' || cat.evidence_mode === 'officer_note'
        ? cat.evidence_mode
        : '',
    )
    setRequireHumanReview(cat.requires_human_review)
    setAutoResolutionAllowed(cat.auto_resolution_allowed)
    const [sup, sen] = splitEscalationHours(cat.escalation_hours)
    setSupervisorHours(sup)
    setSeniorHours(sen)
    setPolicyNote(cat.policy_note)
    setLocalOverrides(cat.local_overrides.map((ov) => ({ ...ov })))
  }, [])

  const loadRules = useCallback(
    async (preserveSelectionId?: string | null) => {
      setLoading(true)
      setLoadError('')
      try {
        const res = await getActivePolicyRules(token)
        setCategories(res.categories)
        setAvailableFields(res.available_fields)
        setDepartments(res.departments)
        setSupportedTalukas(res.supported_talukas)
        setLastUpdatedAt(res.last_updated_at)

        const targetId = preserveSelectionId ?? selectedId
        const match =
          (targetId ? res.categories.find((c) => c.category_id === targetId) : undefined) ??
          res.categories[0] ??
          null
        if (match) {
          setSelectedId(match.category_id)
          syncFormFromCategory(match)
        } else {
          setSelectedId(null)
        }
      } catch (err) {
        setLoadError(err instanceof Error ? err.message : 'Failed to load grievance rules.')
      } finally {
        setLoading(false)
      }
    },
    [selectedId, syncFormFromCategory, token],
  )

  useEffect(() => {
    void loadRules()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, refreshSignal])

  const selectedCategory = useMemo(
    () => categories.find((c) => c.category_id === selectedId) ?? null,
    [categories, selectedId],
  )

  const filteredCategories = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return categories
    return categories.filter(
      (c) =>
        c.category_id.toLowerCase().includes(q) ||
        c.category.toLowerCase().includes(q) ||
        c.subcategory.toLowerCase().includes(q) ||
        c.department_name.toLowerCase().includes(q),
    )
  }, [categories, search])

  const isProtected = Boolean(selectedCategory?.sensitive || selectedCategory?.identity_hiding)

  function handleSelectCategory(cat: PolicyCategoryRuleItem) {
    setSelectedId(cat.category_id)
    syncFormFromCategory(cat)
    setSuccessMsg('')
    setErrorMsg('')
    setValidationErrors([])
  }

  function handleToggleRequiredField(fieldId: string) {
    setRequiredFields((prev) =>
      prev.includes(fieldId) ? prev.filter((f) => f !== fieldId) : [...prev, fieldId],
    )
  }

  function handleAddOverride() {
    if (!selectedCategory) return
    const defaultTaluka =
      supportedTalukas.find((t) => !localOverrides.some((ov) => ov.taluka === t)) ??
      supportedTalukas[0] ??
      'Nanded'
    setLocalOverrides((prev) => [
      ...prev,
      {
        taluka: defaultTaluka,
        department_id: selectedCategory.department_id,
        sla_days: Math.max(1, Number(slaDays) || selectedCategory.sla_days),
        require_review: requireHumanReview,
      },
    ])
  }

  function handleUpdateOverride(index: number, patch: Partial<PolicyRuleLocalOverrideItem>) {
    setLocalOverrides((prev) => prev.map((ov, i) => (i === index ? { ...ov, ...patch } : ov)))
  }

  function handleRemoveOverride(index: number) {
    setLocalOverrides((prev) => prev.filter((_, i) => i !== index))
  }

  async function handleSave(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (!selectedCategory) return

    setSuccessMsg('')
    setErrorMsg('')
    setValidationErrors([])

    const parsedSla = Number(slaDays)
    if (!Number.isInteger(parsedSla) || parsedSla < 1) {
      setErrorMsg('SLA days must be a whole number greater than 0.')
      return
    }

    const sup = supervisorHours.trim()
    const sen = seniorHours.trim()
    let combinedEscalation: string | null = null
    if (sup || sen) {
      if (!sup || !sen || Number(sup) < 1 || Number(sen) < 1) {
        setErrorMsg('Enter both Supervisor and Senior Officer escalation hours (positive whole numbers), or leave both blank.')
        return
      }
      combinedEscalation = `${Number(sup)}|${Number(sen)}`
    }

    setSaving(true)
    try {
      const res = await updatePolicyCategoryRule(token, selectedCategory.category_id, {
        sla_days: parsedSla,
        required_fields: requiredFields,
        evidence_mode: evidenceMode || null,
        require_human_review: requireHumanReview,
        auto_resolution_allowed: autoResolutionAllowed,
        escalation_hours: combinedEscalation,
        policy_note: policyNote,
        local_overrides: localOverrides.map((ov) => ({
          taluka: ov.taluka.trim(),
          department_id: ov.department_id.trim(),
          sla_days: Number(ov.sla_days),
          require_review: Boolean(ov.require_review),
        })),
      })

      setCategories((prev) =>
        prev.map((c) => (c.category_id === res.category.category_id ? res.category : c)),
      )
      setLastUpdatedAt(res.updated_at)
      syncFormFromCategory(res.category)
      setSuccessMsg(
        `${res.message}` +
          (res.reconciled_open_grievances > 0
            ? ` Open cases updated: ${res.reconciled_open_grievances}.`
            : ''),
      )
      onPolicyChanged?.()
    } catch (err) {
      if (err instanceof PolicyImportValidationError) {
        setErrorMsg(err.message)
        setValidationErrors(err.validationErrors)
      } else {
        setErrorMsg(err instanceof Error ? err.message : 'Failed to save rule changes.')
      }
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="ad-card" aria-label="Grievance Rule Configuration">
      <div className="ad-bar" style={{ justifyContent: 'space-between', alignItems: 'center' }}>
        <div>
          <h2 style={{ margin: 0 }}>Grievance Rules &amp; SLA Configuration</h2>
          <p className="ad-note" style={{ margin: '0.2rem 0 0' }}>
            Edit SLA timelines, required intake fields, review safeguards, escalation windows, and taluka overrides directly.
            Changes apply immediately to new grievances without restarting the server.
          </p>
        </div>
        <div className="ad-bar" style={{ marginBottom: 0 }}>
          {lastUpdatedAt && (
            <span className="ad-note">Last updated {formatIsoDate(lastUpdatedAt)}</span>
          )}
          <button type="button" onClick={() => void loadRules(selectedId)} disabled={loading || saving}>
            {loading ? 'Loading…' : 'Reload Rules'}
          </button>
        </div>
      </div>

      {loadError && (
        <div className="ad-error" role="alert">
          {loadError}{' '}
          <button type="button" onClick={() => void loadRules(selectedId)}>Retry</button>
        </div>
      )}
      {successMsg && (
        <div className="ad-success" role="status">
          {successMsg}
        </div>
      )}
      {errorMsg && (
        <div className="ad-error" role="alert">
          {errorMsg}
        </div>
      )}

      {validationErrors.length > 0 && (
        <div className="ad-fx-panel" role="region" aria-label="Rule validation errors" style={{ marginBottom: '1rem' }}>
          <h3>Validation Issues ({validationErrors.length})</h3>
          <div style={{ overflowX: 'auto' }}>
            <table className="ad-table">
              <thead>
                <tr>
                  <th>Field</th>
                  <th>Code</th>
                  <th>Message</th>
                </tr>
              </thead>
              <tbody>
                {validationErrors.map((err, idx) => (
                  <tr key={`${err.error_code}-${idx}`}>
                    <td>{err.field_name ?? '—'}</td>
                    <td><code>{err.error_code}</code></td>
                    <td>{err.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(250px, 340px) minmax(0, 1fr)', gap: '1rem', alignItems: 'start' }}>
        <div className="ad-fx-panel">
          <div style={{ display: 'grid', gap: '0.5rem', marginBottom: '0.75rem' }}>
            <h3 style={{ margin: 0 }}>Grievance Categories ({filteredCategories.length})</h3>
            <input
              type="search"
              aria-label="Search grievance categories"
              placeholder="Search category, department, or code…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          {loading && categories.length === 0 ? (
            <p className="ad-note">Loading live categories…</p>
          ) : (
            <div style={{ display: 'grid', gap: '0.35rem', maxHeight: '560px', overflowY: 'auto' }}>
              {filteredCategories.map((cat) => {
                const active = cat.category_id === selectedId
                return (
                  <button
                    key={cat.category_id}
                    type="button"
                    aria-pressed={active}
                    onClick={() => handleSelectCategory(cat)}
                    style={{
                      textAlign: 'start',
                      display: 'grid',
                      gap: '0.15rem',
                      padding: '0.55rem 0.65rem',
                      background: active ? 'var(--ad-sky-tint)' : 'var(--ad-surface)',
                      borderColor: active ? 'var(--ad-accent)' : 'var(--ad-border)',
                    }}
                  >
                    <span style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem' }}>
                      <strong style={{ fontSize: '0.88rem' }}>{cat.subcategory}</strong>
                      <span className="ad-badge" style={{ fontSize: '0.72rem', whiteSpace: 'nowrap' }}>
                        {cat.sla_days}d SLA
                      </span>
                    </span>
                    <span className="ad-note" style={{ fontSize: '0.76rem' }}>
                      {cat.category} · {cat.department_name}
                    </span>
                    <span style={{ display: 'flex', gap: '0.3rem', flexWrap: 'wrap', marginTop: '0.1rem' }}>
                      {(cat.sensitive || cat.identity_hiding) && (
                        <span className="ad-badge ad-badge-warn" style={{ fontSize: '0.68rem' }}>Protected</span>
                      )}
                      {cat.local_overrides.length > 0 && (
                        <span className="ad-badge" style={{ fontSize: '0.68rem' }}>
                          {cat.local_overrides.length} taluka override{cat.local_overrides.length === 1 ? '' : 's'}
                        </span>
                      )}
                    </span>
                  </button>
                )
              })}
              {filteredCategories.length === 0 && (
                <p className="ad-note">No categories match your search.</p>
              )}
            </div>
          )}
        </div>

        <div className="ad-fx-panel">
          {!selectedCategory ? (
            <p className="ad-note">Select a grievance category to view and edit its rules.</p>
          ) : (
            <form onSubmit={(e) => void handleSave(e)} style={{ display: 'grid', gap: '1rem' }}>
              <div className="ad-bar" style={{ justifyContent: 'space-between', marginBottom: 0 }}>
                <div>
                  <h3 style={{ margin: 0 }}>
                    {selectedCategory.category} — {selectedCategory.subcategory}
                  </h3>
                  <p className="ad-note" style={{ margin: '0.15rem 0 0' }}>
                    {selectedCategory.department_name} · Default priority: <strong>{selectedCategory.default_priority}</strong>
                  </p>
                </div>
                {isProtected && (
                  <span className="ad-badge ad-badge-warn">
                    Protected Category (Mandatory Human Review)
                  </span>
                )}
              </div>

              <div className="ad-grid-2" style={{ gap: '0.75rem' }}>
                <label style={{ display: 'grid', gap: '0.25rem' }}>
                  <span>SLA Days *</span>
                  <input
                    type="number"
                    min={1}
                    max={3650}
                    step={1}
                    aria-label="SLA days"
                    value={slaDays}
                    onChange={(e) => setSlaDays(e.target.value)}
                    required
                  />
                </label>

                <label style={{ display: 'grid', gap: '0.25rem' }}>
                  <span>Evidence Requirement</span>
                  <select
                    aria-label="Evidence requirement"
                    value={evidenceMode}
                    onChange={(e) =>
                      setEvidenceMode(e.target.value as '' | 'before_after' | 'officer_note')
                    }
                  >
                    <option value="">Default (no mandatory photo pair)</option>
                    <option value="before_after">Before &amp; after photos required (before_after)</option>
                    <option value="officer_note">Officer verification note (officer_note)</option>
                  </select>
                </label>

                <label style={{ display: 'grid', gap: '0.25rem' }}>
                  <span>Escalation → Supervisor (hours)</span>
                  <input
                    type="number"
                    min={1}
                    step={1}
                    aria-label="Supervisor escalation hours"
                    placeholder="e.g. 24"
                    value={supervisorHours}
                    onChange={(e) => setSupervisorHours(e.target.value)}
                  />
                </label>

                <label style={{ display: 'grid', gap: '0.25rem' }}>
                  <span>Escalation → Senior Officer (hours)</span>
                  <input
                    type="number"
                    min={1}
                    step={1}
                    aria-label="Senior officer escalation hours"
                    placeholder="e.g. 12"
                    value={seniorHours}
                    onChange={(e) => setSeniorHours(e.target.value)}
                  />
                </label>
              </div>

              <div style={{ display: 'grid', gap: '0.5rem', padding: '0.75rem', borderRadius: '10px', border: '1px solid var(--ad-border)', background: 'var(--ad-bg)' }}>
                <strong style={{ fontSize: '0.9rem' }}>Review &amp; Resolution Safeguards</strong>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                  <input
                    type="checkbox"
                    aria-label="Require human review"
                    checked={isProtected ? true : requireHumanReview}
                    disabled={isProtected}
                    onChange={(e) => {
                      const checked = e.target.checked
                      setRequireHumanReview(checked)
                      if (checked) setAutoResolutionAllowed(false)
                    }}
                  />
                  <span>Require human officer review before closure</span>
                </label>
                <label style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
                  <input
                    type="checkbox"
                    aria-label="Allow auto-close"
                    checked={isProtected ? false : autoResolutionAllowed}
                    disabled={isProtected}
                    onChange={(e) => {
                      const checked = e.target.checked
                      setAutoResolutionAllowed(checked)
                      if (checked) setRequireHumanReview(false)
                    }}
                  />
                  <span>Allow automated resolution / auto-close for routine cases</span>
                </label>
                {isProtected && (
                  <p className="ad-note" style={{ margin: 0 }}>
                    Sensitive and identity-hiding categories are protected by safety policy and can never auto-close.
                  </p>
                )}
              </div>

              <div style={{ display: 'grid', gap: '0.4rem' }}>
                <strong style={{ fontSize: '0.9rem' }}>Required Intake Fields</strong>
                {availableFields.length === 0 ? (
                  <p className="ad-note" style={{ margin: 0 }}>
                    No additional intake fields are currently defined in the active schema.
                  </p>
                ) : (
                  <div className="ad-grid-2" style={{ gap: '0.4rem' }}>
                    {availableFields.map((field) => (
                      <label
                        key={field.field_id}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          gap: '0.45rem',
                          padding: '0.45rem 0.6rem',
                          borderRadius: '8px',
                          border: '1px solid var(--ad-border)',
                          background: 'var(--ad-surface)',
                        }}
                      >
                        <input
                          type="checkbox"
                          checked={requiredFields.includes(field.field_id)}
                          onChange={() => handleToggleRequiredField(field.field_id)}
                        />
                        <span style={{ fontSize: '0.84rem' }}>
                          <strong>{field.field_id}</strong> — {field.prompt}
                        </span>
                      </label>
                    ))}
                  </div>
                )}
              </div>

              <div style={{ display: 'grid', gap: '0.5rem' }}>
                <div className="ad-bar" style={{ justifyContent: 'space-between', marginBottom: 0 }}>
                  <strong style={{ fontSize: '0.9rem' }}>
                    Local / Taluka Overrides ({localOverrides.length})
                  </strong>
                  <button type="button" onClick={handleAddOverride}>
                    + Add Taluka Override
                  </button>
                </div>
                {localOverrides.length === 0 ? (
                  <p className="ad-note" style={{ margin: 0 }}>
                    No taluka-specific overrides configured. All talukas use the default department and SLA above.
                  </p>
                ) : (
                  <div style={{ overflowX: 'auto' }}>
                    <table className="ad-table">
                      <thead>
                        <tr>
                          <th>Taluka</th>
                          <th>Responsible Department</th>
                          <th>SLA Days</th>
                          <th>Require Review</th>
                          <th></th>
                        </tr>
                      </thead>
                      <tbody>
                        {localOverrides.map((ov, idx) => (
                          <tr key={`${ov.taluka}-${idx}`}>
                            <td>
                              {supportedTalukas.length > 0 ? (
                                <select
                                  aria-label={`Override taluka ${idx + 1}`}
                                  value={ov.taluka}
                                  onChange={(e) => handleUpdateOverride(idx, { taluka: e.target.value })}
                                >
                                  {supportedTalukas.map((t) => (
                                    <option key={t} value={t}>{t}</option>
                                  ))}
                                </select>
                              ) : (
                                <input
                                  type="text"
                                  aria-label={`Override taluka ${idx + 1}`}
                                  value={ov.taluka}
                                  onChange={(e) => handleUpdateOverride(idx, { taluka: e.target.value })}
                                  required
                                />
                              )}
                            </td>
                            <td>
                              <select
                                aria-label={`Override department ${idx + 1}`}
                                value={ov.department_id}
                                onChange={(e) => handleUpdateOverride(idx, { department_id: e.target.value })}
                              >
                                {departments.map((d) => (
                                  <option key={d.department_id} value={d.department_id}>
                                    {d.department_name}
                                  </option>
                                ))}
                              </select>
                            </td>
                            <td>
                              <input
                                type="number"
                                min={1}
                                max={3650}
                                step={1}
                                aria-label={`Override SLA days ${idx + 1}`}
                                value={ov.sla_days}
                                onChange={(e) =>
                                  handleUpdateOverride(idx, { sla_days: Number(e.target.value) || 1 })
                                }
                                style={{ width: '80px' }}
                                required
                              />
                            </td>
                            <td>
                              <input
                                type="checkbox"
                                aria-label={`Override require review ${idx + 1}`}
                                checked={ov.require_review}
                                onChange={(e) =>
                                  handleUpdateOverride(idx, { require_review: e.target.checked })
                                }
                              />
                            </td>
                            <td>
                              <button type="button" onClick={() => handleRemoveOverride(idx)}>
                                Remove
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>

              <label style={{ display: 'grid', gap: '0.25rem' }}>
                <span>Policy Note</span>
                <textarea
                  rows={2}
                  aria-label="Policy note"
                  value={policyNote}
                  onChange={(e) => setPolicyNote(e.target.value)}
                />
              </label>

              <div className="ad-bar" style={{ marginBottom: 0 }}>
                <button type="submit" className="ad-btn-primary" disabled={saving}>
                  {saving ? 'Saving & Applying Live…' : 'Save Changes'}
                </button>
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => {
                    syncFormFromCategory(selectedCategory)
                    setSuccessMsg('')
                    setErrorMsg('')
                    setValidationErrors([])
                  }}
                >
                  Reset
                </button>
              </div>
            </form>
          )}
        </div>
      </div>
    </div>
  )
}

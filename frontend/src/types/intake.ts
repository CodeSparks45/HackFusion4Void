/** Strictly typed frontend contracts aligned with Phase 3 & Phase 4.2 FastAPI DTOs. */

export type SpeechRecognitionStatus = 'DOCUMENTED' | 'EXPERIMENTAL' | 'UNSUPPORTED'

export type ConfirmedLanguageCode =
  | 'mr'
  | 'hi'
  | 'en'
  | 'kn'
  | 'te'
  | 'bho'
  | 'gu'
  | 'bn'
  | 'ta'
  | 'fr'
  | 'mixed'

export type DetectedLanguageCode = ConfirmedLanguageCode | 'uncertain'

export type IntakeDraftStatus =
  | 'ACTIVE'
  | 'READY_FOR_REVIEW'
  | 'CONFIRMED_SUBMITTED'
  | 'ABANDONED'

export type IntakeUrgencyLevel = 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL' | 'UNCERTAIN'

export interface LanguageCapabilityItem {
  language_code: string
  language_name: string
  native_label: string
  text_understanding_supported: boolean
  speech_recognition_status: SpeechRecognitionStatus
  notes: string
}

export interface SupportedLanguagesResponse {
  speech_provider: string
  items: LanguageCapabilityItem[]
}

export interface CategoryOption {
  category_id: string
  category: string
  subcategory: string
  responsible_department_id: string
  responsible_department: string
  sla_days: number
  default_priority: string
  requires_human_review: boolean
}

export interface IntakeTurn {
  turn_id: string
  turn_index: number
  role: 'CITIZEN' | 'ASSISTANT'
  input_modality: 'TEXT' | 'VOICE' | 'EDIT'
  message_text: string
  transcript_text: string | null
  detected_language: string | null
  audio_mime_type: string | null
  audio_duration_seconds: number | null
  speech_provider: string | null
  created_at: string
}

export interface IntakeDraft {
  draft_id: string
  status: IntakeDraftStatus
  turn_count: number
  candidate_category_id: string | null
  candidate_category_name: string | null
  candidate_subcategory: string | null
  candidate_department_name: string | null
  candidate_requires_human_review: boolean | null
  title: string | null
  complaint_text: string | null
  original_text: string
  transcript_text: string | null
  detected_language: string
  language_confidence: number | null
  language_uncertainty_reason: string | null
  citizen_confirmed_language: ConfirmedLanguageCode | null
  broad_location_taluka: string | null
  broad_location_locality: string | null
  location_district: string | null
  location_state: string | null
  location_uncertainty_note: string | null
  suggested_urgency: IntakeUrgencyLevel | null
  urgency_evidence: string | null
  extraction_confidence: number | null
  missing_details: string[]
  clarification_questions: string[]
  uncertainties: string[]
  ready_for_confirmation: boolean
  submitted_grievance_id: string | null
  created_at: string
  updated_at: string
  confirmed_at: string | null
  turns: IntakeTurn[]
}

export interface SubmittedGrievanceReceipt {
  grievance_id: string
  category_id: string
  department_id: string
  policy_category: string
  policy_subcategory: string
  policy_department_name: string
  policy_sla_days: number
  policy_requires_human_review: boolean
  title: string
  complaint_text: string
  input_language: ConfirmedLanguageCode
  broad_location_taluka: string
  broad_location_locality: string
  status: string
  priority: string
  created_at: string
}

export interface IntakeConfirmSubmitResponse {
  draft: IntakeDraft
  grievance: SubmittedGrievanceReceipt
  is_idempotent_replay: boolean
}

export interface AuthTokenResponse {
  access_token: string
  token_type: string
  expires_in: number
  user: {
    user_id: string
    email: string
    full_name: string
    role: string
    is_active: boolean
  }
}

export interface IntakeDraftPatchPayload {
  candidate_category_id?: string | null
  title?: string | null
  complaint_text?: string | null
  transcript_text?: string | null
  citizen_confirmed_language?: ConfirmedLanguageCode | null
  broad_location_taluka?: string | null
  broad_location_locality?: string | null
  location_district?: string | null
  location_state?: string | null
}

export interface CitizenGrievanceDetail {
  grievance_id: string
  category_id: string
  department_id: string
  policy_category: string
  policy_subcategory: string
  policy_department_name: string
  policy_sla_days: number
  policy_requires_human_review: boolean
  title: string
  complaint_text: string
  input_language: string
  broad_location_taluka: string
  broad_location_locality: string
  status: string
  priority: string
  sla_due_at: string
  created_at: string
  updated_at: string
  reopened_count: number
  resolution_summary: string | null
  resolved_at: string | null
  policy_state?: CitizenPolicyFollowUpState | null
  sla?: CitizenSlaSummary | null
  linked_tasks?: CitizenLinkedTaskSummary[]
}

export interface CitizenLinkedTaskSummary {
  subtask_id: string
  category_id?: string | null
  department_id: string
  department_name: string
  title: string
  status: string
  due_at?: string | null
}

export interface CitizenSlaSummary {
  sla_due_at: string
  sla_days: number
  elapsed_hours: number
  remaining_hours: number
  utilization_ratio: number
  risk_level: string
  is_overdue: boolean
  based_on_policy_snapshot: boolean
  policy_version_code: string | null
}

export interface PolicyFieldPromptItem {
  field_id: string
  prompt: string
  type: string
  constraint: string
}

export interface CitizenPolicyFollowUpState {
  effective_policy_version_code: string
  effective_department_id: string
  effective_sla_days: number
  effective_sla_due_at: string
  missing_required_fields: PolicyFieldPromptItem[]
  answers_json: Record<string, unknown>
}

export interface CitizenFollowUpResponse {
  grievance_id: string
  effective_policy_version_code: string
  missing_required_fields: PolicyFieldPromptItem[]
  answers_json: Record<string, unknown>
  completed: boolean
  idempotent_replay: boolean
}

export interface CitizenHistoryEntry {
  history_id: string
  from_status: string | null
  to_status: string
  actor_role: string
  citizen_summary: string
  outcome_summary: string | null
  outcome_actor: string | null
  outcome_at: string | null
  created_at: string
}

export interface CitizenHistoryListResponse {
  grievance_id: string
  items: CitizenHistoryEntry[]
  total: number
}

export interface IntakeImageAnalysisItem {
  filename: string
  content_type: string
  size_bytes: number
  visual_summary: string
  detected_issue_tags: string[]
  suggested_category_hint: string | null
  authenticity_status: 'LIKELY_AUTHENTIC' | 'INCONCLUSIVE' | 'SUSPECTED_AI_GENERATED'
  provenance_risk: 'LOW' | 'MEDIUM' | 'HIGH'
  confidence: number
  provenance_signals: string[]
  advisory_note: string
  classification?: 'REAL' | 'UNCERTAIN' | 'LIKELY_AI_GENERATED'
  ai_confidence?: number
  human_review_required?: boolean
  reason_codes?: string[]
}

export interface IntakeImageAnalysisResponse {
  items: IntakeImageAnalysisItem[]
  overall_provenance_risk: 'LOW' | 'MEDIUM' | 'HIGH'
  advisory_note: string
}

export interface CitizenEvidenceUploadResponse {
  grievance_id: string
  uploaded_count: number
  items: {
    evidence_id: string
    file_name: string
    content_type: string
    file_size_bytes: number
    sha256?: string
    created_at?: string
    authenticity_status: string
    provenance_risk: string
  }[]
}

export interface AutoTriageSecondaryIssue {
  title: string
  category_id: string
  category: string
  subcategory: string
  department_code: string
  department_name: string
  priority: string
  confidence: number
  needs_review: boolean
}

export interface SecondaryIssuePayload {
  category_id: string
  title: string
  priority?: string | null
}

export interface AlsoInvolves {
  category_id: string
  category: string
  department_code?: string | null
  department_name?: string | null
}

export interface AutoTriageResponse {
  also_involves?: AlsoInvolves[]
  auto_filled: boolean
  title: string | null
  /** AI-written plain summary of the complaint; absent when the keyword backup filled the form. */
  description?: string | null
  category_id: string | null
  category: string | null
  subcategory: string | null
  department_code: string | null
  department_name: string | null
  priority: string | null
  confidence: number
  needs_manual_input: boolean
  fallback_reason: string | null
  additional_issues?: AutoTriageSecondaryIssue[]
  /** 'RULES' when the built-in keyword backup filled the form because the AI model was unavailable or unsure. */
  source?: 'AI' | 'RULES'
}

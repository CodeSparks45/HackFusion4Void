import { fetchWithAuthRefresh, refreshAccessToken } from './authSession.ts'
import type {
  AuthTokenResponse,
  AutoTriageResponse,
  CategoryOption,
  CitizenEvidenceUploadResponse,
  CitizenFollowUpResponse,
  CitizenGrievanceDetail,
  CitizenHistoryListResponse,
  IntakeConfirmSubmitResponse,
  IntakeDraft,
  IntakeDraftPatchPayload,
  IntakeImageAnalysisResponse,
  SecondaryIssuePayload,
  SupportedLanguagesResponse,
} from '../types/intake.ts'
import type {
  CitizenCommunicationListResponse,
  CitizenGrievanceSummary,
} from '../types/operations.ts'

export class ApiClientError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiClientError'
    this.status = status
  }
}

async function parseErrorDetail(resp: Response): Promise<string> {
  try {
    const data = (await resp.json()) as { detail?: unknown }
    if (typeof data?.detail === 'string' && data.detail.trim()) {
      return data.detail
    }
    if (Array.isArray(data?.detail)) {
      return data.detail
        .map((item) => {
          if (item && typeof item === 'object' && 'msg' in item) {
            return String((item as { msg: unknown }).msg)
          }
          return JSON.stringify(item)
        })
        .join('; ')
    }
  } catch {
    // Ignore non-JSON error bodies safely
  }
  return `Request failed with status ${resp.status}.`
}

async function jsonRequest<T>(
  url: string,
  options: {
    method?: string
    token?: string
    body?: unknown
    headers?: Record<string, string>
  } = {},
): Promise<T> {
  const headers: Record<string, string> = {
    ...(options.headers ?? {}),
  }
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json'
  }

  const resp = await fetchWithAuthRefresh(
    url,
    {
      method: options.method ?? 'GET',
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    },
    options.token,
  )
  if (!resp.ok) {
    throw new ApiClientError(await parseErrorDetail(resp), resp.status)
  }
  return (await resp.json()) as T
}

export interface MfaLoginChallengeResponse {
  mfa_required: true
  mfa_method?: 'email_otp'
  mfa_enrollment_required: boolean
  mfa_challenge_token: string
  challenge_expires_in: number
  resend_cooldown_seconds?: number | null
  masked_email?: string | null
  role: 'CITIZEN' | 'OFFICER' | 'ADMIN'
}

export type LoginApiResponse = AuthTokenResponse | MfaLoginChallengeResponse

export function isMfaChallenge(res: LoginApiResponse): res is MfaLoginChallengeResponse {
  return 'mfa_required' in res && res.mfa_required === true
}

export interface MfaEnrollStartResponse {
  provisioning_uri: string
  manual_entry_key: string
  qr_svg_data_uri: string
  issuer: string
  account_name: string
}

export interface MfaEnrollConfirmResponse extends AuthTokenResponse {
  backup_codes: string[]
}

export interface MfaVerifyResponse extends AuthTokenResponse {
  used_backup_code: boolean
}

export async function loginCitizen(email: string, password: string): Promise<LoginApiResponse> {
  return jsonRequest<LoginApiResponse>('/api/v1/auth/login', {
    method: 'POST',
    body: { email, password },
  })
}

export async function startMfaEnrollment(
  mfaChallengeToken: string,
): Promise<MfaEnrollStartResponse> {
  return jsonRequest<MfaEnrollStartResponse>('/api/v1/auth/mfa/enroll/start', {
    method: 'POST',
    body: { mfa_challenge_token: mfaChallengeToken },
  })
}

export async function confirmMfaEnrollment(
  mfaChallengeToken: string,
  totpCode: string,
): Promise<MfaEnrollConfirmResponse> {
  return jsonRequest<MfaEnrollConfirmResponse>('/api/v1/auth/mfa/enroll/confirm', {
    method: 'POST',
    body: { mfa_challenge_token: mfaChallengeToken, totp_code: totpCode },
  })
}

export async function verifyMfaChallenge(
  mfaChallengeToken: string,
  opts: { otpCode?: string; totpCode?: string; backupCode?: string },
): Promise<MfaVerifyResponse> {
  return jsonRequest<MfaVerifyResponse>('/api/v1/auth/mfa/verify', {
    method: 'POST',
    body: {
      mfa_challenge_token: mfaChallengeToken,
      ...(opts.otpCode ? { otp_code: opts.otpCode } : {}),
      ...(opts.totpCode ? { totp_code: opts.totpCode } : {}),
      ...(opts.backupCode ? { backup_code: opts.backupCode } : {}),
    },
  })
}

export async function resendMfaEmailOtp(
  mfaChallengeToken: string,
): Promise<EmailOtpActionResponse> {
  return jsonRequest<EmailOtpActionResponse>('/api/v1/auth/mfa/resend', {
    method: 'POST',
    body: { mfa_challenge_token: mfaChallengeToken },
  })
}

export async function registerCitizen(
  email: string,
  fullName: string,
  password: string,
): Promise<void> {
  await jsonRequest('/api/v1/auth/register', {
    method: 'POST',
    body: { email, full_name: fullName, password },
  })
}

export interface EmailOtpActionResponse {
  status: 'otp_sent' | 'email_verified'
  message: string
  resend_cooldown_seconds?: number | null
  email_verified: boolean
}

export async function verifyEmailOtp(
  email: string,
  otp: string,
): Promise<EmailOtpActionResponse> {
  return jsonRequest<EmailOtpActionResponse>('/api/v1/auth/verify-email', {
    method: 'POST',
    body: { email, otp },
  })
}

export async function resendVerificationOtp(
  email: string,
): Promise<EmailOtpActionResponse> {
  return jsonRequest<EmailOtpActionResponse>('/api/v1/auth/resend-verification-otp', {
    method: 'POST',
    body: { email },
  })
}

export async function restoreSession(): Promise<AuthTokenResponse | null> {
  try {
    const resp = await fetch('/api/v1/auth/me', {
      method: 'GET',
      credentials: 'include',
    })
    if (resp.status === 401) {
      return await refreshAccessToken()
    }
    if (!resp.ok) {
      return null
    }
    const user = (await resp.json()) as AuthTokenResponse['user']
    if (!user?.user_id || !user?.role) {
      return null
    }
    return {
      access_token: '',
      token_type: 'bearer',
      expires_in: 0,
      user,
    }
  } catch {
    return null
  }
}

export async function logoutSession(): Promise<void> {
  try {
    await fetch('/api/v1/auth/logout', {
      method: 'POST',
      credentials: 'include',
    })
  } catch {
    // Best-effort server logout; always clear client session state
  }
}

export async function fetchCategories(token: string): Promise<CategoryOption[]> {
  const res = await jsonRequest<{ items: CategoryOption[] }>('/api/v1/categories?limit=100', {
    token,
  })
  return res.items
}

export async function fetchSupportedLanguages(token: string): Promise<SupportedLanguagesResponse> {
  return jsonRequest<SupportedLanguagesResponse>('/api/v1/intake/languages', { token })
}

export async function fetchIntakeDraft(token: string, draftId: string): Promise<IntakeDraft> {
  return jsonRequest<IntakeDraft>(`/api/v1/intake/drafts/${encodeURIComponent(draftId)}`, {
    method: 'GET',
    token,
  })
}

export async function createTextIntakeDraft(
  token: string,
  messageText: string,
  preferredLanguage?: string,
): Promise<IntakeDraft> {
  return jsonRequest<IntakeDraft>('/api/v1/intake/drafts', {
    method: 'POST',
    token,
    body: {
      message_text: messageText,
      preferred_language: preferredLanguage || null,
    },
  })
}

export async function appendTextIntakeTurn(
  token: string,
  draftId: string,
  messageText: string,
  preferredLanguage?: string,
): Promise<IntakeDraft> {
  return jsonRequest<IntakeDraft>(`/api/v1/intake/drafts/${encodeURIComponent(draftId)}/turns`, {
    method: 'POST',
    token,
    body: {
      message_text: messageText,
      preferred_language: preferredLanguage || null,
    },
  })
}

export async function uploadVoiceIntake(
  token: string,
  audioBlob: Blob,
  filename: string,
  options: {
    draftId?: string | null
    languageHint?: string | null
    durationSeconds?: number | null
  } = {},
): Promise<IntakeDraft> {
  const form = new FormData()
  form.append('audio_file', audioBlob, filename)
  if (options.languageHint) {
    form.append('language_hint', options.languageHint)
  }
  if (options.durationSeconds !== null && options.durationSeconds !== undefined) {
    form.append('duration_seconds', String(options.durationSeconds))
  }

  const endpoint = options.draftId
    ? `/api/v1/intake/drafts/${encodeURIComponent(options.draftId)}/voice`
    : '/api/v1/intake/drafts/voice'

  const resp = await fetchWithAuthRefresh(
    endpoint,
    {
      method: 'POST',
      body: form,
    },
    token,
  )
  if (!resp.ok) {
    throw new ApiClientError(await parseErrorDetail(resp), resp.status)
  }
  return (await resp.json()) as IntakeDraft
}

export async function patchIntakeDraft(
  token: string,
  draftId: string,
  patch: IntakeDraftPatchPayload,
): Promise<IntakeDraft> {
  return jsonRequest<IntakeDraft>(`/api/v1/intake/drafts/${encodeURIComponent(draftId)}`, {
    method: 'PATCH',
    token,
    body: patch,
  })
}

export interface ConfirmLocationPayload {
  location_source?: 'GPS_AUTO' | 'MANUAL' | null
  latitude?: number | null
  longitude?: number | null
  location_accuracy_m?: number | null
  location_address?: string | null
  reverse_geocoded_address?: string | null
  additional_issues?: SecondaryIssuePayload[]
}

export async function confirmIntakeDraft(
  token: string,
  draftId: string,
  idempotencyKey: string,
  location?: ConfirmLocationPayload,
): Promise<IntakeConfirmSubmitResponse> {
  return jsonRequest<IntakeConfirmSubmitResponse>(
    `/api/v1/intake/drafts/${encodeURIComponent(draftId)}/confirm`,
    {
      method: 'POST',
      token,
      headers: {
        'Idempotency-Key': idempotencyKey,
      },
      body: {
        confirm_submission: true,
        ...(location?.location_source ? { location_source: location.location_source } : {}),
        ...(location?.latitude != null ? { latitude: location.latitude } : {}),
        ...(location?.longitude != null ? { longitude: location.longitude } : {}),
        ...(location?.location_accuracy_m != null
          ? { location_accuracy_m: location.location_accuracy_m }
          : {}),
        ...(location?.location_address ? { location_address: location.location_address } : {}),
        ...(location?.reverse_geocoded_address
          ? { reverse_geocoded_address: location.reverse_geocoded_address }
          : {}),
        ...(location?.additional_issues && location.additional_issues.length > 0
          ? { additional_issues: location.additional_issues }
          : {}),
      },
    },
  )
}

export async function fetchMyGrievances(
  token: string,
): Promise<CitizenGrievanceSummary[]> {
  const res = await jsonRequest<{ items: CitizenGrievanceSummary[] }>(
    '/api/v1/grievances?limit=50',
    { token },
  )
  return res.items
}

export async function fetchCitizenGrievanceCommunications(
  token: string,
  grievanceId: string,
): Promise<CitizenCommunicationListResponse> {
  return jsonRequest<CitizenCommunicationListResponse>(
    `/api/v1/citizen/grievances/${encodeURIComponent(grievanceId)}/communications`,
    { token },
  )
}

export async function fetchCitizenGrievanceDetail(
  token: string,
  grievanceId: string,
): Promise<CitizenGrievanceDetail> {
  return jsonRequest<CitizenGrievanceDetail>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}`,
    { token },
  )
}

export async function fetchCitizenGrievanceHistory(
  token: string,
  grievanceId: string,
): Promise<CitizenHistoryListResponse> {
  return jsonRequest<CitizenHistoryListResponse>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/history`,
    { token },
  )
}

export async function autoTriageComplaint(
  token: string,
  complaintText: string,
  preferredLanguage?: string,
): Promise<AutoTriageResponse> {
  return jsonRequest<AutoTriageResponse>('/api/v1/intake/auto-triage', {
    method: 'POST',
    token,
    body: {
      complaint_text: complaintText,
      preferred_language: preferredLanguage ?? null,
    },
  })
}

export async function analyzeIntakeImages(
  token: string,
  files: File[],
  description?: string,
): Promise<IntakeImageAnalysisResponse> {
  const form = new FormData()
  for (const file of files) {
    form.append('files', file)
  }
  if (description?.trim()) {
    form.append('description', description.trim())
  }
  const resp = await fetchWithAuthRefresh(
    '/api/v1/intake/images/analyze',
    { method: 'POST', body: form },
    token,
  )
  if (!resp.ok) {
    throw new ApiClientError(await parseErrorDetail(resp), resp.status)
  }
  return (await resp.json()) as IntakeImageAnalysisResponse
}

export async function uploadCitizenEvidence(
  token: string,
  grievanceId: string,
  files: File[],
): Promise<CitizenEvidenceUploadResponse> {
  const form = new FormData()
  for (const file of files) {
    form.append('files', file)
  }
  const resp = await fetchWithAuthRefresh(
    `/api/v1/intake/grievances/${encodeURIComponent(grievanceId)}/evidence`,
    { method: 'POST', body: form },
    token,
  )
  if (!resp.ok) {
    throw new ApiClientError(await parseErrorDetail(resp), resp.status)
  }
  return (await resp.json()) as CitizenEvidenceUploadResponse
}

export async function submitCitizenFollowUp(
  token: string,
  grievanceId: string,
  answersJson: Record<string, unknown>,
  idempotencyKey: string,
): Promise<CitizenFollowUpResponse> {
  return jsonRequest<CitizenFollowUpResponse>(
    `/api/v1/grievances/${encodeURIComponent(grievanceId)}/follow-up`,
    {
      method: 'POST',
      token,
      headers: { 'Idempotency-Key': idempotencyKey },
      body: JSON.stringify({ answers_json: answersJson }),
    },
  )
}

export interface ReverseGeocodeResult {
  display_name: string | null
  place: string
  street: string
  block: string
  locality: string
  taluka: string
  city: string
  district: string
  state: string
  postcode: string
  country: string
  attribution: string
  cached: boolean
}

export async function reverseGeocodeCoordinates(
  token: string,
  lat: number,
  lon: number,
  signal?: AbortSignal,
): Promise<ReverseGeocodeResult> {
  const qs = new URLSearchParams({
    lat: String(lat),
    lon: String(lon),
  })
  const resp = await fetchWithAuthRefresh(
    `/api/v1/location/reverse?${qs.toString()}`,
    {
      method: 'GET',
      signal,
    },
    token,
  )
  if (!resp.ok) {
    throw new ApiClientError(await parseErrorDetail(resp), resp.status)
  }
  return (await resp.json()) as ReverseGeocodeResult
}

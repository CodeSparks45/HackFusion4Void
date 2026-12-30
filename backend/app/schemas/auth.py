"""Pydantic request and safe response schemas for Increment 1 auth and user management."""

from datetime import datetime
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.user import UserRole

_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_email(value: str) -> str:
    """Validate and normalize email addresses consistently."""
    cleaned = value.strip().lower()
    if len(cleaned) > 255 or not _EMAIL_PATTERN.match(cleaned):
        raise ValueError("Enter a valid email address.")
    return cleaned


def validate_non_blank_text(value: str, field_label: str) -> str:
    """Strip surrounding whitespace and reject blank values."""
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_label} must not be blank.")
    return cleaned


def validate_password_input(value: str) -> str:
    """Validate password length bounds without silently stripping spaces."""
    if not value.strip():
        raise ValueError("Password must not be blank or whitespace-only.")
    if len(value) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if len(value) > 128:
        raise ValueError("Password must not exceed 128 characters.")
    return value


class CitizenRegisterRequest(BaseModel):
    """Public registration payload locked strictly to CITIZEN accounts."""

    model_config = ConfigDict(extra="forbid")

    email: str
    full_name: str = Field(min_length=2, max_length=255)
    password: str

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("full_name")
    @classmethod
    def _validate_full_name(cls, value: str) -> str:
        cleaned = validate_non_blank_text(value, "full_name")
        if len(cleaned) < 2:
            raise ValueError("full_name must be at least 2 characters long.")
        return cleaned

    @field_validator("password")
    @classmethod
    def _validate_password(cls, value: str) -> str:
        return validate_password_input(value)


class LoginRequest(BaseModel):
    """Credentials payload for JWT login."""

    model_config = ConfigDict(extra="forbid")

    email: str
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return normalize_email(value)


class ChangePasswordRequest(BaseModel):
    """Authenticated user password rotation payload."""

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _validate_new_password(cls, value: str) -> str:
        return validate_password_input(value)


class AdminCreateUserRequest(BaseModel):
    """Admin-only user provisioning payload for OFFICER, ADMIN, or CITIZEN accounts."""

    model_config = ConfigDict(extra="forbid")

    email: str
    full_name: str = Field(min_length=2, max_length=255)
    password: str
    role: UserRole
    department_id: str | None = Field(default=None, max_length=32)
    can_handle_sensitive: bool = False
    is_available: bool = True
    jurisdiction_area: str | None = Field(default=None, max_length=128)
    skills_json: list[str] = Field(default_factory=list)
    is_designated_duty_officer: bool = False

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return normalize_email(value)

    @field_validator("full_name")
    @classmethod
    def _validate_full_name(cls, value: str) -> str:
        cleaned = validate_non_blank_text(value, "full_name")
        if len(cleaned) < 2:
            raise ValueError("full_name must be at least 2 characters long.")
        return cleaned

    @field_validator("password")
    @classmethod
    def _validate_password(cls, value: str) -> str:
        return validate_password_input(value)

    @field_validator("department_id")
    @classmethod
    def _validate_department_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class AdminUpdateUserRequest(BaseModel):
    """Admin-only account update payload affecting role, clearance, department, or activation."""

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, min_length=2, max_length=255)
    role: UserRole | None = None
    department_id: str | None = Field(default=None, max_length=32)
    can_handle_sensitive: bool | None = None
    is_active: bool | None = None
    is_available: bool | None = None
    jurisdiction_area: str | None = Field(default=None, max_length=128)
    skills_json: list[str] | None = None
    is_designated_duty_officer: bool | None = None

    @field_validator("full_name")
    @classmethod
    def _validate_full_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = validate_non_blank_text(value, "full_name")
        if len(cleaned) < 2:
            raise ValueError("full_name must be at least 2 characters long.")
        return cleaned

    @field_validator("department_id")
    @classmethod
    def _validate_department_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def _reject_explicit_null_non_nullable_fields(self) -> "AdminUpdateUserRequest":
        for field_name in ("full_name", "role", "can_handle_sensitive", "is_active"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} must not be null when provided.")
        return self


class UserPublicResponse(BaseModel):
    """Safe user projection never exposing password_hash or token_version."""

    model_config = ConfigDict(from_attributes=True)

    user_id: str
    email: str
    full_name: str
    role: UserRole
    department_id: str | None
    can_handle_sensitive: bool
    is_active: bool
    email_verified: bool = True
    mfa_enabled: bool = False
    is_available: bool = True
    jurisdiction_area: str | None = None
    skills_json: list[str] = Field(default_factory=list)
    is_designated_duty_officer: bool = False
    created_at: datetime
    updated_at: datetime
    last_login_at: datetime | None


class TokenResponse(BaseModel):
    """Bearer JWT response returned after valid authentication."""

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserPublicResponse


class ChangePasswordResponse(BaseModel):
    """Confirmation that password rotated and previous JWTs were invalidated."""

    status: Literal["password_updated"] = "password_updated"
    reauthentication_required: bool = True


class AdminUserListResponse(BaseModel):
    """Paginated user listing for Admin management."""

    items: list[UserPublicResponse]
    total: int
    limit: int
    offset: int


class VerifyEmailRequest(BaseModel):
    """Citizen 6-digit email OTP verification request."""

    model_config = ConfigDict(extra="forbid")

    email: str
    otp: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return normalize_email(value)


class ResendEmailOtpRequest(BaseModel):
    """Request to invalidate any prior OTP and send a fresh citizen email code."""

    model_config = ConfigDict(extra="forbid")

    email: str

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return normalize_email(value)


class EmailOtpActionResponse(BaseModel):
    """Safe confirmation response never containing an OTP value."""

    status: Literal["otp_sent", "email_verified"]
    message: str
    resend_cooldown_seconds: int | None = None
    email_verified: bool = False


class MfaLoginChallengeResponse(BaseModel):
    """Intermediate Email OTP challenge returned to OFFICER/ADMIN logins BEFORE any tokens/cookies."""

    mfa_required: Literal[True] = True
    mfa_method: Literal["email_otp"] = "email_otp"
    mfa_enrollment_required: bool = False
    mfa_challenge_token: str
    challenge_expires_in: int
    resend_cooldown_seconds: int | None = None
    masked_email: str | None = None
    role: UserRole


class MfaChallengeRequest(BaseModel):
    """Opaque single-use challenge token for starting TOTP setup."""

    model_config = ConfigDict(extra="forbid")

    mfa_challenge_token: str = Field(min_length=16, max_length=256)


class MfaEnrollStartResponse(BaseModel):
    """QR code and manual secret returned strictly during active ENROLL challenge."""

    provisioning_uri: str
    manual_entry_key: str
    qr_svg_data_uri: str
    issuer: str
    account_name: str


class MfaEnrollConfirmRequest(BaseModel):
    """Confirms first-time mandatory TOTP setup with the user's first 6-digit code."""

    model_config = ConfigDict(extra="forbid")

    mfa_challenge_token: str = Field(min_length=16, max_length=256)
    totp_code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class MfaEnrollConfirmResponse(TokenResponse):
    """Completes login after first-time TOTP enrollment and returns backup codes once."""

    backup_codes: list[str]


class MfaVerifyRequest(BaseModel):
    """Verifies an active OFFICER/ADMIN login challenge with a 6-digit Email OTP code."""

    model_config = ConfigDict(extra="forbid")

    mfa_challenge_token: str = Field(min_length=16, max_length=256)
    otp_code: str | None = Field(default=None, min_length=6, max_length=6, pattern=r"^\d{6}$")
    totp_code: str | None = Field(default=None, min_length=6, max_length=6, pattern=r"^\d{6}$")
    backup_code: str | None = Field(default=None, min_length=8, max_length=16)

    @model_validator(mode="after")
    def _exactly_one_code(self) -> "MfaVerifyRequest":
        provided = sum(
            [
                bool(self.otp_code),
                bool(self.totp_code),
                bool(self.backup_code and self.backup_code.strip()),
            ]
        )
        if provided != 1:
            raise ValueError("Provide exactly one 6-digit otp_code.")
        return self


class MfaVerifyResponse(TokenResponse):
    """Completes MFA login and indicates if a single-use backup code was consumed."""

    used_backup_code: bool = False

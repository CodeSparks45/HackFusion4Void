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

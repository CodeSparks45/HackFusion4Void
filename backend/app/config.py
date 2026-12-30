"""Application configuration for backend API, database, and authentication."""

from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]
MIN_JWT_SECRET_LENGTH = 32


def normalize_database_url(url: str) -> str:
    """Ensure bare PostgreSQL URLs select psycopg v3 while preserving SSL and query parameters."""
    stripped = url.strip()
    lowered = stripped.lower()
    if lowered.startswith("postgres://"):
        return "postgresql+psycopg://" + stripped[len("postgres://") :]
    if lowered.startswith("postgresql://"):
        return "postgresql+psycopg://" + stripped[len("postgresql://") :]
    return stripped


class Settings(BaseSettings):
    """Typed environment settings loaded from environment variables or `.env`."""

    app_name: str = "Intelligent Grievance Redressal System"
    app_env: str = "development"
    cors_origins: list[str] = ["http://localhost:5173"]
    grs_db_mode: str = "auto"
    database_url: str | None = None
    sqlite_db_path: Path = ROOT_DIR / "backend" / "local_sqlite_test.db"
    dataset_dir: Path = ROOT_DIR / "data" / "synthetic"

    jwt_secret_key: str | None = None
    jwt_algorithm: str = "HS256"
    # Extension 4: when true, an officer must run the repair evidence check before marking RESOLVED.
    field_verification_required: bool = False
    # Extension 7: seconds between automatic missed-deadline checks (0 turns the loop off).
    escalation_sweep_interval_seconds: int = Field(default=0, ge=0, le=86400)
    # Extension 7 demo only: lets an admin run the deadline check as of a chosen time.
    allow_simulated_clock: bool = False
    access_token_expire_minutes: int = Field(default=30, ge=5, le=1440)
    refresh_token_expire_days: int = Field(default=7, ge=1, le=90)
    auth_cookie_name: str = "hf_access_token"
    refresh_cookie_name: str = "hf_refresh_token"
    auth_cookie_samesite: str = "lax"
    auth_cookie_secure: bool | None = None

    @property
    def effective_database_url(self) -> str | None:
        """Resolve database URL honoring explicit GRS_DB_MODE=sqlite without touching .env."""
        mode = (self.grs_db_mode or "auto").strip().lower()
        if mode == "sqlite":
            return f"sqlite:///{self.sqlite_db_path.resolve().as_posix()}"
        if self.database_url is None:
            return None
        return normalize_database_url(self.database_url)

    @property
    def effective_auth_cookie_secure(self) -> bool:
        if self.auth_cookie_secure is not None:
            return self.auth_cookie_secure
        return self.app_env.strip().lower() == "production"

    # Single-process abuse protection & Argon2 resource bounds (not a distributed rate limiter).
    login_rate_limit_max_attempts: int = Field(default=10, ge=1, le=1000)
    login_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    login_ip_rate_limit_max_attempts: int = Field(default=30, ge=1, le=5000)
    login_ip_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    register_rate_limit_max_attempts: int = Field(default=5, ge=1, le=1000)
    register_rate_limit_window_seconds: int = Field(default=300, ge=1, le=86400)
    rate_limit_max_keys: int = Field(default=10000, ge=10, le=100000)
    argon2_max_concurrency: int = Field(default=4, ge=1, le=32)
    argon2_acquire_timeout_seconds: float = Field(default=0.25, ge=0.01, le=10.0)
    trusted_proxy_ips: list[str] = []

    # Configurable audit retention defaults (policy defaults, not legal guarantees) & model allowlist.
    audit_log_retention_days: int = Field(default=365, ge=30, le=3650)
    audit_log_protected_retention_days: int = Field(default=2555, ge=365, le=3650)
    approved_audit_model_names: list[str] = []

    # Centralized Phase 4 AI Core configuration (provider-independent, fail-closed model allowlist).
    ai_provider: str = Field(default="gemini")
    gemini_api_key: str | None = Field(default=None, repr=False)
    ai_default_model: str = Field(default="gemini-3.5-flash-lite")
    ai_approved_models: list[str] = Field(default_factory=list)
    ai_request_timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    ai_max_retries: int = Field(default=2, ge=0, le=5)
    ai_retry_base_delay_seconds: float = Field(default=0.25, ge=0.0, le=10.0)
    ai_retry_max_delay_seconds: float = Field(default=2.0, ge=0.0, le=60.0)
    ai_temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    ai_max_output_tokens: int = Field(default=1024, ge=64, le=8192)
    ai_telemetry_enabled: bool = Field(default=True)

    # Phase 4.2 Multilingual & Voice Intake settings
    speech_provider: str = Field(default="gemini")
    speech_model_name: str = Field(default="gemini-3.5-flash-lite")
    speech_max_audio_bytes: int = Field(default=5 * 1024 * 1024, ge=1024, le=20 * 1024 * 1024)
    speech_max_duration_seconds: float = Field(default=120.0, ge=5.0, le=300.0)
    speech_timeout_seconds: float = Field(default=20.0, ge=1.0, le=120.0)
    intake_max_turns: int = Field(default=20, ge=2, le=50)

    # Phase 4.3 Intelligent Triage & Department Routing thresholds
    triage_low_confidence_threshold: float = Field(default=0.70, ge=0.0, le=1.0)
    triage_high_risk_priorities: list[str] = Field(default_factory=lambda: ["P1"])

    # Phase 4.5 Deterministic Duplicate Grievance Detection thresholds
    duplicate_similarity_threshold: float = Field(default=0.45, ge=0.0, le=1.0)
    duplicate_high_confidence_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    duplicate_time_window_days: int = Field(default=30, ge=1, le=365)
    duplicate_max_candidates: int = Field(default=10, ge=1, le=50)

    # Phase 4.8 pgvector + Gemini Embeddings & Hybrid RAG
    ai_embedding_provider: str = Field(default="gemini")
    ai_embedding_model: str = Field(default="gemini-embedding-001")
    ai_embedding_dimensions: int = Field(default=768, ge=64, le=2000)
    ai_embedding_timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    ai_embedding_max_retries: int = Field(default=2, ge=0, le=5)
    rag_hybrid_candidate_limit: int = Field(default=20, ge=1, le=100)

    # Phase 4.11 Citizen Communication Intelligence Delivery Provider
    communication_delivery_provider: str = Field(default="mock")

    # Phase 4.17 Autonomous Officer Assignment on Submission
    auto_assignment_on_submit: bool = Field(default=True)

    # Phase 2 Smart Site Location reverse-geocoding proxy (Nominatim policy compliance)
    reverse_geocode_provider_url: str = Field(
        default="https://nominatim.openstreetmap.org/reverse"
    )
    reverse_geocode_user_agent: str = Field(
        default="HackFusion4-GrievancePortal/1.0 (contact: support@hackfusion-civic.local)"
    )
    reverse_geocode_timeout_seconds: float = Field(default=6.0, ge=1.0, le=30.0)
    reverse_geocode_cache_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    reverse_geocode_cache_max_entries: int = Field(default=2000, ge=10, le=50000)
    reverse_geocode_rate_limit_max_requests: int = Field(default=1, ge=1, le=10)
    reverse_geocode_rate_limit_window_seconds: float = Field(default=1.0, ge=0.1, le=60.0)

    # Two-Step Auth: Email OTP Verification (smtp, resend, or mock)
    email_provider: str = Field(default="mock")
    resend_api_key: str | None = Field(default=None, repr=False)
    resend_from_email: str = Field(default="Apli Takrar <onboarding@resend.dev>")
    resend_api_url: str = Field(default="https://api.resend.com/emails")
    smtp_host: str = Field(default="smtp.gmail.com")
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = Field(default=None)
    smtp_password: str | None = Field(default=None, repr=False)
    smtp_from_email: str | None = Field(default=None)
    smtp_use_tls: bool = Field(default=True)
    email_otp_expiry_minutes: int = Field(default=5, ge=1, le=30)
    email_otp_resend_cooldown_seconds: int = Field(default=60, ge=1, le=600)
    email_otp_max_attempts: int = Field(default=5, ge=1, le=10)
    email_otp_rate_limit_max_attempts: int = Field(default=5, ge=1, le=100)
    email_otp_rate_limit_window_seconds: int = Field(default=300, ge=1, le=3600)
    email_otp_ip_rate_limit_max_attempts: int = Field(default=20, ge=1, le=1000)
    email_otp_ip_rate_limit_window_seconds: int = Field(default=300, ge=1, le=3600)

    # Two-Step Auth Phase 3: Mandatory Officer/Admin TOTP MFA
    mfa_enforce_for_staff: bool = Field(default=True)
    mfa_encryption_key: str | None = Field(default=None, repr=False)
    mfa_challenge_expire_minutes: int = Field(default=5, ge=2, le=5)
    mfa_max_attempts: int = Field(default=5, ge=1, le=10)
    mfa_issuer_name: str = Field(default="HackFusion4Void")
    mfa_backup_code_count: int = Field(default=8, ge=4, le=16)
    mfa_rate_limit_max_attempts: int = Field(default=10, ge=1, le=100)
    mfa_rate_limit_window_seconds: int = Field(default=300, ge=1, le=3600)

    # Phase 4.6 Optional Langfuse Observability (disabled by default; SDK optional)
    langfuse_enabled: bool = Field(default=False)
    langfuse_public_key: str | None = Field(default=None, repr=False)
    langfuse_secret_key: str | None = Field(default=None, repr=False)
    langfuse_base_url: str | None = Field(default=None)
    langfuse_environment: str = Field(default="development")

    @field_validator("ai_provider", "speech_provider", "ai_embedding_provider")
    @classmethod
    def validate_ai_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"gemini", "mock"}:
            raise ValueError("Provider setting must be either 'gemini' or 'mock'.")
        return normalized

    @field_validator("email_provider")
    @classmethod
    def validate_email_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"smtp", "resend", "mock"}:
            raise ValueError("email_provider must be 'smtp', 'resend', or 'mock'.")
        return normalized

    @field_validator("jwt_algorithm")
    @classmethod
    def _validate_jwt_algorithm(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized != "HS256":
            raise ValueError("Only HS256 JWT signing algorithm is permitted.")
        return normalized

    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


_UNSET = object()


def require_jwt_secret_key(secret_key: str | None | object = _UNSET) -> str:
    """Return a validated JWT signing key or raise a configuration error."""
    resolved = settings.jwt_secret_key if secret_key is _UNSET else secret_key
    if not isinstance(resolved, str) or len(resolved.strip()) < MIN_JWT_SECRET_LENGTH:
        raise RuntimeError(
            "JWT_SECRET_KEY is not configured or is shorter than 32 characters. "
            "Set a cryptographically random JWT_SECRET_KEY in your environment or root .env file."
        )
    return resolved


settings = Settings()

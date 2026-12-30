"""Single-process stdlib sliding-window rate limiting and safe client-IP resolution.

Note: This in-memory limiter guards a single backend process against brute-force
and registration floods on hackathon/single-instance deployments. It is not a
distributed multi-worker rate limiter.
"""

from collections import OrderedDict, deque
from collections.abc import Callable, Sequence
import ipaddress
import math
import threading
import time

from fastapi import HTTPException, Request, status

from app.config import settings


class RateLimitExceededError(HTTPException):
    """HTTP 429 error carrying whether this block crossed a new window audit threshold."""

    def __init__(
        self,
        *,
        detail: str,
        retry_after: int,
        should_audit_block: bool,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=detail,
            headers={"Retry-After": str(retry_after)},
        )
        self.should_audit_block = should_audit_block


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter with bounded key storage."""

    def __init__(
        self,
        *,
        max_requests: int,
        window_seconds: float,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requests < 1:
            raise ValueError("max_requests must be >= 1.")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0.")
        if max_keys < 1:
            raise ValueError("max_keys must be >= 1.")

        self._max_requests = max_requests
        self._window_seconds = float(window_seconds)
        self._max_keys = max_keys
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()
        self._emitted_blocks: dict[str, float] = {}

    def _purge_expired_buckets_locked(self, cutoff: float) -> None:
        """Delete buckets whose newest recorded attempt is already outside the window."""
        expired_keys = [
            tracked_key
            for tracked_key, timestamps in self._buckets.items()
            if not timestamps or timestamps[-1] <= cutoff
        ]
        for tracked_key in expired_keys:
            del self._buckets[tracked_key]
            self._emitted_blocks.pop(tracked_key, None)

    def _mark_block_audit_locked(self, key: str, now: float, cutoff: float) -> bool:
        last_emitted = self._emitted_blocks.get(key)
        if last_emitted is None or last_emitted <= cutoff:
            if len(self._emitted_blocks) >= self._max_keys:
                stale = [k for k, ts in self._emitted_blocks.items() if ts <= cutoff]
                for k in stale:
                    del self._emitted_blocks[k]
                if len(self._emitted_blocks) >= self._max_keys:
                    return False
            self._emitted_blocks[key] = now
            return True
        return False

    def check_and_record_with_threshold(self, key: str) -> tuple[bool, int, bool]:
        """Record an attempt; return ``(allowed, retry_after_seconds, should_audit_block)``."""
        now = self._clock()
        cutoff = now - self._window_seconds

        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                if len(self._buckets) >= self._max_keys:
                    self._purge_expired_buckets_locked(cutoff)
                if len(self._buckets) >= self._max_keys:
                    oldest_bucket = next(iter(self._buckets.values()))
                    while oldest_bucket and oldest_bucket[0] <= cutoff:
                        oldest_bucket.popleft()
                    retry_after = (
                        max(1, math.ceil((oldest_bucket[0] + self._window_seconds) - now))
                        if oldest_bucket
                        else 1
                    )
                    should_audit = self._mark_block_audit_locked(
                        "__cache_overflow__", now, cutoff
                    )
                    return False, retry_after, should_audit
                bucket = deque()
                self._buckets[key] = bucket
            else:
                self._buckets.move_to_end(key)

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self._max_requests:
                retry_after = max(1, math.ceil((bucket[0] + self._window_seconds) - now))
                should_audit = self._mark_block_audit_locked(key, now, cutoff)
                return False, retry_after, should_audit

            bucket.append(now)
            return True, 0, False

    def check_and_record(self, key: str) -> tuple[bool, int]:
        """Record an attempt when within quota; return ``(allowed, retry_after_seconds)``."""
        allowed, retry_after, _ = self.check_and_record_with_threshold(key)
        return allowed, retry_after

    def key_count(self) -> int:
        """Return the number of currently tracked keys (bounded by ``max_keys``)."""
        with self._lock:
            return len(self._buckets)

    def clear(self) -> None:
        """Remove all tracked keys and timestamps."""
        with self._lock:
            self._buckets.clear()
            self._emitted_blocks.clear()

    def reconfigure(
        self,
        *,
        max_requests: int,
        window_seconds: float,
        max_keys: int,
    ) -> None:
        """Update rate-limit parameters and clear old buckets."""
        with self._lock:
            self._max_requests = max_requests
            self._window_seconds = float(window_seconds)
            self._max_keys = max_keys
            self._buckets.clear()
            self._emitted_blocks.clear()


def extract_client_ip(
    request: Request,
    trusted_proxies: Sequence[str] | None = None,
) -> str:
    """Resolve direct client address; trust X-Forwarded-For only from configured proxies."""
    direct_ip = request.client.host if request.client and request.client.host else "unknown"
    trusted = {
        ip.strip()
        for ip in (
            trusted_proxies if trusted_proxies is not None else settings.trusted_proxy_ips
        )
        if ip.strip()
    }

    if direct_ip not in trusted:
        return direct_ip

    raw_xff = request.headers.get("x-forwarded-for", "")
    if not raw_xff:
        return direct_ip

    # Walk right-to-left skipping configured proxies to avoid trusting spoofed leftmost entries.
    hops = [part.strip() for part in raw_xff.split(",") if part.strip()]
    for hop in reversed(hops):
        try:
            ipaddress.ip_address(hop)
        except ValueError:
            return direct_ip
        if hop not in trusted:
            return hop

    return direct_ip


login_rate_limiter = SlidingWindowRateLimiter(
    max_requests=settings.login_rate_limit_max_attempts,
    window_seconds=settings.login_rate_limit_window_seconds,
    max_keys=settings.rate_limit_max_keys,
)

login_ip_rate_limiter = SlidingWindowRateLimiter(
    max_requests=settings.login_ip_rate_limit_max_attempts,
    window_seconds=settings.login_ip_rate_limit_window_seconds,
    max_keys=settings.rate_limit_max_keys,
)

register_rate_limiter = SlidingWindowRateLimiter(
    max_requests=settings.register_rate_limit_max_attempts,
    window_seconds=settings.register_rate_limit_window_seconds,
    max_keys=settings.rate_limit_max_keys,
)

email_otp_rate_limiter = SlidingWindowRateLimiter(
    max_requests=settings.email_otp_rate_limit_max_attempts,
    window_seconds=settings.email_otp_rate_limit_window_seconds,
    max_keys=settings.rate_limit_max_keys,
)

email_otp_ip_rate_limiter = SlidingWindowRateLimiter(
    max_requests=settings.email_otp_ip_rate_limit_max_attempts,
    window_seconds=settings.email_otp_ip_rate_limit_window_seconds,
    max_keys=settings.rate_limit_max_keys,
)

mfa_rate_limiter = SlidingWindowRateLimiter(
    max_requests=settings.mfa_rate_limit_max_attempts,
    window_seconds=settings.mfa_rate_limit_window_seconds,
    max_keys=settings.rate_limit_max_keys,
)


def reset_rate_limiters() -> None:
    """Sync rate limiters with current settings and clear buckets (useful in tests)."""
    login_rate_limiter.reconfigure(
        max_requests=settings.login_rate_limit_max_attempts,
        window_seconds=settings.login_rate_limit_window_seconds,
        max_keys=settings.rate_limit_max_keys,
    )
    login_ip_rate_limiter.reconfigure(
        max_requests=settings.login_ip_rate_limit_max_attempts,
        window_seconds=settings.login_ip_rate_limit_window_seconds,
        max_keys=settings.rate_limit_max_keys,
    )
    register_rate_limiter.reconfigure(
        max_requests=settings.register_rate_limit_max_attempts,
        window_seconds=settings.register_rate_limit_window_seconds,
        max_keys=settings.rate_limit_max_keys,
    )
    email_otp_rate_limiter.reconfigure(
        max_requests=settings.email_otp_rate_limit_max_attempts,
        window_seconds=settings.email_otp_rate_limit_window_seconds,
        max_keys=settings.rate_limit_max_keys,
    )
    email_otp_ip_rate_limiter.reconfigure(
        max_requests=settings.email_otp_ip_rate_limit_max_attempts,
        window_seconds=settings.email_otp_ip_rate_limit_window_seconds,
        max_keys=settings.rate_limit_max_keys,
    )
    mfa_rate_limiter.reconfigure(
        max_requests=settings.mfa_rate_limit_max_attempts,
        window_seconds=settings.mfa_rate_limit_window_seconds,
        max_keys=settings.rate_limit_max_keys,
    )


def enforce_mfa_rate_limit(request: Request, challenge_prefix: str) -> None:
    """Rate-limit MFA challenge verification/enrollment by client IP and challenge prefix."""
    client_ip = extract_client_ip(request)
    allowed, retry_after, should_audit = mfa_rate_limiter.check_and_record_with_threshold(
        f"mfa:{client_ip}:{challenge_prefix[:16]}"
    )
    if not allowed:
        raise RateLimitExceededError(
            detail="Too many MFA verification attempts. Please sign in again later.",
            retry_after=retry_after,
            should_audit_block=should_audit,
        )


def enforce_email_otp_rate_limit(request: Request, normalized_email: str) -> None:
    """Enforce per-IP and per-(IP, email) limits on OTP verify/resend endpoints."""
    client_ip = extract_client_ip(request)
    ip_allowed, ip_retry_after, ip_should_audit = email_otp_ip_rate_limiter.check_and_record_with_threshold(
        f"email-otp-ip:{client_ip}"
    )
    if not ip_allowed:
        raise RateLimitExceededError(
            detail="Too many verification requests from this address. Please try again later.",
            retry_after=ip_retry_after,
            should_audit_block=ip_should_audit,
        )
    allowed, retry_after, should_audit = email_otp_rate_limiter.check_and_record_with_threshold(
        f"email-otp:{client_ip}:{normalized_email}"
    )
    if not allowed:
        raise RateLimitExceededError(
            detail="Too many verification attempts for this account. Please try again later.",
            retry_after=retry_after,
            should_audit_block=should_audit,
        )


def enforce_login_rate_limit(request: Request, normalized_email: str) -> None:
    """Enforce aggregate per-IP and targeted per-(IP, normalized email) login limits."""
    client_ip = extract_client_ip(request)

    ip_allowed, ip_retry_after, ip_should_audit = login_ip_rate_limiter.check_and_record_with_threshold(
        f"login-ip:{client_ip}"
    )
    if not ip_allowed:
        raise RateLimitExceededError(
            detail="Too many login attempts from this address. Please try again later.",
            retry_after=ip_retry_after,
            should_audit_block=ip_should_audit,
        )

    allowed, retry_after, should_audit = login_rate_limiter.check_and_record_with_threshold(
        f"login:{client_ip}:{normalized_email}"
    )
    if not allowed:
        raise RateLimitExceededError(
            detail="Too many login attempts. Please try again later.",
            retry_after=retry_after,
            should_audit_block=should_audit,
        )


def enforce_register_rate_limit(request: Request) -> None:
    """Reject registration floods keyed by client IP."""
    client_ip = extract_client_ip(request)
    allowed, retry_after, should_audit = register_rate_limiter.check_and_record_with_threshold(
        f"register:{client_ip}"
    )
    if not allowed:
        raise RateLimitExceededError(
            detail="Too many registration attempts. Please try again later.",
            retry_after=retry_after,
            should_audit_block=should_audit,
        )

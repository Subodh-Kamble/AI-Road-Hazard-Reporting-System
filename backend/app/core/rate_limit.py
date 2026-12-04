"""In-memory sliding-window rate limiter for authentication endpoints.

Note: This limiter stores counters in process memory and enforces limits per
single worker process. Multi-worker deployments require a shared store (e.g. Redis).
"""

import threading
import time
from collections import defaultdict, deque

from app.core.config import Settings, get_settings
from app.core.exceptions import RateLimitError


class InMemoryRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check_and_consume(
        self,
        keys: list[str],
        *,
        limit: int,
        window_seconds: int = 60,
    ) -> None:
        """Verify none of the keys exceed limit within window_seconds, then record the hit."""
        now = time.monotonic()
        cutoff = now - window_seconds

        with self._lock:
            for key in keys:
                bucket = self._buckets[key]
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()
                if len(bucket) >= limit:
                    raise RateLimitError(
                        message="Too many authentication requests. Please try again later."
                    )

            for key in keys:
                self._buckets[key].append(now)

    def reset(self) -> None:
        """Clear all recorded rate-limit buckets."""
        with self._lock:
            self._buckets.clear()


auth_rate_limiter = InMemoryRateLimiter()


def enforce_auth_rate_limit(
    *,
    scope: str,
    client_ip: str,
    email: str | None = None,
    settings: Settings | None = None,
) -> None:
    """Enforce per-IP and per-email rate limiting for sensitive auth routes."""
    resolved = settings or get_settings()
    keys = [f"{scope}:ip:{client_ip or 'unknown'}"]
    if email:
        keys.append(f"{scope}:email:{email.strip().lower()}")
    auth_rate_limiter.check_and_consume(
        keys,
        limit=resolved.RATE_LIMIT_AUTH_PER_MINUTE,
        window_seconds=60,
    )

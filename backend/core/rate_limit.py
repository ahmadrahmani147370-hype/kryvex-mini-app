"""In-process sliding-window rate limiter for authentication endpoints."""

from __future__ import annotations

from collections import defaultdict, deque
from time import monotonic

from fastapi import HTTPException, Request


class SlidingWindowRateLimiter:
    """Tracks hits per key over a rolling window and returns retry-after seconds."""

    # Drop idle keys every N checks so the per-IP dict cannot grow forever.
    _PRUNE_EVERY = 1000

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._checks = 0

    def reset(self) -> None:
        """Clear all recorded hits. Used by tests to isolate rate-limit cases."""
        self._hits.clear()

    def check(self, key: str, limit: int, window_seconds: int = 60) -> int | None:
        """Record a hit. Return Retry-After seconds when the limit is exceeded."""
        now = monotonic()
        window_start = now - window_seconds
        self._checks += 1
        if self._checks % self._PRUNE_EVERY == 0:
            self._prune(window_start)
        bucket = self._hits[key]
        while bucket and bucket[0] <= window_start:
            bucket.popleft()
        if len(bucket) >= limit:
            retry_after = int(bucket[0] + window_seconds - now) + 1
            return max(retry_after, 1)
        bucket.append(now)
        return None

    def _prune(self, window_start: float) -> None:
        for stale_key in [k for k, b in self._hits.items() if not b or b[-1] <= window_start]:
            self._hits.pop(stale_key, None)


auth_rate_limiter = SlidingWindowRateLimiter()


def reset_auth_rate_limiter() -> None:
    """Reset the process-wide auth limiter (test helper)."""
    auth_rate_limiter.reset()


def client_key(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def rate_limit_auth(request: Request) -> None:
    """FastAPI dependency that enforces the auth-per-minute limit."""
    from backend.core.config import get_settings

    settings = get_settings()
    retry_after = auth_rate_limiter.check(
        f"auth:{client_key(request)}",
        limit=settings.RATE_LIMIT_AUTH_PER_MINUTE,
        window_seconds=60,
    )
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many authentication attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )



admin_login_rate_limiter = SlidingWindowRateLimiter()


def reset_admin_login_rate_limiter() -> None:
    """Reset the process-wide admin login limiter (test helper)."""
    admin_login_rate_limiter.reset()


def rate_limit_admin_login(request: Request) -> None:
    """FastAPI dependency that enforces the admin-login-per-minute limit."""
    from backend.core.config import get_settings

    settings = get_settings()
    retry_after = admin_login_rate_limiter.check(
        f"admin-login:{client_key(request)}",
        limit=settings.RATE_LIMIT_ADMIN_LOGIN_PER_MINUTE,
        window_seconds=60,
    )
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many admin login attempts. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )

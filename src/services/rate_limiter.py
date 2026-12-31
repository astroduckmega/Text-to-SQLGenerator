from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from src.config.settings import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RateLimitResult:
    """Outcome of an LLM API rate-limit check."""

    allowed: bool
    retry_after_seconds: int = 0
    scope: str = "ok"  # ok | session | global | disabled
    backend: str = "memory"  # redis | memory | disabled


class RateLimiter:
    """Enforces per-session and global LLM API call limits.

    Uses Redis (Upstash-compatible fixed-window counter via INCR/EXPIRE) when
    a Redis client is available so limits are shared across restarts and
    replicas. Automatically falls back to a thread-safe in-memory sliding
    window if Redis is disabled or unreachable.
    """

    def __init__(self, settings: Settings, redis_client: Any | None = None) -> None:
        self._settings = settings
        self._enabled = settings.llm_rate_limit_enabled
        self._per_session_limit = settings.llm_rate_limit_requests
        self._global_limit = settings.llm_rate_limit_global_requests
        self._window_seconds = settings.llm_rate_limit_window_seconds
        self._redis = redis_client
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def _check_redis_bucket(self, key: str, limit: int) -> tuple[bool, int]:
        """Increment a Redis fixed-window counter and return (allowed, retry_after_s)."""
        now = int(time.time())
        window_id = now // self._window_seconds
        namespaced = f"text2sql:rl:{key}:{window_id}"
        count = int(self._redis.incr(namespaced))
        if count == 1:
            self._redis.expire(namespaced, self._window_seconds + 5)
        if count > limit:
            retry_after = max(1, self._window_seconds - (now % self._window_seconds))
            return False, retry_after
        return True, 0

    def _check_memory_bucket(self, key: str, limit: int) -> tuple[bool, int]:
        """Check and record a request in a thread-safe sliding window."""
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            dq = self._buckets.setdefault(key, deque())
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                oldest = dq[0]
                retry_after = max(1, math.ceil((oldest + self._window_seconds) - now))
                return False, retry_after
            dq.append(now)
            return True, 0

    def _check_bucket(self, key: str, limit: int) -> tuple[bool, int, str]:
        if limit <= 0:
            return True, 0, "disabled"
        if self._redis is not None:
            try:
                allowed, retry_after = self._check_redis_bucket(key, limit)
                return allowed, retry_after, "redis"
            except Exception as exc:
                logger.warning(
                    "Redis rate limiter failed (%s); falling back to in-memory limiter.",
                    type(exc).__name__,
                )
        allowed, retry_after = self._check_memory_bucket(key, limit)
        return allowed, retry_after, "memory"

    def allow_request(self, session_id: str | None = None) -> RateLimitResult:
        """Check per-session and global limits for an upcoming LLM API call."""
        if not self._enabled:
            return RateLimitResult(allowed=True, scope="disabled", backend="disabled")

        session_key = f"session:{(session_id or 'default').strip() or 'default'}"
        session_ok, session_retry, session_backend = self._check_bucket(
            session_key, self._per_session_limit
        )
        if not session_ok:
            return RateLimitResult(
                allowed=False,
                retry_after_seconds=session_retry,
                scope="session",
                backend=session_backend,
            )

        global_ok, global_retry, global_backend = self._check_bucket(
            "global", self._global_limit
        )
        if not global_ok:
            return RateLimitResult(
                allowed=False,
                retry_after_seconds=global_retry,
                scope="global",
                backend=global_backend,
            )

        return RateLimitResult(allowed=True, scope="ok", backend=global_backend)

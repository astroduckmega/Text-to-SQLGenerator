from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from pydantic import ValidationError

from src.config.settings import Settings
from src.models.contracts import ParsedSchema, SQLResponse

logger = logging.getLogger(__name__)


def _normalize_question(question: str) -> str:
    """Collapse redundant whitespace while preserving quoted values and punctuation."""
    return re.sub(r"\s+", " ", question.strip())


def build_cache_key(
    *,
    schema: ParsedSchema,
    question: str,
    dialect: str,
    model_id: str,
    prompt_version: str,
    response_schema_version: str,
    temperature: float = 0.0,
    reasoning_effort: str = "medium",
) -> str:
    """Build a deterministic namespaced SHA-256 Redis key (never contains secrets or raw query text)."""
    payload = {
        "schema": schema.canonical_signature(),
        "question": _normalize_question(question),
        "dialect": dialect.strip().lower(),
        "model_id": model_id.strip(),
        "prompt_version": prompt_version.strip(),
        "response_schema_version": response_schema_version.strip(),
        "temperature": temperature,
        "reasoning_effort": reasoning_effort,
    }
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return f"text2sql:{response_schema_version}:{digest}"


class CacheService:
    """Redis-backed cache for validated SQLResponse payloads with graceful outage handling."""

    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self._settings = settings
        self._enabled = settings.redis_enabled
        self._ttl = settings.redis_cache_ttl_seconds
        self._client = client
        self._init_attempted = client is not None

    def _get_client(self) -> Any | None:
        if not self._enabled:
            return None
        if self._client is not None:
            return self._client
        if self._init_attempted:
            return None
        self._init_attempted = True
        try:
            import redis

            self._client = redis.Redis.from_url(
                self._settings.redis_url,
                decode_responses=True,
                socket_timeout=self._settings.redis_socket_timeout_seconds,
                socket_connect_timeout=self._settings.redis_socket_timeout_seconds,
                retry_on_timeout=True,
                health_check_interval=30,
            )
            return self._client
        except Exception as exc:
            logger.warning("Redis client initialization failed (%s); caching bypassed.", type(exc).__name__)
            return None

    def health_check(self) -> bool:
        """Return True if Redis is enabled and responds to PING."""
        client = self._get_client()
        if client is None:
            return False
        try:
            return bool(client.ping())
        except Exception as exc:
            logger.warning("Redis health check failed (%s).", type(exc).__name__)
            return False

    def get(self, key: str) -> tuple[SQLResponse | None, str]:
        """Look up a validated response in Redis.

        Returns (response_or_none, status) where status is one of:
        `hit`, `miss`, `bypass`, `unavailable`, `corrupt`.
        """
        if not self._enabled:
            return None, "bypass"
        client = self._get_client()
        if client is None:
            return None, "unavailable"

        try:
            raw = client.get(key)
        except Exception as exc:
            logger.warning("Redis GET failed (%s); continuing without cache.", type(exc).__name__)
            return None, "unavailable"

        if raw is None:
            return None, "miss"

        try:
            data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
            parsed = SQLResponse.model_validate(data)
            return parsed, "hit"
        except (ValueError, TypeError, ValidationError) as exc:
            logger.warning("Corrupt Redis entry deleted (%s).", type(exc).__name__)
            try:
                client.delete(key)
            except Exception:
                pass
            return None, "corrupt"

    def set(self, key: str, response: SQLResponse) -> bool:
        """Store a validated SQLResponse with the configured TTL."""
        if not self._enabled:
            return False
        client = self._get_client()
        if client is None:
            return False
        try:
            payload = response.model_dump_json()
            client.set(key, payload, ex=self._ttl)
            return True
        except Exception as exc:
            logger.warning("Redis SET failed (%s); returning uncached result.", type(exc).__name__)
            return False

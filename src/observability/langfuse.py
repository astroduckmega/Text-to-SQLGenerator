from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterator

from src.config.settings import Settings

logger = logging.getLogger(__name__)


class NoOpObservation:
    """Safe no-op observation used when Langfuse is disabled or unavailable."""

    def update(self, **_: Any) -> None:
        return None


class LangfuseTracer:
    """Thin wrapper around Langfuse Python SDK (v3/v4/v5 OpenTelemetry API).

    Always degrades gracefully when Langfuse is disabled, unconfigured, or unreachable.
    Respects `LANGFUSE_CAPTURE_CONTENT` so raw schemas/questions/SQL are omitted by default.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: Any | None = None
        self._enabled = False
        self._init_client()

    def _init_client(self) -> None:
        if not self._settings.langfuse_enabled:
            return
        if not (self._settings.langfuse_public_key and self._settings.langfuse_secret_key):
            logger.warning("Langfuse enabled but keys are missing; tracing disabled.")
            return
        try:
            from langfuse import Langfuse

            self._client = Langfuse(
                public_key=self._settings.langfuse_public_key,
                secret_key=self._settings.langfuse_secret_key,
                host=self._settings.langfuse_base_url,
            )
            self._enabled = True
        except Exception as exc:
            logger.warning("Failed to initialize Langfuse client (%s); continuing without tracing.", type(exc).__name__)
            self._client = None
            self._enabled = False

    @property
    def enabled(self) -> bool:
        return self._enabled and self._client is not None

    def safe_payload(self, value: Any) -> Any:
        """Only include raw content when explicitly enabled via settings."""
        if self._settings.langfuse_capture_content:
            return value
        return "[redacted]"

    @contextmanager
    def start_observation(
        self,
        name: str,
        as_type: str = "span",
        **kwargs: Any,
    ) -> Iterator[Any]:
        """Context manager for a Langfuse span/generation observation."""
        if not self.enabled:
            yield NoOpObservation()
            return

        ctx = None
        try:
            ctx = self._client.start_as_current_observation(
                as_type=as_type,
                name=name,
                **kwargs,
            )
            observation = ctx.__enter__()
        except Exception as exc:
            logger.warning("Langfuse observation '%s' failed to start (%s).", name, type(exc).__name__)
            yield NoOpObservation()
            return

        try:
            yield observation
        except Exception as exc:
            try:
                observation.update(level="ERROR", status_message=type(exc).__name__)
            except Exception:
                pass
            raise
        finally:
            try:
                ctx.__exit__(None, None, None)
            except Exception:
                pass

    @contextmanager
    def propagate(self, **attrs: Any) -> Iterator[None]:
        """Propagate trace-level attributes (e.g., session_id, user_id, tags) to child observations."""
        if not self.enabled:
            yield
            return
        try:
            from langfuse import propagate_attributes

            with propagate_attributes(**attrs):
                yield
        except Exception:
            yield

    def get_current_trace_id(self) -> str | None:
        if not self.enabled:
            return None
        try:
            return self._client.get_current_trace_id()
        except Exception:
            return None

    def flush(self) -> None:
        if not self.enabled:
            return
        try:
            self._client.flush()
        except Exception as exc:
            logger.warning("Langfuse flush failed (%s).", type(exc).__name__)

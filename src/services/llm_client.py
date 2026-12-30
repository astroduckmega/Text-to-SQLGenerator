from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Any

from src.config.settings import Settings
from src.models.contracts import ProviderResult, SQLRequest, SQLResponse, TokenUsage

logger = logging.getLogger(__name__)


class LLMProviderError(RuntimeError):
    """Application-level error raised when an LLM provider call fails."""

    def __init__(self, message: str, *, error_category: str = "provider_error", retryable: bool = False) -> None:
        super().__init__(message)
        self.error_category = error_category
        self.retryable = retryable


class LLMProvider(ABC):
    """Provider-neutral interface for Text-to-SQL generation."""

    provider_name: str
    model_name: str

    @property
    def model_id(self) -> str:
        return f"{self.provider_name}:{self.model_name}"

    @abstractmethod
    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        request: SQLRequest,
        prompt_version: str,
    ) -> ProviderResult:
        """Send prompts to the underlying model and return a normalized ProviderResult."""


def load_system_prompt(settings: Settings) -> str:
    """Load the versioned system prompt from disk."""
    path = settings.prompt_path
    if not path.is_file():
        raise FileNotFoundError(f"Prompt file not found: {path}")
    return path.read_text(encoding="utf-8").strip()


def build_user_prompt(request: SQLRequest) -> str:
    """Build a delimited user prompt that treats schema and question as untrusted data."""
    return (
        f"SQL Dialect: {request.dialect}\n\n"
        "<<<DATABASE_CONTEXT>>>\n"
        f"{request.database_context}\n"
        "<<<END_DATABASE_CONTEXT>>>\n\n"
        "<<<USER_QUESTION>>>\n"
        f"{request.question}\n"
        "<<<END_USER_QUESTION>>>\n\n"
        "Return only valid JSON matching the required four-field contract."
    )


def build_repair_prompt(request: SQLRequest, invalid_output: str, validation_error: str) -> str:
    """Construct a single bounded repair prompt without encouraging schema invention."""
    return (
        f"SQL Dialect: {request.dialect}\n\n"
        "<<<DATABASE_CONTEXT>>>\n"
        f"{request.database_context}\n"
        "<<<END_DATABASE_CONTEXT>>>\n\n"
        "<<<USER_QUESTION>>>\n"
        f"{request.question}\n"
        "<<<END_USER_QUESTION>>>\n\n"
        "Your previous response did not match the required JSON contract.\n"
        f"Validation error: {validation_error}\n"
        "Previous response (for formatting repair only):\n"
        f"{invalid_output[:2000]}\n\n"
        "Fix ONLY the JSON structure so it contains exactly the four keys "
        "(sql_query, explanation, tables_used, conditions_applied) with the required types. "
        "Do NOT invent any missing tables, columns, or business rules."
    )


class GroqLLMClient(LLMProvider):
    """Groq adapter using `openai/gpt-oss-120b` with strict structured outputs."""

    def __init__(self, settings: Settings, client: Any | None = None) -> None:
        self._settings = settings
        self.provider_name = "groq"
        self.model_name = settings.groq_model
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._settings.groq_api_key:
            raise LLMProviderError(
                "GROQ_API_KEY is not configured. Set it in your .env file or environment.",
                error_category="missing_api_key",
                retryable=False,
            )
        from groq import Groq

        self._client = Groq(
            api_key=self._settings.groq_api_key,
            timeout=self._settings.llm_timeout_seconds,
            max_retries=self._settings.llm_max_retries,
        )
        return self._client

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        request: SQLRequest,
        prompt_version: str,
    ) -> ProviderResult:
        del request, prompt_version  # Metadata logged by orchestrator/tracer
        client = self._get_client()

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        start = time.perf_counter()
        try:
            completion = client.chat.completions.create(
                model=self.model_name,
                messages=messages,
                temperature=self._settings.llm_temperature,
                reasoning_effort=self._settings.llm_reasoning_effort,
                response_format={
                    "type": "json_schema",
                    "json_schema": SQLResponse.json_schema_for_llm(),
                },
            )
        except Exception as exc:
            # Handle transient or unsupported parameter issues cleanly
            exc_name = type(exc).__name__
            err_msg = str(exc)
            lower_msg = err_msg.lower()

            if "json_schema" in lower_msg or "response_format" in lower_msg:
                logger.warning("Strict json_schema rejected (%s); falling back to json_object.", exc_name)
                try:
                    completion = client.chat.completions.create(
                        model=self.model_name,
                        messages=messages,
                        temperature=self._settings.llm_temperature,
                        reasoning_effort=self._settings.llm_reasoning_effort,
                        response_format={"type": "json_object"},
                    )
                except Exception as fallback_exc:
                    raise self._translate_error(fallback_exc) from fallback_exc
            else:
                raise self._translate_error(exc) from exc

        latency_ms = (time.perf_counter() - start) * 1000.0
        choice = completion.choices[0] if getattr(completion, "choices", None) else None
        raw_text = (choice.message.content or "") if choice and choice.message else ""
        finish_reason = getattr(choice, "finish_reason", None) if choice else None

        usage = TokenUsage()
        raw_usage = getattr(completion, "usage", None)
        if raw_usage is not None:
            usage = TokenUsage(
                input_tokens=getattr(raw_usage, "prompt_tokens", None),
                output_tokens=getattr(raw_usage, "completion_tokens", None),
                total_tokens=getattr(raw_usage, "total_tokens", None),
            )

        return ProviderResult(
            raw_text=raw_text,
            model=getattr(completion, "model", None) or self.model_name,
            provider=self.provider_name,
            latency_ms=latency_ms,
            usage=usage,
            finish_reason=finish_reason,
        )

    @staticmethod
    def _translate_error(exc: Exception) -> LLMProviderError:
        name = type(exc).__name__
        low = name.lower()
        msg_low = str(exc).lower()

        if "timeout" in low or "timeout" in msg_low:
            return LLMProviderError(
                "The LLM request timed out. Please try again.",
                error_category="timeout",
                retryable=True,
            )
        if "ratelimit" in low or "rate limit" in msg_low or "429" in msg_low:
            return LLMProviderError(
                "The LLM provider rate limit was reached. Please wait a moment and retry.",
                error_category="rate_limit",
                retryable=True,
            )
        if "auth" in low or "api_key" in msg_low or "401" in msg_low:
            return LLMProviderError(
                "Authentication with the LLM provider failed. Check your GROQ_API_KEY configuration.",
                error_category="auth_error",
                retryable=False,
            )
        return LLMProviderError(
            "Unable to generate SQL right now due to a provider error. Please try again.",
            error_category="provider_error",
            retryable=False,
        )


def build_llm_provider(settings: Settings) -> LLMProvider:
    """Factory that constructs the configured LLM provider adapter."""
    provider = settings.llm_provider.strip().lower()
    if provider == "groq":
        return GroqLLMClient(settings)
    raise ValueError(f"Unsupported LLM_PROVIDER '{settings.llm_provider}'. Supported: groq.")

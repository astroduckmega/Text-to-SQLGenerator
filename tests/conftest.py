from __future__ import annotations

from typing import Any

import pytest

from src.config.settings import Settings
from src.models.contracts import ProviderResult, SQLRequest, TokenUsage
from src.services.llm_client import LLMProvider


class FakeLLMProvider(LLMProvider):
    """Deterministic fake LLM provider for tests."""

    def __init__(self, responses: list[str] | None = None, *, error: Exception | None = None) -> None:
        self.provider_name = "groq"
        self.model_name = "openai/gpt-oss-120b"
        self._responses = list(responses or [])
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        request: SQLRequest,
        prompt_version: str,
    ) -> ProviderResult:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "dialect": request.dialect,
                "prompt_version": prompt_version,
            }
        )
        if self._error is not None:
            raise self._error
        raw = self._responses.pop(0) if self._responses else "{}"
        return ProviderResult(
            raw_text=raw,
            model=self.model_name,
            provider=self.provider_name,
            latency_ms=12.5,
            usage=TokenUsage(input_tokens=40, output_tokens=20, total_tokens=60),
            finish_reason="stop",
        )


class FakeRedis:
    """In-memory Redis stand-in for unit and integration tests."""

    def __init__(self, *, fail_get: bool = False, fail_set: bool = False) -> None:
        self.store: dict[str, str] = {}
        self.fail_get = fail_get
        self.fail_set = fail_set
        self.deleted_keys: list[str] = []

    def ping(self) -> bool:
        if self.fail_get:
            raise ConnectionError("Redis unavailable")
        return True

    def get(self, key: str) -> str | None:
        if self.fail_get:
            raise ConnectionError("Redis unavailable")
        return self.store.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        del ex
        if self.fail_set:
            raise ConnectionError("Redis write failed")
        self.store[key] = value
        return True

    def delete(self, key: str) -> int:
        self.deleted_keys.append(key)
        return 1 if self.store.pop(key, None) is not None else 0

    def incr(self, key: str) -> int:
        if self.fail_get:
            raise ConnectionError("Redis unavailable")
        current = int(self.store.get(key, "0")) + 1
        self.store[key] = str(current)
        return current

    def expire(self, key: str, seconds: int) -> bool:
        del key, seconds
        return True


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        llm_provider="groq",
        groq_api_key="test-key",
        groq_model="openai/gpt-oss-120b",
        redis_enabled=True,
        langfuse_enabled=False,
    )

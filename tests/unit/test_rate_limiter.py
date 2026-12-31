from __future__ import annotations

import json

from src.config.settings import Settings
from src.models.contracts import InternalStatus
from src.services.cache_service import CacheService
from src.services.orchestrator import TextToSQLOrchestrator
from src.services.rate_limiter import RateLimiter
from tests.conftest import FakeLLMProvider, FakeRedis


def test_in_memory_per_session_rate_limit() -> None:
    settings = Settings(
        llm_rate_limit_enabled=True,
        llm_rate_limit_requests=2,
        llm_rate_limit_global_requests=10,
        llm_rate_limit_window_seconds=60,
    )
    limiter = RateLimiter(settings)

    assert limiter.allow_request("s1").allowed is True
    assert limiter.allow_request("s1").allowed is True
    blocked = limiter.allow_request("s1")
    assert blocked.allowed is False
    assert blocked.scope == "session"
    assert blocked.backend == "memory"
    assert blocked.retry_after_seconds >= 1

    # A different session still has quota
    assert limiter.allow_request("s2").allowed is True


def test_in_memory_global_rate_limit() -> None:
    settings = Settings(
        llm_rate_limit_enabled=True,
        llm_rate_limit_requests=5,
        llm_rate_limit_global_requests=2,
        llm_rate_limit_window_seconds=60,
    )
    limiter = RateLimiter(settings)

    assert limiter.allow_request("s1").allowed is True
    assert limiter.allow_request("s2").allowed is True
    blocked = limiter.allow_request("s3")
    assert blocked.allowed is False
    assert blocked.scope == "global"


def test_redis_rate_limit_and_fallback() -> None:
    settings = Settings(
        llm_rate_limit_enabled=True,
        llm_rate_limit_requests=2,
        llm_rate_limit_global_requests=10,
        llm_rate_limit_window_seconds=60,
    )
    fake_redis = FakeRedis()
    limiter = RateLimiter(settings, redis_client=fake_redis)

    r1 = limiter.allow_request("s1")
    r2 = limiter.allow_request("s1")
    r3 = limiter.allow_request("s1")
    assert r1.allowed is True and r1.backend == "redis"
    assert r2.allowed is True and r2.backend == "redis"
    assert r3.allowed is False and r3.scope == "session" and r3.backend == "redis"

    # Simulate Redis outage -> falls back to in-memory limiter gracefully
    fake_redis.fail_get = True
    fallback = limiter.allow_request("s_outage")
    assert fallback.allowed is True
    assert fallback.backend == "memory"


def test_cache_hit_does_not_consume_rate_limit(test_settings: Settings) -> None:
    settings = test_settings.model_copy(
        update={
            "llm_rate_limit_enabled": True,
            "llm_rate_limit_requests": 1,
            "llm_rate_limit_global_requests": 10,
            "llm_rate_limit_window_seconds": 60,
        }
    )
    good_json = json.dumps(
        {
            "sql_query": "SELECT * FROM users WHERE age > 25;",
            "explanation": "Returns users older than 25.",
            "tables_used": ["users"],
            "conditions_applied": ["age > 25"],
        }
    )
    llm = FakeLLMProvider([good_json])
    redis = FakeRedis()
    cache = CacheService(settings, client=redis)
    limiter = RateLimiter(settings, redis_client=redis)
    orch = TextToSQLOrchestrator(
        settings=settings,
        llm_provider=llm,
        cache_service=cache,
        rate_limiter=limiter,
    )

    # First call: MISS -> calls LLM and uses the 1 allowed token
    first = orch.handle(
        database_context="Table users(id, name, age, city)",
        question="Show all users older than 25",
        dialect="postgres",
        session_id="sess-1",
    )
    assert first.status == InternalStatus.SUCCESS
    assert len(llm.calls) == 1

    # Second identical call: HIT -> does NOT burn quota or call LLM
    second = orch.handle(
        database_context="Table users(id, name, age, city)",
        question="Show all users older than 25",
        dialect="postgres",
        session_id="sess-1",
    )
    assert second.status == InternalStatus.CACHE_HIT
    assert len(llm.calls) == 1

    # Third different uncached question: MISS -> blocked by rate limiter
    third = orch.handle(
        database_context="Table users(id, name, age, city)",
        question="Show all users older than 30",
        dialect="postgres",
        session_id="sess-1",
    )
    assert third.status == InternalStatus.RATE_LIMITED
    assert third.response.sql_query == ""
    assert len(llm.calls) == 1

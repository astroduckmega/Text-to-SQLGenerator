from __future__ import annotations

import json

from src.config.settings import Settings
from src.models.contracts import InternalStatus
from src.services.cache_service import CacheService
from src.services.llm_client import LLMProviderError
from src.services.orchestrator import TextToSQLOrchestrator
from tests.conftest import FakeLLMProvider, FakeRedis


def test_happy_path_then_cache_hit(test_settings: Settings) -> None:
    good_json = json.dumps(
        {
            "sql_query": "SELECT * FROM users WHERE age > 25;",
            "explanation": "Retrieves users older than 25.",
            "tables_used": ["users"],
            "conditions_applied": ["age > 25"],
        }
    )
    llm = FakeLLMProvider([good_json])
    redis = FakeRedis()
    orch = TextToSQLOrchestrator(
        settings=test_settings,
        llm_provider=llm,
        cache_service=CacheService(test_settings, client=redis),
    )

    first = orch.handle(
        database_context="Table users(id, name, age, city)",
        question="Show all users older than 25",
        dialect="postgres",
    )
    assert first.status == InternalStatus.SUCCESS
    assert first.cache_status == "miss"
    assert len(llm.calls) == 1
    assert set(first.response.model_dump().keys()) == {
        "sql_query",
        "explanation",
        "tables_used",
        "conditions_applied",
    }

    second = orch.handle(
        database_context="Table users(id, name, age, city)",
        question="Show all users older than 25",
        dialect="postgres",
    )
    assert second.status == InternalStatus.CACHE_HIT
    assert second.cache_status == "hit"
    assert len(llm.calls) == 1  # LLM not called on cache hit


def test_redis_outage_does_not_block_generation(test_settings: Settings) -> None:
    good_json = json.dumps(
        {
            "sql_query": "SELECT * FROM users WHERE age > 25;",
            "explanation": "Retrieves users older than 25.",
            "tables_used": ["users"],
            "conditions_applied": ["age > 25"],
        }
    )
    llm = FakeLLMProvider([good_json])
    redis = FakeRedis(fail_get=True, fail_set=True)
    orch = TextToSQLOrchestrator(
        settings=test_settings,
        llm_provider=llm,
        cache_service=CacheService(test_settings, client=redis),
    )

    res = orch.handle(
        database_context="Table users(id, name, age, city)",
        question="Show all users older than 25",
        dialect="postgres",
    )
    assert res.status == InternalStatus.SUCCESS
    assert res.cache_status == "unavailable"


def test_malformed_json_uses_single_repair_and_succeeds(test_settings: Settings) -> None:
    bad_json = "Sorry, here is your query: SELECT * FROM users;"
    repaired_json = json.dumps(
        {
            "sql_query": "SELECT * FROM users;",
            "explanation": "All users.",
            "tables_used": ["users"],
            "conditions_applied": [],
        }
    )
    llm = FakeLLMProvider([bad_json, repaired_json])
    redis = FakeRedis()
    orch = TextToSQLOrchestrator(
        settings=test_settings,
        llm_provider=llm,
        cache_service=CacheService(test_settings, client=redis),
    )

    res = orch.handle(
        database_context="Table users(id, name, age, city)",
        question="Show all users",
        dialect="postgres",
    )
    assert res.status == InternalStatus.SUCCESS
    assert len(llm.calls) == 2


def test_invalid_sql_column_is_rejected_and_not_cached(test_settings: Settings) -> None:
    hallucinated_json = json.dumps(
        {
            "sql_query": "SELECT * FROM users WHERE salary > 50000;",
            "explanation": "Users with salary above 50000.",
            "tables_used": ["users"],
            "conditions_applied": ["salary > 50000"],
        }
    )
    llm = FakeLLMProvider([hallucinated_json])
    redis = FakeRedis()
    orch = TextToSQLOrchestrator(
        settings=test_settings,
        llm_provider=llm,
        cache_service=CacheService(test_settings, client=redis),
    )

    res = orch.handle(
        database_context="Table users(id, name, age, city)",
        question="Show users earning over 50000",
        dialect="postgres",
    )
    assert res.status == InternalStatus.VALIDATION_FAILED
    assert res.response.sql_query == ""
    cache_keys = [k for k in redis.store if not k.startswith("text2sql:rl:")]
    assert len(cache_keys) == 0  # Must NOT cache failed validation


def test_llm_error_is_handled_safely_and_not_cached(test_settings: Settings) -> None:
    llm = FakeLLMProvider(
        error=LLMProviderError("The LLM request timed out.", error_category="timeout", retryable=True)
    )
    redis = FakeRedis()
    orch = TextToSQLOrchestrator(
        settings=test_settings,
        llm_provider=llm,
        cache_service=CacheService(test_settings, client=redis),
    )

    res = orch.handle(
        database_context="Table users(id, name, age, city)",
        question="Show all users",
        dialect="postgres",
    )
    assert res.status == InternalStatus.LLM_ERROR
    assert res.response.sql_query == ""
    cache_keys = [k for k in redis.store if not k.startswith("text2sql:rl:")]
    assert len(cache_keys) == 0

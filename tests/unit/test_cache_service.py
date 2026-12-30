from __future__ import annotations

from src.config.settings import Settings
from src.models.contracts import SQLResponse
from src.services.cache_service import CacheService, build_cache_key
from src.services.schema_parser import parse_schema
from tests.conftest import FakeRedis


def test_cache_key_changes_on_relevant_inputs() -> None:
    s1 = parse_schema("Table users(id, name, age)")
    s2 = parse_schema("Table users(id, name, city)")

    k_base = build_cache_key(
        schema=s1,
        question="Show users older than 25",
        dialect="postgres",
        model_id="groq:openai/gpt-oss-120b",
        prompt_version="text_to_sql_v1",
        response_schema_version="v1",
    )
    k_same = build_cache_key(
        schema=s1,
        question="  Show   users older than 25 ",
        dialect="postgres",
        model_id="groq:openai/gpt-oss-120b",
        prompt_version="text_to_sql_v1",
        response_schema_version="v1",
    )
    k_schema = build_cache_key(
        schema=s2,
        question="Show users older than 25",
        dialect="postgres",
        model_id="groq:openai/gpt-oss-120b",
        prompt_version="text_to_sql_v1",
        response_schema_version="v1",
    )
    k_dialect = build_cache_key(
        schema=s1,
        question="Show users older than 25",
        dialect="mysql",
        model_id="groq:openai/gpt-oss-120b",
        prompt_version="text_to_sql_v1",
        response_schema_version="v1",
    )
    k_prompt = build_cache_key(
        schema=s1,
        question="Show users older than 25",
        dialect="postgres",
        model_id="groq:openai/gpt-oss-120b",
        prompt_version="text_to_sql_v2",
        response_schema_version="v1",
    )

    assert k_base == k_same
    assert k_base != k_schema
    assert k_base != k_dialect
    assert k_base != k_prompt


def test_cache_corrupt_entry_is_deleted(test_settings: Settings) -> None:
    redis = FakeRedis()
    redis.store["k1"] = "{not valid json"
    cache = CacheService(test_settings, client=redis)

    val, status = cache.get("k1")
    assert val is None
    assert status == "corrupt"
    assert "k1" in redis.deleted_keys


def test_cache_round_trip(test_settings: Settings) -> None:
    redis = FakeRedis()
    cache = CacheService(test_settings, client=redis)
    resp = SQLResponse(
        sql_query="SELECT * FROM users;",
        explanation="All users.",
        tables_used=["users"],
        conditions_applied=[],
    )

    assert cache.set("k2", resp) is True
    loaded, status = cache.get("k2")
    assert status == "hit"
    assert loaded == resp

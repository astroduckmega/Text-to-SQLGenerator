from __future__ import annotations

from src.models.contracts import InternalStatus
from src.services.guardrails import run_pre_generation_guardrails
from src.services.schema_parser import parse_schema


def test_allows_clear_request() -> None:
    schema = parse_schema("Table users(id, name, age, city)")
    decision = run_pre_generation_guardrails("Show all users older than 25", schema)
    assert decision.allowed is True
    assert decision.status == InternalStatus.SUCCESS


def test_blocks_ambiguous_recent_without_definition() -> None:
    schema = parse_schema("Table users(id, name, created_at)")
    decision = run_pre_generation_guardrails("Show recent users", schema)
    assert not decision.allowed
    assert decision.status == InternalStatus.AMBIGUOUS_TERM
    assert decision.response is not None
    assert decision.response.sql_query == ""
    assert any("Unclear:" in item for item in decision.response.conditions_applied)


def test_allows_recent_when_defined_in_schema_context() -> None:
    schema = parse_schema(
        "Table users(id, name, created_at)\n"
        "Definition: recent means created_at >= CURRENT_DATE - INTERVAL '7 days'"
    )
    decision = run_pre_generation_guardrails("Show recent users", schema)
    assert decision.allowed is True


def test_blocks_missing_column_age() -> None:
    schema = parse_schema("Table users(id, name, city)")
    decision = run_pre_generation_guardrails("Show users older than 25", schema)
    assert not decision.allowed
    assert decision.status == InternalStatus.NEEDS_CLARIFICATION
    assert decision.response is not None
    assert decision.response.sql_query == ""
    assert "age" in decision.response.explanation.lower()


def test_blocks_missing_payments_table() -> None:
    schema = parse_schema("Table users(id, name, age)")
    decision = run_pre_generation_guardrails("Show users and their payments", schema)
    assert not decision.allowed
    assert decision.status == InternalStatus.NEEDS_CLARIFICATION
    assert decision.response is not None
    assert decision.response.sql_query == ""

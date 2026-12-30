from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.models.contracts import SQLRequest, SQLResponse


def test_sql_response_exact_contract() -> None:
    resp = SQLResponse(
        sql_query="SELECT * FROM users WHERE age > 25;",
        explanation="Returns users older than 25.",
        tables_used=["users"],
        conditions_applied=["age > 25"],
    )
    assert set(resp.model_dump().keys()) == {
        "sql_query",
        "explanation",
        "tables_used",
        "conditions_applied",
    }


def test_sql_response_rejects_extra_keys() -> None:
    with pytest.raises(ValidationError):
        SQLResponse(
            sql_query="SELECT 1;",
            explanation="ok",
            tables_used=[],
            conditions_applied=[],
            confidence=0.95,  # type: ignore[call-arg]
        )


def test_sql_response_rejects_wrong_types() -> None:
    with pytest.raises(ValidationError):
        SQLResponse(
            sql_query="SELECT 1;",
            explanation="ok",
            tables_used="users",  # type: ignore[arg-type]
            conditions_applied=[],
        )


def test_sql_response_json_schema_strict() -> None:
    wrapped = SQLResponse.json_schema_for_llm()
    assert wrapped["strict"] is True
    assert wrapped["schema"]["additionalProperties"] is False
    assert set(wrapped["schema"]["required"]) == {
        "sql_query",
        "explanation",
        "tables_used",
        "conditions_applied",
    }


def test_sql_request_dialect_validation() -> None:
    req = SQLRequest(
        database_context="Table users(id, name)",
        question="Show users",
        dialect="PostgreSQL",
    )
    assert req.dialect == "postgres"

    with pytest.raises(ValidationError):
        SQLRequest(
            database_context="Table users(id, name)",
            question="Show users",
            dialect="oracle_unsupported",
        )

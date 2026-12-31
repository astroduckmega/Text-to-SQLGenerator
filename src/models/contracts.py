from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.config.settings import SUPPORTED_DIALECTS


class InternalStatus(str, Enum):
    """Internal pipeline status codes (kept separate from the public 4-field contract)."""

    SUCCESS = "success"
    CACHE_HIT = "cache_hit"
    NEEDS_CLARIFICATION = "needs_clarification"
    MISSING_SCHEMA = "missing_schema"
    MISSING_QUESTION = "missing_question"
    INVALID_SCHEMA = "invalid_schema"
    INVALID_DIALECT = "invalid_dialect"
    INPUT_TOO_LARGE = "input_too_large"
    AMBIGUOUS_TERM = "ambiguous_term"
    BLOCKED_SCOPE = "blocked_scope"
    BLOCKED_INJECTION = "blocked_injection"
    SQL_POLICY_VIOLATION = "sql_policy_violation"
    VALIDATION_FAILED = "validation_failed"
    RATE_LIMITED = "rate_limited"
    LLM_ERROR = "llm_error"


class SQLRequest(BaseModel):
    """Validated user request for Text-to-SQL generation."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    database_context: str = Field(..., min_length=1, max_length=12000)
    question: str = Field(..., min_length=1, max_length=1000)
    dialect: str = Field(default="postgres")

    @field_validator("dialect")
    @classmethod
    def validate_dialect(cls, value: str) -> str:
        normalized = value.strip().lower()
        aliases = {"postgresql": "postgres", "psql": "postgres", "sqlite3": "sqlite"}
        normalized = aliases.get(normalized, normalized)
        if normalized not in SUPPORTED_DIALECTS:
            allowed = ", ".join(SUPPORTED_DIALECTS)
            raise ValueError(f"Unsupported SQL dialect '{value}'. Allowed: {allowed}.")
        return normalized


class SQLResponse(BaseModel):
    """Exact public four-field JSON response contract."""

    model_config = ConfigDict(extra="forbid", strict=True)

    sql_query: str
    explanation: str
    tables_used: list[str]
    conditions_applied: list[str]

    @classmethod
    def json_schema_for_llm(cls) -> dict[str, Any]:
        """Return a strict JSON schema compatible with Groq Structured Outputs."""
        schema = cls.model_json_schema()
        schema["additionalProperties"] = False
        schema["required"] = [
            "sql_query",
            "explanation",
            "tables_used",
            "conditions_applied",
        ]
        return {
            "name": "text_to_sql_response",
            "strict": True,
            "schema": schema,
        }


class ParsedSchema(BaseModel):
    """Normalized representation of the user-supplied database schema."""

    model_config = ConfigDict(extra="forbid")

    raw_text: str
    tables: dict[str, list[str]] = Field(default_factory=dict)
    column_types: dict[str, dict[str, str]] = Field(default_factory=dict)
    relationships: list[str] = Field(default_factory=list)
    definitions: list[str] = Field(default_factory=list)
    parse_errors: list[str] = Field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return bool(self.tables) and not self.parse_errors

    @property
    def normalized_tables(self) -> dict[str, set[str]]:
        return {
            table.lower(): {col.lower() for col in cols}
            for table, cols in self.tables.items()
        }

    @property
    def table_count(self) -> int:
        return len(self.tables)

    @property
    def column_count(self) -> int:
        return sum(len(cols) for cols in self.tables.values())

    def canonical_signature(self) -> dict[str, Any]:
        """Stable canonical structure used for cache key generation."""
        return {
            "tables": {
                table.lower(): sorted(col.lower() for col in cols)
                for table, cols in sorted(self.tables.items(), key=lambda kv: kv[0].lower())
            },
            "relationships": sorted(r.strip().lower() for r in self.relationships),
            "definitions": sorted(d.strip().lower() for d in self.definitions),
        }


class TokenUsage(BaseModel):
    """Token counts reported by the LLM provider (None when unavailable)."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None


class ProviderResult(BaseModel):
    """Provider-neutral LLM response envelope."""

    raw_text: str
    model: str
    provider: str
    latency_ms: float
    usage: TokenUsage = Field(default_factory=TokenUsage)
    finish_reason: str | None = None


class ValidationResult(BaseModel):
    """Outcome of independent SQLGlot + schema validation."""

    is_valid: bool
    formatted_sql: str = ""
    extracted_tables: list[str] = Field(default_factory=list)
    extracted_columns: list[str] = Field(default_factory=list)
    extracted_conditions: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class GenerationResult(BaseModel):
    """Internal orchestrator result combining public contract and diagnostics."""

    response: SQLResponse
    status: InternalStatus
    request_id: str
    cache_status: str = "bypass"  # hit | miss | bypass | unavailable | error
    model_id: str = ""
    prompt_version: str = ""
    latency_ms: float = 0.0
    validation_errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    usage: TokenUsage | None = None
    trace_id: str | None = None

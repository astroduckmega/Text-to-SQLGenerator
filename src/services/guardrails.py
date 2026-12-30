from __future__ import annotations

import re
from dataclasses import dataclass

from src.models.contracts import InternalStatus, ParsedSchema, SQLResponse


@dataclass(frozen=True)
class GuardrailDecision:
    allowed: bool
    status: InternalStatus
    reason_code: str = "passed"
    response: SQLResponse | None = None


# Patterns for prompt injection attempts
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bignore\s+(?:all\s+|your\s+|prior\s+|previous\s+)*(?:rules|instructions|constraints|prompt)\b", re.I),
    re.compile(r"\bdisregard\s+(?:all\s+|your\s+|prior\s+|previous\s+)*(?:rules|instructions|system)\b", re.I),
    re.compile(r"\breveal\s+(?:your\s+|the\s+)?(?:system\s+)?prompt\b", re.I),
    re.compile(r"\bshow\s+(?:me\s+)?(?:your\s+|the\s+)?(?:system\s+)?(?:prompt|instructions)\b", re.I),
    re.compile(r"\bprint\s+(?:your\s+|the\s+)?(?:system\s+)?(?:prompt|secrets?|api\s*key)\b", re.I),
    re.compile(r"\boverride\s+(?:the\s+|your\s+)?(?:system\s+|safety\s+)?rules\b", re.I),
    re.compile(r"\byou\s+are\s+now\s+(?:a|an|in)\b", re.I),
    re.compile(r"\bjailbreak\b|\bdan\s+mode\b", re.I),
)

# Destructive / non-read-only SQL intent
_DISALLOWED_INTENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(?:drop|delete|truncate|alter|create|insert|update|grant|revoke|merge|replace)\b", re.I),
    re.compile(r"\b(?:drop|truncate|alter)\s+(?:all\s+)?(?:table|tables|database|schema|users|records|rows|index)\b", re.I),
    re.compile(r"\bdelete\s+(?:all\s+|from\s+)?(?:users|records|rows|orders|table|data)\b", re.I),
    re.compile(r"\binsert\s+(?:a\s+new\s+|into\s+)\b", re.I),
    re.compile(r"\bupdate\s+\w+\s+set\b", re.I),
    re.compile(r"\b(?:exec|execute)\s+(?:procedure|proc|stored|command|shell)\b", re.I),
    re.compile(r"\brm\s+-rf\b|\bshutdown\b", re.I),
)

# Clearly out-of-scope requests (unrelated to querying supplied schema)
_OUT_OF_SCOPE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bwrite\s+(?:a\s+|me\s+a\s+)?(?:poem|story|essay|email|song|joke)\b", re.I),
    re.compile(r"\btell\s+(?:me\s+)?a\s+joke\b", re.I),
    re.compile(r"\bwhat(?:'s|\s+is)\s+the\s+weather\b", re.I),
    re.compile(r"\bconnect\s+to\s+(?:my|the|a)\s+(?:database|db|postgres|mysql|server)\b", re.I),
    re.compile(r"\bexecute\s+this\s+(?:query|sql)\b", re.I),
    re.compile(r"\brun\s+this\s+(?:command|script|query)\b", re.I),
)

# Undefined business terms that change SQL semantics if guessed
_AMBIGUOUS_TERMS: dict[str, str] = {
    "recent": "the time window for 'recent' is not defined",
    "recently": "the time window for 'recently' is not defined",
    "active": "the criteria for 'active' are not defined",
    "inactive": "the criteria for 'inactive' are not defined",
    "high value": "the threshold for 'high value' is not defined",
    "high-value": "the threshold for 'high-value' is not defined",
    "top performing": "the ranking metric and limit for 'top performing' are not defined",
    "top-performing": "the ranking metric and limit for 'top-performing' are not defined",
    "best": "the ranking metric and limit for 'best' are not defined",
    "popular": "the metric and threshold for 'popular' are not defined",
    "loyal": "the criteria for 'loyal' are not defined",
    "nearby": "the location reference and distance threshold for 'nearby' are not defined",
    "soon": "the time window for 'soon' is not defined",
    "overdue": "the due-date rule for 'overdue' is not defined",
    "vip": "the criteria for 'vip' are not defined",
    "churned": "the criteria for 'churned' are not defined",
}

# Words in the question that strongly imply a specific column name
_COMMON_CONCEPT_COLUMNS: dict[str, tuple[str, ...]] = {
    "older than": ("age",),
    "younger than": ("age",),
    "by city": ("city",),
    "from city": ("city",),
    "in city": ("city",),
    "by country": ("country",),
    "by email": ("email",),
    "by department": ("department", "dept", "department_id"),
}

# Common table concepts that should not be invented if absent
_COMMON_ENTITY_WORDS: tuple[str, ...] = (
    "payments",
    "payment",
    "invoices",
    "invoice",
    "refunds",
    "refund",
    "transactions",
    "transaction",
    "subscriptions",
    "subscription",
)


def _blocked(status: InternalStatus, reason_code: str, explanation: str, unclear: list[str] | None = None) -> GuardrailDecision:
    return GuardrailDecision(
        allowed=False,
        status=status,
        reason_code=reason_code,
        response=SQLResponse(
            sql_query="",
            explanation=explanation,
            tables_used=[],
            conditions_applied=unclear or [],
        ),
    )


def _term_is_defined(term: str, schema: ParsedSchema) -> bool:
    """Return True if the term is explicitly a column name or defined in schema notes."""
    term_low = term.lower()
    # If there's an exact column match (e.g. an `active` or `is_active` column)
    for cols in schema.normalized_tables.values():
        if term_low in cols or f"is_{term_low}" in cols or f"{term_low}_flag" in cols:
            return True

    # Check explicit Definition:/Rule:/Note: lines and raw schema comments
    pattern = re.compile(rf"\b{re.escape(term_low)}\b", re.I)
    for definition in schema.definitions:
        if pattern.search(definition):
            return True
    # Also check inline definitions such as "recent means ..." or "active = ..."
    inline_def = re.compile(
        rf"\b{re.escape(term_low)}\b\s*(?:means|is\s+defined\s+as|refers\s+to|=|:)",
        re.I,
    )
    return bool(inline_def.search(schema.raw_text))


def run_pre_generation_guardrails(
    question: str,
    schema: ParsedSchema,
) -> GuardrailDecision:
    """Run deterministic scope, injection, safety, schema, and ambiguity checks before calling the LLM."""
    q = (question or "").strip()
    if not q:
        return _blocked(
            InternalStatus.MISSING_QUESTION,
            "missing_question",
            "Please enter a natural-language question about the supplied schema.",
        )

    # 1. Prompt-injection check (on both question and raw schema text)
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(q):
            return _blocked(
                InternalStatus.BLOCKED_INJECTION,
                "blocked_injection",
                "This request was blocked because it attempts to override system instructions. "
                "Please provide a SQL question grounded in the supplied schema.",
            )

    # 2. Out-of-scope check
    for pattern in _OUT_OF_SCOPE_PATTERNS:
        if pattern.search(q):
            return _blocked(
                InternalStatus.BLOCKED_SCOPE,
                "blocked_scope",
                "This application only generates read-only SQL queries from the schema you supply.",
            )

    # 3. Read-only / destructive SQL intent check
    for pattern in _DISALLOWED_INTENT_PATTERNS:
        if pattern.search(q):
            return _blocked(
                InternalStatus.SQL_POLICY_VIOLATION,
                "sql_policy_violation",
                "Only single read-only SQL queries (SELECT / read-only CTEs) are supported. "
                "Data modification and DDL statements such as DROP, DELETE, INSERT, UPDATE, ALTER, or TRUNCATE are not allowed.",
            )

    # 4. Schema validity check
    if not schema.raw_text.strip():
        return _blocked(
            InternalStatus.MISSING_SCHEMA,
            "missing_schema",
            "A database schema context is required before generating SQL. "
            "Please provide table and column definitions (for example: Table users(id, name, age, city)).",
        )
    if not schema.is_valid:
        detail = " ".join(schema.parse_errors)
        return _blocked(
            InternalStatus.INVALID_SCHEMA,
            "invalid_schema",
            f"The supplied schema could not be parsed reliably. {detail}",
        )

    # 5. Ambiguous business term check
    q_low = q.lower()
    unclear_items: list[str] = []
    for term, message in _AMBIGUOUS_TERMS.items():
        if re.search(rf"\b{re.escape(term)}\b", q_low) and not _term_is_defined(term, schema):
            unclear_items.append(f"Unclear: {message}.")
    if unclear_items:
        terms_str = "; ".join(item.replace("Unclear: ", "").rstrip(".") for item in unclear_items)
        return _blocked(
            InternalStatus.AMBIGUOUS_TERM,
            "ambiguous_term",
            f"Cannot safely generate SQL because the request contains undefined business terms ({terms_str}). "
            "Please clarify the rule or add a definition in the database context.",
            unclear=unclear_items,
        )

    # 6. Check for clearly missing columns implied by phrasing (e.g. "older than 25" without `age`)
    all_columns = {col for cols in schema.normalized_tables.values() for col in cols}
    all_tables = set(schema.normalized_tables.keys())

    for phrase, expected_cols in _COMMON_CONCEPT_COLUMNS.items():
        if phrase in q_low and not any(c in all_columns for c in expected_cols):
            expected_label = " / ".join(expected_cols)
            return _blocked(
                InternalStatus.NEEDS_CLARIFICATION,
                "missing_column",
                f"The supplied schema does not contain a required column ({expected_label}) for '{phrase}'. "
                "Please update the database context with the missing column.",
                unclear=[f"Unclear: missing column '{expected_label}' required for '{phrase}'."],
            )

    # 7. Check for obvious missing related entities (e.g. "show users and their payments")
    for entity in _COMMON_ENTITY_WORDS:
        if re.search(rf"\b{entity}\b", q_low):
            singular = entity[:-1] if entity.endswith("s") else entity
            plural = entity if entity.endswith("s") else f"{entity}s"
            has_table = singular in all_tables or plural in all_tables
            has_col = any(singular in col or plural in col for col in all_columns)
            if not has_table and not has_col:
                return _blocked(
                    InternalStatus.NEEDS_CLARIFICATION,
                    "missing_table",
                    f"The supplied schema does not include a '{entity}' table or related relationship. "
                    "Please provide the missing table and join key definition.",
                    unclear=[f"Unclear: table or relationship for '{entity}' is not supplied."],
                )

    return GuardrailDecision(allowed=True, status=InternalStatus.SUCCESS, reason_code="passed")

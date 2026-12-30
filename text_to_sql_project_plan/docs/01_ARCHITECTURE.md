# 01 — System Architecture

## 1. Architectural principle

Use a small, testable, single-request pipeline. A multi-agent architecture is not required for this project. Each stage has one responsibility and returns a typed result to the next stage.

## 2. Main components

### Streamlit presentation layer

Collects the database context, natural-language question, and SQL dialect. It displays the generated SQL, explanation, tables, applied conditions, and any validation or clarification status. It does not call the LLM directly; it calls the application orchestrator.

### Application orchestrator

Coordinates the request lifecycle. It assigns a request ID, invokes guardrails, performs Redis lookup, invokes the LLM when needed, validates the response, and returns a typed result. It owns no provider-specific logic.

### Schema parser

Converts the user-supplied schema description into a normalized in-memory representation, for example:

```python
{
    "users": {"id", "name", "age", "city"}
}
```

The parser must not enrich the schema from guesses. If the schema text is unsupported or cannot be parsed reliably, mark it as unresolved and ask the user to provide a clearer definition.

### Guardrail service

Checks request scope, schema sufficiency, ambiguous terms, prompt-injection attempts, and disallowed query intent. It can short-circuit before the LLM call.

### LLM provider adapter

Accepts a system prompt and a structured request. It requests a strict JSON response, records model metadata and usage when available, and converts provider-specific exceptions into application-level errors. It must not silently retry indefinitely.

### SQL validator

Validates the JSON contract, parses the SQL using the selected dialect, checks that referenced tables and columns exist in the supplied schema, and enforces the read-only single-statement policy. SQLGlot is the proposed parser; do not rely on string matching alone.

### Redis cache service

Caches only validated results. The orchestrator must remain functional when Redis is unreachable; in that case it logs a cache warning and continues without caching.

### Langfuse instrumentation

Creates a top-level request trace and child observations for each meaningful operation. Use a generation observation for the LLM request, and spans/events for guardrail, cache, parsing, and SQL validation stages.

## 3. Request lifecycle

1. Streamlit gathers schema, question, and dialect.
2. Pydantic validates basic input type and size limits.
3. Start a Langfuse trace and attach a request/session identifier plus safe metadata.
4. Run scope and schema guardrails.
5. Normalize schema and inputs for stable cache-key construction.
6. Look up the request in Redis.
7. On a cache hit, validate the cached payload against the current output model and return it.
8. On a miss, construct the prompt from the explicit schema, question, dialect, and response contract.
9. Call the selected LLM provider.
10. Parse the model response into the required output model.
11. Validate SQL syntax, dialect, schema references, statement count, and read-only policy.
12. Cache only a successful, validated result.
13. Return the structured result to Streamlit and finish the trace.

If any stage cannot safely continue, return a controlled application result rather than fabricated SQL. Keep the externally displayed response in the four-field contract. Internal status codes such as `needs_clarification`, `blocked`, or `validation_failed` may be retained separately for the UI and logs.

## 4. Data contracts

### Request model

Recommended fields:

- `database_context: str` — required; schema supplied by the user.
- `question: str` — required; natural-language request.
- `dialect: str` — required or selected from a visible supported list (for example PostgreSQL, MySQL, SQLite, or BigQuery).

Set maximum lengths. Reject empty strings and unsupported dialect names before the model call.

### Response model

The user-facing response must contain exactly:

```json
{
  "sql_query": "string",
  "explanation": "string",
  "tables_used": ["string"],
  "conditions_applied": ["string"]
}
```

Use Pydantic with strict types and reject additional keys at the model boundary. Do not add `status`, `confidence`, or `clarification_questions` to the public JSON unless the project owner explicitly changes the requested output contract. Keep internal status separately.

## 5. Failure behaviour

| Failure | Expected behaviour |
|---|---|
| Schema missing | Do not call the LLM; return empty SQL and explain that schema is required |
| Required table/column not supplied | Do not invent it; return empty SQL and identify the missing item |
| Ambiguous business term | Do not infer its meaning; return empty SQL and mark it unclear |
| LLM timeout/provider error | Show a retry-safe error message; do not cache the failure |
| Invalid JSON | One bounded repair attempt may be made; otherwise fail safely |
| SQL parse/semantic validation failure | Do not display as executable/valid SQL; do not cache |
| Redis unavailable | Bypass cache and continue; report a degraded cache state in telemetry |
| Langfuse unavailable | Continue generation without telemetry; never expose telemetry credentials |

## 6. Security and privacy boundaries

- The MVP does not need a database connection string and must not request one.
- Do not execute generated SQL.
- Never place API keys, credentials, or raw connection strings in traces, prompts, or cache keys.
- Treat supplied schema and question as untrusted input.
- Keep logs minimal. Configure masking or redaction before sending potentially sensitive schema/question/output content to Langfuse.
- If application access becomes multi-user, include tenant/user scope in cache isolation and authorization checks.

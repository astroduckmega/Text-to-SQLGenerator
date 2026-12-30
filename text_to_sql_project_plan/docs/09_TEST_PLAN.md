# 09 — Test Plan

## 1. Testing layers

### Unit tests

Test individual functions without network access:

- Pydantic request/response models.
- Schema parser and normalization.
- Ambiguity and missing-schema checks.
- Cache-key construction.
- SQL parsing and schema-reference validation.
- Read-only statement enforcement.
- Output metadata consistency (`tables_used`, `conditions_applied`).

### Integration tests

Use a fake LLM provider and a disposable Redis instance:

- Full happy path from request to validated response.
- Provider returns malformed JSON.
- Provider returns syntactically invalid SQL.
- Provider returns SQL with an unknown column.
- Redis hit/miss and TTL expiry.
- Redis unavailable but generation succeeds.
- Langfuse enabled and disabled.

### Evaluation tests

Run the golden dataset in `06_EVALUATION.md` after every prompt/model change. Save a report and compare it to the accepted baseline.

### Security tests

- Prompt-injection content in question/schema.
- Requests for DDL/DML.
- Multi-statement model output.
- Oversized inputs.
- Unsupported dialect values.
- Secret-like strings in user input and error messages.
- Cross-tenant cache isolation if multi-user support is introduced.

## 2. Example unit assertions

```python
# Contract shape
assert set(result.model_dump().keys()) == {
    "sql_query",
    "explanation",
    "tables_used",
    "conditions_applied",
}

# Unclear business meaning must not become guessed SQL
assert ambiguous_result.sql_query == ""
assert any("Unclear:" in item for item in ambiguous_result.conditions_applied)

# Generated SQL must not reference unknown schema fields
assert validation_result.is_valid is False
```

These are illustrative assertions; adapt names to the actual implementation.

## 3. Failure injection

Explicitly simulate:

- LLM timeout.
- LLM rate limit.
- Empty model response.
- Truncated JSON.
- Langfuse connection failure.
- Redis connection failure and corrupt cache value.
- SQLGlot parse exception.

For every injected failure, confirm that the UI message is safe, the trace records a redacted error category when available, and no failed result is cached.

## 4. Manual acceptance walkthrough

1. Enter `Table users(id, name, age, city)` and ask `Show all users older than 25`.
2. Confirm SQL is `SELECT`-only, references `users` and `age`, and all four output fields are present.
3. Submit the same request again and confirm Redis hit telemetry.
4. Change the schema to omit `age`; confirm the app no longer generates the filter.
5. Ask `Show recent users` without defining “recent”; confirm it requests clarification.
6. Ask for a destructive statement; confirm it is blocked.
7. Disconnect Redis; confirm generation still works.
8. Disable Langfuse; confirm generation still works.
9. Open Langfuse and inspect the request trace and child observations.
10. Run the golden evaluation suite and review the report.

## 5. Release checklist

- [ ] Unit, integration, and security tests pass.
- [ ] Golden evaluation set meets agreed release gates.
- [ ] No schema hallucinations in the golden set.
- [ ] Output contract remains unchanged.
- [ ] Redis cache keys include all generation-affecting inputs.
- [ ] Langfuse instrumentation is verified and redaction is configured.
- [ ] No secrets are committed or logged.
- [ ] SQL execution is absent from the MVP.
- [ ] User-facing errors are clear and safe.

# 05 — Langfuse Observability

## 1. Objective

Use Langfuse to understand each request's execution path, model behaviour, token usage, latency, cache performance, and failures. A trace should show not only the final answer but also which stage produced a delay or error.

## 2. SDK baseline

Use the current Langfuse Python SDK documented for the deployed Langfuse server. At the time this blueprint was prepared, the official reference identifies Python SDK v5 as current and recommends the OpenTelemetry-based API (`get_client()`, observations, and `@observe` / context managers) rather than legacy v2 `trace()` / `span()` / `generation()` calls. Confirm server compatibility and exact API signatures before implementation.

Official references:

- https://langfuse.com/docs/observability/sdk/overview
- https://python.reference.langfuse.com/langfuse

## 3. Environment configuration

Use environment variables; do not hard-code credentials.

```env
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_BASE_URL=
LANGFUSE_ENABLED=true
```

For local development, load them from an ignored `.env` file. In deployment, use the platform's secret manager.

## 4. Trace structure

Create one top-level trace per user submission, named along the lines of `text-to-sql-request`.

Suggested child observations:

| Observation | Type | What to record |
|---|---|---|
| `input-validation` | span | Duration, accepted/rejected, reason code |
| `schema-normalization` | span | Duration, table count, column count, parse outcome |
| `guardrail-check` | guardrail/span | Decision category, passed/blocked |
| `redis-cache-lookup` | span | Hit/miss/error, lookup duration |
| `llm-generation` | generation | Model, prompt version, duration, input/output token counts when available, provider status |
| `response-parsing` | span | JSON/Pydantic parse result and duration |
| `sql-validation` | span | SQL parse result, dialect, referenced table/column counts, validation outcome |
| `cache-write` | span | Stored/skipped/error and duration |
| `request-complete` | event | Final internal status and total duration |

Use the SDK's current observation types and context-propagation approach. Do not copy deprecated APIs from old examples.

## 5. Metrics to monitor

### Application performance

- End-to-end request latency (p50, p95, p99).
- Per-stage latency, especially LLM generation and SQL validation.
- Provider timeout/error rate.
- JSON parse failure rate.
- SQL validation failure rate.

### LLM usage

- Model name and model version when available.
- Input and output token counts from provider usage metadata.
- Estimated cost if the provider returns or supports cost information.
- Average tokens and latency by prompt version.

Do not guess token counts when the provider does not return usage. Mark usage as unavailable.

### Cache performance

- Cache hit rate = hits / (hits + misses).
- Cache lookup latency.
- Cache write failures.
- Generation calls avoided by cache hits.

### Quality and safety

- Successful structured-response rate.
- Schema-grounded SQL pass rate.
- Ambiguity/clarification rate.
- Guardrail block rate by category.
- Evaluation scores by model and prompt version.

## 6. Privacy and data minimization

- Never log API keys, Redis credentials, database connection strings, or secrets.
- Prefer metadata such as `schema_table_count`, `dialect`, `prompt_version`, and internal status over full raw inputs.
- Decide explicitly whether prompts, schemas, and generated SQL may be stored in Langfuse. If they may contain business-sensitive data, redact or disable content capture by default.
- Use pseudonymous identifiers for user/session correlation.
- Restrict Langfuse project access and retention according to the application's data policy.

## 7. Error handling

Wrap each stage so its error is recorded as a failed observation with a safe error category. The Streamlit user should see a short actionable message; the trace should contain redacted technical diagnostics. Langfuse outages must not break SQL generation.

## 8. Verification checklist

- [ ] One submission creates one trace.
- [ ] All pipeline stages appear as child observations in order.
- [ ] Generation observations show model metadata.
- [ ] Token usage is present when the provider supplies it.
- [ ] Cache hit and cache miss can be distinguished.
- [ ] Failed validation appears as a failed observation with a useful reason category.
- [ ] No credentials or unapproved sensitive content appear in traces.
- [ ] Disabling Langfuse does not prevent the app from running.

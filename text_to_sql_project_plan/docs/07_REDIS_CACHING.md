# 07 — Redis Caching Design

## 1. Objective

Avoid repeated model calls when the exact same schema, question, dialect, model, prompt, and response contract are used. Redis is the shared application cache; Streamlit session state is only for UI state.

## 2. What to cache

Cache only successful results that have:

- Valid JSON / Pydantic response structure.
- Valid SQL syntax for the selected dialect.
- Passed read-only and single-statement checks.
- Passed table/column grounding checks.
- Consistent `tables_used` and `conditions_applied` metadata.

Do not cache provider errors, timeouts, malformed output, invalid SQL, guardrail blocks, or partially repaired failures. Do not cache secrets or raw connection details.

A later version may cache deterministic clarification responses, but the first implementation should cache only successful validated SQL results to keep the behaviour simple and auditable.

## 3. Cache key

Build a canonical request payload from:

- Normalized schema text or canonical parsed schema.
- Whitespace-normalized question (preserve quoted values and meaningful punctuation).
- SQL dialect.
- Provider/model identifier.
- Prompt version.
- Output-schema version.
- Any generation parameters that affect output (for example temperature or top-p).

Serialize this payload deterministically and create a SHA-256 digest. Use a namespaced key, for example:

```text
text2sql:v1:<sha256-digest>
```

Do not use the raw user question or schema as the Redis key. Never include API keys or credentials in the key.

## 4. TTL and configuration

Start with a configurable TTL of 3600 seconds for development. Make it an environment setting, such as `REDIS_CACHE_TTL_SECONDS`. Tune it based on observed reuse and schema volatility. Since the schema is part of the key, a changed schema naturally produces a different cache key.

## 5. Read/write algorithm

```text
key = make_cache_key(request, model_id, prompt_version, output_version)

try:
    cached = redis.get(key)
except RedisError:
    record cache_error
    cached = None

if cached exists:
    result = parse_with_response_model(cached)
    if result is valid:
        record cache_hit
        return result
    else:
        delete corrupt entry
        record cache_corruption

record cache_miss
result = generate_with_llm(request)
result = validate_contract_and_sql(result, request.schema, request.dialect)

if result passed all validations:
    try:
        redis.set(key, serialize(result), ex=ttl)
    except RedisError:
        record cache_write_error

return result
```

On a cache hit, validate the cached object against the current response model. Optionally re-run the SQL validator after a deployment or validator-version change.

## 6. Cache isolation

If the app becomes multi-tenant, include a stable tenant/authorization scope in the key. Never let one tenant receive another tenant's cached result. Do not use a user-provided tenant ID as proof of authorization; use the authenticated identity established by the application.

## 7. Redis outage behaviour

Redis is an optimization, not a hard dependency for generation:

- Connection unavailable: log the issue and continue without cache.
- Read timeout: treat as a miss and continue.
- Write error: return the validated result; record the cache-write failure.
- Corrupt value: delete it, treat as a miss, and regenerate.

Do not let a cache outage surface as a misleading “SQL generation failed” message.

## 8. Tests

- Same request twice: first miss, second hit, only one model call.
- Change question: miss.
- Change schema: miss.
- Change dialect: miss.
- Change model ID or prompt version: miss.
- Expire TTL: miss after expiry.
- Corrupt cached JSON: delete and regenerate.
- Redis unavailable: generation still succeeds.
- Invalid model output: not written to Redis.
- Unsafe SQL: not written to Redis.

## 9. Streamlit caching distinction

Use `st.cache_resource` only for shared long-lived resources such as a Redis client, where appropriate for the deployment model. Use `st.session_state` for UI interaction state. Do not use Streamlit's global data cache as a substitute for the Redis result cache; it can create a second cache layer with different invalidation and isolation behaviour.

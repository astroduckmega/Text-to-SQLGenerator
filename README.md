# Text-to-SQL Generator — Project Blueprint

## 1. Project goal

Build a Generative AI application that accepts:

1. A database schema/context explicitly supplied by the user.
2. A natural-language question about that schema.

It returns a structured result containing:

```json
{
  "sql_query": "string",
  "explanation": "string",
  "tables_used": ["string"],
  "conditions_applied": ["string"]
}
```

The application must not invent tables, columns, relationships, data types, date fields, or business definitions that are absent from the supplied context. If the schema or intent is insufficient, it must say so safely instead of guessing.

This blueprint follows the attached **Text-to-SQL Generator** brief. It preserves its required response fields and its three key test expectations: clear request + schema, missing schema details, and ambiguous terms such as “recent”.

## 2. Recommended technology choices

| Area | Choice | Responsibility |
|---|---|---|
| UI | Streamlit | Schema input, question input, SQL result, explanation, validation feedback |
| Language | Python 3.11+ | Application implementation |
| Request/response validation | Pydantic | Typed input and exact output contract |
| LLM integration | Provider adapter | Keep model vendor replaceable; use structured output / JSON mode where available |
| SQL parsing | SQLGlot | Parse generated SQL using the selected SQL dialect and inspect its AST |
| Cache | Redis | Reuse previously validated results for identical requests |
| Observability | Langfuse Python SDK | Trace requests, observations, model generations, latency, token usage, errors |
| Evaluation | pytest + an evaluation runner | Functional, SQL-validity, quality, and regression tests |
| Configuration | Environment variables / `.env` locally | Keys, model, dialect defaults, Redis and Langfuse settings |

Keep the LLM provider behind a small interface. Do not couple the application to a particular model vendor or model name in the core orchestration code.

## 3. Application flow

```text
Streamlit UI
    |
    v
Input validation (schema + question + dialect)
    |
    v
Guardrail: scope, prompt-injection and schema-sufficiency checks
    |
    +---- blocked / insufficient / ambiguous ----> Safe structured response
    |
    v
Normalize request + build cache key
    |
    v
Redis lookup
    |                         \
    | hit                      \ miss
    v                            v
Return cached result        LLM provider adapter
                                 |
                                 v
                         Parse structured JSON
                                 |
                                 v
                         Pydantic contract check
                                 |
                                 v
                         SQLGlot + schema checks
                                 |
                   invalid / unsupported SQL? --+--> Safe failure; do not cache
                                 |
                                 v
                         Store validated result in Redis
                                 |
                                 v
                         Render result in Streamlit

Every request is traced in Langfuse. Cache hits, guardrail decisions,
model generation, parsing, validation, and errors are recorded as observations.
```

## 4. Core product rules

1. **Use only supplied context.** No hidden database introspection and no assumed schema.
2. **No guessing.** “Recent”, “active”, “top”, “best”, “nearby”, or similar terms need a definition if the supplied context does not define them.
3. **Clarify safely.** For an unresolved request, return an empty `sql_query` and explain exactly what is missing. Put unresolved items in `conditions_applied` as clearly labelled `Unclear: ...` entries when relevant.
4. **Preserve the output contract.** The final response contains exactly `sql_query`, `explanation`, `tables_used`, and `conditions_applied`.
5. **Generate, do not execute.** The MVP displays SQL only. It must not connect to or execute statements against the user's database.
6. **Read-only policy.** As a product safety policy for this reporting-focused MVP, accept only a single read-only query (`SELECT`, including supported read-only CTEs). Reject DDL, DML, stored procedure calls, multi-statement output, and other side-effecting SQL.
7. **Validate before caching.** Only schema-consistent, syntactically valid, policy-compliant outputs may be cached.
8. **Degrade gracefully.** If Redis or Langfuse is unavailable, core generation should still work where possible; record a local warning and never expose credentials.

## 5. Suggested repository layout

```text
text-to-sql-generator/
├── app.py                         # Streamlit entry point
├── src/
│   ├── config/settings.py         # Environment-backed settings
│   ├── models/contracts.py        # Pydantic input/output models
│   ├── services/orchestrator.py   # Main request workflow
│   ├── services/schema_parser.py  # Parse/normalize supplied schema
│   ├── services/guardrails.py     # Scope, ambiguity, and safety checks
│   ├── services/llm_client.py     # Provider-neutral LLM adapter
│   ├── services/sql_validator.py  # SQLGlot and schema validation
│   ├── services/cache_service.py  # Redis cache abstraction
│   └── observability/langfuse.py  # Langfuse client and trace helpers
├── prompts/
│   └── text_to_sql_v1.md          # Versioned system prompt
├── evaluation/
│   ├── cases.jsonl               # Golden evaluation examples
│   └── run_evaluation.py         # Offline evaluation runner
├── tests/
│   ├── unit/
│   ├── integration/
│   └── security/
├── docs/                          # This project blueprint
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

## 6. Implementation sequence

Follow the phases in [`docs/02_IMPLEMENTATION_PLAN.md`](docs/02_IMPLEMENTATION_PLAN.md). Build a thin end-to-end vertical slice first, then add quality controls and platform components.

## 7. Local development setup (planned)

1. Install Python 3.11 or newer and create a virtual environment.
2. Install the pinned dependencies from `requirements.txt`.
3. Start Redis locally (for example, with Docker) or point `REDIS_URL` to a managed Redis instance.
4. Create a Langfuse project and place its keys in environment variables.
5. Configure the LLM provider, model, and SQL dialect.
6. Run the Streamlit app with `streamlit run app.py`.
7. Run unit and integration tests with `pytest`.
8. Run the offline evaluation set before changing the model or prompt.

The implementation should include a `.env.example` with variable names only. Never commit `.env`, API keys, database credentials, or real customer schema examples.

## 8. Definition of done

- [ ] User can enter a schema and natural-language request in Streamlit.
- [ ] Output always conforms to the required four-field JSON contract.
- [ ] Missing schema details and ambiguous business terms are not guessed.
- [ ] SQL is parsed for the selected dialect and checked against supplied tables/columns.
- [ ] Unsafe, multi-statement, or non-read-only SQL is rejected.
- [ ] Langfuse traces show the important stages, errors, latency, and token usage when provided by the model API.
- [ ] Redis returns a validated cached result for the same normalized request and does not serve stale results after relevant inputs change.
- [ ] Evaluation covers the supplied examples plus edge cases and regression cases.
- [ ] Tests confirm cache hits, cache misses, Redis outage behaviour, guardrails, and malformed model output.
- [ ] No generated SQL is executed by the application.

## 9. Further design notes

- [Architecture](docs/01_ARCHITECTURE.md)
- [Implementation plan](docs/02_IMPLEMENTATION_PLAN.md)
- [Prompt and output contract](docs/03_PROMPT_AND_OUTPUT_CONTRACT.md)
- [Guardrails](docs/04_GUARDRAILS.md)
- [Langfuse observability](docs/05_LANGFUSE_OBSERVABILITY.md)
- [Evaluation strategy](docs/06_EVALUATION.md)
- [Redis caching](docs/07_REDIS_CACHING.md)
- [Streamlit UI](docs/08_STREAMLIT_UI.md)
- [Test plan](docs/09_TEST_PLAN.md)

## 10. Official technical references

- [Langfuse Python SDK overview](https://langfuse.com/docs/observability/sdk/overview)
- [Langfuse Python API reference](https://python.reference.langfuse.com/langfuse)
- [Streamlit caching and state](https://docs.streamlit.io/develop/concepts/architecture/caching)
- [Streamlit session state](https://docs.streamlit.io/develop/concepts/architecture/session-state)
- [SQLGlot documentation](https://sqlglot.com/sqlglot.html)
- [Redis documentation](https://redis.io/docs/latest/)

Check package compatibility and current API signatures at implementation time. In particular, use the current Langfuse SDK documentation rather than copying deprecated tracing examples from older tutorials.

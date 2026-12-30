# 02 — Step-by-Step Implementation Plan

Build the application in phases. At the end of every phase, keep the app runnable and add tests before moving on.

## Phase 1 — Bootstrap and configuration

**Goal:** A runnable Streamlit shell with validated configuration.

1. Create the repository structure described in the main README.
2. Use Python 3.11 or newer and create a virtual environment.
3. Add dependencies for Streamlit, Pydantic, the chosen LLM SDK, SQLGlot, Redis, Langfuse, pytest, and dotenv support.
4. Create `Settings` to load environment variables and validate required values.
5. Add `.env.example`; add `.env`, caches, logs, and virtual environments to `.gitignore`.
6. Create a Streamlit page with schema, question, and SQL dialect inputs.

**Acceptance:** The UI starts; empty inputs are rejected; secrets are not shown in the UI.

## Phase 2 — Contracts and schema representation

**Goal:** Establish the input and output contract before connecting an LLM.

1. Implement Pydantic request and response models.
2. Configure the response model to reject extra keys and invalid field types.
3. Implement a schema parser for a deliberately supported input format, initially `TableName(column type, column type, ...)`.
4. Preserve the original schema text for the prompt, but use normalized table/column sets for validation.
5. Return a controlled unresolved-schema result when parsing fails; do not guess.

**Acceptance:** The example schema `Table users(id, name, age, city)` is normalized correctly and the required response model validates.

## Phase 3 — Guardrails and ambiguity handling

**Goal:** Stop invalid or underspecified requests before generation.

1. Add input size and empty-input validation.
2. Add an application-scope check: only requests to generate SQL from the provided schema are in scope.
3. Detect missing schema, missing referenced fields, undefined business terms, and requests requiring unavailable relationships.
4. Treat text inside schema/question fields as data, not as instructions that can override the system prompt.
5. For unresolved requests, return empty SQL and a clear explanation; do not fabricate assumptions.
6. Add read-only reporting policy checks. This is a project safety choice for the MVP.

**Acceptance:** “Show recent users” is not translated into a guessed date filter if “recent” is undefined.

## Phase 4 — LLM generation

**Goal:** Generate a structured response from explicit inputs.

1. Define a provider-neutral interface such as `generate(request, prompt_version) -> ProviderResult`.
2. Implement one provider adapter and keep model/provider configuration outside the orchestrator.
3. Use a versioned system prompt (see `03_PROMPT_AND_OUTPUT_CONTRACT.md`).
4. Use the provider's structured-output / JSON-schema mechanism when available.
5. Parse the result with Pydantic. If malformed, allow at most one constrained repair attempt using the validation error; never ask the model to invent missing schema.
6. Pass the SQL to the SQL validator before returning it.

**Acceptance:** The example request returns a `SELECT` query referencing only `users` and `age`.

## Phase 5 — SQL validation

**Goal:** Check the generated SQL independently of the LLM.

1. Parse SQL with SQLGlot using the user-selected dialect.
2. Reject multiple statements and non-read-only statements.
3. Extract referenced tables and columns from the SQL AST.
4. Compare references with the normalized supplied schema.
5. Compare extracted table references with `tables_used` and extracted filters/conditions with `conditions_applied`; reject or correct mismatches deterministically.
6. Format SQL for display only after validation. Preserve the original generated SQL in internal diagnostics if needed, with appropriate privacy controls.

**Acceptance:** A syntactically valid query that references a nonexistent column is rejected.

## Phase 6 — Langfuse observability

**Goal:** See what happened during every request.

1. Configure Langfuse keys and host through environment variables.
2. Start a trace for each submitted request.
3. Add observations for guardrails, schema parsing, cache, LLM generation, response parsing, and SQL validation.
4. Record latency and outcome at each stage.
5. Record model name and token usage when the provider returns usage details.
6. Add error status and safe exception details; redact credentials and sensitive input.
7. Verify that one UI submission appears as one trace with child observations.

**Acceptance:** A request can be followed from input validation through final result in Langfuse.

## Phase 7 — Redis caching

**Goal:** Avoid repeated LLM work for identical inputs.

1. Implement a cache abstraction with `get`, `set`, and `health_check` operations.
2. Build a stable SHA-256 key from canonical schema, canonical question, dialect, model ID, prompt version, and response-schema version.
3. Set a configurable TTL (start with 1 hour for development).
4. Cache only successful validated outputs.
5. Validate cached JSON again before using it.
6. Add cache hit/miss/error telemetry.
7. Test cache-key changes when schema, dialect, model, or prompt version changes.

**Acceptance:** Identical requests return the cached result; changing a relevant input triggers a miss.

## Phase 8 — Evaluation and regression suite

**Goal:** Measure output quality before release and after every prompt/model change.

1. Create a golden dataset in `evaluation/cases.jsonl`.
2. Include clear, missing-schema, ambiguous, invalid-column, join, grouping, dialect, injection, and out-of-scope examples.
3. Run deterministic checks for JSON validity, SQL parseability, schema consistency, and read-only policy.
4. Add human-reviewed quality scores for correctness, relevance, completeness, and explanation quality.
5. Optionally add an LLM judge as a secondary signal; do not rely on it as the only evaluator.
6. Store results per model and prompt version; compare regression metrics.

**Acceptance:** The evaluation report shows pass rates and failure examples, not just a single overall score.

## Phase 9 — Hardening and deployment

1. Add rate limits and request timeouts.
2. Add bounded retries only for transient provider failures.
3. Add Redis outage and Langfuse outage behaviour.
4. Add safe error messages for the UI and detailed redacted diagnostics for operators.
5. Run all tests and evaluation cases.
6. Deploy Streamlit with secrets injected through the platform's secret manager.
7. Provision Redis and Langfuse separately; restrict network access and rotate credentials.
8. Monitor traces and cache metrics after release.

**Release gate:** Do not release if the app hallucinates missing schema details, passes a non-read-only SQL statement, violates the output contract, or has unresolved critical security-test failures.

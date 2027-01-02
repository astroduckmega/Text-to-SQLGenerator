# Text-to-SQL Generator

A guarded, observable Generative AI application that converts natural-language questions into validated, read-only SQL queries strictly grounded in a user-supplied database schema.

---

## 1. Overview

The **Text-to-SQL Generator** accepts two explicit inputs from the user:
1. A database schema / context (for example, `Table users(id, name, age, city)` or `CREATE TABLE ...` statements).
2. A natural-language question about that schema.

It returns a strict, four-field JSON contract:

```json
{
  "sql_query": "string",
  "explanation": "string",
  "tables_used": ["string"],
  "conditions_applied": ["string"]
}
```

The application is **generation-only** — it never connects to or executes queries against a database. It is powered by **Groq** (`openai/gpt-oss-120b`), validated independently with **SQLGlot**, cached and rate-limited with **Upstash Redis**, traced with **Langfuse (US Cloud)**, and served via **Streamlit on Render**.

---

## 2. Problem Statement

Business users and analysts often understand what data exists in their tables and what question they want to answer, without knowing SQL syntax or dialect quirks. Naive LLM-based Text-to-SQL tools introduce serious reliability and safety risks:

- **Schema hallucination** — inventing tables, columns, relationships, or data types not present in the schema.
- **Silent guessing on ambiguity** — translating vague terms like `"recent"`, `"active"`, or `"top"` into arbitrary filters (e.g., last 7 or 30 days).
- **Unsafe SQL generation** — producing DDL/DML (`DROP`, `DELETE`, `UPDATE`, `INSERT`) or multi-statement SQL injection payloads.
- **Unbounded API usage & latency** — calling the LLM repeatedly for identical requests without caching or rate limiting.
- **Lack of observability** — no structured traces showing which pipeline stage failed, token consumption, or cache effectiveness.

---

## 3. Project Objectives

1. **Ground strictly in supplied context** — Use only tables, columns, relationships, and business definitions provided by the user.
2. **Refuse to guess** — Detect missing schema elements, undefined business terms, out-of-scope requests, and prompt injections before calling the LLM; return an empty `sql_query` with clear `Unclear: ...` items.
3. **Guarantee output structure** — Enforce the exact four-field Pydantic JSON contract with strict types and no extra keys.
4. **Validate independently** — Parse every generated query using SQLGlot for the selected dialect, allow only a single read-only statement (`SELECT` or read-only CTEs), and verify every table/column against the parsed schema.
5. **Optimize cost & protect quotas** — Cache validated results in Redis (SHA-256 keyed) and enforce per-session + global LLM API rate limits on cache misses.
6. **Observe every stage safely** — Trace requests, latency, cache hits/misses, rate-limit decisions, and token usage in Langfuse with content redaction enabled by default (`LANGFUSE_CAPTURE_CONTENT=false`).
7. **Degrade gracefully** — Remain usable if Redis or Langfuse is temporarily unavailable, without exposing secrets or stack traces.

---

## 4. Workflow & Architecture

```mermaid
flowchart TD
    UI["Streamlit UI (app.py)"] --> InputVal["1. Input Validation<br/>(size, empty checks, dialect)"]
    InputVal --> SchemaParse["2. Schema Normalization<br/>(schema_parser.py)"]
    SchemaParse --> Guard["3. Pre-LLM Guardrails<br/>(injection, scope, DDL/DML, ambiguity, missing schema)"]
    Guard -->|Blocked / Unclear| SafeResp["Safe Structured Response<br/>(sql_query = '')"]
    Guard -->|Allowed| CacheLookup["4. Redis Cache Lookup<br/>(SHA-256 key)"]
    CacheLookup -->|HIT| ReturnCached["Return Validated Cached Result"]
    CacheLookup -->|MISS| RateLimit["5. LLM Rate Limiter<br/>(per-session & global via Redis / memory fallback)"]
    RateLimit -->|Limit Exceeded| RateLimitedResp["Safe Rate-Limited Response<br/>(retry-after seconds)"]
    RateLimit -->|Allowed| LLM["6. Groq LLM Adapter<br/>(openai/gpt-oss-120b, strict JSON schema)"]
    LLM --> Parse["7. Pydantic Contract Check<br/>(max 1 bounded repair attempt)"]
    Parse --> SQLVal["8. SQLGlot AST & Schema Validator<br/>(single read-only statement + table/column check)"]
    SQLVal -->|Invalid| SafeFail["Safe Failure (not cached)"]
    SQLVal -->|Valid| CacheWrite["9. Store Validated Result in Redis"]
    CacheWrite --> Final["Render Result in Streamlit"]
```

Every stage executes inside a top-level **Langfuse** trace (`text-to-sql-request`) with child observations (`input-validation`, `schema-normalization`, `guardrail-check`, `redis-cache-lookup`, `rate-limit-check`, `llm-generation`, `response-parsing`, `sql-validation`, and `cache-write`).

---

## 5. Technologies & Tools Used

| Layer | Technology | Role |
|---|---|---|
| **UI** | Streamlit | Form-based input, dialect selector, SQL display, cache badge, JSON viewer |
| **Language & Runtime** | Python 3.12+ | Core application runtime (pinned to `3.12.8` on Render) |
| **LLM Provider & Model** | Groq API (`openai/gpt-oss-120b`) | Structured JSON generation behind a provider-neutral adapter |
| **Validation & Contracts** | Pydantic v2 & `pydantic-settings` | Strict 4-field response contract and environment configuration |
| **SQL Parsing** | SQLGlot | Dialect-aware AST parsing, read-only enforcement, table/column verification |
| **Caching & Rate Limiting** | Redis / Upstash Redis (TLS `rediss://`) | Shared result cache and atomic fixed-window LLM rate limiting (with in-memory fallback) |
| **Observability** | Langfuse Python SDK (v5 / OTEL, US Cloud) | Request traces, stage spans, token usage, latency, redacted diagnostics |
| **Hosting / Deployment** | Render (Native Python Blueprint) | Managed web service via `render.yaml` and `/_stcore/health` |
| **Testing & Evaluation** | `pytest` + custom golden runner | Unit, integration, security tests, and 12-case evaluation suite |

---

## 6. Installation & Execution Instructions

### Prerequisites
- Python **3.11+** (3.12 recommended for deployment parity)
- A **Groq API key**
- *(Optional locally)* Docker or an **Upstash Redis** database (`rediss://...`)
- *(Optional)* A **Langfuse** project (Public Key, Secret Key, Base URL)

### Local Setup

```powershell
# 1. Clone the repository
git clone https://github.com/<your-user>/<your-repo>.git
cd LAE_phase1_project

# 2. Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment variables
Copy-Item .env.example .env
# Edit .env and set GROQ_API_KEY (and optionally REDIS_URL / Langfuse keys)
```

### Key Environment Variables

| Variable | Default | Description |
|---|---|---|
| `GROQ_API_KEY` | *(required)* | Groq API key for live generation |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Model identifier on Groq |
| `LLM_RATE_LIMIT_ENABLED` | `true` | Enable/disable LLM API rate limiting |
| `LLM_RATE_LIMIT_REQUESTS` | `10` | Max uncached LLM calls per session per window |
| `LLM_RATE_LIMIT_GLOBAL_REQUESTS` | `60` | Max uncached LLM calls globally per window |
| `LLM_RATE_LIMIT_WINDOW_SECONDS` | `60` | Rate-limit window duration in seconds |
| `REDIS_ENABLED` | `true` | Enable Redis caching |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis URL (`rediss://...` for Upstash TLS) |
| `REDIS_CACHE_TTL_SECONDS` | `3600` | TTL for cached validated SQL responses |
| `REDIS_SOCKET_TIMEOUT_SECONDS` | `2.0` (`5.0` on Render) | Redis socket & connect timeout |
| `LANGFUSE_ENABLED` | `false` | Enable Langfuse tracing |
| `LANGFUSE_BASE_URL` | `https://cloud.langfuse.com` | Langfuse host (`https://us.cloud.langfuse.com` for US) |
| `LANGFUSE_CAPTURE_CONTENT` | `false` | Keep `false` to redact raw schemas/questions/SQL in traces |

### Running the App

```powershell
# Optional: start local Redis with Docker
docker run -d --name text2sql-redis -p 6379:6379 redis:7-alpine

# Start the Streamlit UI
streamlit run app.py
```

### Running Tests & Evaluation

```powershell
# Unit, integration, and security tests
python -m pytest -v

# Offline guardrail evaluation (no LLM API call)
python -m evaluation.run_evaluation --offline-guardrails-only

# Full golden evaluation against live Groq
python -m evaluation.run_evaluation
```

### Deployment (Render + Upstash + Langfuse)
1. Push the repository to GitHub (`.env` and `.venv` are excluded via `.gitignore`).
2. Create a Redis database in **Upstash** and copy the TLS `rediss://` URL (default read/write token).
3. In **Render Dashboard → New → Blueprint**, connect the repo — Render automatically reads [render.yaml](render.yaml), [.python-version](.python-version), and [.streamlit/config.toml](.streamlit/config.toml).
4. Provide the four secret env vars in Render (`GROQ_API_KEY`, `REDIS_URL`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`).

---

## 7. Key Features & Implementation Details

- **Repository Layout**
  ```text
  ├── app.py                         # Streamlit UI entry point
  ├── render.yaml                    # Render Native Python Blueprint
  ├── .python-version                # Pins Python 3.12.8 for cloud builds
  ├── .streamlit/config.toml         # Headless reverse-proxy Streamlit config
  ├── prompts/text_to_sql_v1.md      # Versioned system prompt
  ├── src/
  │   ├── config/settings.py         # Pydantic environment settings
  │   ├── models/contracts.py        # Strict input/output models & statuses
  │   ├── services/
  │   │   ├── orchestrator.py        # End-to-end single-request pipeline
  │   │   ├── schema_parser.py       # Inline Table(...) & CREATE TABLE(...) parser
  │   │   ├── guardrails.py          # Scope, injection, ambiguity & policy checks
  │   │   ├── llm_client.py          # Provider-neutral adapter + GroqLLMClient
  │   │   ├── rate_limiter.py        # Redis + in-memory LLM rate limiter
  │   │   ├── sql_validator.py       # SQLGlot AST & schema validator
  │   │   └── cache_service.py       # Redis cache + SHA-256 key builder
  │   └── observability/langfuse.py  # OTEL Langfuse wrapper with redaction
  ├── evaluation/                    # Golden dataset (cases.jsonl) & runner
  └── tests/                         # Unit, integration, and security tests
  ```

- **Schema Parser (`src/services/schema_parser.py`)** — Supports `Table users(id, name, age, city)`, multiline `CREATE TABLE (...)` with balanced-parenthesis parsing (handling nested `REFERENCES` and `NUMERIC(10, 2)`), plus explicit `Definition:` and `Relationship:` annotations so user-defined business rules are respected.
- **Guardrails (`src/services/guardrails.py`)** — Blocks prompt injection, out-of-scope requests, destructive SQL intent (`DROP`, `DELETE`, `INSERT`, `UPDATE`, `ALTER`, `TRUNCATE`), undefined business terms (`recent`, `active`, `best`, `high value`, etc. unless defined in the context), and obviously missing columns/tables before any LLM call is made.
- **Provider-Neutral Groq Adapter (`src/services/llm_client.py`)** — Uses Groq `openai/gpt-oss-120b` with strict `json_schema` structured outputs (and safe fallback to `json_object`), delimited prompt framing, bounded repair (at most 1 attempt for malformed JSON), and user-safe error mapping.
- **Independent SQL Validator (`src/services/sql_validator.py`)** — Parses generated SQL with SQLGlot in the selected dialect (`postgres`, `mysql`, `sqlite`, `bigquery`), rejects multi-statement and non-read-only queries, supports read-only CTEs, validates every referenced table and column against the supplied schema, and synchronizes `tables_used` deterministically.
- **SHA-256 Redis Cache (`src/services/cache_service.py`)** — Keys include canonical schema, normalized question, dialect, model ID, prompt version, response schema version, temperature, and reasoning effort. Only fully validated SQL responses are cached; corrupt entries are deleted automatically. Uses `retry_on_timeout=True` and `health_check_interval=30` for reliable serverless TLS connections on Upstash.
- **LLM API Rate Limiter (`src/services/rate_limiter.py`)** — Runs **only on cache misses** right before calling Groq (so cache hits and guardrail blocks never burn quota). Enforces both per-session (`LLM_RATE_LIMIT_REQUESTS`) and global (`LLM_RATE_LIMIT_GLOBAL_REQUESTS`) limits per window (`LLM_RATE_LIMIT_WINDOW_SECONDS`), using atomic Redis `INCR`/`EXPIRE` counters with automatic fallback to a thread-safe in-memory sliding window when Redis is disabled or unavailable.
- **Observability (`src/observability/langfuse.py`)** — Uses Langfuse's OpenTelemetry API (`start_as_current_observation` / `propagate_attributes`) to record stage outcomes, cache status, rate-limit decisions, latency, and token usage while redacting raw user content by default.
## 8. deployment link
- **link**-https://text-to-sql-generator-664w.onrender.com

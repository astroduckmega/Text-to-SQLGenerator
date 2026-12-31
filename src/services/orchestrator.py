from __future__ import annotations

import json
import logging
import re
import time
import uuid
from typing import Any

from pydantic import ValidationError

from src.config.settings import Settings
from src.models.contracts import (
    GenerationResult,
    InternalStatus,
    SQLRequest,
    SQLResponse,
    TokenUsage,
)
from src.observability.langfuse import LangfuseTracer
from src.services.cache_service import CacheService, build_cache_key
from src.services.guardrails import run_pre_generation_guardrails
from src.services.rate_limiter import RateLimiter
from src.services.llm_client import (
    LLMProvider,
    LLMProviderError,
    build_llm_provider,
    build_repair_prompt,
    build_user_prompt,
    load_system_prompt,
)
from src.services.schema_parser import parse_schema
from src.services.sql_validator import validate_sql

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def _parse_sql_response(raw_text: str) -> SQLResponse:
    """Parse raw model text strictly into the four-field SQLResponse contract."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        raise ValueError("Model returned an empty response.")
    # Strip accidental markdown code fences only if the entire body is fenced
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Model response must be a JSON object.")
    return SQLResponse.model_validate(data)


class TextToSQLOrchestrator:
    """Single-request pipeline coordinating guardrails, cache, LLM, validation, and tracing."""

    def __init__(
        self,
        settings: Settings,
        *,
        llm_provider: LLMProvider | None = None,
        cache_service: CacheService | None = None,
        tracer: LangfuseTracer | None = None,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        self._settings = settings
        self._llm = llm_provider or build_llm_provider(settings)
        self._cache = cache_service or CacheService(settings)
        self._tracer = tracer or LangfuseTracer(settings)
        self._rate_limiter = rate_limiter or RateLimiter(
            settings,
            redis_client=self._cache._get_client(),
        )
        self._system_prompt = load_system_prompt(settings)

    def _safe_error(
        self,
        *,
        request_id: str,
        status: InternalStatus,
        explanation: str,
        start_time: float,
        cache_status: str = "bypass",
        validation_errors: list[str] | None = None,
        unclear: list[str] | None = None,
        usage: TokenUsage | None = None,
        trace_id: str | None = None,
    ) -> GenerationResult:
        return GenerationResult(
            response=SQLResponse(
                sql_query="",
                explanation=explanation,
                tables_used=[],
                conditions_applied=unclear or [],
            ),
            status=status,
            request_id=request_id,
            cache_status=cache_status,
            model_id=self._llm.model_id,
            prompt_version=self._settings.prompt_version,
            latency_ms=(time.perf_counter() - start_time) * 1000.0,
            validation_errors=validation_errors or [],
            usage=usage,
            trace_id=trace_id,
        )

    def handle(
        self,
        *,
        database_context: str,
        question: str,
        dialect: str,
        session_id: str | None = None,
    ) -> GenerationResult:
        """Process one user submission through the full guarded Text-to-SQL pipeline."""
        request_id = str(uuid.uuid4())
        start_time = time.perf_counter()

        with self._tracer.start_observation(
            name="text-to-sql-request",
            as_type="span",
            metadata={
                "request_id": request_id,
                "dialect": dialect,
                "prompt_version": self._settings.prompt_version,
                "model_id": self._llm.model_id,
            },
        ) as root_span:
            trace_id = self._tracer.get_current_trace_id()
            prop_attrs: dict[str, Any] = {}
            if session_id:
                prop_attrs["session_id"] = session_id

            with self._tracer.propagate(**prop_attrs):
                # 1. Input validation
                with self._tracer.start_observation("input-validation", as_type="span") as val_obs:
                    raw_schema = (database_context or "").strip()
                    raw_question = (question or "").strip()

                    if len(raw_schema) > self._settings.max_schema_chars:
                        val_obs.update(output={"accepted": False, "reason": "schema_too_large"})
                        res = self._safe_error(
                            request_id=request_id,
                            status=InternalStatus.INPUT_TOO_LARGE,
                            explanation=f"Database context exceeds the {self._settings.max_schema_chars}-character limit. Please trim it and try again.",
                            start_time=start_time,
                            trace_id=trace_id,
                        )
                        root_span.update(output={"status": res.status.value})
                        return res

                    if len(raw_question) > self._settings.max_question_chars:
                        val_obs.update(output={"accepted": False, "reason": "question_too_large"})
                        res = self._safe_error(
                            request_id=request_id,
                            status=InternalStatus.INPUT_TOO_LARGE,
                            explanation=f"Question exceeds the {self._settings.max_question_chars}-character limit. Please shorten it and try again.",
                            start_time=start_time,
                            trace_id=trace_id,
                        )
                        root_span.update(output={"status": res.status.value})
                        return res

                    if not raw_question:
                        val_obs.update(output={"accepted": False, "reason": "missing_question"})
                        res = self._safe_error(
                            request_id=request_id,
                            status=InternalStatus.MISSING_QUESTION,
                            explanation="Please enter a natural-language question about the supplied schema.",
                            start_time=start_time,
                            trace_id=trace_id,
                        )
                        root_span.update(output={"status": res.status.value})
                        return res

                    if not raw_schema:
                        val_obs.update(output={"accepted": False, "reason": "missing_schema"})
                        res = self._safe_error(
                            request_id=request_id,
                            status=InternalStatus.MISSING_SCHEMA,
                            explanation="A database schema context is required before generating SQL. Example: Table users(id, name, age, city)",
                            start_time=start_time,
                            trace_id=trace_id,
                        )
                        root_span.update(output={"status": res.status.value})
                        return res

                    try:
                        request = SQLRequest(
                            database_context=raw_schema,
                            question=raw_question,
                            dialect=dialect,
                        )
                    except ValidationError as exc:
                        val_obs.update(output={"accepted": False, "reason": "invalid_request"})
                        msg = exc.errors()[0].get("msg", "Invalid input.") if exc.errors() else "Invalid input."
                        status = InternalStatus.INVALID_DIALECT if "dialect" in msg.lower() else InternalStatus.VALIDATION_FAILED
                        res = self._safe_error(
                            request_id=request_id,
                            status=status,
                            explanation=msg,
                            start_time=start_time,
                            trace_id=trace_id,
                        )
                        root_span.update(output={"status": res.status.value})
                        return res

                    val_obs.update(output={"accepted": True, "dialect": request.dialect})

                # 2. Schema normalization
                with self._tracer.start_observation("schema-normalization", as_type="span") as schema_obs:
                    parsed_schema = parse_schema(request.database_context)
                    schema_obs.update(
                        output={
                            "is_valid": parsed_schema.is_valid,
                            "table_count": parsed_schema.table_count,
                            "column_count": parsed_schema.column_count,
                        }
                    )

                # 3. Pre-generation guardrails
                with self._tracer.start_observation("guardrail-check", as_type="span") as guard_obs:
                    decision = run_pre_generation_guardrails(request.question, parsed_schema)
                    guard_obs.update(
                        output={"allowed": decision.allowed, "reason_code": decision.reason_code}
                    )
                    if not decision.allowed and decision.response is not None:
                        res = GenerationResult(
                            response=decision.response,
                            status=decision.status,
                            request_id=request_id,
                            cache_status="bypass",
                            model_id=self._llm.model_id,
                            prompt_version=self._settings.prompt_version,
                            latency_ms=(time.perf_counter() - start_time) * 1000.0,
                            trace_id=trace_id,
                        )
                        root_span.update(output={"status": res.status.value, "reason_code": decision.reason_code})
                        return res

                # 4. Cache key + Redis lookup
                cache_key = build_cache_key(
                    schema=parsed_schema,
                    question=request.question,
                    dialect=request.dialect,
                    model_id=self._llm.model_id,
                    prompt_version=self._settings.prompt_version,
                    response_schema_version=self._settings.response_schema_version,
                    temperature=self._settings.llm_temperature,
                    reasoning_effort=self._settings.llm_reasoning_effort,
                )

                with self._tracer.start_observation("redis-cache-lookup", as_type="span") as cache_obs:
                    cached_response, cache_status = self._cache.get(cache_key)
                    cache_obs.update(output={"status": cache_status})

                if cached_response is not None and cache_status == "hit":
                    res = GenerationResult(
                        response=cached_response,
                        status=InternalStatus.CACHE_HIT,
                        request_id=request_id,
                        cache_status="hit",
                        model_id=self._llm.model_id,
                        prompt_version=self._settings.prompt_version,
                        latency_ms=(time.perf_counter() - start_time) * 1000.0,
                        trace_id=trace_id,
                    )
                    root_span.update(output={"status": res.status.value, "cache_status": "hit"})
                    return res

                # 4b. Rate limit check (only on cache misses before calling the LLM API)
                with self._tracer.start_observation("rate-limit-check", as_type="span") as rl_obs:
                    rl_result = self._rate_limiter.allow_request(session_id=session_id)
                    rl_obs.update(
                        output={
                            "allowed": rl_result.allowed,
                            "scope": rl_result.scope,
                            "backend": rl_result.backend,
                            "retry_after_seconds": rl_result.retry_after_seconds,
                        }
                    )
                    if not rl_result.allowed:
                        res = self._safe_error(
                            request_id=request_id,
                            status=InternalStatus.RATE_LIMITED,
                            explanation=(
                                f"Rate limit reached ({rl_result.scope} limit). "
                                f"Please wait {rl_result.retry_after_seconds} seconds and try again."
                            ),
                            start_time=start_time,
                            cache_status=cache_status,
                            validation_errors=[f"rate_limited_{rl_result.scope}"],
                            trace_id=trace_id,
                        )
                        root_span.update(output={"status": res.status.value, "rate_limit_scope": rl_result.scope})
                        return res

                # 5. LLM generation
                user_prompt = build_user_prompt(request)
                total_usage = TokenUsage()
                try:
                    with self._tracer.start_observation(
                        name="llm-generation",
                        as_type="generation",
                        model=self._llm.model_name,
                        input=self._tracer.safe_payload(user_prompt),
                        metadata={"prompt_version": self._settings.prompt_version},
                    ) as gen_obs:
                        provider_result = self._llm.generate(
                            system_prompt=self._system_prompt,
                            user_prompt=user_prompt,
                            request=request,
                            prompt_version=self._settings.prompt_version,
                        )
                        total_usage = provider_result.usage
                        gen_kwargs: dict[str, Any] = {
                            "output": self._tracer.safe_payload(provider_result.raw_text),
                            "model": provider_result.model,
                        }
                        if total_usage.input_tokens is not None or total_usage.output_tokens is not None:
                            gen_kwargs["usage_details"] = {
                                "input": total_usage.input_tokens or 0,
                                "output": total_usage.output_tokens or 0,
                            }
                        gen_obs.update(**gen_kwargs)
                except LLMProviderError as exc:
                    res = self._safe_error(
                        request_id=request_id,
                        status=InternalStatus.LLM_ERROR,
                        explanation=str(exc),
                        start_time=start_time,
                        cache_status=cache_status,
                        validation_errors=[exc.error_category],
                        trace_id=trace_id,
                    )
                    root_span.update(output={"status": res.status.value, "error_category": exc.error_category})
                    return res

                # 6. Parse JSON contract (with at most 1 bounded repair attempt)
                parsed_response: SQLResponse | None = None
                parse_error: str | None = None
                with self._tracer.start_observation("response-parsing", as_type="span") as parse_obs:
                    try:
                        parsed_response = _parse_sql_response(provider_result.raw_text)
                        parse_obs.update(output={"valid": True, "repaired": False})
                    except Exception as exc:
                        parse_error = str(exc)
                        try:
                            repair_prompt = build_repair_prompt(
                                request,
                                provider_result.raw_text,
                                parse_error,
                            )
                            repair_result = self._llm.generate(
                                system_prompt=self._system_prompt,
                                user_prompt=repair_prompt,
                                request=request,
                                prompt_version=self._settings.prompt_version,
                            )
                            parsed_response = _parse_sql_response(repair_result.raw_text)
                            parse_error = None
                            parse_obs.update(output={"valid": True, "repaired": True})
                        except Exception as repair_exc:
                            parse_error = str(repair_exc)
                            parse_obs.update(output={"valid": False, "repaired": True, "error": type(repair_exc).__name__})

                if parsed_response is None:
                    res = self._safe_error(
                        request_id=request_id,
                        status=InternalStatus.VALIDATION_FAILED,
                        explanation="A valid structured SQL response could not be produced. Please try again.",
                        start_time=start_time,
                        cache_status=cache_status,
                        validation_errors=[parse_error or "invalid_json"],
                        usage=total_usage,
                        trace_id=trace_id,
                    )
                    root_span.update(output={"status": res.status.value})
                    return res

                # 7. If the model itself safely declined (empty SQL), return without caching
                if not parsed_response.sql_query.strip():
                    status = (
                        InternalStatus.NEEDS_CLARIFICATION
                        if any("unclear" in c.lower() for c in parsed_response.conditions_applied)
                        or "missing" in parsed_response.explanation.lower()
                        or "not defined" in parsed_response.explanation.lower()
                        else InternalStatus.BLOCKED_SCOPE
                    )
                    res = GenerationResult(
                        response=parsed_response,
                        status=status,
                        request_id=request_id,
                        cache_status=cache_status,
                        model_id=self._llm.model_id,
                        prompt_version=self._settings.prompt_version,
                        latency_ms=(time.perf_counter() - start_time) * 1000.0,
                        usage=total_usage,
                        trace_id=trace_id,
                    )
                    root_span.update(output={"status": res.status.value, "sql_generated": False})
                    return res

                # 8. Independent SQLGlot + schema validation
                with self._tracer.start_observation("sql-validation", as_type="span") as sql_obs:
                    validation = validate_sql(
                        parsed_response.sql_query,
                        parsed_schema,
                        request.dialect,
                        reported_tables=parsed_response.tables_used,
                    )
                    sql_obs.update(
                        output={
                            "is_valid": validation.is_valid,
                            "dialect": request.dialect,
                            "table_count": len(validation.extracted_tables),
                            "column_count": len(validation.extracted_columns),
                            "error_count": len(validation.errors),
                        }
                    )

                if not validation.is_valid:
                    res = self._safe_error(
                        request_id=request_id,
                        status=InternalStatus.VALIDATION_FAILED,
                        explanation=(
                            "The generated query did not pass independent SQL and schema validation. "
                            + " ".join(validation.errors)
                        ),
                        start_time=start_time,
                        cache_status=cache_status,
                        validation_errors=validation.errors,
                        usage=total_usage,
                        trace_id=trace_id,
                    )
                    root_span.update(output={"status": res.status.value, "validation_errors": len(validation.errors)})
                    return res

                # Synchronize formatted SQL & AST-verified tables_used deterministically
                final_response = SQLResponse(
                    sql_query=validation.formatted_sql,
                    explanation=parsed_response.explanation.strip(),
                    tables_used=validation.extracted_tables,
                    conditions_applied=parsed_response.conditions_applied,
                )

                # 9. Cache ONLY validated successful responses
                with self._tracer.start_observation("cache-write", as_type="span") as write_obs:
                    stored = self._cache.set(cache_key, final_response)
                    write_obs.update(output={"stored": stored})

                res = GenerationResult(
                    response=final_response,
                    status=InternalStatus.SUCCESS,
                    request_id=request_id,
                    cache_status=cache_status,
                    model_id=self._llm.model_id,
                    prompt_version=self._settings.prompt_version,
                    latency_ms=(time.perf_counter() - start_time) * 1000.0,
                    warnings=validation.warnings,
                    usage=total_usage,
                    trace_id=trace_id,
                )
                root_span.update(output={"status": res.status.value, "cache_stored": stored})
                return res

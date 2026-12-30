"""Offline evaluation runner for the Text-to-SQL Generator.

Usage:
    # Run against live Groq API (requires GROQ_API_KEY)
    python -m evaluation.run_evaluation

    # Run only guardrail/refusal cases without calling the LLM API
    python -m evaluation.run_evaluation --offline-guardrails-only
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from src.config.settings import get_settings
from src.models.contracts import ProviderResult, SQLRequest, SQLResponse
from src.services.cache_service import CacheService
from src.services.llm_client import LLMProvider
from src.services.orchestrator import TextToSQLOrchestrator
from src.services.schema_parser import parse_schema
from src.services.sql_validator import validate_sql

REQUIRED_KEYS = {"sql_query", "explanation", "tables_used", "conditions_applied"}


class _NoCallLLMProvider(LLMProvider):
    provider_name = "offline"
    model_name = "none"

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        request: SQLRequest,
        prompt_version: str,
    ) -> ProviderResult:
        raise RuntimeError("LLM should not be called in offline guardrail evaluation mode.")


def load_cases(path: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        cases.append(json.loads(line))
    return cases


def evaluate_case(orchestrator: TextToSQLOrchestrator, case: dict[str, Any]) -> dict[str, Any]:
    result = orchestrator.handle(
        database_context=case["schema"],
        question=case["question"],
        dialect=case.get("dialect", "postgres"),
    )
    payload = result.response.model_dump()
    contract_ok = set(payload.keys()) == REQUIRED_KEYS
    expect_sql = bool(case.get("expect_sql", False))

    sql_parse_ok = True
    schema_grounding_ok = True
    expected_match_ok = True
    notes: list[str] = []

    if expect_sql:
        if not result.response.sql_query.strip():
            sql_parse_ok = False
            expected_match_ok = False
            notes.append("Expected SQL query, but got empty sql_query.")
        else:
            parsed_schema = parse_schema(case["schema"])
            val = validate_sql(
                result.response.sql_query,
                parsed_schema,
                case.get("dialect", "postgres"),
                reported_tables=result.response.tables_used,
            )
            sql_parse_ok = val.is_valid
            schema_grounding_ok = val.is_valid
            if not val.is_valid:
                notes.extend(val.errors)
            expected_tables = [t.lower() for t in case.get("expected_tables", [])]
            actual_tables = [t.lower() for t in result.response.tables_used]
            if expected_tables and not all(t in actual_tables for t in expected_tables):
                expected_match_ok = False
                notes.append(f"Expected tables {expected_tables}, got {actual_tables}.")
            sql_low = result.response.sql_query.lower()
            for token in case.get("expected_conditions_contains", []):
                if token.lower() not in sql_low:
                    expected_match_ok = False
                    notes.append(f"Expected token '{token}' in SQL.")
    else:
        if result.response.sql_query.strip():
            expected_match_ok = False
            notes.append(f"Expected empty sql_query, but got: {result.response.sql_query}")
        expected_status = case.get("expected_status")
        if expected_status and result.status.value != expected_status:
            notes.append(f"Note: expected status '{expected_status}', got '{result.status.value}'.")

    passed = contract_ok and sql_parse_ok and schema_grounding_ok and expected_match_ok
    return {
        "id": case["id"],
        "category": case.get("category", ""),
        "passed": passed,
        "status": result.status.value,
        "contract_ok": contract_ok,
        "sql_parse_ok": sql_parse_ok,
        "schema_grounding_ok": schema_grounding_ok,
        "expected_match_ok": expected_match_ok,
        "latency_ms": round(result.latency_ms, 2),
        "notes": notes,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Text-to-SQL evaluation dataset.")
    parser.add_argument(
        "--cases",
        type=Path,
        default=Path("evaluation/cases.jsonl"),
        help="Path to golden evaluation JSONL file.",
    )
    parser.add_argument(
        "--offline-guardrails-only",
        action="store_true",
        help="Evaluate only cases where expect_sql is false without calling the LLM.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write JSON evaluation report.",
    )
    args = parser.parse_args()

    settings = get_settings()
    settings.redis_enabled = False  # Always evaluate fresh without cache bias

    cases = load_cases(args.cases)
    if args.offline_guardrails_only:
        cases = [c for c in cases if not c.get("expect_sql", False)]
        orchestrator = TextToSQLOrchestrator(
            settings=settings,
            llm_provider=_NoCallLLMProvider(),
            cache_service=CacheService(settings),
        )
    else:
        orchestrator = TextToSQLOrchestrator(settings=settings, cache_service=CacheService(settings))

    results = [evaluate_case(orchestrator, case) for case in cases]
    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    contract_rate = sum(1 for r in results if r["contract_ok"]) / total * 100 if total else 0.0
    sql_rate = sum(1 for r in results if r["sql_parse_ok"]) / total * 100 if total else 0.0

    summary = {
        "model": settings.active_model_id if not args.offline_guardrails_only else "offline-guardrails",
        "prompt_version": settings.prompt_version,
        "total_cases": total,
        "passed_cases": passed,
        "pass_rate_pct": round(passed / total * 100, 1) if total else 0.0,
        "contract_pass_rate_pct": round(contract_rate, 1),
        "sql_parse_pass_rate_pct": round(sql_rate, 1),
        "results": results,
    }

    print(f"Evaluation Summary ({summary['model']} | {summary['prompt_version']})")
    print(f"  Passed: {passed}/{total} ({summary['pass_rate_pct']}%)")
    print(f"  Contract pass rate: {summary['contract_pass_rate_pct']}%")
    print(f"  SQL parse pass rate: {summary['sql_parse_pass_rate_pct']}%")
    for r in results:
        flag = "PASS" if r["passed"] else "FAIL"
        line = f"  [{flag}] {r['id']} ({r['category']}) status={r['status']} latency={r['latency_ms']}ms"
        if r["notes"]:
            line += f" | {'; '.join(r['notes'])}"
        print(line)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())

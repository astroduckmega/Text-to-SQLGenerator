"""Streamlit UI for the Text-to-SQL Generator."""

from __future__ import annotations

import json
import uuid

import streamlit as st

from src.config.settings import DIALECT_LABELS, SUPPORTED_DIALECTS, get_settings
from src.models.contracts import GenerationResult, InternalStatus
from src.services.orchestrator import TextToSQLOrchestrator

EXAMPLE_SCHEMA = "Table users(id, name, age, city)"
EXAMPLE_QUESTION = "Show all users older than 25"


@st.cache_resource
def get_orchestrator() -> TextToSQLOrchestrator:
    """Create a shared orchestrator instance for long-lived clients."""
    settings = get_settings()
    return TextToSQLOrchestrator(settings=settings)


def _init_session_state() -> None:
    if "session_id" not in st.session_state:
        st.session_state.session_id = str(uuid.uuid4())
    if "last_result" not in st.session_state:
        st.session_state.last_result = None
    if "schema_input" not in st.session_state:
        st.session_state.schema_input = ""
    if "question_input" not in st.session_state:
        st.session_state.question_input = ""
    if "is_running" not in st.session_state:
        st.session_state.is_running = False


def _render_result(result: GenerationResult) -> None:
    payload = result.response.model_dump()
    is_success = result.status in {InternalStatus.SUCCESS, InternalStatus.CACHE_HIT}

    st.divider()
    st.subheader("Result")

    if is_success:
        badge_col, cache_col = st.columns([3, 1])
        with badge_col:
            st.success("Validated against supplied schema (read-only single statement).")
        with cache_col:
            if result.cache_status == "hit":
                st.info("Cache: HIT")
            elif result.cache_status == "miss":
                st.caption("Cache: MISS")
            else:
                st.caption(f"Cache: {result.cache_status.upper()}")

        st.markdown("**Generated SQL**")
        st.code(result.response.sql_query, language="sql")

        st.markdown("**Explanation**")
        st.write(result.response.explanation)

        col_tables, col_conds = st.columns(2)
        with col_tables:
            st.markdown("**Tables used**")
            if result.response.tables_used:
                for tbl in result.response.tables_used:
                    st.markdown(f"- `{tbl}`")
            else:
                st.caption("None")
        with col_conds:
            st.markdown("**Conditions applied**")
            if result.response.conditions_applied:
                for cond in result.response.conditions_applied:
                    st.markdown(f"- `{cond}`")
            else:
                st.caption("None")
    else:
        if result.status in {
            InternalStatus.BLOCKED_INJECTION,
            InternalStatus.BLOCKED_SCOPE,
            InternalStatus.SQL_POLICY_VIOLATION,
        }:
            st.error(result.response.explanation)
        elif result.status in {InternalStatus.LLM_ERROR, InternalStatus.VALIDATION_FAILED}:
            st.error(result.response.explanation)
        else:
            st.warning(result.response.explanation)

        if result.response.conditions_applied:
            st.markdown("**Items requiring clarification**")
            for item in result.response.conditions_applied:
                st.markdown(f"- {item}")

        st.caption("Update the database context or question above and submit again.")

    with st.expander("Structured JSON output (exact 4-field contract)"):
        st.code(json.dumps(payload, indent=2), language="json")


def main() -> None:
    st.set_page_config(
        page_title="Text-to-SQL Generator",
        page_icon="🗄️",
        layout="centered",
    )
    _init_session_state()

    st.title("Text-to-SQL Generator")
    st.write("Convert a question into SQL using only the schema you provide.")
    st.info("SQL is generated for review only; this app does not execute queries.")

    settings = get_settings()
    if not settings.groq_api_key:
        st.warning(
            "GROQ_API_KEY is not set. Guardrail checks still work locally, "
            "but live SQL generation requires GROQ_API_KEY in your environment or `.env` file."
        )

    btn_col1, btn_col2, _ = st.columns([1.2, 1, 2])
    with btn_col1:
        if st.button("Load example"):
            st.session_state.schema_input = EXAMPLE_SCHEMA
            st.session_state.question_input = EXAMPLE_QUESTION
            st.rerun()
    with btn_col2:
        if st.button("Clear"):
            st.session_state.schema_input = ""
            st.session_state.question_input = ""
            st.session_state.last_result = None
            st.rerun()

    with st.form("text_to_sql_form", clear_on_submit=False):
        schema_text = st.text_area(
            "Database context (schema)",
            value=st.session_state.schema_input,
            height=150,
            placeholder=f"Example: {EXAMPLE_SCHEMA}",
            help="Supply table names, columns, and any business definitions (e.g. 'Definition: recent means created_at >= ...').",
        )
        question_text = st.text_area(
            "Question",
            value=st.session_state.question_input,
            height=90,
            placeholder=EXAMPLE_QUESTION,
        )
        default_idx = (
            SUPPORTED_DIALECTS.index(settings.default_sql_dialect)
            if settings.default_sql_dialect in SUPPORTED_DIALECTS
            else 0
        )
        dialect = st.selectbox(
            "SQL dialect",
            options=list(SUPPORTED_DIALECTS),
            index=default_idx,
            format_func=lambda d: DIALECT_LABELS.get(d, d),
        )

        submitted = st.form_submit_button(
            "Generate SQL",
            type="primary",
            disabled=st.session_state.is_running,
        )

    if submitted:
        st.session_state.schema_input = schema_text
        st.session_state.question_input = question_text
        st.session_state.is_running = True
        try:
            orchestrator = get_orchestrator()
            with st.spinner("Validating request and generating SQL..."):
                result = orchestrator.handle(
                    database_context=schema_text,
                    question=question_text,
                    dialect=dialect,
                    session_id=st.session_state.session_id,
                )
            st.session_state.last_result = result
        finally:
            st.session_state.is_running = False

    if st.session_state.last_result is not None:
        _render_result(st.session_state.last_result)


if __name__ == "__main__":
    main()

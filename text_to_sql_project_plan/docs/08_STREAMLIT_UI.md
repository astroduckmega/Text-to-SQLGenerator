# 08 — Streamlit UI Specification

## 1. UI objective

Create a simple workspace for a business user who knows the database structure and the question but does not know SQL. The interface should guide the user to supply enough context and make uncertainty visible.

## 2. Page layout

### Header

- App title: **Text-to-SQL Generator**
- Subtitle: “Convert a question into SQL using only the schema you provide.”
- Small notice: “SQL is generated for review only; this app does not execute queries.”

### Input panel

1. **Database context** — large text area. Show a short example such as `Table users(id, name, age, city)`.
2. **Question** — text area or input. Placeholder: `Show all users older than 25`.
3. **SQL dialect** — select box with only implemented and tested dialects.
4. **Generate SQL** — primary submit button. Submit through a Streamlit form so inputs are submitted together.

### Results panel

On success, show:

- Generated SQL in a code block with SQL syntax highlighting.
- Copy-friendly SQL text.
- Short explanation.
- Tables used.
- Conditions applied.
- Validation badge such as `Validated against supplied schema`.

On ambiguity or missing information, show:

- No SQL code block presented as a successful result.
- A clear message naming the missing schema field or undefined term.
- The empty `sql_query` in an expandable structured-output section if useful.
- A prompt for the user to update the schema/question and submit again.

### Diagnostics panel (optional)

Show only safe application-level details:

- Request ID.
- Cache status (`hit`, `miss`, `unavailable`).
- Model label, if appropriate.
- Total response time.

Do not show API keys, raw exception tracebacks, Redis credentials, Langfuse credentials, or internal system prompts.

## 3. Recommended interaction

1. User enters schema, question, and dialect.
2. User clicks Generate.
3. Disable duplicate submission while the request is running.
4. Show a spinner and concise progress state.
5. Display either validated SQL or a clarification/guardrail message.
6. Preserve the current form and result with `st.session_state` where needed across Streamlit reruns.
7. Provide a Reset/Clear action.

## 4. Streamlit implementation notes

- Use `st.form` for a predictable submit boundary.
- Use `st.session_state` for the current result, request ID, and form workflow state.
- Use `st.cache_resource` for reusable clients only when the resource is safe to share across sessions and is configured for concurrent use.
- Keep orchestration, LLM, Redis, and Langfuse code outside `app.py`.
- Do not use `st.cache_data` as the primary LLM response cache; Redis owns that responsibility.
- Add helpful validation near the input fields before showing provider errors.

## 5. Suggested navigation (later)

For the first version, one page is enough. Once evaluation and monitoring views are implemented, add a second “Evaluation” or “About” page. Do not expose Langfuse administrative credentials or raw telemetry data through the public UI.

## 6. UI acceptance criteria

- A first-time user can understand which schema and question to enter.
- The selected dialect is explicit.
- A successful result is visually distinct from a clarification or blocked result.
- Generated SQL is never executed automatically.
- The four required output fields can be inspected.
- Errors are understandable and do not leak internal details.

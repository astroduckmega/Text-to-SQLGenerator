from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from src.models.contracts import ParsedSchema, ValidationResult

# Allowed top-level read-only statement types (including read-only CTEs wrapping SELECT/UNION)
_READ_ONLY_ROOTS = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
    exp.Subquery,
)

# Forbidden expressions anywhere inside the AST (DDL, DML, command execution)
_FORBIDDEN_NODE_TYPES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Alter,
    exp.Create,
    exp.Merge,
    exp.Command,
    exp.TruncateTable,
)


def _normalize_dialect(dialect: str) -> str:
    return {"postgresql": "postgres", "psql": "postgres", "sqlite3": "sqlite"}.get(
        dialect.strip().lower(), dialect.strip().lower()
    )


def _extract_conditions(tree: exp.Expression, dialect: str) -> list[str]:
    """Extract top-level WHERE and HAVING predicates as human-readable strings."""
    conditions: list[str] = []
    for where in tree.find_all(exp.Where):
        if where.this is not None:
            conditions.append(where.this.sql(dialect=dialect))
    for having in tree.find_all(exp.Having):
        if having.this is not None:
            conditions.append(f"HAVING {having.this.sql(dialect=dialect)}")
    return conditions


def validate_sql(
    sql: str,
    schema: ParsedSchema,
    dialect: str,
    reported_tables: list[str] | None = None,
) -> ValidationResult:
    """Parse and independently validate generated SQL against policy and supplied schema."""
    raw_sql = (sql or "").strip()
    if not raw_sql:
        return ValidationResult(
            is_valid=False,
            errors=["SQL query is empty."],
        )

    sg_dialect = _normalize_dialect(dialect)

    # 1. Parse all statements using SQLGlot
    try:
        statements = sqlglot.parse(raw_sql, read=sg_dialect)
    except ParseError as exc:
        return ValidationResult(
            is_valid=False,
            errors=[f"SQL syntax error for dialect '{sg_dialect}': {exc}"],
        )
    except Exception as exc:
        return ValidationResult(
            is_valid=False,
            errors=[f"Failed to parse SQL ({type(exc).__name__})."],
        )

    # Filter out accidental empty statements from trailing semicolons
    non_empty = [stmt for stmt in statements if stmt is not None]
    if len(non_empty) == 0:
        return ValidationResult(is_valid=False, errors=["No SQL statement found."])
    if len(non_empty) > 1:
        return ValidationResult(
            is_valid=False,
            errors=["Multiple SQL statements are not allowed. Generate exactly one read-only query."],
        )

    tree = non_empty[0]

    # 2. Enforce single read-only statement policy
    for forbidden_cls in _FORBIDDEN_NODE_TYPES:
        if tree.find(forbidden_cls) is not None:
            return ValidationResult(
                is_valid=False,
                errors=[
                    f"Disallowed SQL operation '{forbidden_cls.__name__}' detected. "
                    "Only read-only SELECT queries are allowed."
                ],
            )

    if not isinstance(tree, _READ_ONLY_ROOTS):
        return ValidationResult(
            is_valid=False,
            errors=[
                f"Statement type '{type(tree).__name__}' is not allowed. "
                "Only read-only SELECT queries (including read-only CTEs) are supported."
            ],
        )

    # 3. Collect CTE names so we don't mistake them for physical tables
    cte_names = {
        cte.alias_or_name.lower()
        for cte in tree.find_all(exp.CTE)
        if cte.alias_or_name
    }

    # 4. Extract physical tables and alias map
    normalized_schema = schema.normalized_tables
    all_schema_columns = {col for cols in normalized_schema.values() for col in cols}

    alias_to_table: dict[str, str] = {}
    extracted_tables_ordered: list[str] = []
    seen_tables: set[str] = set()
    errors: list[str] = []
    warnings: list[str] = []

    for table in tree.find_all(exp.Table):
        tbl_name = table.name
        if not tbl_name:
            continue
        tbl_low = tbl_name.lower()
        if tbl_low in cte_names:
            alias_to_table[tbl_low] = tbl_low
            if table.alias:
                alias_to_table[table.alias.lower()] = tbl_low
            continue

        if tbl_low not in seen_tables:
            seen_tables.add(tbl_low)
            extracted_tables_ordered.append(tbl_name)

        alias_to_table[tbl_low] = tbl_low
        if table.alias:
            alias_to_table[table.alias.lower()] = tbl_low

        if tbl_low not in normalized_schema:
            errors.append(
                f"Table '{tbl_name}' is not present in the supplied database schema."
            )

    # 5. Validate column references against supplied schema
    # Skip column aliases defined in SELECT projections (e.g., ORDER BY total_users)
    select_aliases = {
        alias.alias.lower()
        for alias in tree.find_all(exp.Alias)
        if alias.alias
    }

    extracted_columns_ordered: list[str] = []
    seen_columns: set[str] = set()

    for col in tree.find_all(exp.Column):
        col_name = col.name
        if not col_name or col_name == "*":
            continue
        col_low = col_name.lower()
        qual_low = col.table.lower() if col.table else ""

        if col_low not in seen_columns:
            seen_columns.add(col_low)
            extracted_columns_ordered.append(col_name)

        if qual_low:
            target_table = alias_to_table.get(qual_low, qual_low)
            # If qualifier references a CTE, skip physical column check
            if target_table in cte_names:
                continue
            if target_table in normalized_schema:
                if col_low not in normalized_schema[target_table]:
                    errors.append(
                        f"Column '{col_name}' does not exist in table '{target_table}'."
                    )
            else:
                errors.append(
                    f"Table/alias '{col.table}' referenced by column '{col_name}' is not in the supplied schema."
                )
        else:
            # Unqualified column: allow if it matches a projection alias or exists in any referenced table
            if col_low in select_aliases:
                continue
            referenced_real_tables = [t.lower() for t in seen_tables if t.lower() in normalized_schema]
            if referenced_real_tables:
                if not any(col_low in normalized_schema[t] for t in referenced_real_tables):
                    errors.append(
                        f"Column '{col_name}' does not exist in the referenced table(s): {', '.join(referenced_real_tables)}."
                    )
            elif col_low not in all_schema_columns:
                errors.append(
                    f"Column '{col_name}' does not exist in the supplied schema."
                )

    # 6. Check tables_used metadata consistency (warn if caller differs)
    if reported_tables is not None:
        reported_low = {t.strip().lower() for t in reported_tables if t.strip()}
        actual_low = {t.lower() for t in extracted_tables_ordered}
        if reported_low != actual_low:
            warnings.append(
                f"tables_used adjusted from {sorted(reported_low)} to match SQL AST {sorted(actual_low)}."
            )

    # 7. Extract predicates and format SQL for display
    extracted_conditions = _extract_conditions(tree, sg_dialect)
    formatted_sql = tree.sql(dialect=sg_dialect, pretty=False)
    if not formatted_sql.endswith(";"):
        formatted_sql = f"{formatted_sql};"

    return ValidationResult(
        is_valid=len(errors) == 0,
        formatted_sql=formatted_sql if len(errors) == 0 else "",
        extracted_tables=extracted_tables_ordered,
        extracted_columns=extracted_columns_ordered,
        extracted_conditions=extracted_conditions,
        errors=errors,
        warnings=warnings,
    )

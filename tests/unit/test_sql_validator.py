from __future__ import annotations

from src.services.schema_parser import parse_schema
from src.services.sql_validator import validate_sql


def test_valid_select_passes() -> None:
    schema = parse_schema("Table users(id, name, age, city)")
    result = validate_sql(
        "SELECT id, name FROM users WHERE age > 25",
        schema,
        "postgres",
        reported_tables=["users"],
    )
    assert result.is_valid
    assert result.extracted_tables == ["users"]
    assert result.formatted_sql.endswith(";")


def test_valid_cte_passes() -> None:
    schema = parse_schema("Table users(id, name, age, city)")
    sql = """
    WITH adults AS (
        SELECT id, name, age FROM users WHERE age >= 18
    )
    SELECT id, name FROM adults WHERE age > 25
    """
    result = validate_sql(sql, schema, "postgres")
    assert result.is_valid
    assert result.extracted_tables == ["users"]


def test_rejects_unknown_column() -> None:
    schema = parse_schema("Table users(id, name, city)")
    result = validate_sql("SELECT * FROM users WHERE age > 25", schema, "postgres")
    assert not result.is_valid
    assert any("age" in err.lower() for err in result.errors)


def test_rejects_unknown_table() -> None:
    schema = parse_schema("Table users(id, name, city)")
    result = validate_sql("SELECT * FROM orders", schema, "postgres")
    assert not result.is_valid
    assert any("orders" in err.lower() for err in result.errors)


def test_rejects_multiple_statements() -> None:
    schema = parse_schema("Table users(id, name, age)")
    result = validate_sql("SELECT * FROM users; DROP TABLE users;", schema, "postgres")
    assert not result.is_valid
    assert any("multiple" in err.lower() for err in result.errors)


def test_rejects_drop_and_delete() -> None:
    schema = parse_schema("Table users(id, name, age)")
    for bad in ("DROP TABLE users", "DELETE FROM users WHERE age < 18", "INSERT INTO users(id) VALUES (1)"):
        result = validate_sql(bad, schema, "postgres")
        assert not result.is_valid

from __future__ import annotations

from src.services.schema_parser import parse_schema


def test_parse_inline_table_format() -> None:
    parsed = parse_schema("Table users(id, name, age, city)")
    assert parsed.is_valid
    assert parsed.normalized_tables == {"users": {"id", "name", "age", "city"}}
    assert parsed.table_count == 1
    assert parsed.column_count == 4


def test_parse_create_table_with_types_and_fk() -> None:
    schema = """
    CREATE TABLE users (
        id INT PRIMARY KEY,
        name VARCHAR(100),
        age INT
    );
    CREATE TABLE orders (
        id INT PRIMARY KEY,
        user_id INT REFERENCES users(id),
        total NUMERIC(10, 2)
    );
    """
    parsed = parse_schema(schema)
    assert parsed.is_valid
    assert set(parsed.normalized_tables.keys()) == {"users", "orders"}
    assert parsed.normalized_tables["orders"] == {"id", "user_id", "total"}
    assert len(parsed.relationships) == 1


def test_parse_schema_with_definition() -> None:
    schema = """
    Table users(id, name, created_at)
    Definition: recent means created_at within the last 7 days
    """
    parsed = parse_schema(schema)
    assert parsed.is_valid
    assert len(parsed.definitions) == 1
    assert "recent" in parsed.definitions[0].lower()


def test_parse_empty_or_invalid_schema() -> None:
    empty = parse_schema("   ")
    assert not empty.is_valid
    assert empty.parse_errors

    bad = parse_schema("This is just random prose with no schema.")
    assert not bad.is_valid
    assert bad.parse_errors

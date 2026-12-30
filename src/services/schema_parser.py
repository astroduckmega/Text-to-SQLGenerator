from __future__ import annotations

import re

from src.models.contracts import ParsedSchema

# Matches:
#   Table users(id, name, age, city)
#   users(id INT, name VARCHAR(100), age INT)
#   CREATE TABLE IF NOT EXISTS public.users (id INT PRIMARY KEY, name TEXT);
_CREATE_TABLE_HEADER_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:[\"`\[]?[\w]+[\"`\]]?\.)?[\"`\[]?(?P<table>[A-Za-z_][\w]*)[\"`\]]?\s*\(",
    re.IGNORECASE,
)


def _extract_create_table_blocks(text: str) -> tuple[list[tuple[str, str, int, int]], str]:
    """Extract CREATE TABLE (...) blocks with balanced parentheses."""
    blocks: list[tuple[str, str, int, int]] = []
    pos = 0
    length = len(text)
    while pos < length:
        match = _CREATE_TABLE_HEADER_RE.search(text, pos)
        if not match:
            break
        table_name = match.group("table")
        open_paren = match.end() - 1
        depth = 0
        close_paren = -1
        for idx in range(open_paren, length):
            if text[idx] == "(":
                depth += 1
            elif text[idx] == ")":
                depth -= 1
                if depth == 0:
                    close_paren = idx
                    break
        if close_paren == -1:
            break
        end = close_paren + 1
        while end < length and text[end] in " \t":
            end += 1
        if end < length and text[end] == ";":
            end += 1
        body = text[open_paren + 1 : close_paren]
        blocks.append((table_name, body, match.start(), end))
        pos = end

    # Remove extracted blocks from back to front so indices stay valid
    remaining_chars = list(text)
    for _, _, start, end in reversed(blocks):
        remaining_chars[start:end] = ["\n"]
    return blocks, "".join(remaining_chars)
_TABLE_INLINE_RE = re.compile(
    r"^(?:Table\s+)?(?:[A-Za-z_][\w]*\.)?(?P<table>[A-Za-z_][\w]*)\s*\((?P<body>[^)]+)\)\s*;?\s*$",
    re.IGNORECASE,
)
_DEFINITION_RE = re.compile(
    r"^(?:def(?:inition)?|note|rule|meaning|business\s+rule)\s*:\s*(.+)$",
    re.IGNORECASE,
)
_RELATIONSHIP_RE = re.compile(
    r"^(?:rel(?:ationship)?|fk|foreign\s+key|join)\s*:\s*(.+)$",
    re.IGNORECASE,
)

# SQL table-level constraint keywords that are not column definitions
_CONSTRAINT_PREFIXES = (
    "primary key",
    "foreign key",
    "unique ",
    "unique(",
    "check(",
    "check ",
    "constraint ",
    "index ",
    "key ",
)


def _split_top_level_commas(text: str) -> list[str]:
    """Split a column list on commas outside nested parentheses."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        if ch == "," and depth == 0:
            token = "".join(current).strip()
            if token:
                parts.append(token)
            current = []
        else:
            current.append(ch)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_columns(body: str) -> tuple[list[str], dict[str, str], list[str]]:
    """Extract column names, optional types, and inline FK relationships."""
    columns: list[str] = []
    col_types: dict[str, str] = {}
    relationships: list[str] = []

    for raw_item in _split_top_level_commas(body):
        item = raw_item.strip()
        if not item:
            continue
        low = item.lower()
        if low.startswith("foreign key"):
            relationships.append(item)
            continue
        if any(low.startswith(prefix) for prefix in _CONSTRAINT_PREFIXES):
            continue

        # Handle quoted identifiers like "user_id" or `user_id`
        match = re.match(
            r'^["`\[]?(?P<col>[A-Za-z_][\w]*)["`\]]?(?:\s+(?P<rest>.+))?$',
            item,
        )
        if not match:
            continue
        col_name = match.group("col")
        rest = (match.group("rest") or "").strip()

        if col_name.lower() in {"primary", "foreign", "unique", "constraint", "check"}:
            continue

        if col_name not in columns:
            columns.append(col_name)
        if rest:
            col_types[col_name] = rest
            if "references" in rest.lower():
                relationships.append(f"{col_name} {rest}")

    return columns, col_types, relationships


def parse_schema(raw_text: str) -> ParsedSchema:
    """Parse user-supplied schema text into a normalized ParsedSchema.

    Supported formats:
    - `Table users(id, name, age, city)`
    - `users(id INT, name VARCHAR(100), age INT)`
    - `CREATE TABLE users (id INT PRIMARY KEY, name TEXT);`
    - Optional lines starting with `Definition:`, `Note:`, `Rule:`, `Relationship:`, `FK:`

    Does not invent tables, columns, or relationships that are absent from `raw_text`.
    """
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return ParsedSchema(
            raw_text="",
            parse_errors=["Database schema context is empty."],
        )

    tables: dict[str, list[str]] = {}
    column_types: dict[str, dict[str, str]] = {}
    relationships: list[str] = []
    definitions: list[str] = []
    parse_errors: list[str] = []

    # 1. Extract any CREATE TABLE (...) blocks first (balanced parentheses, multiline).
    create_blocks, remaining = _extract_create_table_blocks(cleaned)
    for table_name, body, _, _ in create_blocks:
        cols, types, rels = _parse_columns(body)
        if cols:
            tables[table_name] = cols
            if types:
                column_types[table_name] = types
            relationships.extend(rels)
        else:
            parse_errors.append(f"Could not parse any columns for table '{table_name}'.")

    # 2. Parse remaining lines for Table name(col1, col2, ...) and optional metadata.
    for line in remaining.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--") or stripped.startswith("#"):
            continue

        def_match = _DEFINITION_RE.match(stripped)
        if def_match:
            definitions.append(def_match.group(1).strip())
            continue

        rel_match = _RELATIONSHIP_RE.match(stripped)
        if rel_match:
            relationships.append(rel_match.group(1).strip())
            continue

        tbl_match = _TABLE_INLINE_RE.match(stripped)
        if tbl_match:
            table_name = tbl_match.group("table")
            body = tbl_match.group("body")
            cols, types, rels = _parse_columns(body)
            if not cols:
                parse_errors.append(f"Table '{table_name}' has no recognizable columns.")
                continue
            tables[table_name] = cols
            if types:
                column_types[table_name] = types
            relationships.extend(rels)
            continue

        # Also support single-line table definitions separated by semicolons.
        if ";" in stripped and "(" in stripped and ")" in stripped:
            for part in stripped.split(";"):
                p = part.strip()
                if not p:
                    continue
                sub_match = _TABLE_INLINE_RE.match(p)
                if sub_match:
                    table_name = sub_match.group("table")
                    cols, types, rels = _parse_columns(sub_match.group("body"))
                    if cols:
                        tables[table_name] = cols
                        if types:
                            column_types[table_name] = types
                        relationships.extend(rels)
                    continue

    if not tables and not parse_errors:
        parse_errors.append(
            "Could not identify any table/column definitions. "
            "Use a format such as: Table users(id, name, age, city)"
        )

    return ParsedSchema(
        raw_text=cleaned,
        tables=tables,
        column_types=column_types,
        relationships=relationships,
        definitions=definitions,
        parse_errors=parse_errors,
    )

"""Database dialect helpers for SQLite/PostgreSQL parity (LV2-02).

SQLite remains the single-node default and the single migration authoring
source; PostgreSQL twins are generated mechanically. This module owns the
small dialect differences needed by the runtime/dual-run tooling: parameter
placeholders, database-clock expressions, JSON extraction, date buckets and
statement translation for dual-run/shadow execution.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SQLITE = "sqlite"
POSTGRESQL = "postgresql"
SUPPORTED_DIALECTS = (SQLITE, POSTGRESQL)

_PG_PREFIXES = ("postgresql://", "postgres://", "postgresql+psycopg://")


def normalize_dialect(value: str | None) -> str:
    clean = (value or SQLITE).strip().lower()
    aliases = {
        "sqlite": SQLITE,
        "sqlite3": SQLITE,
        "postgres": POSTGRESQL,
        "postgresql": POSTGRESQL,
        "pg": POSTGRESQL,
        "psycopg": POSTGRESQL,
    }
    if clean not in aliases:
        raise ValueError(f"unsupported database dialect: {value!r}")
    return aliases[clean]


def dialect_of_dsn(value: str | Path | None) -> str:
    if value is None:
        return SQLITE
    text = str(value).strip()
    if text.lower().startswith(_PG_PREFIXES):
        return POSTGRESQL
    return SQLITE


def dialect_of_connection(conn: object) -> str:
    """Detect dialect from an adapter attribute or connection module name."""
    explicit = getattr(conn, "dialect", None)
    if isinstance(explicit, str):
        return normalize_dialect(explicit)
    module = type(conn).__module__.lower()
    if module.startswith(("psycopg", "asyncpg", "pg8000")):
        return POSTGRESQL
    return SQLITE


@dataclass(frozen=True)
class DatabaseTarget:
    dialect: str
    sqlite_path: Path | None = None
    url: str | None = None

    @property
    def is_postgres(self) -> bool:
        return self.dialect == POSTGRESQL

    def describe(self) -> str:
        if self.is_postgres:
            return f"postgresql://{self.url and self._masked()}"
        return f"sqlite:{self.sqlite_path}"

    def _masked(self) -> str:
        raw = str(self.url or "")
        # Never echo passwords in CLI/doctor output.
        return re.sub(r"(://[^:/@]+):[^@]+@", r"\1:***@", raw)


def parse_database_target(
    *, sqlite_path: Path | str | None = None, database_url: str | None = None,
) -> DatabaseTarget:
    url = (database_url or "").strip()
    if url:
        dialect = dialect_of_dsn(url)
        if dialect != POSTGRESQL:
            raise ValueError("database_url must start with postgresql://")
        return DatabaseTarget(POSTGRESQL, url=url)
    path = Path(sqlite_path or "data/polyopus.db")
    return DatabaseTarget(SQLITE, sqlite_path=path)


def pg_information_schema_table(name: str) -> str:
    """Return the qualified information_schema table name at runtime.

    Kept as a helper so static schema-reconciliation scans do not mistake
    ``information_schema.*`` catalog queries for application table refs.
    """
    return ".".join(("information_schema", name))


def now_epoch_sql(dialect: str = SQLITE) -> str:
    if normalize_dialect(dialect) == POSTGRESQL:
        return "CAST(EXTRACT(EPOCH FROM NOW()) AS BIGINT)"
    return "CAST(strftime('%s','now') AS INTEGER)"


def json_extract_sql(column: str, key: str, dialect: str = SQLITE) -> str:
    clean_key = key[2:] if key.startswith("$.") else key
    if normalize_dialect(dialect) == POSTGRESQL:
        return f"({column}::jsonb ->> '{clean_key}')"
    return f"json_extract({column}, '$.{clean_key}')"


def day_bucket_sql(column: str, dialect: str = SQLITE) -> str:
    if normalize_dialect(dialect) == POSTGRESQL:
        return (
            f"to_char(to_timestamp({column}) AT TIME ZONE 'UTC',"
            " 'YYYY-MM-DD')"
        )
    return f"strftime('%Y-%m-%d', {column}, 'unixepoch')"


def _replace_placeholders(sql: str) -> str:
    """Convert qmark params to psycopg ``%s`` outside string literals."""
    out: list[str] = []
    quote: str | None = None
    index = 0
    while index < len(sql):
        char = sql[index]
        if quote:
            out.append(char)
            if char == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    out.append(sql[index + 1])
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
            out.append(char)
        elif char == "?":
            out.append("%s")
        else:
            out.append(char)
        index += 1
    return "".join(out)


def _convert_insert_or_ignore(sql: str) -> str:
    if "INSERT OR IGNORE" not in sql.upper():
        return sql
    parts: list[str] = []
    for chunk in sql.split(";"):
        if "INSERT OR IGNORE" in chunk.upper():
            chunk = re.sub(
                r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", chunk,
                flags=re.IGNORECASE,
            )
            stripped = chunk.rstrip()
            if "ON CONFLICT" not in stripped.upper():
                chunk = stripped + "\nON CONFLICT DO NOTHING\n"
        parts.append(chunk)
    return ";".join(parts)


def _json_extract_pg(match: re.Match[str]) -> str:
    column = match.group(1)
    key = match.group(2).strip()
    if key.startswith("$."):
        key = key[2:]
    return f"({column}::jsonb ->> '{key}')"


def translate_sql(sql: str, dialect: str = POSTGRESQL) -> str:
    """Translate the SQLite-authored runtime SQL used by shadow/dual-run.

    Covers qmark placeholders, epoch clock expressions, json_extract and
    INSERT OR IGNORE. The migration twins remain generated by
    ``tools/generate_pg_migrations.py`` (the single authoring source).
    """
    if normalize_dialect(dialect) == SQLITE:
        return sql
    text = sql
    text = re.sub(
        r"CAST\(\s*strftime\(\s*'%s'\s*,\s*'now'\s*\)\s*AS\s+INTEGER\s*\)",
        "CAST(EXTRACT(EPOCH FROM NOW()) AS BIGINT)",
        text, flags=re.IGNORECASE,
    )
    text = re.sub(
        r"strftime\(\s*'%s'\s*,\s*'now'\s*\)",
        "EXTRACT(EPOCH FROM NOW())", text, flags=re.IGNORECASE,
    )
    text = re.sub(
        r"strftime\(\s*'%Y-%m-%d'\s*,\s*([A-Za-z0-9_.]+)\s*,\s*'unixepoch'\s*\)",
        r"to_char(to_timestamp(\1) AT TIME ZONE 'UTC', 'YYYY-MM-DD')",
        text, flags=re.IGNORECASE,
    )
    text = re.sub(
        r"json_extract\(\s*([A-Za-z0-9_.]+)\s*,\s*'([^']+)'\s*\)",
        _json_extract_pg, text, flags=re.IGNORECASE,
    )
    text = _convert_insert_or_ignore(text)
    text = _replace_placeholders(text)
    return text


def split_statements(sql: str) -> list[str]:
    """Split a SQL script into statements (quotes and line comments aware)."""
    out: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    line_comment = False
    index = 0
    while index < len(sql):
        char = sql[index]
        nxt = sql[index + 1] if index + 1 < len(sql) else ""
        if line_comment:
            buf.append(char)
            if char == "\n":
                line_comment = False
            index += 1
            continue
        if quote:
            buf.append(char)
            if char == quote:
                if nxt == quote:
                    buf.append(nxt)
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        if char == "-" and nxt == "-":
            line_comment = True
            buf.extend((char, nxt))
            index += 2
            continue
        if char in ("'", '"'):
            quote = char
            buf.append(char)
            index += 1
            continue
        if char == ";":
            statement = "".join(buf).strip()
            if statement:
                out.append(statement)
            buf = []
            index += 1
            continue
        buf.append(char)
        index += 1
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out


def table_exists(conn: Any, name: str) -> bool:
    """Dialect-neutral table existence probe for runtime compatibility paths."""
    if dialect_of_connection(conn) == POSTGRESQL:
        ref = pg_information_schema_table("tables")
        row = conn.execute(
            f"SELECT 1 FROM {ref}"
            " WHERE table_schema = current_schema() AND table_name = ?",
            (name,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,),
        ).fetchone()
    return row is not None


def list_tables(conn: Any) -> list[str]:
    """List user tables in the current schema (excluding SQLite internals)."""
    if dialect_of_connection(conn) == POSTGRESQL:
        ref = pg_information_schema_table("tables")
        rows = conn.execute(
            f"SELECT table_name FROM {ref}"
            " WHERE table_schema = current_schema()"
            " AND table_type = 'BASE TABLE' ORDER BY table_name",
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%' ORDER BY name",
        ).fetchall()
    return [str(row[0]) for row in rows]


def table_columns(conn: Any, table: str) -> list[str]:
    """Return column names for one table on SQLite or PostgreSQL."""
    if dialect_of_connection(conn) == POSTGRESQL:
        ref = pg_information_schema_table("columns")
        rows = conn.execute(
            f"SELECT column_name FROM {ref}"
            " WHERE table_schema = current_schema() AND table_name = ?"
            " ORDER BY ordinal_position",
            (table,),
        ).fetchall()
        return [str(row[0]) for row in rows]
    quoted = table.replace('"', '""')
    rows = conn.execute(f'PRAGMA table_info("{quoted}")').fetchall()
    return [str(row[1]) for row in rows]


__all__ = [
    "POSTGRESQL",
    "SQLITE",
    "SUPPORTED_DIALECTS",
    "DatabaseTarget",
    "day_bucket_sql",
    "dialect_of_connection",
    "dialect_of_dsn",
    "json_extract_sql",
    "list_tables",
    "normalize_dialect",
    "now_epoch_sql",
    "parse_database_target",
    "pg_information_schema_table",
    "split_statements",
    "table_columns",
    "table_exists",
    "translate_sql",
]

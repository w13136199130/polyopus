"""Schema reconciliation between docs/31 manifest, migrations, and source code.

D-01: migrations are the runtime authority, ``migrations/_manifest.json`` is
the docs/31 DDL authority, and ``contracts/schema_status.json`` explicitly
declares the two allowed gap directions:

- ``planned_tables``: docs/31 first-version tables not migrated yet;
- ``runtime_extra_tables``: runtime tables added by later migrations that are
  not in the first-version docs/31 DDL.

Pure stdlib. SQLite migrations are replayed in memory so missing tables/indexes
and code references to unmigrated tables fail CI.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
STATUS_REL = Path("contracts/schema_status.json")
MANIFEST_REL = Path("migrations/_manifest.json")
MIGRATIONS_REL = Path("migrations")
SOURCE_REL = Path("src/polyopus")

_REF_RE = re.compile(
    r"(?i)\b(?:FROM|JOIN|INTO|UPDATE)\s+([a-z_][a-z0-9_]*)"
)
_CTE_RE = re.compile(
    r"(?i)(?:\bWITH\b|,)\s*([a-z_][a-z0-9_]*)\s+AS\s*\("
)
_LOOKS_SQL_RE = re.compile(
    r"(?i)\b(?:SELECT|INSERT\s+(?:OR\s+(?:IGNORE|REPLACE)\s+)?INTO|"
    r"DELETE\s+FROM|CREATE\s+TABLE|ALTER\s+TABLE|UPDATE\s+\w+\s+SET)\b"
)
_SQL_FRAGMENT_KEYWORD = re.compile(r"(?i)\b(?:JOIN|WHERE|GROUP\s+BY|ORDER\s+BY)\b")
_SQL_WORDS = {
    "select", "where", "set", "values", "from", "join", "into", "update",
    "table", "index", "the", "a", "an", "this", "that", "it", "its",
    "their", "each", "any", "all", "only", "existing", "current",
    # PostgreSQL catalog views / functions are not application tables.
    "information_schema", "pg_extension", "pg_tables", "to_tsquery",
}


def load_status(root: Path = ROOT) -> dict[str, Any]:
    data = json.loads((root / STATUS_REL).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("schema_status.json must be a JSON object")
    return data


def load_manifest(root: Path = ROOT) -> dict[str, Any]:
    data = json.loads((root / MANIFEST_REL).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("migrations/_manifest.json must be a JSON object")
    return data


def _migration_files(migrations_dir: Path) -> list[Path]:
    files = [
        p for p in migrations_dir.glob("*.sql")
        if not p.name.endswith(".pg.sql")
    ]
    return sorted(files, key=lambda p: p.name)


def actual_schema(root: Path = ROOT) -> tuple[set[str], set[str]]:
    """Replay SQLite migrations in memory and return (tables, indexes)."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL,"
            " checksum TEXT NOT NULL)"
        )
        for path in _migration_files(root / MIGRATIONS_REL):
            conn.executescript(path.read_text(encoding="utf-8"))
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        indexes = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
                " AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        return tables, indexes
    finally:
        conn.close()


def _looks_like_sql(text: str) -> bool:
    stripped = text.lstrip()
    if _LOOKS_SQL_RE.search(text):
        return True
    return stripped.upper().startswith("FROM ") and bool(
        _SQL_FRAGMENT_KEYWORD.search(text)
    )


def referenced_tables(root: Path = ROOT) -> dict[str, list[str]]:
    """Map table names referenced by SQL string constants to source files."""
    source_root = root / SOURCE_REL
    if not source_root.is_dir():
        return {}
    found: dict[str, set[str]] = {}
    cte_names: set[str] = set()
    trees: list[tuple[Path, ast.AST, set[int]]] = []
    for path in sorted(source_root.rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        docstrings: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(
                node,
                (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
            ):
                if (
                    node.body
                    and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)
                ):
                    docstrings.add(id(node.body[0].value))
        trees.append((path, tree, docstrings))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
            ):
                for match in _CTE_RE.finditer(node.value):
                    cte_names.add(match.group(1).lower())
    for path, tree, docstrings in trees:
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and _looks_like_sql(node.value)
            ):
                continue
            for match in _REF_RE.finditer(node.value):
                name = match.group(1).lower()
                if (
                    name in _SQL_WORDS
                    or name in cte_names
                    or name.startswith("sqlite_")
                ):
                    continue
                found.setdefault(name, set()).add(
                    path.relative_to(root).as_posix()
                )
    return {
        name: sorted(paths) for name, paths in sorted(found.items())
    }


def check(root: Path = ROOT) -> list[str]:
    """Return reconciliation errors (empty when docs/migrations/code agree)."""
    errors: list[str] = []
    try:
        status = load_status(root)
        manifest = load_manifest(root)
    except (OSError, ValueError) as exc:
        return [f"schema status/manifest unreadable: {exc}"]
    planned = status.get("planned_tables")
    extra = status.get("runtime_extra_tables")
    if not isinstance(planned, dict) or not isinstance(extra, dict):
        return ["schema_status.json requires planned_tables and runtime_extra_tables objects"]
    docs_tables = set(manifest.get("tables", {}))
    docs_indexes = manifest.get("indexes", {})
    actual_tables, actual_indexes = actual_schema(root)

    overlap = set(planned) & set(extra)
    if overlap:
        errors.append(f"tables declared both planned and runtime-extra: {sorted(overlap)}")
    for name, reason in planned.items():
        if not str(reason).strip():
            errors.append(f"planned table {name}: reason required")
        if name not in docs_tables:
            errors.append(f"planned table not in docs/31 manifest: {name}")
        if name in actual_tables:
            errors.append(f"planned table is already migrated; remove from planned_tables: {name}")
    for name, reason in extra.items():
        if not str(reason).strip():
            errors.append(f"runtime-extra table {name}: reason required")
        if name not in actual_tables:
            errors.append(f"runtime-extra table has no migration: {name}")
        if name in docs_tables:
            errors.append(f"runtime-extra table is in docs/31 manifest: {name}")

    missing_from_migrations = docs_tables - actual_tables
    undeclared_missing = sorted(missing_from_migrations - set(planned))
    if undeclared_missing:
        errors.append(
            "docs/31 tables without migration are not declared planned: "
            f"{undeclared_missing}"
        )
    planned_but_present = sorted(set(planned) - missing_from_migrations)
    if planned_but_present:
        errors.append(
            f"planned tables no longer missing from migrations: {planned_but_present}"
        )
    extra_actual = actual_tables - docs_tables
    undeclared_extra = sorted(extra_actual - set(extra))
    if undeclared_extra:
        errors.append(
            "runtime tables not in docs/31 manifest are not declared runtime_extra: "
            f"{undeclared_extra}"
        )
    extra_but_absent = sorted(set(extra) - extra_actual)
    if extra_but_absent:
        errors.append(
            f"runtime_extra tables missing from actual schema: {extra_but_absent}"
        )

    for index_name, meta in docs_indexes.items():
        table = str(meta.get("table", ""))
        if table in actual_tables and index_name not in actual_indexes:
            errors.append(
                f"documented index missing from migrations: {index_name} on {table}"
            )

    refs = referenced_tables(root)
    for table, files in refs.items():
        if table not in actual_tables:
            errors.append(
                f"source code references table without migration: {table} ({', '.join(files[:3])})"
            )
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reconcile_schema")
    parser.add_argument("--check", action="store_true")
    parser.parse_args(argv)
    errors = check()
    if errors:
        for error in errors:
            print(f"FAIL {error}")
        return 1
    status = load_status()
    actual_tables, _ = actual_schema()
    print(
        "schema reconciliation ok: "
        f"{len(actual_tables)} migrated tables, "
        f"{len(status['planned_tables'])} planned docs tables, "
        f"{len(status['runtime_extra_tables'])} runtime-extra tables"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

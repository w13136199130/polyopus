"""PostgreSQL dual-run, shadow-read and rollback drill helpers (LV2-02).

The tooling treats SQLite as the source of truth and a PostgreSQL (or second
SQLite) database as the shadow target:
- ``compare_databases`` compares row sets per table (PK-aware when available);
- ``shadow_read`` runs the same SELECTs against both and reports drift;
- ``sync_to_target`` copies/updates source rows into the target (dry-run
  supported) using the dialect abstraction;
- ``verify_sqlite_rollback`` proves the SQLite database is intact and at the
  code migration version so switching back is safe.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import struct
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from polyopus.platform.db.connection import open_connection
from polyopus.platform.db.dialect import (
    POSTGRESQL,
    dialect_of_connection,
    dialect_of_dsn,
    pg_information_schema_table,
)
from polyopus.platform.db.tx import transaction

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
EXCLUDED_TABLES = frozenset({"schema_migrations", "sqlite_sequence"})


def _ident(name: str) -> str:
    if not _IDENT.match(name):
        raise ValueError(f"invalid SQL identifier: {name!r}")
    return name


def _quote_ident(name: str) -> str:
    return f'"{_ident(name)}"'


def _row_dict(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return dict(row)
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    raise TypeError(f"unsupported row type: {type(row)!r}")


def list_tables(conn: Any) -> list[str]:
    if dialect_of_connection(conn) == POSTGRESQL:
        tables_ref = pg_information_schema_table("tables")
        rows = conn.execute(
            f"SELECT table_name FROM {tables_ref}"
            " WHERE table_schema = current_schema()"
            " AND table_type = 'BASE TABLE' ORDER BY table_name"
        ).fetchall()
        return [
            str(_row_dict(row).get("table_name") or row[0])
            for row in rows
            if str(_row_dict(row).get("table_name") or row[0])
            not in EXCLUDED_TABLES
        ]
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='table'"
        " AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    entries = [
        (str(_row_dict(row)["name"]), str(_row_dict(row).get("sql") or ""))
        for row in rows
    ]
    virtual = {
        name for name, sql in entries
        if sql.lstrip().upper().startswith("CREATE VIRTUAL TABLE")
    }
    return [
        name for name, _sql in entries
        if name not in EXCLUDED_TABLES
        and name not in virtual
        and not any(name.startswith(f"{table}_") for table in virtual)
    ]


def _primary_key(conn: Any, table: str) -> list[str]:
    _ident(table)
    if dialect_of_connection(conn) == POSTGRESQL:
        constraints = pg_information_schema_table("table_constraints")
        key_usage = pg_information_schema_table("key_column_usage")
        rows = conn.execute(
            "SELECT kcu.column_name AS column_name"
            f" FROM {constraints} tc"
            f" JOIN {key_usage} kcu"
            "   ON kcu.constraint_name = tc.constraint_name"
            "  AND kcu.table_schema = tc.table_schema"
            " WHERE tc.constraint_type = 'PRIMARY KEY'"
            "   AND tc.table_schema = current_schema()"
            "   AND tc.table_name = ?"
            " ORDER BY kcu.ordinal_position",
            (table,),
        ).fetchall()
        return [str(_row_dict(row)["column_name"]) for row in rows]
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    info = [_row_dict(row) for row in rows]
    pk = [row for row in info if int(row.get("pk") or 0) > 0]
    pk.sort(key=lambda row: int(row.get("pk") or 0))
    return [str(row.get("name")) for row in pk]


def _rows(conn: Any, table: str) -> list[dict[str, Any]]:
    _ident(table)
    rows = conn.execute(f"SELECT * FROM {table}").fetchall()
    return [_row_dict(row) for row in rows]


def _normalise_value(value: Any) -> Any:
    if isinstance(value, float):
        if not math.isfinite(value):
            return value
        try:
            # PostgreSQL REAL columns are float32 while SQLite stores float64;
            # compare at float32 precision so cross-dialect copies are stable.
            return struct.unpack("f", struct.pack("f", value))[0]
        except (OverflowError, struct.error):
            return value
    if isinstance(value, dict):
        return {key: _normalise_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalise_value(item) for item in value]
    return value


def _canonical(row: dict[str, Any]) -> str:
    return json.dumps(
        _normalise_value(row),
        ensure_ascii=False, sort_keys=True, default=str,
    )


def _pk_key(row: dict[str, Any], pk: list[str]) -> str:
    return _canonical({col: row.get(col) for col in pk})


def _digest(rows: list[dict[str, Any]]) -> str:
    joined = "\n".join(sorted(_canonical(row) for row in rows))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


@dataclass
class TableComparison:
    table: str
    source_rows: int
    target_rows: int
    missing: int = 0
    extra: int = 0
    changed: int = 0
    source_sha256: str = ""
    target_sha256: str = ""
    ok: bool = True
    sample: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "table": self.table,
            "ok": self.ok,
            "sourceRows": self.source_rows,
            "targetRows": self.target_rows,
            "missing": self.missing,
            "extra": self.extra,
            "changed": self.changed,
            "sourceSha256": self.source_sha256,
            "targetSha256": self.target_sha256,
            "sample": self.sample,
        }


def compare_databases(
    source: Any,
    target: Any,
    *,
    tables: list[str] | None = None,
    target_tables: list[str] | None = None,
) -> dict[str, Any]:
    """Compare row sets between source and shadow target."""
    selected = tables or list_tables(source)
    target_known = set(list_tables(target)) if target_tables is None else set(target_tables)
    results: list[TableComparison] = []
    for table in selected:
        _ident(table)
        source_rows = _rows(source, table)
        if table not in target_known:
            results.append(TableComparison(
                table=table, source_rows=len(source_rows), target_rows=0,
                missing=len(source_rows), ok=False,
                source_sha256=_digest(source_rows),
                sample=source_rows[:3],
            ))
            continue
        target_rows = _rows(target, table)
        pk = _primary_key(source, table)
        diff = TableComparison(
            table=table,
            source_rows=len(source_rows),
            target_rows=len(target_rows),
            source_sha256=_digest(source_rows),
            target_sha256=_digest(target_rows),
        )
        if pk:
            src_map = {_pk_key(row, pk): row for row in source_rows}
            tgt_map = {_pk_key(row, pk): row for row in target_rows}
            for key, row in src_map.items():
                if key not in tgt_map:
                    diff.missing += 1
                    if len(diff.sample) < 3:
                        diff.sample.append({"reason": "missing", "row": row})
                elif _canonical(row) != _canonical(tgt_map[key]):
                    diff.changed += 1
                    if len(diff.sample) < 3:
                        diff.sample.append({
                            "reason": "changed", "source": row,
                            "target": tgt_map[key],
                        })
            for key, row in tgt_map.items():
                if key not in src_map:
                    diff.extra += 1
                    if len(diff.sample) < 3:
                        diff.sample.append({"reason": "extra", "row": row})
        else:
            src_counts: dict[str, int] = {}
            for row in source_rows:
                src_counts[_canonical(row)] = src_counts.get(_canonical(row), 0) + 1
            for row in target_rows:
                key = _canonical(row)
                if src_counts.get(key, 0) > 0:
                    src_counts[key] -= 1
                else:
                    diff.extra += 1
            diff.missing = sum(src_counts.values())
        diff.ok = (
            diff.missing == 0 and diff.extra == 0 and diff.changed == 0
            and diff.source_rows == diff.target_rows
        )
        results.append(diff)
    return {
        "ok": all(item.ok for item in results),
        "sourceDialect": dialect_of_connection(source),
        "targetDialect": dialect_of_connection(target),
        "generatedAt": int(time.time()),
        "tables": [item.as_dict() for item in results],
    }


def shadow_read(
    source: Any,
    target: Any,
    queries: list[str],
) -> dict[str, Any]:
    """Execute the same read queries on both databases and compare rows."""
    checks: list[dict[str, Any]] = []
    for query in queries:
        entry: dict[str, Any] = {"query": query, "ok": False}
        try:
            source_rows = [
                _row_dict(row) for row in source.execute(query).fetchall()
            ]
            target_rows = [
                _row_dict(row) for row in target.execute(query).fetchall()
            ]
            source_canon = sorted(_canonical(row) for row in source_rows)
            target_canon = sorted(_canonical(row) for row in target_rows)
            entry.update({
                "ok": source_canon == target_canon,
                "sourceRows": len(source_rows),
                "targetRows": len(target_rows),
                "sourceSha256": hashlib.sha256(
                    "\n".join(source_canon).encode("utf-8"),
                ).hexdigest(),
                "targetSha256": hashlib.sha256(
                    "\n".join(target_canon).encode("utf-8"),
                ).hexdigest(),
            })
            if source_canon != target_canon:
                entry["sample"] = {
                    "source": source_rows[:3],
                    "target": target_rows[:3],
                }
        except Exception as exc:  # noqa: BLE001 - report per query
            entry["error"] = str(exc)[:300]
        checks.append(entry)
    return {
        "ok": all(item["ok"] for item in checks),
        "generatedAt": int(time.time()),
        "queries": checks,
    }


def _fk_dependencies(conn: Any, table: str) -> list[str]:
    if dialect_of_connection(conn) == POSTGRESQL:
        constraints = pg_information_schema_table("table_constraints")
        column_usage = pg_information_schema_table("constraint_column_usage")
        try:
            rows = conn.execute(
                "SELECT DISTINCT ccu.table_name AS table_name"
                f" FROM {constraints} tc"
                f" JOIN {column_usage} ccu"
                "   ON ccu.constraint_name = tc.constraint_name"
                "  AND ccu.constraint_schema = tc.constraint_schema"
                " WHERE tc.constraint_type = 'FOREIGN KEY'"
                "   AND tc.table_schema = current_schema()"
                "   AND tc.table_name = ?",
                (table,),
            ).fetchall()
        except Exception:  # noqa: BLE001
            return []
        deps: list[str] = []
        for row in rows:
            item = _row_dict(row)
            ref = str(item.get("table_name") or "")
            if ref and ref not in deps and ref != table:
                deps.append(ref)
        return deps
    try:
        rows = conn.execute(f"PRAGMA foreign_key_list({_ident(table)})").fetchall()
    except Exception:  # noqa: BLE001
        return []
    deps: list[str] = []
    for row in rows:
        item = _row_dict(row)
        ref = str(item.get("table") or "")
        if ref and ref not in deps and ref != table:
            deps.append(ref)
    return deps


def _ordered_tables(conn: Any, tables: list[str]) -> list[str]:
    remaining = list(tables)
    ordered: list[str] = []
    guard = 0
    while remaining and guard < len(tables) + 1:
        guard += 1
        progressed = False
        for table in list(remaining):
            deps = [
                dep for dep in _fk_dependencies(conn, table)
                if dep in remaining
            ]
            if not deps:
                ordered.append(table)
                remaining.remove(table)
                progressed = True
        if not progressed:
            ordered.extend(remaining)
            break
    return ordered


def sync_pg_sequences(
    conn: Any, *, tables: Iterable[str] | None = None,
) -> int:
    """Advance PostgreSQL identity/serial sequences past copied explicit ids."""
    if dialect_of_connection(conn) != POSTGRESQL:
        return 0
    columns = pg_information_schema_table("columns")
    rows = conn.execute(
        "SELECT c.table_name AS table_name, c.column_name AS column_name,"
        " pg_get_serial_sequence("
        "   format('%I.%I', c.table_schema, c.table_name), c.column_name"
        " ) AS sequence_name"
        f" FROM {columns} c"
        " WHERE c.table_schema = current_schema()"
        "   AND (c.is_identity = 'YES'"
        "        OR c.column_default LIKE 'nextval(%')"
    ).fetchall()
    wanted = {str(table) for table in tables} if tables is not None else None
    advanced = 0
    for row in rows:
        item = _row_dict(row)
        table = str(item.get("table_name") or "")
        column = str(item.get("column_name") or "")
        sequence = str(item.get("sequence_name") or "")
        if not table or not column or not sequence:
            continue
        if wanted is not None and table not in wanted:
            continue
        result = conn.execute(
            f"SELECT MAX({_quote_ident(column)}) AS max_value"
            f" FROM {_quote_ident(table)}",
        ).fetchone()
        value = _row_dict(result).get("max_value") if result is not None else None
        if value is None:
            conn.execute(
                "SELECT setval(CAST(? AS regclass), 1, false)",
                (sequence,),
            )
        else:
            conn.execute(
                "SELECT setval(CAST(? AS regclass), ?, true)",
                (sequence, int(value)),
            )
        advanced += 1
    return advanced


def sync_to_target(
    source: Any,
    target: Any,
    *,
    tables: list[str] | None = None,
    dry_run: bool = False,
    replace: bool = False,
    progress: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Copy/refresh source rows into the shadow target (idempotent upsert).

    ``replace`` clears the selected target tables first, which is used for the
    initial baseline copy so target seed rows with different auto-increment
    ids cannot conflict with source unique constraints.
    """
    selected = _ordered_tables(source, tables or list_tables(source))
    target_known = set(list_tables(target))
    is_pg_target = dialect_of_connection(target) == POSTGRESQL
    stats: dict[str, Any] = {}
    total = 0
    with transaction(target):
        if replace and not dry_run:
            present = [table for table in selected if table in target_known]
            for table in reversed(_ordered_tables(target, present)):
                target.execute(f"DELETE FROM {_quote_ident(table)}")
        for table in selected:
            _ident(table)
            if table not in target_known:
                stats[table] = {"error": "table_missing"}
                continue
            source_rows = _rows(source, table)
            pk = _primary_key(source, table)
            existing_target = [] if (replace and not dry_run) else _rows(target, table)
            target_keys = {_pk_key(row, pk): row for row in existing_target} if pk else {}
            inserted = updated = skipped = 0
            for row in source_rows:
                if pk:
                    key = _pk_key(row, pk)
                    if key in target_keys:
                        if _canonical(target_keys[key]) == _canonical(row):
                            skipped += 1
                            continue
                        updated += 1
                        if not dry_run:
                            where = " AND ".join(
                                f"{_quote_ident(col)} = ?" for col in pk
                            )
                            target.execute(
                                f"DELETE FROM {_quote_ident(table)} WHERE {where}",
                                tuple(row.get(col) for col in pk),
                            )
                    else:
                        inserted += 1
                else:
                    inserted += 1
                if dry_run:
                    continue
                columns = [_quote_ident(name) for name in row.keys()]
                placeholders = ", ".join("?" for _ in columns)
                values = tuple(row[name] for name in row.keys())
                insert_sql = (
                    f"INSERT INTO {_quote_ident(table)} ({', '.join(columns)})"
                    f" VALUES ({placeholders})"
                )
                if not pk and is_pg_target:
                    insert_sql += " ON CONFLICT DO NOTHING"
                try:
                    result = target.execute(insert_sql, values)
                except sqlite3.IntegrityError:
                    if is_pg_target or pk:
                        raise
                    # Duplicate rows in PK-less SQLite tables are already present.
                    skipped += 1
                else:
                    if (
                        not pk and is_pg_target
                        and getattr(result, "rowcount", 1) == 0
                    ):
                        inserted -= 1
                        skipped += 1
            stats[table] = {
                "sourceRows": len(source_rows),
                "inserted": inserted,
                "updated": updated,
                "skipped": skipped,
            }
            total += len(source_rows)
            if progress is not None:
                progress(table, dict(stats[table]))
        if is_pg_target and not dry_run:
            sync_pg_sequences(target, tables=selected)
    return {
        "dryRun": dry_run,
        "tables": stats,
        "totalRows": total,
        "generatedAt": int(time.time()),
    }


def verify_sqlite_rollback(
    sqlite_path: Path | str, *, migrations_dir: Path | str,
) -> dict[str, Any]:
    """Validate the SQLite database before/after rolling back from PG."""
    from polyopus.platform.db import migrator as m

    path = Path(sqlite_path)
    expected = m.discover(Path(migrations_dir))
    result: dict[str, Any] = {
        "path": str(path),
        "exists": path.is_file(),
        "integrityCheck": "",
        "appliedVersion": 0,
        "expectedVersion": max((item.version for item in expected), default=0),
        "pending": [],
        "ready": False,
    }
    if not path.is_file():
        result["error"] = "sqlite database not found"
        return result
    conn = m.connect(path)
    try:
        check = conn.execute("PRAGMA integrity_check").fetchone()
        result["integrityCheck"] = str(check[0]) if check is not None else ""
        done = m.applied(conn)
        result["appliedVersion"] = max(done) if done else 0
        result["pending"] = [
            item.path.name for item in m.pending(conn, expected)
        ]
        result["ready"] = (
            result["integrityCheck"] == "ok"
            and not result["pending"]
            and result["appliedVersion"] == result["expectedVersion"]
        )
    finally:
        conn.close()
    return result


def rollback_config_to_sqlite(
    config_path: Path | str,
    *,
    sqlite_path: Path | str,
    secret_key: str = "",
) -> dict[str, Any]:
    """Point config.json back at SQLite (explicit rollback action)."""
    from polyopus.config import (
        read_config_file,
        seal_config_database_url,
        write_config_file,
    )

    path = Path(config_path)
    raw = read_config_file(path) or {}
    raw_db = raw.get("database")
    database: dict[str, Any] = dict(raw_db) if isinstance(raw_db, dict) else {}
    database["driver"] = "sqlite"
    database["sqlite_path"] = str(sqlite_path)
    raw["database"] = database
    if secret_key:
        raw = seal_config_database_url(raw, secret_key)
    write_config_file(path, raw)
    return raw


def switch_config_to_target(
    config_path: Path | str,
    *,
    target: str,
    source_sqlite_path: Path | str = "",
    secret_key: str = "",
) -> dict[str, Any]:
    """Atomically point config.json at a PostgreSQL DSN or SQLite path."""
    from polyopus.config import (
        read_config_file,
        seal_config_database_url,
        write_config_file,
    )

    path = Path(config_path)
    raw = read_config_file(path) or {}
    raw_db = raw.get("database")
    database: dict[str, Any] = dict(raw_db) if isinstance(raw_db, dict) else {}
    if dialect_of_dsn(str(target)) == POSTGRESQL:
        database["driver"] = "postgresql"
        database["url"] = str(target)
        database.pop("url_enc", None)
        if source_sqlite_path:
            database["sqlite_path"] = str(source_sqlite_path)
    else:
        database["driver"] = "sqlite"
        database["sqlite_path"] = str(target)
    raw["database"] = database
    if secret_key:
        raw = seal_config_database_url(raw, secret_key)
    write_config_file(path, raw)
    return raw


__all__ = [
    "EXCLUDED_TABLES",
    "TableComparison",
    "compare_databases",
    "list_tables",
    "open_connection",
    "rollback_config_to_sqlite",
    "shadow_read",
    "switch_config_to_target",
    "sync_pg_sequences",
    "sync_to_target",
    "verify_sqlite_rollback",
]

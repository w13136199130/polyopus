"""Database connection abstraction (LV2-02): SQLite default + PG adapter.

SQLite remains the single-node default. PostgreSQL connections are used by
the migration verifier, dual-run/shadow tooling and PG integration tests; the
adapter exposes the subset of the sqlite3 connection API the runtime needs
(``execute``/``commit``/``rollback``/``in_transaction``) and translates the
SQLite-authored runtime SQL through ``platform.db.dialect.translate_sql``.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from polyopus.platform.db.dialect import (
    POSTGRESQL,
    SQLITE,
    DatabaseTarget,
    dialect_of_connection,
    dialect_of_dsn,
    normalize_dialect,
    translate_sql,
)

DRIVER_HINT = "install psycopg: uv add 'psycopg[binary]'"


class DatabaseConnectionError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def driver_available() -> bool:
    return bool(
        importlib.util.find_spec("psycopg")
        or importlib.util.find_spec("psycopg2")
    )


def driver_name() -> str:
    if importlib.util.find_spec("psycopg"):
        return "psycopg"
    if importlib.util.find_spec("psycopg2"):
        return "psycopg2"
    return ""


class PgRow(dict[str, Any]):
    """Dict row supporting both ``row['col']`` and ``row[0]`` access."""

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class PgResult:
    """Small DB-API cursor facade compatible with sqlite3.Cursor users."""

    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor

    @property
    def rowcount(self) -> int:
        value = getattr(self._cursor, "rowcount", -1)
        return int(value if value is not None else -1)

    @property
    def lastrowid(self) -> Any:
        return getattr(self._cursor, "lastrowid", None)

    def _wrap(self, row: Any) -> PgRow | None:
        if row is None:
            return None
        if isinstance(row, PgRow):
            return row
        if isinstance(row, dict):
            return PgRow(row)
        if isinstance(row, (tuple, list)):
            names = [
                str(item[0]) for item in (self._cursor.description or ())
            ]
            return PgRow(zip(names, row, strict=False))
        return PgRow({"value": row})

    def fetchone(self) -> PgRow | None:
        return self._wrap(self._cursor.fetchone())

    def fetchall(self) -> list[PgRow]:
        return [
            row for row in (
                self._wrap(item) for item in self._cursor.fetchall()
            )
            if row is not None
        ]

    def __iter__(self) -> Iterator[PgRow]:
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row


class PostgresConnection:
    """Sync psycopg3/psycopg2 adapter with SQLite-SQL translation."""

    dialect = POSTGRESQL

    def __init__(self, dsn: str, *, readonly: bool = False) -> None:
        raw = _connect_pg(dsn, readonly=readonly)
        self._raw = raw
        self._driver = driver_name()
        self._in_tx = False
        self.dsn = dsn

    @property
    def in_transaction(self) -> bool:
        return self._in_tx

    def _translate(self, sql: str) -> str:
        return translate_sql(sql, POSTGRESQL)

    def execute(self, sql: str, params: Iterable[Any] | None = None) -> PgResult:
        head = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
        if head == "PRAGMA":
            raise sqlite3.OperationalError("PRAGMA is not supported on PostgreSQL")
        if head == "BEGIN":
            if not self._in_tx:
                self._raw.cursor().execute("BEGIN")
                self._in_tx = True
            return PgResult(self._raw.cursor())
        if head == "COMMIT":
            self.commit()
            return PgResult(self._raw.cursor())
        if head == "ROLLBACK" and "TO SAVEPOINT" not in sql.upper():
            self.rollback()
            return PgResult(self._raw.cursor())
        translated = self._translate(sql)
        cursor = self._raw.cursor()
        try:
            if params is None:
                cursor.execute(translated)
            else:
                cursor.execute(translated, tuple(params))
        except Exception as exc:  # noqa: BLE001 - map common SQLite expectations
            mapped = _map_pg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        return PgResult(cursor)

    def executemany(
        self, sql: str, seq_of_params: Iterable[Iterable[Any]],
    ) -> PgResult:
        cursor = self._raw.cursor()
        try:
            cursor.executemany(
                self._translate(sql), [tuple(p) for p in seq_of_params],
            )
        except Exception as exc:  # noqa: BLE001 - map common SQLite expectations
            mapped = _map_pg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        return PgResult(cursor)

    def commit(self) -> None:
        if self._in_tx:
            self._raw.cursor().execute("COMMIT")
            self._in_tx = False

    def rollback(self) -> None:
        if self._in_tx:
            self._raw.cursor().execute("ROLLBACK")
            self._in_tx = False

    def close(self) -> None:
        try:
            if self._in_tx:
                self.rollback()
        finally:
            self._raw.close()

    def __enter__(self) -> PostgresConnection:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _map_pg_error(exc: BaseException) -> BaseException | None:
    sqlstate = getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
    if sqlstate == "23505":  # unique_violation
        return sqlite3.IntegrityError(str(exc))
    if sqlstate == "23503":  # foreign_key_violation
        return sqlite3.IntegrityError(str(exc))
    return None


def _connect_pg(dsn: str, *, readonly: bool) -> Any:
    if importlib.util.find_spec("psycopg"):
        psycopg = importlib.import_module("psycopg")
        dict_row = importlib.import_module("psycopg.rows").dict_row

        conn = psycopg.connect(dsn, autocommit=True, row_factory=dict_row)
        if readonly:
            conn.cursor().execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        return conn
    if importlib.util.find_spec("psycopg2"):
        psycopg2 = importlib.import_module("psycopg2")

        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        if readonly:
            conn.cursor().execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        return _Psycopg2Adapter(conn)
    raise DatabaseConnectionError(
        "PG_DRIVER_MISSING",
        f"PostgreSQL driver not installed; {DRIVER_HINT}",
    )


class _Psycopg2CursorAdapter:
    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor
        self.description = cursor.description

    @property
    def rowcount(self) -> int:
        return int(self._cursor.rowcount)

    def execute(self, sql: str, params: Any = None) -> None:
        if params is None:
            self._cursor.execute(sql)
        else:
            self._cursor.execute(sql, params)

    def fetchone(self) -> Any:
        row = self._cursor.fetchone()
        if row is None:
            return None
        if hasattr(self._cursor, "description"):
            names = [str(item[0]) for item in (self._cursor.description or ())]
            if names:
                return dict(zip(names, row, strict=False))
        return row

    def fetchall(self) -> list[Any]:
        rows = self._cursor.fetchall()
        names = [str(item[0]) for item in (self._cursor.description or ())]
        if names:
            return [dict(zip(names, row, strict=False)) for row in rows]
        return list(rows)

    def close(self) -> None:
        self._cursor.close()


class _Psycopg2Adapter:
    """Minimal psycopg2 connection with psycopg3-like cursor shape."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def cursor(self) -> _Psycopg2CursorAdapter:
        return _Psycopg2CursorAdapter(self._conn.cursor())

    def close(self) -> None:
        self._conn.close()


def _sqlite_open(target: DatabaseTarget, *, readonly: bool) -> sqlite3.Connection:
    from polyopus.platform.db import migrator as m

    path = target.sqlite_path or Path("data/polyopus.db")
    if str(path) == ":memory:":
        conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn
    if readonly:
        return m.connect_readonly(path)
    return m.connect(path)


def open_connection(
    target: DatabaseTarget | str | Path | dict[str, Any] | None = None,
    *,
    readonly: bool = False,
) -> Any:
    """Open SQLite or PostgreSQL connection from a target descriptor."""
    if isinstance(target, DatabaseTarget):
        descriptor = target
    elif isinstance(target, dict):
        url = str(target.get("url") or target.get("database_url") or "")
        driver = str(target.get("driver") or target.get("dialect") or "")
        if driver:
            normalize_dialect(driver)
        if url:
            descriptor = DatabaseTarget(POSTGRESQL, url=url)
        else:
            descriptor = DatabaseTarget(
                SQLITE,
                sqlite_path=Path(
                    str(target.get("sqlite_path") or target.get("path") or "data/polyopus.db")
                ),
            )
    elif target is None:
        descriptor = DatabaseTarget(SQLITE, sqlite_path=Path("data/polyopus.db"))
    else:
        text = str(target)
        if dialect_of_dsn(text) == POSTGRESQL:
            descriptor = DatabaseTarget(POSTGRESQL, url=text)
        else:
            descriptor = DatabaseTarget(SQLITE, sqlite_path=Path(text))
    if descriptor.dialect == POSTGRESQL:
        if not descriptor.url:
            raise DatabaseConnectionError(
                "PG_URL_MISSING", "PostgreSQL target requires a database URL",
            )
        return PostgresConnection(descriptor.url, readonly=readonly)
    return _sqlite_open(descriptor, readonly=readonly)


def connect_settings(settings: Any, *, readonly: bool = False) -> Any:
    """Open a connection for a Settings-like object."""
    resolved = getattr(settings, "resolved_database_target", None)
    if callable(resolved):
        target = resolved()
    else:
        target = DatabaseTarget(
            SQLITE, sqlite_path=Path(settings.resolved_db_path()),
        )
    return open_connection(target, readonly=readonly)


def use_sqlite(conn: Any) -> bool:
    return dialect_of_connection(conn) == SQLITE


def connect_runtime(target: Any = None, *, readonly: bool = False) -> Any:
    """Open a runtime connection from a Path, DSN, target or dict.

    SQLite remains the default; PostgreSQL targets flow through
    ``open_connection`` so API/worker code can switch drivers without
    branching on SQLite paths at every call site.
    """
    if isinstance(target, str) and dialect_of_dsn(target) != POSTGRESQL:
        target = Path(target)
    return open_connection(target, readonly=readonly)


def runtime_target_of(conn: Any) -> Any:
    """Best-effort reconnect target (SQLite path or PostgreSQL DSN)."""
    if dialect_of_connection(conn) == POSTGRESQL:
        dsn = str(getattr(conn, "dsn", "") or "")
        if dsn:
            return dsn
        raw = getattr(conn, "_raw", None)
        info = getattr(raw, "info", None) if raw is not None else None
        return str(getattr(info, "dsn", "") or "") or None
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except Exception:  # noqa: BLE001 - non-SQLite or closed handle
        return None
    for row in rows:
        try:
            name = row[1]
            file_name = row[2]
        except Exception:  # noqa: BLE001 - dict-like fallback
            if hasattr(row, "keys"):
                name = row["name"]
                file_name = row["file"]
            else:
                continue
        if str(name) == "main" and file_name:
            return Path(str(file_name)).resolve()
    return None


def sqlite_path_of_target(target: Any) -> Path | None:
    """Return the SQLite file path for SQLite-specific helpers, else None."""
    if isinstance(target, DatabaseTarget):
        return None if target.is_postgres else target.sqlite_path
    if isinstance(target, dict):
        url = str(target.get("url") or target.get("database_url") or "").strip()
        if url:
            return None
        return Path(str(
            target.get("sqlite_path") or target.get("path")
            or "data/polyopus.db"
        ))
    if target is None:
        return Path("data/polyopus.db")
    if isinstance(target, (str, Path)):
        if str(target).lower().startswith(("postgresql://", "postgres://")):
            return None
        return Path(target)
    return None


__all__ = [
    "DRIVER_HINT",
    "DatabaseConnectionError",
    "PgResult",
    "PgRow",
    "PostgresConnection",
    "connect_runtime",
    "connect_settings",
    "driver_available",
    "driver_name",
    "open_connection",
    "runtime_target_of",
    "sqlite_path_of_target",
    "use_sqlite",
]

"""Minimal forward-only migrator (SQLite, M0).

Design notes:
- `docs/31` is the DDL source; `migrations/*.sql` are generated/curated from it.
- `schema_migrations(version, applied_at, checksum)` follows `31 §2.7`.
- Each migration runs in its own transaction; checksums are verified on re-run.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polyopus.platform.db.dialect import (
    POSTGRESQL,
    dialect_of_connection,
    pg_information_schema_table,
    split_statements,
)

VERSION_RE = re.compile(r"^(\d+)_([a-z0-9_]+)\.sql$")
VERSION_PG_RE = re.compile(r"^(\d+)_([a-z0-9_]+)\.pg\.sql$")

BOOTSTRAP_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version       INTEGER PRIMARY KEY,
  applied_at    INTEGER NOT NULL,
  checksum      TEXT NOT NULL
)
"""


class MigratorError(RuntimeError):
    """Migration failure with a stable error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path
    sql: str
    checksum: str


def _normalize(sql: str) -> str:
    return sql.replace("\r\n", "\n")


def _checksum(sql: str) -> str:
    return hashlib.sha256(_normalize(sql).encode("utf-8")).hexdigest()


def discover(migrations_dir: Path, *, dialect: str = "sqlite") -> list[Migration]:
    if not migrations_dir.is_dir():
        raise MigratorError("MIGRATIONS_DIR_MISSING", f"{migrations_dir} not found")
    pattern = VERSION_PG_RE if dialect == "postgresql" else VERSION_RE
    found: list[Migration] = []
    for path in migrations_dir.glob("*.sql"):
        if dialect == "postgresql":
            if not path.name.endswith(".pg.sql"):
                continue
        elif path.name.endswith(".pg.sql"):
            continue
        m = pattern.match(path.name)
        if not m:
            raise MigratorError("MIGRATION_NAME_INVALID", f"invalid name: {path.name}")
        sql = path.read_text(encoding="utf-8")
        found.append(
            Migration(version=int(m.group(1)), name=m.group(2), path=path,
                      sql=sql, checksum=_checksum(sql))
        )
    found.sort(key=lambda x: x.version)
    versions = [m.version for m in found]
    if len(set(versions)) != len(versions):
        raise MigratorError("MIGRATION_VERSION_DUPLICATE", f"versions: {versions}")
    if versions and versions != list(range(1, len(versions) + 1)):
        missing = sorted(set(range(1, max(versions) + 1)) - set(versions))
        raise MigratorError(
            "MIGRATION_VERSION_GAP",
            f"migration versions must be contiguous from 1; missing: {missing}",
        )
    return found


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False: FastAPI runs sync endpoints and dependency
    # teardown on different threadpool workers, so a request-scoped conn can
    # be closed on another thread. Usage stays serialized per request.
    conn = sqlite3.connect(
        str(db_path), isolation_level=None, check_same_thread=False
    )
    conn.row_factory = sqlite3.Row
    # P1-02: setting journal_mode on every new connection takes a lock and
    # contends with active writers; only switch when the file is not WAL yet.
    try:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        if str(mode).lower() != "wal":
            conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.Error:
        pass
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")  # concurrent writers wait, not fail
    conn.execute("PRAGMA wal_autocheckpoint=1000")  # O-16: bound WAL growth
    conn.execute("PRAGMA journal_size_limit=67108864")
    if os.name == "nt":
        conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def connect_readonly(db_path: Path) -> sqlite3.Connection:
    """Read-only connection for SSE/long reads (P1-02).

    WAL lets readers proceed while a writer commits; opening with `mode=ro`
    guarantees this connection can never take the write lock or trigger WAL
    setup on a fresh file.
    """
    path = db_path.resolve()
    if not path.exists():
        raise sqlite3.OperationalError(f"database does not exist: {path}")
    uri = path.as_uri() + "?mode=ro"
    conn = sqlite3.connect(
        uri, uri=True, isolation_level=None, check_same_thread=False
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def ensure_bootstrap(conn: Any) -> None:
    conn.execute(BOOTSTRAP_SQL)
    if dialect_of_connection(conn) != "sqlite" and hasattr(conn, "commit"):
        conn.commit()


def applied(conn: Any) -> dict[int, str]:
    if dialect_of_connection(conn) == POSTGRESQL:
        tables_ref = pg_information_schema_table("tables")
        row = conn.execute(
            f"SELECT 1 FROM {tables_ref}"
            " WHERE table_schema = current_schema()"
            " AND table_name = 'schema_migrations'"
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='schema_migrations'"
        ).fetchone()
    if row is None:
        return {}
    rows = conn.execute(
        "SELECT version, checksum FROM schema_migrations"
    ).fetchall()
    out: dict[int, str] = {}
    for r in rows:
        if hasattr(r, "keys"):
            out[int(r["version"])] = str(r["checksum"])
        else:
            out[int(r[0])] = str(r[1])
    return out


def pending(conn: sqlite3.Connection, migrations: list[Migration]) -> list[Migration]:
    done = applied(conn)
    known = {m.version for m in migrations}
    if done and migrations and max(done) > max(known):
        raise MigratorError(
            "SCHEMA_TOO_NEW",
            f"database has version {max(done)}, code only has {max(known)}",
        )
    missing = sorted(set(done) - known)
    if missing:
        raise MigratorError(
            "MIGRATION_MISSING",
            f"database has applied versions not present in code: {missing}",
        )
    return [m for m in migrations if m.version not in done]


def _statements(sql: str) -> list[str]:
    out: list[str] = []
    buf = ""
    for line in _normalize(sql).splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            stmt = buf.strip()
            if stmt:
                out.append(stmt)
            buf = ""
    tail = buf.strip()
    if tail and not tail.startswith("--"):
        raise MigratorError("MIGRATION_SQL_INCOMPLETE", f"dangling SQL: {tail[:60]!r}")
    return out


def _pg_placeholder(conn: Any) -> str:
    if getattr(conn, "dialect", None) == POSTGRESQL:
        return "?"
    return "%s"


def _apply_postgres(
    conn: Any,
    migrations: list[Migration],
    now: int | None = None,
) -> list[Migration]:
    """Apply PG twin migrations through a psycopg connection or adapter."""
    ensure_bootstrap(conn)
    ph = _pg_placeholder(conn)
    applied_now: list[Migration] = []
    for migration in migrations:
        existing = conn.execute(
            f"SELECT checksum FROM schema_migrations WHERE version = {ph}",
            (migration.version,),
        ).fetchone()
        if existing is not None:
            checksum = (
                existing["checksum"]
                if hasattr(existing, "keys") else existing[0]
            )
            if str(checksum) != migration.checksum:
                raise MigratorError(
                    "MIGRATION_CHECKSUM_MISMATCH",
                    f"{migration.path.name} changed after being applied; "
                    "restore it or add a new migration",
                )
            continue
        try:
            # PostgreSQL connections run autocommit=True for runtime queries;
            # wrap each migration explicitly so a failed DDL statement does not
            # leave a partially applied migration behind.
            conn.execute("BEGIN")
            for statement in split_statements(migration.sql):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations(version, applied_at, checksum)"
                f" VALUES ({ph}, {ph}, {ph})",
                (migration.version, now or int(time.time()), migration.checksum),
            )
            if hasattr(conn, "commit"):
                conn.commit()
        except MigratorError:
            if hasattr(conn, "rollback"):
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
            raise
        except Exception as exc:  # noqa: BLE001 - normalized migration error
            if hasattr(conn, "rollback"):
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
            raise MigratorError(
                "MIGRATION_FAILED", f"{migration.path.name}: {exc}"
            ) from exc
        applied_now.append(migration)
    return applied_now


def apply(
    conn: Any,
    migrations: list[Migration],
    now: int | None = None,
) -> list[Migration]:
    """Apply pending migrations in order. Returns the ones applied."""
    if dialect_of_connection(conn) == POSTGRESQL:
        return _apply_postgres(conn, migrations, now=now)
    from polyopus.platform.db.tx import transaction

    with transaction(conn, immediate=True):
        ensure_bootstrap(conn)
    applied_now: list[Migration] = []

    for migration in migrations:
        applied_flag = False
        try:
            with transaction(conn, immediate=True):
                # Re-check inside the write lock: two processes starting at
                # the same time must serialize instead of both running DDL.
                row = conn.execute(
                    "SELECT checksum FROM schema_migrations WHERE version = ?",
                    (migration.version,),
                ).fetchone()
                if row is not None:
                    if str(row[0]) != migration.checksum:
                        raise MigratorError(
                            "MIGRATION_CHECKSUM_MISMATCH",
                            f"{migration.path.name} changed after being applied; "
                            "restore it or add a new migration",
                        )
                else:
                    for stmt in _statements(migration.sql):
                        conn.execute(stmt)
                    conn.execute(
                        "INSERT INTO schema_migrations(version, applied_at, checksum)"
                        " VALUES (?,?,?)",
                        (migration.version, now or int(time.time()), migration.checksum),
                    )
                    applied_flag = True
        except sqlite3.Error as exc:
            raise MigratorError(
                "MIGRATION_FAILED", f"{migration.path.name}: {exc}"
            ) from exc

        if applied_flag:
            applied_now.append(migration)

    if migrations:
        conn.execute(f"PRAGMA user_version = {max(m.version for m in migrations)}")
    return applied_now


def render(migrations: list[Migration]) -> str:
    parts: list[str] = []
    for m in migrations:
        parts.append(f"-- {m.path.name} (sha256 {m.checksum[:12]})")
        parts.append(_normalize(m.sql).rstrip())
        parts.append("")
    return "\n".join(parts).rstrip() + "\n"

"""Unified SQLite write transaction context (P1-02).

SQLite has a single writer per database file. When two connections in the
same process both start deferred transactions and then try to write, one can
fail with `SQLITE_BUSY_SNAPSHOT` even with a busy timeout. `transaction()`
serializes in-process writers behind a per-database RLock and uses
`BEGIN IMMEDIATE` so lock acquisition waits instead of failing late. Nested
calls use SAVEPOINTs so callers can compose service helpers safely.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from polyopus.platform.db.dialect import POSTGRESQL, dialect_of_connection
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.db")

_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}


def _db_key(conn: sqlite3.Connection) -> str:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except sqlite3.Error:
        return ""
    for row in rows:
        # (seq, name, file)
        if len(row) >= 3 and str(row[1]) == "main" and row[2]:
            return str(Path(str(row[2])).resolve())
    return ""


def _lock_for(conn: sqlite3.Connection) -> threading.RLock:
    key = _db_key(conn) or f"conn:{id(conn)}"
    with _guard:
        lock = _locks.get(key)
        if lock is None:
            lock = threading.RLock()
            _locks[key] = lock
        return lock


@contextmanager
def transaction(
    conn: sqlite3.Connection,
    *,
    immediate: bool = True,
) -> Iterator[sqlite3.Connection]:
    """Serialize and wrap writes in one transaction (or a savepoint nested).

    SQLite serializes writers with a process lock + BEGIN IMMEDIATE.
    PostgreSQL relies on row locks/SKIP LOCKED and uses a plain transaction.
    """
    is_pg = dialect_of_connection(conn) == POSTGRESQL
    lock_ctx = _null_lock() if is_pg else _lock_for(conn)
    with lock_ctx:
        if conn.in_transaction:
            savepoint = f"sp_{uuid.uuid4().hex[:12]}"
            conn.execute(f"SAVEPOINT {savepoint}")
            try:
                yield conn
            except BaseException:
                try:
                    conn.execute(f"ROLLBACK TO {savepoint}")
                    conn.execute(f"RELEASE {savepoint}")
                except sqlite3.Error:
                    pass
                raise
            else:
                conn.execute(f"RELEASE {savepoint}")
            return
        conn.execute(
            "BEGIN" if is_pg
            else ("BEGIN IMMEDIATE" if immediate else "BEGIN")
        )
        try:
            yield conn
        except sqlite3.Error as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                tlog.log(logger, 30, "db_busy", error=str(exc))
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        else:
            conn.execute("COMMIT")


@contextmanager
def _null_lock() -> Iterator[None]:
    yield

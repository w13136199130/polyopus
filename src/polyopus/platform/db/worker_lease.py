"""Database-backed lease for periodic background workers (P1-03).

Each worker tick acquires a short lease on a logical name; a second process
(embedded + standalone worker, or multiple replicas) skips the tick while the
lease is held. Leases use the database clock so replicas do not depend on
synchronized wall clocks.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from polyopus.platform.db.tx import transaction


def owner_id(name: str) -> str:
    return f"{name}:{os.getpid()}:{threading.get_ident()}"


def _now(conn: sqlite3.Connection, now: int | None) -> int:
    if now is not None:
        return int(now)
    from polyopus.platform.db.dialect import dialect_of_connection, now_epoch_sql

    row = conn.execute(
        "SELECT " + now_epoch_sql(dialect_of_connection(conn))
    ).fetchone()
    return int(row[0]) if row is not None and row[0] is not None else int(time.time())


def try_acquire(
    conn: sqlite3.Connection,
    name: str,
    owner: str,
    ttl: int = 60,
    *,
    now: int | None = None,
) -> bool:
    ts = _now(conn, now)
    with transaction(conn):
        row = conn.execute(
            "SELECT owner, lease_until FROM worker_leases WHERE name = ?",
            (name,),
        ).fetchone()
        if (
            row is not None
            and str(row["owner"]) != owner
            and int(row["lease_until"]) >= ts
        ):
            return False
        conn.execute(
            """
            INSERT INTO worker_leases (name, owner, lease_until, heartbeat_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
              owner = excluded.owner,
              lease_until = excluded.lease_until,
              heartbeat_at = excluded.heartbeat_at
            """,
            (name, owner, ts + max(1, ttl), ts),
        )
        return True


def renew(
    conn: sqlite3.Connection,
    name: str,
    owner: str,
    ttl: int = 60,
    *,
    now: int | None = None,
) -> bool:
    ts = _now(conn, now)
    cur = conn.execute(
        "UPDATE worker_leases SET lease_until = ?, heartbeat_at = ?"
        " WHERE name = ? AND owner = ?",
        (ts + max(1, ttl), ts, name, owner),
    )
    conn.commit()
    return cur.rowcount == 1


def release(conn: sqlite3.Connection, name: str, owner: str) -> None:
    conn.execute(
        "DELETE FROM worker_leases WHERE name = ? AND owner = ?",
        (name, owner),
    )
    conn.commit()


def is_active(
    conn: sqlite3.Connection,
    name: str,
    *,
    owner: str | None = None,
    now: int | None = None,
) -> bool:
    """True when another owner currently holds an unexpired lease."""
    ts = _now(conn, now)
    row = conn.execute(
        "SELECT owner, lease_until FROM worker_leases WHERE name = ?",
        (name,),
    ).fetchone()
    if row is None or int(row["lease_until"]) < ts:
        return False
    return owner is None or str(row["owner"]) != owner


@contextmanager
def hold(
    conn: sqlite3.Connection,
    name: str,
    *,
    ttl: int = 60,
    owner: str | None = None,
) -> Iterator[bool]:
    owner_value = owner or owner_id(name)
    acquired = try_acquire(conn, name, owner_value, ttl)
    try:
        yield acquired
    finally:
        if acquired:
            try:
                release(conn, name, owner_value)
            except sqlite3.Error:
                pass


__all__ = [
    "hold", "is_active", "owner_id", "release", "renew", "try_acquire",
]

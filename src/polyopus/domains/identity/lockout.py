"""Persistent login failure tracking and temporary lockouts.

State lives in the `login_lockouts` table (tenant + normalized username) so
limits hold across restarts and multiple workers instead of a process-local
dict. Callers pass the per-request SQLite connection.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any


def _key(username: str) -> str:
    return username.strip().lower()


def retry_after(
    conn: sqlite3.Connection, *, tenant_id: str, username: str,
    now: int | None = None,
) -> int:
    """Seconds until the current lock expires, or 0 when not locked."""
    current = int(time.time()) if now is None else now
    row = conn.execute(
        "SELECT locked_until FROM login_lockouts"
        " WHERE tenant_id = ? AND username_key = ?",
        (tenant_id, _key(username)),
    ).fetchone()
    if row is None or not row["locked_until"]:
        return 0
    remaining = int(row["locked_until"]) - current
    return remaining if remaining > 0 else 0


def record_failure(
    conn: sqlite3.Connection, *, tenant_id: str, username: str,
    max_attempts: int = 5, lockout_seconds: int = 900,
    now: int | None = None,
) -> int:
    """Increment the failure counter; lock when it reaches the threshold.

    Returns the remaining lockout seconds (0 when the account is not locked).
    An expired lock starts a fresh window.
    """
    current = int(time.time()) if now is None else now
    limit = max(1, int(max_attempts))
    duration = max(1, int(lockout_seconds))
    key = _key(username)
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT failed_attempts, locked_until FROM login_lockouts"
            " WHERE tenant_id = ? AND username_key = ?",
            (tenant_id, key),
        ).fetchone()
        locked_until = int(row["locked_until"] or 0) if row is not None else 0
        if locked_until > current:
            conn.commit()
            return locked_until - current
        previous = (
            int(row["failed_attempts"] or 0)
            if row is not None and locked_until <= current else 0
        )
        attempts = previous + 1
        if attempts >= limit:
            attempts = 0
            locked_until = current + duration
        else:
            locked_until = 0
        conn.execute(
            "INSERT INTO login_lockouts (tenant_id, username_key,"
            " failed_attempts, locked_until, updated_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(tenant_id, username_key) DO UPDATE SET"
            " failed_attempts = excluded.failed_attempts,"
            " locked_until = excluded.locked_until,"
            " updated_at = excluded.updated_at",
            (tenant_id, key, attempts, locked_until or None, current),
        )
        conn.commit()
        return max(0, locked_until - current) if locked_until else 0
    except Exception:
        conn.rollback()
        raise


def clear(
    conn: sqlite3.Connection, *, tenant_id: str, username: str,
) -> None:
    """Reset failure state after a successful login or admin unlock."""
    conn.execute(
        "DELETE FROM login_lockouts WHERE tenant_id = ? AND username_key = ?",
        (tenant_id, _key(username)),
    )
    conn.commit()


def state_for(
    conn: sqlite3.Connection, *, tenant_id: str, username: str,
    now: int | None = None,
) -> dict[str, Any]:
    current = int(time.time()) if now is None else now
    row = conn.execute(
        "SELECT failed_attempts, locked_until FROM login_lockouts"
        " WHERE tenant_id = ? AND username_key = ?",
        (tenant_id, _key(username)),
    ).fetchone()
    return _state(row, current)


def states(
    conn: sqlite3.Connection, *, tenant_id: str, now: int | None = None,
) -> dict[str, dict[str, Any]]:
    current = int(time.time()) if now is None else now
    rows = conn.execute(
        "SELECT username_key, failed_attempts, locked_until"
        " FROM login_lockouts WHERE tenant_id = ?",
        (tenant_id,),
    ).fetchall()
    return {str(row["username_key"]): _state(row, current) for row in rows}


def state_from_map(
    mapping: dict[str, dict[str, Any]], username: str,
) -> dict[str, Any]:
    return mapping.get(_key(username), {"failedAttempts": 0, "lockedUntil": None})


def _state(row: sqlite3.Row | None, now: int) -> dict[str, Any]:
    if row is None:
        return {"failedAttempts": 0, "lockedUntil": None}
    locked_until = int(row["locked_until"] or 0)
    if locked_until > now:
        return {"failedAttempts": 0, "lockedUntil": locked_until}
    if locked_until:
        # An expired lock starts a clean window; don't surface stale attempts.
        return {"failedAttempts": 0, "lockedUntil": None}
    return {
        "failedAttempts": int(row["failed_attempts"] or 0),
        "lockedUntil": None,
    }


__all__ = [
    "clear", "record_failure", "retry_after", "state_for", "state_from_map",
    "states",
]

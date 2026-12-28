"""Short-lived write barrier for final migration catch-up.

While a barrier is open for a tenant, persistent file mutations and mutating
workspace API calls are rejected with ``CONFLICT`` so the coordinator can
drain the outbox, run final DB delta sync, verify both sides, and switch
configuration without accepting concurrent writes.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from polyopus.platform.errors import AppError

STATUS_OPEN = "open"
STATUS_RELEASED = "released"


def _now() -> int:
    return int(time.time())


def _view(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "runId": str(row["run_id"]),
        "tenantId": str(row["tenant_id"]),
        "status": str(row["status"]),
        "reason": str(row["reason"] or ""),
        "openedAt": int(row["opened_at"]),
        "releasedAt": row["released_at"],
    }


def active_barrier(
    conn: sqlite3.Connection, *, tenant_id: str,
) -> dict[str, Any] | None:
    try:
        row = conn.execute(
            "SELECT * FROM migration_barriers"
            " WHERE tenant_id = ? AND status = 'open'"
            " ORDER BY id DESC LIMIT 1",
            (tenant_id,),
        ).fetchone()
    except Exception:  # noqa: BLE001 - old schema without barrier table
        return None
    return _view(row) if row is not None else None


def any_active_barrier(conn: sqlite3.Connection) -> dict[str, Any] | None:
    try:
        row = conn.execute(
            "SELECT * FROM migration_barriers WHERE status = 'open'"
            " ORDER BY id DESC LIMIT 1",
        ).fetchone()
    except Exception:  # noqa: BLE001 - old schema without barrier table
        return None
    return _view(row) if row is not None else None


def open_barrier(
    conn: sqlite3.Connection, *, run_id: str, tenant_id: str, reason: str = "",
) -> dict[str, Any]:
    existing = active_barrier(conn, tenant_id=tenant_id)
    if existing is not None:
        if existing["runId"] != run_id:
            raise AppError(
                "CONFLICT",
                details={
                    "reason": "barrier_active",
                    "runId": existing["runId"],
                },
            )
        return existing
    now = _now()
    conn.execute(
        "INSERT INTO migration_barriers"
        " (run_id, tenant_id, status, reason, opened_at)"
        " VALUES (?, ?, 'open', ?, ?)"
        " ON CONFLICT(run_id) DO UPDATE SET"
        " tenant_id = excluded.tenant_id, status = 'open',"
        " reason = excluded.reason, opened_at = excluded.opened_at,"
        " released_at = NULL",
        (run_id, tenant_id, str(reason or "")[:300], now),
    )
    if getattr(conn, "in_transaction", False):
        conn.commit()
    row = conn.execute(
        "SELECT * FROM migration_barriers WHERE run_id = ?", (run_id,),
    ).fetchone()
    if row is None:
        raise AppError("INTERNAL_ERROR", details={"reason": "barrier_missing"})
    return _view(row)


def release_barrier(
    conn: sqlite3.Connection, *, run_id: str, now: int | None = None,
) -> bool:
    cur = conn.execute(
        "UPDATE migration_barriers SET status = 'released', released_at = ?"
        " WHERE run_id = ? AND status = 'open'",
        (_now() if now is None else int(now), run_id),
    )
    if getattr(conn, "in_transaction", False):
        conn.commit()
    return int(cur.rowcount or 0) > 0


def assert_writes_allowed(conn: sqlite3.Connection, *, tenant_id: str) -> None:
    barrier = active_barrier(conn, tenant_id=tenant_id)
    if barrier is not None:
        raise AppError(
            "CONFLICT",
            details={
                "reason": "storage_migration_barrier",
                "runId": barrier["runId"],
                "tenantId": tenant_id,
            },
        )


__all__ = [
    "STATUS_OPEN",
    "STATUS_RELEASED",
    "active_barrier",
    "any_active_barrier",
    "assert_writes_allowed",
    "open_barrier",
    "release_barrier",
]

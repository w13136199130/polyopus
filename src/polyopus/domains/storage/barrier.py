"""Two-phase write barrier and worker drain for final migration catch-up.

Phase 1 (``pausing``): new HTTP mutations and new worker claims are rejected,
while already running worker turns/jobs may finish and write.

Phase 2 (``open``): once active work has fully drained, persistent file
mutations and mutations reaching domain services are also rejected. The
coordinator then runs final DB/file catch-up, verification and cutover.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from typing import Any

from polyopus.platform.errors import AppError

STATUS_PAUSING = "pausing"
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
    """Domain-level fully open barrier (blocks persistent file mutations)."""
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
    """Any pausing/open barrier (pauses worker claims and HTTP mutations)."""
    try:
        row = conn.execute(
            "SELECT * FROM migration_barriers"
            " WHERE status IN ('pausing', 'open')"
            " ORDER BY id DESC LIMIT 1",
        ).fetchone()
    except Exception:  # noqa: BLE001 - old schema without barrier table
        return None
    return _view(row) if row is not None else None


def _upsert(
    conn: sqlite3.Connection, *, run_id: str, tenant_id: str,
    status: str, reason: str,
) -> dict[str, Any]:
    now = _now()
    conn.execute(
        "INSERT INTO migration_barriers"
        " (run_id, tenant_id, status, reason, opened_at)"
        " VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(run_id) DO UPDATE SET"
        " tenant_id = excluded.tenant_id, status = excluded.status,"
        " reason = excluded.reason, opened_at = excluded.opened_at,"
        " released_at = NULL",
        (run_id, tenant_id, status, str(reason or "")[:300], now),
    )
    if getattr(conn, "in_transaction", False):
        conn.commit()
    row = conn.execute(
        "SELECT * FROM migration_barriers WHERE run_id = ?", (run_id,),
    ).fetchone()
    if row is None:
        raise AppError("INTERNAL_ERROR", details={"reason": "barrier_missing"})
    return _view(row)


def start_barrier(
    conn: sqlite3.Connection, *, run_id: str, tenant_id: str, reason: str = "",
) -> dict[str, Any]:
    """Enter phase 1: pause new work while active work drains."""
    existing = any_active_barrier(conn)
    if existing is not None and existing["runId"] != run_id:
        raise AppError(
            "CONFLICT",
            details={
                "reason": "barrier_active",
                "runId": existing["runId"],
            },
        )
    return _upsert(
        conn, run_id=run_id, tenant_id=tenant_id,
        status=STATUS_PAUSING, reason=reason,
    )


def activate_barrier(
    conn: sqlite3.Connection, *, run_id: str,
) -> dict[str, Any]:
    """Enter phase 2: all persistent writes are now blocked."""
    row = conn.execute(
        "SELECT * FROM migration_barriers WHERE run_id = ?", (run_id,),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    if str(row["status"]) == STATUS_RELEASED:
        raise AppError("CONFLICT", details={"reason": "barrier_released"})
    conn.execute(
        "UPDATE migration_barriers SET status = 'open' WHERE run_id = ?"
        " AND status IN ('pausing', 'open')",
        (run_id,),
    )
    if getattr(conn, "in_transaction", False):
        conn.commit()
    updated = conn.execute(
        "SELECT * FROM migration_barriers WHERE run_id = ?", (run_id,),
    ).fetchone()
    if updated is None:
        raise AppError("INTERNAL_ERROR", details={"reason": "barrier_missing"})
    return _view(updated)


def open_barrier(
    conn: sqlite3.Connection, *, run_id: str, tenant_id: str, reason: str = "",
) -> dict[str, Any]:
    """Immediate fully-open barrier (kept for single-step callers/tests)."""
    existing = any_active_barrier(conn)
    if existing is not None:
        if existing["runId"] != run_id:
            raise AppError(
                "CONFLICT",
                details={
                    "reason": "barrier_active",
                    "runId": existing["runId"],
                },
            )
        if existing["status"] == STATUS_OPEN:
            return existing
        return activate_barrier(conn, run_id=run_id)
    _upsert(
        conn, run_id=run_id, tenant_id=tenant_id,
        status=STATUS_OPEN, reason=reason,
    )
    return activate_barrier(conn, run_id=run_id)


def release_barrier(
    conn: sqlite3.Connection, *, run_id: str, now: int | None = None,
) -> bool:
    cur = conn.execute(
        "UPDATE migration_barriers SET status = 'released', released_at = ?"
        " WHERE run_id = ? AND status IN ('pausing', 'open')",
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


def active_work_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """Count worker work that must drain before phase 2 barrier activation."""
    from polyopus.platform.jobs.runtime import db_now

    try:
        now = db_now(conn)
    except Exception:  # noqa: BLE001 - fall back to wall clock
        now = _now()
    counts = {"jobs": 0, "turns": 0, "toolCalls": 0}
    queries = {
        "jobs": (
            "SELECT COUNT(*) FROM jobs WHERE status = 'running'"
            " AND queue != 'migration.coordinator'"
            " AND (lease_until IS NULL OR lease_until >= ?)",
            (now,),
        ),
        "turns": (
            "SELECT COUNT(*) FROM turns WHERE status = 'running'",
            (),
        ),
        "toolCalls": (
            "SELECT COUNT(*) FROM tool_calls WHERE status = 'running'",
            (),
        ),
    }
    for key, (sql, params) in queries.items():
        try:
            row = conn.execute(sql, params).fetchone()
        except Exception:  # noqa: BLE001 - old/minimal schema
            continue
        counts[key] = int(row[0] or 0) if row is not None else 0
    return counts


def wait_for_drain(
    conn: sqlite3.Connection,
    *,
    timeout_seconds: float = 15.0,
    poll_seconds: float = 0.2,
    check_cancelled: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Wait until active worker work finishes or the timeout expires."""
    started = time.monotonic()
    deadline = started + max(0.0, float(timeout_seconds))
    counts = active_work_counts(conn)
    while any(counts.values()):
        if check_cancelled is not None:
            check_cancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(max(0.01, float(poll_seconds)), remaining))
        counts = active_work_counts(conn)
    return {
        "drained": not any(counts.values()),
        "waitedSeconds": round(time.monotonic() - started, 3),
        "active": counts,
        "timeoutSeconds": float(timeout_seconds),
    }


__all__ = [
    "STATUS_OPEN",
    "STATUS_PAUSING",
    "STATUS_RELEASED",
    "activate_barrier",
    "active_barrier",
    "active_work_counts",
    "any_active_barrier",
    "assert_writes_allowed",
    "open_barrier",
    "release_barrier",
    "start_barrier",
    "wait_for_drain",
]

"""Graceful shutdown coordinator (O-18).

Order of operations:
1. signal loops to stop claiming new work (``stop.set()``);
2. wait up to ``shutdown_grace_seconds`` for in-flight turns/loops to finish;
3. if threads are still alive, request cooperative cancellation for this
   process's active turns (``cancel_requested`` + async tool cancel) and wait
   one more bounded ``shutdown_join_timeout_seconds``;
4. close inline/async executors and kill tracked async child processes;
5. log and audit ``service.shutdown`` with the reason and outcome.

Leases of work that could not finish are left in place for normal lease
expiry/recovery after restart (never released while a thread may still write).
"""

from __future__ import annotations

import os
import socket
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.shutdown")

DEFAULT_GRACE_SECONDS = 4.0
DEFAULT_JOIN_TIMEOUT_SECONDS = 4.0


@dataclass
class ShutdownReport:
    reason: str
    grace_seconds: float
    join_timeout_seconds: float
    waited_seconds: float = 0.0
    joined_threads: int = 0
    alive_threads: list[str] = field(default_factory=list)
    cancelled_turns: list[str] = field(default_factory=list)
    killed_children: int = 0
    executors_closed: list[str] = field(default_factory=list)
    recorded: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _settings_defaults(
    grace_seconds: float | None, join_timeout_seconds: float | None,
) -> tuple[float, float]:
    if grace_seconds is not None and join_timeout_seconds is not None:
        return max(0.0, float(grace_seconds)), max(0.0, float(join_timeout_seconds))
    try:
        from polyopus.config import load_settings

        settings = load_settings()
        default_grace = float(settings.shutdown_grace_seconds)
        default_join = float(settings.shutdown_join_timeout_seconds)
    except Exception:  # noqa: BLE001 - defaults must always work
        default_grace = DEFAULT_GRACE_SECONDS
        default_join = DEFAULT_JOIN_TIMEOUT_SECONDS
    return (
        max(0.0, float(grace_seconds if grace_seconds is not None else default_grace)),
        max(
            0.0,
            float(
                join_timeout_seconds
                if join_timeout_seconds is not None else default_join
            ),
        ),
    )


def _join_until(
    threads: list[threading.Thread], deadline: float,
) -> None:
    for thread in threads:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        thread.join(remaining)


def _target_available(target: Any | None) -> bool:
    from polyopus.platform.db.connection import sqlite_path_of_target

    if target is None:
        return False
    sqlite_path = sqlite_path_of_target(target)
    return sqlite_path is None or sqlite_path.exists()


def cancel_active_turns(
    db_path: Any,
    *,
    reason: str = "shutdown",
    turn_ids: list[str] | None = None,
) -> list[str]:
    """Cooperatively cancel this process's running turns (best effort)."""
    from polyopus.domains.tools import async_control
    from polyopus.platform.db.connection import connect_runtime
    from polyopus.platform.events.store import EventStore
    from polyopus.workers import worker_loop

    ids = list(turn_ids) if turn_ids is not None else worker_loop.active_turn_ids()
    if not ids or not _target_available(db_path):
        return []
    cancelled: list[str] = []
    conn: sqlite3.Connection | None = None
    try:
        conn = connect_runtime(db_path)
        store = EventStore(conn)
        for turn_id in ids:
            row = conn.execute(
                "SELECT tenant_id, thread_id, status FROM turns WHERE turn_id = ?",
                (turn_id,),
            ).fetchone()
            if row is None:
                continue
            status = str(row["status"])
            if status not in ("running", "cancel_requested"):
                continue
            changed = 0
            if status == "running":
                changed = conn.execute(
                    "UPDATE turns SET status = 'cancel_requested', updated_at = ?"
                    " WHERE turn_id = ? AND status = 'running'",
                    (int(time.time()), turn_id),
                ).rowcount
                conn.commit()
            try:
                async_control.cancel_for_turn(conn, store, turn_id)
            except Exception as exc:  # noqa: BLE001 - keep cancelling others
                tlog.log(
                    logger, 30, "shutdown.cancel_tool_failed",
                    turn_id=turn_id, error=str(exc),
                )
            if changed:
                try:
                    store.append(
                        str(row["thread_id"]),
                        "turn.cancel_requested",
                        {"turn_id": turn_id, "by": "system", "reason": reason},
                        tenant_id=str(row["tenant_id"]),
                        turn_id=turn_id,
                    )
                except Exception as exc:  # noqa: BLE001
                    tlog.log(
                        logger, 30, "shutdown.cancel_event_failed",
                        turn_id=turn_id, error=str(exc),
                    )
                cancelled.append(turn_id)
    except Exception as exc:  # noqa: BLE001 - shutdown must stay bounded
        tlog.log(logger, 30, "shutdown.cancel_failed", error=str(exc))
    finally:
        if conn is not None:
            conn.close()
    return cancelled


def _record_shutdown(report: ShutdownReport, db_path: Any | None) -> bool:
    payload = report.as_dict()
    tlog.log(logger, 20, "service.shutdown", **payload)
    if not _target_available(db_path):
        return False
    conn: sqlite3.Connection | None = None
    try:
        from polyopus.domains.audit import service as audit
        from polyopus.platform.db.connection import connect_runtime

        conn = connect_runtime(db_path)
        audit.record(
            conn,
            action="service.shutdown",
            result="ok",
            actor_id="system",
            resource_type="service",
            resource_id=f"{socket.gethostname()}:{os.getpid()}",
            detail=payload,
        )
        return True
    except Exception as exc:  # noqa: BLE001 - audit failure must not block exit
        tlog.log(logger, 30, "shutdown.audit_failed", error=str(exc))
        return False
    finally:
        if conn is not None:
            conn.close()


def shutdown_workers(
    db_path: Any | None = None,
    *,
    stop: threading.Event | None = None,
    threads: list[threading.Thread] | None = None,
    reason: str = "shutdown",
    grace_seconds: float | None = None,
    join_timeout_seconds: float | None = None,
    turn_ids: list[str] | None = None,
    close_executors: bool = True,
) -> ShutdownReport:
    """Stop loops, drain/cancel running turns, close executors and record."""
    from polyopus.workers import async_tools, tool_loop

    grace, join_timeout = _settings_defaults(grace_seconds, join_timeout_seconds)
    report = ShutdownReport(
        reason=reason,
        grace_seconds=grace,
        join_timeout_seconds=join_timeout,
    )
    started = time.monotonic()
    if stop is not None:
        stop.set()
    crew = list(threads or [])
    _join_until(crew, started + grace)
    alive = [thread for thread in crew if thread.is_alive()]
    if alive and db_path is not None:
        report.cancelled_turns = cancel_active_turns(
            db_path, reason=reason, turn_ids=turn_ids,
        )
        _join_until(crew, time.monotonic() + join_timeout)
    if (
        not alive
        and turn_ids
        and db_path is not None
    ):
        # Explicit turn ids can be cancelled even with no worker threads.
        report.cancelled_turns = cancel_active_turns(
            db_path, reason=reason, turn_ids=turn_ids,
        )
    if close_executors:
        from polyopus.platform.db.connection import sqlite_path_of_target

        async_info = async_tools.shutdown_async_tools(
            db_path=sqlite_path_of_target(db_path),
        )
        report.killed_children = int(async_info.get("killed_children") or 0)
        if async_info.get("executor_closed"):
            report.executors_closed.append("async-tool-supervisor")
        if tool_loop.shutdown_tool_pool():
            report.executors_closed.append("tool-inline")
    report.waited_seconds = round(time.monotonic() - started, 3)
    report.alive_threads = [thread.name for thread in crew if thread.is_alive()]
    report.joined_threads = len(crew) - len(report.alive_threads)
    report.recorded = _record_shutdown(report, db_path)
    return report


__all__ = [
    "DEFAULT_GRACE_SECONDS",
    "DEFAULT_JOIN_TIMEOUT_SECONDS",
    "ShutdownReport",
    "cancel_active_turns",
    "shutdown_workers",
]

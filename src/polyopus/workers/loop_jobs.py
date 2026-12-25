"""Periodic worker loops modeled as JobRuntime handlers (O-10b).

Each formerly hand-rolled polling loop (tickets, delegations, intake,
scheduler, outbox, channels, memory, proactive, backup) is now one queue
handler. The generic runner below only ensures a single ``periodic`` job
exists for that queue and lets **JobRuntime** provide claim, lease heartbeat,
retry/backoff, dead-letter and replay. Domain-level CAS claims stay intact.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.loop_jobs")

HandlerFn = Callable[[Any, dict[str, Any]], Any]
PERIODIC_KEY = "periodic"


@dataclass(frozen=True)
class PeriodicSpec:
    loop_name: str
    queue: str
    handler: HandlerFn
    lease_seconds: int = 60
    max_attempts: int = 3
    backoff_base: int = 1


def _ticket_tick(ctx: Any, _payload: dict[str, Any]) -> dict[str, Any]:
    from polyopus.workers import ticket_loop

    worked = int(ticket_loop.ticket_tick(ctx.conn))
    return {"work": worked, "processed": worked}


def _delegations_tick(ctx: Any, _payload: dict[str, Any]) -> dict[str, Any]:
    from polyopus.workers import delegations_loop

    stats = delegations_loop.process_once(ctx.conn)
    work = sum(int(value or 0) for value in stats.values())
    return {"work": work, **stats}


def _intake_tick(ctx: Any, _payload: dict[str, Any]) -> dict[str, Any]:
    from polyopus.platform.events.store import EventStore
    from polyopus.workers import intake_loop

    processed = int(intake_loop.intake_once(ctx.conn, EventStore(ctx.conn)))
    return {"work": processed, "processed": processed}


def _scheduler_tick(ctx: Any, _payload: dict[str, Any]) -> dict[str, Any]:
    from polyopus.workers import scheduler_loop

    fired = int(scheduler_loop.scheduler_once(ctx.conn))
    return {"work": fired, "fired": fired}


def _outbox_tick(ctx: Any, _payload: dict[str, Any]) -> dict[str, Any]:
    from polyopus.workers import outbox_loop

    try:
        from polyopus.config import load_settings

        interval = float(load_settings().outbox_reconcile_interval_seconds)
    except Exception:  # noqa: BLE001 - fall back to the default cadence
        interval = outbox_loop.RECONCILE_INTERVAL_SECONDS
    stats = outbox_loop.dispatch_once(ctx.conn, reconcile_interval=interval)
    work = sum(int(value or 0) for value in stats.values())
    return {"work": work, **stats}


def _channels_tick(ctx: Any, _payload: dict[str, Any]) -> dict[str, Any]:
    from polyopus.domains.channels import service as channels

    delivered = int(channels.deliver_queued(ctx.conn))
    return {"work": delivered, "delivered": delivered}


def _memory_tick(ctx: Any, _payload: dict[str, Any]) -> dict[str, Any]:
    from polyopus.workers import memory_loop

    changed = int(memory_loop.memory_once(ctx.conn))
    return {"work": changed, "handled": changed}


def _proactive_tick(ctx: Any, _payload: dict[str, Any]) -> dict[str, Any]:
    from polyopus.domains.proactive import service as proactive

    sent = int(proactive.proactive_once(ctx.conn))
    return {"work": sent, "sent": sent}


def _db_path_of(conn: sqlite3.Connection) -> Path:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except sqlite3.Error:
        rows = []
    for row in rows:
        if len(row) >= 3 and str(row[1]) == "main" and row[2]:
            return Path(str(row[2]))
    from polyopus.config import load_settings

    return Path(load_settings().resolved_db_path())


def _backup_tick(ctx: Any, _payload: dict[str, Any]) -> dict[str, Any]:
    from polyopus.config import load_settings
    from polyopus.platform.db.connection import (
        runtime_target_of,
        sqlite_path_of_target,
    )
    from polyopus.workers import backup_loop

    sqlite_db = sqlite_path_of_target(runtime_target_of(ctx.conn))
    if sqlite_db is None:
        return {"work": 0, "skipped": "postgresql_backup_unsupported"}
    settings = load_settings()
    created = backup_loop.maybe_run(
        ctx.conn,
        db_path=_db_path_of(ctx.conn),
        data_dir=Path(settings.data_dir),
        workspace_dir=Path(settings.workspace_dir),
    )
    drill = backup_loop.maybe_drill(
        ctx.conn, data_dir=Path(settings.data_dir),
        interval_days=int(getattr(settings, "backup_drill_interval_days", 90) or 90),
        secret_key=settings.secret_key,
    )
    return {
        "work": 1 if created is not None or drill is not None else 0,
        "backupId": created.get("backupId") if created is not None else None,
        "drill": drill.get("status") if drill is not None else None,
    }


PERIODIC_SPECS: tuple[PeriodicSpec, ...] = (
    PeriodicSpec("tickets", "ticket.tick", _ticket_tick, lease_seconds=180),
    PeriodicSpec("delegations", "delegation.tick", _delegations_tick),
    PeriodicSpec("intake", "intake.tick", _intake_tick),
    PeriodicSpec("scheduler", "scheduler.tick", _scheduler_tick),
    PeriodicSpec("outbox", "outbox.tick", _outbox_tick),
    PeriodicSpec("channels", "channels.tick", _channels_tick),
    PeriodicSpec("memory", "memory.tick", _memory_tick, lease_seconds=300),
    PeriodicSpec("proactive", "proactive.tick", _proactive_tick),
    PeriodicSpec("backup", "backup.tick", _backup_tick, lease_seconds=300),
)

PERIODIC_BY_LOOP: dict[str, str] = {
    spec.loop_name: spec.queue for spec in PERIODIC_SPECS
}
PERIODIC_BY_QUEUE: dict[str, PeriodicSpec] = {
    spec.queue: spec for spec in PERIODIC_SPECS
}


def registered_queues() -> tuple[str, ...]:
    return tuple(spec.queue for spec in PERIODIC_SPECS)


def register_periodic_handlers(
    runtime: Any, *, only: tuple[str, ...] | None = None,
) -> None:
    from polyopus.platform.jobs import JobHandler

    for spec in PERIODIC_SPECS:
        if only is not None and spec.queue not in only:
            continue
        runtime.register(JobHandler(
            spec.queue,
            spec.handler,
            max_attempts=spec.max_attempts,
            lease_seconds=spec.lease_seconds,
            backoff_base=spec.backoff_base,
            max_concurrency=1,
        ))


def _latest_periodic_row(conn: sqlite3.Connection, queue: str) -> Any:
    return conn.execute(
        "SELECT * FROM jobs WHERE queue = ? AND idempotency_key = ?"
        " ORDER BY id DESC LIMIT 1",
        (queue, PERIODIC_KEY),
    ).fetchone()


def _result_work(row: Any) -> int:
    if row is None or str(row["status"]) != "done":
        return 0
    try:
        parsed = json.loads(str(row["result_json"] or "{}"))
    except (TypeError, ValueError):
        return 0
    if not isinstance(parsed, dict):
        return 0
    try:
        return max(0, int(parsed.get("work") or 0))
    except (TypeError, ValueError):
        return 0


def _ensure_periodic_job(runtime: Any, queue: str, poll_seconds: float) -> None:
    row = _latest_periodic_row(runtime.conn, queue)
    if row is None:
        runtime.enqueue(
            queue, {"periodic": True}, idempotency_key=PERIODIC_KEY,
        )
        return
    status = str(row["status"])
    if status in ("pending", "running"):
        return
    work = _result_work(row)
    delay = 0.0 if work > 0 else max(0.0, float(poll_seconds))
    last = row["finished_at"] if row["finished_at"] is not None else row["updated_at"]
    if time.time() - int(last or 0) >= delay:
        runtime.enqueue(
            queue, {"periodic": True}, idempotency_key=PERIODIC_KEY,
        )


def run_periodic_job_loop(
    queue: str,
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float,
    max_work: int | None = None,
) -> int:
    """Drive one periodic queue through JobRuntime (no bespoke claim loop)."""
    from polyopus.platform.db.connection import connect_runtime
    from polyopus.platform.jobs import JobRuntime

    owner = f"{queue}:{os.getpid()}:{threading.get_ident()}"
    total_work = 0
    conn: sqlite3.Connection | None = None
    runtime: JobRuntime | None = None
    try:
        while not stop.is_set() and (
            max_work is None or total_work < max_work
        ):
            try:
                if conn is None:
                    conn = connect_runtime(db_path_factory())
                    runtime = JobRuntime(conn, owner=owner)
                    register_periodic_handlers(runtime, only=(queue,))
                assert runtime is not None
                _ensure_periodic_job(runtime, queue, poll_seconds)
                outcome = runtime.run_one(queue=queue)
                if outcome is None:
                    _ensure_periodic_job(runtime, queue, poll_seconds)
                    outcome = runtime.run_one(queue=queue)
                if outcome is None:
                    stop.wait(poll_seconds)
                    continue
                work = 0
                if outcome == "done":
                    work = _result_work(_latest_periodic_row(conn, queue))
                if work > 0:
                    total_work += work
                    stop.wait(0)
                    continue
                stop.wait(poll_seconds)
            except Exception as exc:  # noqa: BLE001 - runner must survive
                tlog.log(
                    logger, 40, "loop_job_runner_error",
                    queue=queue, error=str(exc),
                )
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                conn = None
                runtime = None
                stop.wait(poll_seconds)
    finally:
        if conn is not None:
            conn.close()
    return total_work


__all__ = [
    "PERIODIC_BY_LOOP",
    "PERIODIC_BY_QUEUE",
    "PERIODIC_KEY",
    "PERIODIC_SPECS",
    "PeriodicSpec",
    "register_periodic_handlers",
    "registered_queues",
    "run_periodic_job_loop",
]

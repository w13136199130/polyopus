"""Queue-driven turn worker (P0-02 state machine).

`turns.status='queued'` IS the queue. A claim is a single atomic UPDATE from
`queued` to `running` (no intermediate `picking` state). Every failure path
ends in a terminal `turns.status` (`failed`/`cancelled`) or `waiting_approval`
so one bad turn can never block the queue or spin the worker.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from pathlib import Path
from sqlite3 import Connection

from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.platform.telemetry import log as tlog
from polyopus.platform.telemetry import tracing

logger = tlog.get_logger("polyopus.worker")

POLL_SECONDS = 0.2
ACTIVE_BACKOFF_SECONDS = 0.5
SWEEP_SECONDS = 25.0
# O-01: process-unique executor identity (never the shared literal "worker").
_EXECUTOR_ID = lease.new_executor_id("turn-worker")
# O-18: turns currently executing in this process (for graceful shutdown).
_ACTIVE_LOCK = threading.Lock()
_ACTIVE_TURNS: dict[str, str] = {}


def active_turn_ids() -> list[str]:
    with _ACTIVE_LOCK:
        return sorted(_ACTIVE_TURNS)


def active_turn_owners() -> dict[str, str]:
    with _ACTIVE_LOCK:
        return dict(_ACTIVE_TURNS)


def _workspace() -> Path:
    from polyopus.config import load_settings

    path = load_settings().workspace_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


# Statuses that keep a thread busy: a queued turn on the same thread must
# wait until the active turn reaches a terminal state (O-04).
ACTIVE_TURN_STATUSES = (
    "running", "cancel_requested", "waiting_approval", "waiting_children",
)
_ACTIVE_SQL = (
    "('running', 'cancel_requested', 'waiting_approval', 'waiting_children')"
)


def claim_next(conn: Connection) -> str | None:
    """Atomically claim the oldest eligible queued turn.

    A thread runs at most one turn at a time: queued turns whose thread has a
    running/cancel_requested/waiting_approval turn stay queued, and other
    threads' turns can still be claimed. Exception (ticket S8): on system-owned
    execution threads a waiting_approval turn yields to a queued human
    follow-up, which then wakes the parked ticket.
    """
    from polyopus.platform.db.tx import transaction

    with transaction(conn):
        from polyopus.platform.db.dialect import (
            POSTGRESQL,
            dialect_of_connection,
        )

        # Lock the thread row before choosing a queued turn. The partial
        # unique index prevents two running turns, while this lock makes
        # waiting_approval + human follow-up (S8) safe too: two claimers can
        # never both pass the NOT EXISTS check for the same thread.
        lock_clause = (
            " FOR UPDATE OF th SKIP LOCKED"
            if dialect_of_connection(conn) == POSTGRESQL else ""
        )
        row = conn.execute(
            "SELECT t.turn_id, t.thread_id FROM turns t"
            " JOIN threads th ON th.tenant_id = t.tenant_id"
            " AND th.thread_id = t.thread_id"
            " WHERE t.status = 'queued'"
            " AND NOT EXISTS ("
            "   SELECT 1 FROM turns b JOIN threads bt"
            "     ON bt.tenant_id = b.tenant_id AND bt.thread_id = b.thread_id"
            "    WHERE b.thread_id = t.thread_id"
            "     AND b.turn_id != t.turn_id"
            f"     AND b.status IN {_ACTIVE_SQL}"
            # S8: a human follow-up on a ticket's system-owned execution
            # thread must run while the parked assignment waits for approval.
            "     AND NOT (bt.owner_id = 'system' AND b.status = 'waiting_approval')"
            " )"
            # O-15 tenant fairness: prefer tenants with fewer active turns;
            # ties rotate away from the tenant served most recently.
            " ORDER BY ("
            "   SELECT COUNT(*) FROM turns r WHERE r.tenant_id = t.tenant_id"
            f"    AND r.status IN {_ACTIVE_SQL}"
            " ) ASC,"
            " COALESCE(("
            "   SELECT MAX(x.updated_at) FROM turns x"
            "    WHERE x.tenant_id = t.tenant_id"
            " ), 0) ASC,"
            " t.id ASC LIMIT 1"
            + lock_clause
        ).fetchone()
        if row is None:
            return None
        turn_id = str(row["turn_id"])
        thread_id = str(row["thread_id"])
        cur = conn.execute(
            "UPDATE turns SET status = 'running',"
            " started_at = COALESCE(started_at, CAST(strftime('%s','now') AS INTEGER)),"
            " updated_at = CAST(strftime('%s','now') AS INTEGER)"
            " WHERE turn_id = ? AND status = 'queued'"
            " AND NOT EXISTS ("
            "   SELECT 1 FROM turns b JOIN threads bt"
            "     ON bt.tenant_id = b.tenant_id AND bt.thread_id = b.thread_id"
            "    WHERE b.thread_id = ? AND b.turn_id != ?"
            f"     AND b.status IN {_ACTIVE_SQL}"
            "     AND NOT (bt.owner_id = 'system' AND b.status = 'waiting_approval')"
            " )",
            (turn_id, thread_id, turn_id),
        )
        if cur.rowcount == 1:
            return turn_id
        from polyopus.platform.observability import metrics

        metrics.duplicate_claim("turn")
        return None


def process_one(
    conn: Connection, turn_id: str, *, owner: str | None = None,
) -> str:
    from polyopus.workers import engine
    from polyopus.workers.turn_checkpoint import fail_turn

    try:
        with tracing.span("turn.run", turn_id=turn_id):
            result = asyncio.run(
                engine.run_turn(
                    conn, EventStore(conn), turn_id,
                    owner=owner or _EXECUTOR_ID,
                    config=engine.EngineConfig(
                        chunk_words=2, workspace=_workspace(),
                        workspace_scoped=True, durable_subagents=True,
                    ),
                )
            )
            _advance_plan_after_turn(conn, turn_id)
            _maybe_auto_dispatch(conn, turn_id)
            return result
    except lease.LeaseLost as exc:
        # Another worker owns this run now; do not fail its turn.
        tlog.log(logger, 30, "turn.lease_lost", turn_id=turn_id, error=str(exc))
        return "lease_lost"
    except AppError as exc:
        if exc.normalized_code() == "THREAD_TURN_ACTIVE":
            raise
        # run_turn normally finalized the turn already; make sure a bug in
        # early-setup failure cannot leave it `running`.
        fail_turn(
            conn, EventStore(conn), turn_id,
            code=exc.normalized_code(), message=exc.message or str(exc),
        )
        _advance_plan_after_turn(conn, turn_id)
        return "failed"
    except Exception as exc:  # noqa: BLE001 - one failed turn must not kill loop
        fail_turn(
            conn, EventStore(conn), turn_id,
            code="INTERNAL_ERROR", message=str(exc),
        )
        _advance_plan_after_turn(conn, turn_id)
        return "failed"


def _advance_plan_after_turn(conn: Connection, turn_id: str) -> None:
    """P1-02: a finished plan task turn advances its plan execution."""
    try:
        from polyopus.domains.plans import service as plan_service

        row = conn.execute(
            "SELECT tenant_id FROM turns WHERE turn_id = ?", (turn_id,),
        ).fetchone()
        if row is None:
            return
        plan_service.advance_after_turn(
            conn, EventStore(conn), tenant_id=str(row[0]), turn_id=turn_id,
        )
    except Exception as exc:  # noqa: BLE001 - a plan advance must not kill a turn
        tlog.log(logger, 30, "plan_advance_failed", turn_id=turn_id, error=str(exc))


def _maybe_auto_dispatch(conn: Connection, turn_id: str) -> None:
    """P1-04: opt-in auto-dispatch runs once on a completed human Act turn."""
    try:
        from polyopus.domains.orchestration import auto_dispatch

        row = conn.execute(
            "SELECT t.tenant_id, t.thread_id, t.status, t.mode, t.plan_id,"
            " th.owner_id FROM turns t JOIN threads th"
            " ON th.tenant_id = t.tenant_id AND th.thread_id = t.thread_id"
            " WHERE t.turn_id = ?",
            (turn_id,),
        ).fetchone()
        if row is None:
            return
        if (
            str(row["status"]) != "completed"
            or str(row["mode"] or "act") != "act"
            or (row["plan_id"] and str(row["plan_id"]))
            or str(row["owner_id"] or "") == "system"
        ):
            return
        run = conn.execute(
            "SELECT run_id FROM runs WHERE turn_id = ?"
            " ORDER BY attempt DESC, id DESC LIMIT 1",
            (turn_id,),
        ).fetchone()
        message = conn.execute(
            "SELECT content FROM messages WHERE turn_id = ? AND role = 'user'"
            " ORDER BY seq LIMIT 1",
            (turn_id,),
        ).fetchone()
        if run is None or message is None:
            return
        auto_dispatch.maybe_dispatch(
            conn, EventStore(conn), tenant_id=str(row["tenant_id"]),
            thread_id=str(row["thread_id"]), turn_id=turn_id,
            run_id=str(run["run_id"]), owner_id=str(row["owner_id"]),
            content=str(message["content"] or ""), workspace=_workspace(),
        )
    except Exception as exc:  # noqa: BLE001 - routing must not fail a turn
        tlog.log(logger, 30, "auto_dispatch_failed", turn_id=turn_id, error=str(exc))


def _recover_once(
    conn: Connection, executor_id: str | None = None,
) -> None:
    """Requeue/close runs whose lease expired or turns left orphaned."""
    from polyopus.workers.recovery import recover_expired

    try:
        recover_expired(
            conn, EventStore(conn),
            owner=f"{executor_id or _EXECUTOR_ID}:sweep",
        )
    except Exception as exc:  # noqa: BLE001 - recovery must not crash the loop
        tlog.log(logger, 30, "worker_recovery_failed", error=str(exc))
    try:
        from polyopus.domains.plans import service as plan_service

        plan_service.advance_active_executions(conn, EventStore(conn))
    except Exception as exc:  # noqa: BLE001 - plan sweep must not crash the loop
        tlog.log(logger, 30, "plan_advance_failed", error=str(exc))


def run_worker_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
    max_turns: int | None = None,
    sweep_seconds: float = SWEEP_SECONDS,
    executor_id: str | None = None,
) -> int:
    """Process queued turns until stopped (or max_turns reached).

    Recovery runs on startup and periodically (every ``sweep_seconds``) so
    expired leases and orphaned turns heal without a process restart.
    ``executor_id`` gives each concurrent worker thread its own lease identity.
    Returns how many turns were driven. Failures on one turn are terminalized
    and never kill the loop.
    """
    from polyopus.domains.storage import barrier as migration_barrier
    from polyopus.platform.db.connection import connect_runtime

    exec_id = executor_id or _EXECUTOR_ID
    processed = 0
    conn: Connection | None = None
    last_sweep: float | None = None
    sweep_every = max(0.01, float(sweep_seconds))
    while not stop.is_set() and (max_turns is None or processed < max_turns):
        try:
            if conn is None:
                conn = connect_runtime(db_path_factory())
                last_sweep = None
            if migration_barrier.any_active_barrier(conn) is not None:
                stop.wait(poll_seconds)
                continue
            now_sweep = time.monotonic()
            if last_sweep is None or now_sweep - last_sweep >= sweep_every:
                _recover_once(conn, exec_id)
                last_sweep = now_sweep
            turn_id = claim_next(conn)
            if turn_id is None:
                stop.wait(poll_seconds)
                continue
            started = time.perf_counter()
            with _ACTIVE_LOCK:
                _ACTIVE_TURNS[turn_id] = exec_id
            try:
                try:
                    result = process_one(conn, turn_id, owner=exec_id)
                except AppError as exc:
                    if exc.normalized_code() == "THREAD_TURN_ACTIVE":
                        # Another worker owns the active run; back off instead
                        # of spinning, and leave that turn's state alone.
                        stop.wait(ACTIVE_BACKOFF_SECONDS)
                        continue
                    raise
            finally:
                with _ACTIVE_LOCK:
                    _ACTIVE_TURNS.pop(turn_id, None)
            from polyopus.platform.observability import metrics

            metrics.turn_finished(result, time.perf_counter() - started)
            processed += 1
            tlog.log(logger, 20, "turn.processed", turn_id=turn_id, result=result)
        except AppError as exc:
            tlog.log(logger, 30, "turn.skipped", error=exc.normalized_code(),
                     message=exc.message)
            stop.wait(poll_seconds)
        except Exception as exc:  # noqa: BLE001 - the loop must survive
            tlog.log(logger, 40, "worker_error", error=str(exc))
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
                conn = None
            stop.wait(poll_seconds)
    if conn is not None:
        conn.close()
    return processed


MAX_WORKER_CONCURRENCY = 32


def start_embedded(
    db_path_factory: Callable[[], Path], *, concurrency: int = 1,
) -> threading.Event:
    """Serve's dual role: N turn worker threads next to the API process.

    Each thread gets its own executor identity so leases and logs attribute
    work unambiguously; the per-thread-serialization rule in ``claim_next``
    keeps one thread's turns ordered while other threads run in parallel.
    """
    stop = threading.Event()
    workers = max(1, min(MAX_WORKER_CONCURRENCY, int(concurrency)))
    for index in range(workers):
        name = "turn-worker" if workers == 1 else f"turn-worker-{index + 1}"
        thread = threading.Thread(
            target=run_worker_loop,
            args=(db_path_factory,),
            kwargs={
                "stop": stop,
                "executor_id": lease.new_executor_id(name),
            },
            name=name,
            daemon=True,
        )
        thread.start()
    return stop

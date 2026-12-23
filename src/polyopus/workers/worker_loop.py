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


def _workspace() -> Path:
    from polyopus.config import load_settings

    path = load_settings().workspace_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


def claim_next(conn: Connection) -> str | None:
    """Atomically claim the oldest queued turn by flipping it to running."""
    from polyopus.platform.db.tx import transaction

    with transaction(conn):
        row = conn.execute(
            "SELECT turn_id FROM turns WHERE status = 'queued' ORDER BY id LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        turn_id = str(row[0])
        cur = conn.execute(
            "UPDATE turns SET status = 'running',"
            " started_at = COALESCE(started_at, CAST(strftime('%s','now') AS INTEGER)),"
            " updated_at = CAST(strftime('%s','now') AS INTEGER)"
            " WHERE turn_id = ? AND status = 'queued'",
            (turn_id,),
        )
        return turn_id if cur.rowcount == 1 else None


def process_one(
    conn: Connection, turn_id: str, *, owner: str | None = None,
) -> str:
    from polyopus.workers import engine
    from polyopus.workers.turn_checkpoint import fail_turn

    try:
        with tracing.span("turn.run", turn_id=turn_id):
            return asyncio.run(
                engine.run_turn(
                    conn, EventStore(conn), turn_id,
                    owner=owner or _EXECUTOR_ID,
                    config=engine.EngineConfig(
                        chunk_words=2, workspace=_workspace(), workspace_scoped=True
                    ),
                )
            )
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
        return "failed"
    except Exception as exc:  # noqa: BLE001 - one failed turn must not kill loop
        fail_turn(
            conn, EventStore(conn), turn_id,
            code="INTERNAL_ERROR", message=str(exc),
        )
        return "failed"


def _recover_once(conn: Connection) -> None:
    """Requeue/close runs whose lease expired or turns left orphaned."""
    from polyopus.workers.recovery import recover_expired

    try:
        recover_expired(conn, EventStore(conn), owner=f"{_EXECUTOR_ID}:sweep")
    except Exception as exc:  # noqa: BLE001 - recovery must not crash the loop
        tlog.log(logger, 30, "worker_recovery_failed", error=str(exc))


def run_worker_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
    max_turns: int | None = None,
    sweep_seconds: float = SWEEP_SECONDS,
) -> int:
    """Process queued turns until stopped (or max_turns reached).

    Recovery runs on startup and periodically (every ``sweep_seconds``) so
    expired leases and orphaned turns heal without a process restart.
    Returns how many turns were driven. Failures on one turn are terminalized
    and never kill the loop.
    """
    from polyopus.platform.db.migrator import connect

    processed = 0
    conn: Connection | None = None
    last_sweep: float | None = None
    sweep_every = max(0.01, float(sweep_seconds))
    while not stop.is_set() and (max_turns is None or processed < max_turns):
        try:
            if conn is None:
                conn = connect(db_path_factory())
                last_sweep = None
            now_sweep = time.monotonic()
            if last_sweep is None or now_sweep - last_sweep >= sweep_every:
                _recover_once(conn)
                last_sweep = now_sweep
            turn_id = claim_next(conn)
            if turn_id is None:
                stop.wait(poll_seconds)
                continue
            started = time.perf_counter()
            try:
                result = process_one(conn, turn_id)
            except AppError as exc:
                if exc.normalized_code() == "THREAD_TURN_ACTIVE":
                    # Another worker owns the active run; back off instead of
                    # spinning, and leave that run's turn state alone.
                    stop.wait(ACTIVE_BACKOFF_SECONDS)
                    continue
                raise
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


def start_embedded(db_path_factory: Callable[[], Path]) -> threading.Event:
    """Serve's dual role: one worker thread next to the API process."""
    stop = threading.Event()
    thread = threading.Thread(
        target=run_worker_loop,
        args=(db_path_factory,),
        kwargs={"stop": stop},
        name="turn-worker",
        daemon=True,
    )
    thread.start()
    return stop

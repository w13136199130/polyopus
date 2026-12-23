"""Scheduler loop (V05-14): the fourth embedded worker.

Polls `cron_jobs` on DB time and fires due jobs through intake (ADR-004).
All timing decisions live in `domains/intake/schedule.py::run_due` — this
loop only owns the poll cadence and survival, exactly like ticket_loop.
DB time + the CAS claim inside run_due make a second scheduler harmless.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

from polyopus.domains.intake import schedule
from polyopus.platform.events.store import EventStore
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.scheduler")

POLL_SECONDS = 1.0


def scheduler_once(conn: sqlite3.Connection) -> int:
    return schedule.run_due(conn, EventStore(conn))


def run_scheduler_loop(
    db_path_factory: Callable[[], Path], *, stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
) -> int:
    """Run scheduler ticks through JobRuntime (O-10b)."""
    from polyopus.workers import loop_jobs

    return loop_jobs.run_periodic_job_loop(
        "scheduler.tick", db_path_factory, stop=stop,
        poll_seconds=poll_seconds,
    )


def start_embedded(db_path_factory: Callable[[], Path]) -> threading.Event:
    stop = threading.Event()
    thread = threading.Thread(
        target=run_scheduler_loop,
        args=(db_path_factory,),
        kwargs={"stop": stop},
        name="scheduler-worker",
        daemon=True,
    )
    thread.start()
    return stop

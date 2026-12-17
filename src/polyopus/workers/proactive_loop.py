"""Proactive care worker: checks due triggers and delivers in-app messages.

Every enabled per-user/per-expert setting is evaluated at a short cadence.
Delivery creates a real assistant message, so the chat list and notifications
are the observable result; the loop never reports a send that did not happen.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

from polyopus.domains.proactive import service as proactive
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.proactive")
POLL_SECONDS = 30.0


def run_proactive_loop(
    db_path_factory: Callable[[], Path], *, stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
) -> int:
    from polyopus.platform.db.migrator import connect

    sent = 0
    conn: sqlite3.Connection | None = None
    while not stop.is_set():
        try:
            if conn is None:
                conn = connect(db_path_factory())
            from polyopus.platform.db.worker_lease import hold

            with hold(conn, "proactive", ttl=120) as leader:
                count = proactive.proactive_once(conn) if leader else 0
            if count:
                sent += count
                continue
            stop.wait(poll_seconds)
        except Exception as exc:  # noqa: BLE001 - the loop must survive
            tlog.log(logger, 40, "proactive_worker_error", error=str(exc))
            conn = None
            stop.wait(poll_seconds)
    if conn is not None:
        conn.close()
    return sent


def start_embedded(db_path_factory: Callable[[], Path]) -> threading.Event:
    stop = threading.Event()
    thread = threading.Thread(
        target=run_proactive_loop,
        args=(db_path_factory,),
        kwargs={"stop": stop},
        name="proactive-worker",
        daemon=True,
    )
    thread.start()
    return stop

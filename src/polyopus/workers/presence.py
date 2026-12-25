"""Worker-process presence leases for embedded/standalone conflict detection.

A serve process with embedded workers claims ``serve_embedded``; a standalone
``poly worker`` claims ``standalone_worker``. Each process renews its lease
periodically so the other mode can detect and warn about a duplicate worker
topology at startup. Actual work remains protected by per-loop leases and
row-level CAS claims; this presence lease is an operator warning, not a lock.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

from polyopus.platform.db.worker_lease import owner_id, release, try_acquire
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.presence")

PRESENCE_TTL_SECONDS = 60
PRESENCE_INTERVAL_SECONDS = 20.0


def run_presence_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    name: str,
    ttl: int = PRESENCE_TTL_SECONDS,
    interval: float = PRESENCE_INTERVAL_SECONDS,
) -> None:
    from polyopus.platform.db.connection import connect_runtime

    owner = owner_id(name)
    conn: sqlite3.Connection | None = None
    try:
        while not stop.is_set():
            try:
                if conn is None:
                    conn = connect_runtime(db_path_factory())
                try_acquire(conn, name, owner, ttl)
            except Exception as exc:  # noqa: BLE001 - presence must not crash serve
                tlog.log(logger, 30, "worker.presence_error", error=str(exc))
                if conn is not None:
                    conn.close()
                    conn = None
            stop.wait(interval)
    finally:
        if conn is not None:
            try:
                release(conn, name, owner)
            except sqlite3.Error:
                pass
            conn.close()


def start_presence(
    db_path_factory: Callable[[], Path],
    name: str,
    *,
    interval: float = PRESENCE_INTERVAL_SECONDS,
) -> threading.Event:
    stop = threading.Event()
    thread = threading.Thread(
        target=run_presence_loop,
        args=(db_path_factory,),
        kwargs={"stop": stop, "name": name, "interval": interval},
        name=f"presence-{name}",
        daemon=True,
    )
    thread.start()
    return stop

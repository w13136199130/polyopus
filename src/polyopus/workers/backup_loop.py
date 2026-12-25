"""Scheduled auto-backup loop (embedded in `poly serve` / `poly worker`)."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from polyopus.domains.backup import service as backup
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.backupworker")
POLL_SECONDS = 60.0


def maybe_run(
    conn: sqlite3.Connection, *,
    db_path: Path, data_dir: Path, workspace_dir: Path,
    now: int | None = None,
) -> dict[str, Any] | None:
    settings = backup.get_auto(conn)
    if not settings["autoEnabled"]:
        return None
    interval = int(settings["intervalHours"]) * 3600
    row = conn.execute(
        "SELECT MAX(created_at) FROM backups WHERE tenant_id = ? AND auto = 1"
        " AND status IN ('ready', 'restored')",
        (backup.SYSTEM,),
    ).fetchone()
    last = int(row[0]) if row is not None and row[0] is not None else 0
    current = int(now if now is not None else time.time())
    if last and current - last < interval:
        return None
    from polyopus.config import load_settings

    return backup.run_auto(
        conn, db_path=db_path, data_dir=data_dir, workspace_dir=workspace_dir,
        secret_key=getattr(settings, "secret_key", None),
        **backup.offsite_from_settings(load_settings()),
    )


def maybe_drill(
    conn: sqlite3.Connection, *,
    data_dir: Path,
    interval_days: int = 90,
    secret_key: Any | None = None,
    now: int | None = None,
) -> dict[str, Any] | None:
    """Run the in-app restore drill when due (D-19)."""
    return backup.maybe_run_drill(
        conn, data_dir=data_dir, interval_days=interval_days,
        secret_key=secret_key, now=now,
    )


def run_backup_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
) -> int:
    """Run auto-backup ticks through JobRuntime (O-10b)."""
    from polyopus.workers import loop_jobs

    return loop_jobs.run_periodic_job_loop(
        "backup.tick", db_path_factory, stop=stop,
        poll_seconds=poll_seconds,
    )


def start_embedded(db_path_factory: Callable[[], Path]) -> threading.Event:
    stop = threading.Event()
    thread = threading.Thread(
        target=run_backup_loop,
        args=(db_path_factory,),
        kwargs={"stop": stop},
        name="backup-worker",
        daemon=True,
    )
    thread.start()
    return stop

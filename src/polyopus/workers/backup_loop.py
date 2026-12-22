"""Scheduled auto-backup loop (embedded in `poly serve` / `poly worker`)."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from polyopus.domains.backup import service as backup
from polyopus.platform.db import migrator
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


def run_backup_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
) -> int:
    from polyopus.config import load_settings

    runs = 0
    conn: sqlite3.Connection | None = None
    while not stop.is_set():
        try:
            if conn is None:
                conn = migrator.connect(db_path_factory())
            settings = load_settings()
            from polyopus.platform.db.worker_lease import hold

            with hold(conn, "backup_auto", ttl=300) as leader:
                created = maybe_run(
                    conn,
                    db_path=db_path_factory(),
                    data_dir=Path(settings.data_dir),
                    workspace_dir=Path(settings.workspace_dir),
                ) if leader else None
            if created is not None:
                runs += 1
                tlog.log(
                    logger, 20, "backup.auto_created",
                    backup_id=created.get("backupId"),
                )
        except Exception as exc:  # noqa: BLE001 - scheduler must survive
            tlog.log(logger, 40, "backup.auto_failed", error=str(exc))
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
                conn = None
        stop.wait(poll_seconds)
    if conn is not None:
        conn.close()
    return runs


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

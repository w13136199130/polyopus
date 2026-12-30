"""Embedded data-job worker: run export/purge jobs + audit retention (V1-06)."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path

from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.data_jobs")
POLL_SECONDS = 0.5
RETENTION_INTERVAL = 86400


def _data_dir() -> Path:
    from polyopus.config import load_settings

    path = Path(load_settings().data_dir).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _workspace_dir() -> Path:
    from polyopus.config import load_settings

    return Path(load_settings().workspace_dir).resolve()


_last_purge_at = 0.0
_last_report_reconcile_at = 0.0
REPORT_RECONCILE_INTERVAL = 5.0


def _retention_tick(conn: sqlite3.Connection) -> None:
    global _last_purge_at
    now = time.time()
    if now - _last_purge_at < RETENTION_INTERVAL:
        return
    from polyopus.config import load_settings
    from polyopus.domains.audit import service as audit
    from polyopus.platform.events import retention as event_retention

    settings = load_settings()
    audit.purge_expired(
        conn,
        retention_days=int(settings.audit_retention_days),
    )
    event_retention.run_scheduled_retention(
        conn,
        data_dir=Path(settings.data_dir),
        event_retention_days=int(settings.event_retention_days),
        tool_call_retention_days=int(settings.tool_call_retention_days),
    )
    _last_purge_at = now


def _reports_tick(conn: sqlite3.Connection) -> None:
    """P1-09: settle cancelled/crashed report extraction runs periodically."""
    global _last_report_reconcile_at
    now = time.time()
    if now - _last_report_reconcile_at < REPORT_RECONCILE_INTERVAL:
        return
    from polyopus.domains.reports import service as reports

    try:
        reports.reconcile_runs(conn)
    except Exception as exc:  # noqa: BLE001 - tick must survive
        tlog.log(logger, 30, "report_reconcile_failed", error=str(exc))
    _last_report_reconcile_at = now


def _tick(conn: sqlite3.Connection) -> None:
    _reports_tick(conn)
    _retention_tick(conn)


def run_data_jobs_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
    data_dir_factory: Callable[[], Path] | None = None,
    workspace_dir_factory: Callable[[], Path] | None = None,
) -> int:
    """Unified JobRuntime worker loop (+ daily audit retention tick)."""
    from polyopus.workers import jobs_loop

    del data_dir_factory, workspace_dir_factory
    return jobs_loop.run_jobs_loop(
        db_path_factory, stop=stop, poll_seconds=poll_seconds,
        queues=jobs_loop.CORE_QUEUES, on_tick=_tick,
    )


def start_embedded(
    db_path_factory: Callable[[], Path],
    *,
    workspace_dir_factory: Callable[[], Path] | None = None,
) -> threading.Event:
    stop = threading.Event()
    thread = threading.Thread(
        target=run_data_jobs_loop,
        args=(db_path_factory,),
        kwargs={"stop": stop, "workspace_dir_factory": workspace_dir_factory},
        name="data-jobs-worker",
        daemon=True,
    )
    thread.start()
    return stop

"""Durable async intake worker (P1-08).

Sources with model-based assessment cannot finish inside the webhook HTTP
request budget. The webhook endpoint persists the trigger and returns 202;
this loop picks `disposition='pending'` triggers, holds a DB lease so two
processes never process the same trigger, and runs the normal Gate/assessment/
ticket pipeline. A crash leaves the trigger pending, so the next tick retries.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

from polyopus.domains.intake import service as intake
from polyopus.platform.db.worker_lease import hold, owner_id
from polyopus.platform.events.store import EventStore
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.intake")

POLL_SECONDS = 0.5
LEASE_TTL_SECONDS = 120


def intake_once(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    limit: int = 20,
    owner: str | None = None,
) -> int:
    """Process one batch of pending triggers. Returns how many were attempted."""
    lease_owner = owner or owner_id("intake_worker")
    with hold(
        conn, "intake_worker", ttl=LEASE_TTL_SECONDS, owner=lease_owner,
    ) as acquired:
        if not acquired:
            return 0
        rows = conn.execute(
            "SELECT trigger_id, tenant_id, source_id FROM triggers"
            " WHERE disposition = 'pending' ORDER BY id LIMIT ?",
            (max(1, min(limit, 100)),),
        ).fetchall()
        processed = 0
        for row in rows:
            trigger_id = str(row["trigger_id"])
            source = conn.execute(
                "SELECT * FROM sources WHERE tenant_id = ? AND source_id = ?",
                (str(row["tenant_id"]), str(row["source_id"])),
            ).fetchone()
            if source is None:
                conn.execute(
                    "UPDATE triggers SET disposition = 'filtered'"
                    " WHERE trigger_id = ? AND disposition = 'pending'",
                    (trigger_id,),
                )
                conn.commit()
                tlog.log(logger, 30, "intake.source_missing", trigger_id=trigger_id)
                continue
            try:
                intake.process(conn, store, source, trigger_id)
                processed += 1
            except sqlite3.OperationalError as exc:
                tlog.log(
                    logger, 30, "intake.deferred",
                    trigger_id=trigger_id, error=str(exc),
                )
                break
            except Exception as exc:  # noqa: BLE001 - one bad trigger must not kill loop
                tlog.log(
                    logger, 40, "intake.failed",
                    trigger_id=trigger_id, error=str(exc),
                )
        return processed


def run_intake_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
    max_batches: int | None = None,
) -> int:
    from polyopus.platform.db.migrator import connect

    batches = 0
    conn: sqlite3.Connection | None = None
    try:
        while not stop.is_set() and (max_batches is None or batches < max_batches):
            try:
                if conn is None:
                    conn = connect(db_path_factory())
                processed = intake_once(conn, EventStore(conn))
                if processed:
                    batches += 1
                    stop.wait(0)
                    continue
            except Exception as exc:  # noqa: BLE001 - loop must survive
                tlog.log(logger, 40, "intake.loop_error", error=str(exc))
                if conn is not None:
                    conn.close()
                    conn = None
            stop.wait(poll_seconds)
    finally:
        if conn is not None:
            conn.close()
    return batches


def start_embedded(db_path_factory: Callable[[], Path]) -> threading.Event:
    stop = threading.Event()
    thread = threading.Thread(
        target=run_intake_loop,
        args=(db_path_factory,),
        kwargs={"stop": stop},
        name="intake-worker",
        daemon=True,
    )
    thread.start()
    return stop

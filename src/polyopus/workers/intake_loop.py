"""Durable async intake worker (P1-08 / O-09).

Sources with model-based assessment cannot finish inside the webhook HTTP
request budget. The webhook endpoint persists the trigger and returns 202;
this loop picks due `disposition='pending'` triggers, holds/renews a DB lease
so two processes never process the same batch, and runs the normal Gate/
assessment/ticket pipeline.

Poison triggers do not spin forever: each attempt increments `attempts`,
failures schedule exponential `next_retry_at` backoff, and after
``MAX_ATTEMPTS`` the trigger moves to the terminal `disposition='dead'` state
(replayable via ``replay_dead_triggers``).
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path

from polyopus.domains.intake import service as intake
from polyopus.platform.db.worker_lease import hold, owner_id, renew
from polyopus.platform.events.store import EventStore
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.intake")

POLL_SECONDS = 0.5
LEASE_TTL_SECONDS = 120
MAX_ATTEMPTS = 5
RETRY_BASE_SECONDS = 5.0
RETRY_MAX_SECONDS = 300.0
DEFAULT_BATCH = 10
DEAD_DISPOSITION = "dead"


def _now() -> int:
    return int(time.time())


def retry_delay(attempts: int) -> float:
    delay = float(RETRY_BASE_SECONDS) * (2 ** max(0, int(attempts) - 1))
    return float(min(float(RETRY_MAX_SECONDS), delay))


def intake_once(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    limit: int = DEFAULT_BATCH,
    owner: str | None = None,
    now: int | None = None,
) -> int:
    """Process one batch of due pending triggers. Returns how many were run."""
    lease_owner = owner or owner_id("intake_worker")
    ts = _now() if now is None else int(now)
    with hold(
        conn, "intake_worker", ttl=LEASE_TTL_SECONDS, owner=lease_owner,
    ) as acquired:
        if not acquired:
            return 0
        # Recover claims left behind by a crashed synchronous webhook request.
        conn.execute(
            "UPDATE triggers SET disposition = 'pending'"
            " WHERE disposition = 'processing' AND received_at < ?",
            (ts - 300,),
        )
        conn.commit()
        rows = conn.execute(
            "SELECT trigger_id, tenant_id, source_id FROM triggers"
            " WHERE disposition = 'pending'"
            " AND (next_retry_at IS NULL OR next_retry_at <= ?)"
            " ORDER BY id LIMIT ?",
            (ts, max(1, min(limit, 100))),
        ).fetchall()
        processed = 0
        for row in rows:
            trigger_id = str(row["trigger_id"])
            # Single-trigger claim: increments attempts atomically before work.
            claimed = conn.execute(
                "UPDATE triggers SET attempts = attempts + 1, next_retry_at = NULL"
                " WHERE trigger_id = ? AND disposition = 'pending'"
                " AND (next_retry_at IS NULL OR next_retry_at <= ?)",
                (trigger_id, ts),
            ).rowcount
            conn.commit()
            if not claimed:
                from polyopus.platform.observability import metrics

                metrics.duplicate_claim("intake")
                continue
            try:
                renew(conn, "intake_worker", lease_owner, ttl=LEASE_TTL_SECONDS)
            except sqlite3.Error:
                pass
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
                from polyopus.platform.observability import metrics

                metrics.intake_event("filtered")
                continue
            try:
                intake.process(conn, store, source, trigger_id)
                processed += 1
                from polyopus.platform.observability import metrics

                metrics.intake_event("processed")
            except sqlite3.OperationalError as exc:
                # Transient DB busy: roll back the attempt penalty and retry soon.
                conn.execute(
                    "UPDATE triggers SET attempts = MAX(attempts - 1, 0),"
                    " next_retry_at = ?, last_error = ?"
                    " WHERE trigger_id = ? AND disposition = 'pending'",
                    (ts + 1, str(exc)[:500], trigger_id),
                )
                conn.commit()
                tlog.log(
                    logger, 30, "intake.deferred",
                    trigger_id=trigger_id, error=str(exc),
                )
                break
            except Exception as exc:  # noqa: BLE001 - one bad trigger must not kill loop
                attempts = int(conn.execute(
                    "SELECT attempts FROM triggers WHERE trigger_id = ?",
                    (trigger_id,),
                ).fetchone()[0])
                error_text = str(exc)[:500]
                if attempts >= MAX_ATTEMPTS:
                    conn.execute(
                        "UPDATE triggers SET disposition = ?, next_retry_at = NULL,"
                        " last_error = ?"
                        " WHERE trigger_id = ? AND disposition = 'pending'",
                        (DEAD_DISPOSITION, error_text, trigger_id),
                    )
                    tlog.log(
                        logger, 40, "intake.dead",
                        trigger_id=trigger_id, attempts=attempts, error=error_text,
                    )
                    from polyopus.platform.observability import metrics

                    metrics.intake_event("dead")
                else:
                    delay = int(retry_delay(attempts))
                    conn.execute(
                        "UPDATE triggers SET next_retry_at = ?, last_error = ?"
                        " WHERE trigger_id = ? AND disposition = 'pending'",
                        (ts + delay, error_text, trigger_id),
                    )
                    tlog.log(
                        logger, 40, "intake.failed",
                        trigger_id=trigger_id, attempts=attempts,
                        retry_in=delay, error=error_text,
                    )
                    from polyopus.platform.observability import metrics

                    metrics.intake_event("retried")
                conn.commit()
        return processed


def replay_dead_triggers(
    conn: sqlite3.Connection, *,
    tenant_id: str | None = None,
    trigger_id: str | None = None,
    limit: int = 100,
) -> int:
    """Move dead triggers back to pending (attempts reset) for manual replay."""
    where = ["disposition = ?"]
    params: list[object] = [DEAD_DISPOSITION]
    if tenant_id is not None:
        where.append("tenant_id = ?")
        params.append(tenant_id)
    if trigger_id is not None:
        where.append("trigger_id = ?")
        params.append(trigger_id)
    rows = conn.execute(
        "SELECT trigger_id FROM triggers WHERE " + " AND ".join(where)
        + " ORDER BY id LIMIT ?",
        (*params, max(1, min(int(limit), 500))),
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE triggers SET disposition = 'pending', attempts = 0,"
            " next_retry_at = NULL, last_error = ''"
            " WHERE trigger_id = ? AND disposition = ?",
            (str(row["trigger_id"]), DEAD_DISPOSITION),
        )
    conn.commit()
    return len(rows)


def run_intake_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
    max_batches: int | None = None,
) -> int:
    """Run intake ticks through JobRuntime (O-10b)."""
    from polyopus.workers import loop_jobs

    return loop_jobs.run_periodic_job_loop(
        "intake.tick", db_path_factory, stop=stop,
        poll_seconds=poll_seconds, max_work=max_batches,
    )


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

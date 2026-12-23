"""Startup recovery for expired run leases (P0-01).

Expired runs are never replayed with the old M0 fake runner. A turn is
requeued only when a real step checkpoint exists; the next worker attempt
resumes from that checkpoint in `engine._run_turn`. Turns without a checkpoint
are closed as failed/interrupted with a `turn.finished` error so they cannot
lodge in the queue or stay `running` forever.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass

from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.recovery")

CHECKPOINT_KIND = "checkpoint"


@dataclass(frozen=True)
class Recovered:
    turn_id: str
    thread_id: str
    old_run_id: str
    new_run_id: str
    attempt: int
    from_step: int


def _checkpoint_info(conn: sqlite3.Connection, turn_id: str) -> tuple[int, int] | None:
    """Return (from_step, old_attempt) for the latest checkpoint, if any."""
    row = conn.execute(
        """
        SELECT s.output_json, r.attempt
          FROM steps s JOIN runs r ON r.run_id = s.run_id
         WHERE r.turn_id = ? AND s.kind = ?
         ORDER BY s.id DESC LIMIT 1
        """,
        (turn_id, CHECKPOINT_KIND),
    ).fetchone()
    if row is None:
        return None
    from_step = 0
    try:
        parsed = json.loads(str(row[0] or "{}"))
        if isinstance(parsed, dict):
            from_step = int(parsed.get("tool_round") or 0)
    except (TypeError, ValueError):
        pass
    return from_step, int(row[1] or 1)


def _clear_checkpoints(conn: sqlite3.Connection, turn_id: str) -> None:
    conn.execute(
        """
        DELETE FROM steps
         WHERE kind = ?
           AND run_id IN (SELECT run_id FROM runs WHERE turn_id = ?)
        """,
        (CHECKPOINT_KIND, turn_id),
    )


def recover_expired(
    conn: sqlite3.Connection,
    store: EventStore,
    owner: str,
    lease_ttl: int = 60,
    now: int | None = None,
) -> list[Recovered]:
    """Requeue checkpointed turns; fail turns that cannot be resumed safely."""
    from polyopus.platform.db.tx import transaction
    from polyopus.workers.turn_checkpoint import fail_turn

    ts = lease._now(conn, now)
    out: list[Recovered] = []

    from polyopus.domains.tools import async_control

    try:
        recovered_async = async_control.recover_orphaned_async_calls(
            conn, store, now=ts,
        )
        if recovered_async:
            tlog.log(
                logger, logging.WARNING, "async_tools.interrupted",
                count=len(recovered_async),
            )
    except Exception as exc:  # noqa: BLE001 - legacy DBs / best effort
        tlog.log(logger, 30, "async_tool_recovery_failed", error=str(exc))

    for run in lease.expired(conn, now):
        turn_id = str(run["turn_id"])
        old_run_id = str(run["run_id"])
        # CAS the expiry claim: concurrent recoveries (multiple workers or
        # startups) must only process an expired run once.
        with transaction(conn):
            claimed = conn.execute(
                "UPDATE runs SET status = 'failed', finished_at = ?,"
                " lease_owner = NULL, lease_until = NULL, lease_token = NULL"
                " WHERE run_id = ? AND status IN ('leased', 'running')"
                " AND lease_until IS NOT NULL AND lease_until < ?",
                (ts, old_run_id, ts),
            ).rowcount
        if claimed != 1:
            continue
        turn = conn.execute(
            "SELECT tenant_id, thread_id, status FROM turns WHERE turn_id = ?",
            (turn_id,),
        ).fetchone()
        if turn is None:
            continue
        tenant_id = str(turn["tenant_id"])
        thread_id = str(turn["thread_id"])
        status = str(turn["status"])
        if status in ("completed", "cancelled", "failed"):
            continue

        checkpoint = _checkpoint_info(conn, turn_id)
        if checkpoint is None:
            # No safe resume point: close the turn instead of overwriting it
            # with a fake answer or leaving it running forever.
            fail_turn(
                conn, store, turn_id,
                code="INTERNAL_ERROR",
                message="turn interrupted: no resumable checkpoint",
            )
            tlog.log(
                logger, logging.WARNING, "turn.interrupted_no_checkpoint",
                turn_id=turn_id, old_run_id=old_run_id,
            )
            continue

        from_step, old_attempt = checkpoint
        if status in ("cancel_requested", "cancelled"):
            conn.execute(
                "UPDATE turns SET status = 'cancelled', finished_at = ?, updated_at = ?"
                " WHERE turn_id = ?",
                (ts, ts, turn_id),
            )
            _clear_checkpoints(conn, turn_id)
            conn.commit()
            store.append(
                thread_id,
                "turn.finished",
                {
                    "turn_id": turn_id,
                    "run_id": old_run_id,
                    "status": "cancelled",
                    "duration_ms": 0,
                    "finish_reason": "cancelled",
                },
                tenant_id=tenant_id,
                turn_id=turn_id,
                run_id=old_run_id,
            )
            continue

        # Requeue the turn; the next engine attempt loads the checkpoint and
        # emits turn.resumed itself.
        conn.execute(
            "UPDATE turns SET status = 'queued', updated_at = ?"
            " WHERE turn_id = ? AND status NOT IN ('completed', 'cancelled', 'failed')",
            (ts, turn_id),
        )
        conn.commit()
        tlog.log(
            logger, logging.WARNING, "run.recovered",
            turn_id=turn_id, old_run_id=old_run_id,
            attempt=old_attempt + 1, from_step=from_step,
        )
        out.append(
            Recovered(
                turn_id=turn_id,
                thread_id=thread_id,
                old_run_id=old_run_id,
                new_run_id="",
                attempt=old_attempt + 1,
                from_step=from_step,
            )
        )
    return out


def recover_and_resume(
    conn: sqlite3.Connection,
    store: EventStore,
    owner: str,
    delay: float = 0.0,
    lease_ttl: int = 60,
    now: int | None = None,
) -> list[Recovered]:
    """Requeue expired checkpointed turns and drive them with the real engine."""
    from polyopus.workers import worker_loop

    recovered = recover_expired(
        conn, store, owner, lease_ttl=lease_ttl, now=now
    )
    for item in recovered:
        if delay:
            time.sleep(delay)
        worker_loop.process_one(conn, item.turn_id)
    return recovered

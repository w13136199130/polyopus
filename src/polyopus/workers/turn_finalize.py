"""Turn finalization: cancellation and completion cleanup (P1-09).

Extracted from ``workers/engine.py`` so both normal turns and approval
resumes can close a run through the same path.
"""

from __future__ import annotations

import sqlite3

from polyopus.domains.conversations import runs
from polyopus.platform.events import projection
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.workers.engine_common import _now, _set_turn_status
from polyopus.workers.engine_context import _record_usage
from polyopus.workers.turn_checkpoint import (
    _clear_checkpoints,
    _message_blocks,
    _StreamState,
)


def _cancel_turn(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    state: _StreamState,
    message_id: str,
    model: str,
    owner: str | None = None,
    lease_token: str | None = None,
) -> None:
    """Close a turn that was cancelled while streaming or delegating."""
    projection.apply(
        conn,
        store.append(
            thread_id,
            "message.failed",
            {
                "message_id": message_id,
                "blocks": _message_blocks(state),
                "reason": "cancelled",
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        ),
    )
    _record_usage(
        conn, store, tenant_id=tenant_id, thread_id=thread_id,
        turn_id=turn_id, model=model,
        input_tokens=state.input_tokens, output_tokens=state.output_tokens,
        cached_tokens=state.cached_tokens,
        first_token_ms=state.first_token_ms,
    )
    _finish(
        conn, store, tenant_id=tenant_id, thread_id=thread_id,
        turn_id=turn_id, run_id=run_id, status="cancelled",
        note="cancelled_by_human", owner=owner, lease_token=lease_token,
    )


def _finish(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    status: str,
    note: str | None = None,
    owner: str | None = None,
    lease_token: str | None = None,
) -> None:
    if owner is not None:
        lease.assert_owned(conn, run_id, owner=owner, token=lease_token)
    now = _now()
    try:
        from polyopus.domains.conversations import steer as steer_svc

        steer_svc.reject_pending(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, reason=f"turn_{status}",
        )
    except Exception:  # noqa: BLE001 - cleanup must never block finalization
        pass
    # events are the truth: append turn.finished BEFORE flipping row status,
    # so no reader can observe status=completed without the terminal event.
    store.append(
        thread_id,
        "turn.finished",
        {
            "turn_id": turn_id,
            "run_id": run_id,
            "status": status,
            "duration_ms": 0,
            "finish_reason": "cancelled" if status == "cancelled" else "stop",
        },
        tenant_id=tenant_id,
        turn_id=turn_id,
        run_id=run_id,
    )
    if owner is not None:
        sql = (
            "UPDATE runs SET status = ?, finished_at = ?, lease_owner = NULL, "
            "lease_until = NULL, lease_token = NULL"
            " WHERE run_id = ? AND lease_owner = ?"
        )
        params: list[object] = [status, now, run_id, owner]
        if lease_token is not None:
            sql += " AND lease_token = ?"
            params.append(lease_token)
        updated = conn.execute(sql, tuple(params)).rowcount
        if updated != 1:
            raise lease.LeaseLost(f"run {run_id} lost its lease before finish")
    else:
        conn.execute(
            "UPDATE runs SET status = ?, finished_at = ?, lease_owner = NULL, "
            "lease_until = NULL, lease_token = NULL WHERE run_id = ?",
            (status, now, run_id),
        )
    lease.stop_heartbeat(run_id, lease_token)
    _set_turn_status(conn, turn_id, status, now)
    _clear_checkpoints(conn, turn_id)
    # Whatever run closes here spent the turn's retry directive: it either
    # re-executed the step or was cancelled before it could.
    runs.clear_retry(conn, turn_id=turn_id)
    _ = note  # reserved for richer finish payloads
    if status == "completed":
        # V05-11 (S8): a completed HUMAN-message turn on a parked ticket's
        # execution thread re-queues the ticket. Auto/approval turns are
        # filtered out inside (re-running them would loop into the same
        # pause); plain chat threads no-op; the wake itself never raises.
        from polyopus.domains.tickets import service as tickets

        tickets.wake_thread_ticket(conn, store, thread_id, turn_id)

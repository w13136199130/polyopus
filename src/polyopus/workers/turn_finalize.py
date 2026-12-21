"""Turn finalization: cancellation and completion cleanup (P1-09).

Extracted from ``workers/engine.py`` so both normal turns and approval
resumes can close a run through the same path.
"""

from __future__ import annotations

import sqlite3

from polyopus.platform.events import projection
from polyopus.platform.events.store import EventStore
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
        note="cancelled_by_human",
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
) -> None:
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
    conn.execute(
        "UPDATE runs SET status = ?, finished_at = ?, lease_owner = NULL, "
        "lease_until = NULL WHERE run_id = ?",
        (status, now, run_id),
    )
    _set_turn_status(conn, turn_id, status, now)
    _clear_checkpoints(conn, turn_id)
    _ = note  # reserved for richer finish payloads
    if status == "completed":
        # V05-11 (S8): a completed HUMAN-message turn on a parked ticket's
        # execution thread re-queues the ticket. Auto/approval turns are
        # filtered out inside (re-running them would loop into the same
        # pause); plain chat threads no-op; the wake itself never raises.
        from polyopus.domains.tickets import service as tickets

        tickets.wake_thread_ticket(conn, store, thread_id, turn_id)

"""Turn step checkpoints, message serialization and failure finalization.

Extracted from ``workers/engine.py`` (P1-09) without behavior changes so the
turn engine keeps only orchestration and the checkpoint logic can be tested
independently.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any

from polyopus.domains.conversations import runs
from polyopus.kernel.models import gateway as gateway_types
from polyopus.platform.events import projection
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease


def _now() -> int:
    return int(time.time())


@dataclass
class _StreamState:
    text: str = ""
    reasoning: str = ""
    index: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cached_write_tokens: int = 0
    first_token_ms: int | None = None
    finish_reason: str = ""
    model_rounds: int = 0
    started: float = field(default_factory=time.monotonic)


def _message_blocks(state: _StreamState) -> list[dict[str, object]]:
    """Persist thinking separately from the answer (UI renders it collapsed)."""
    blocks: list[dict[str, object]] = []
    if state.reasoning.strip():
        blocks.append({"type": "reasoning", "text": state.reasoning})
    blocks.append({"type": "text", "text": state.text})
    return blocks


# ---- step checkpoint (P0-01) -------------------------------------------------

CHECKPOINT_KIND = "checkpoint"
CHECKPOINT_IDX_BASE = runs.CHECKPOINT_IDX_BASE
LEASE_TTL_SECONDS = 60
HEARTBEAT_INTERVAL_SECONDS = 15.0


# Message (de)serialization lives in the conversations domain so the replay
# a single-step retry is built from and the worker checkpoint share one form.
_serialize_messages = runs.serialize_messages
_deserialize_messages = runs.deserialize_messages


def tail_start_of(checkpoint: dict[str, Any]) -> int | None:
    """Where a checkpointed run's own tool exchange begins in its messages.

    ``None`` for checkpoints written before the index was recorded; such a
    run stores no replay rather than guessing where history ends."""
    raw = checkpoint.get("tail_start")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return None
    return raw


def _serialize_calls(calls: list[gateway_types.ToolCallDelta]) -> list[dict[str, str]]:
    return [
        {"id": call.id, "name": call.name, "arguments_json": call.arguments_json}
        for call in calls
    ]


def _deserialize_calls(raw: object) -> list[gateway_types.ToolCallDelta]:
    out: list[gateway_types.ToolCallDelta] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        out.append(gateway_types.ToolCallDelta(
            id=str(item.get("id") or ""),
            name=str(item.get("name") or ""),
            arguments_json=str(item.get("arguments_json") or "{}"),
        ))
    return out


def _serialize_state(state: _StreamState) -> dict[str, object]:
    return {
        "text": state.text,
        "reasoning": state.reasoning,
        "index": state.index,
        "input_tokens": state.input_tokens,
        "output_tokens": state.output_tokens,
        "cached_tokens": state.cached_tokens,
        "cached_write_tokens": state.cached_write_tokens,
        "first_token_ms": state.first_token_ms,
        "finish_reason": state.finish_reason,
        "model_rounds": state.model_rounds,
    }


def _restore_state(raw: object) -> _StreamState:
    data = raw if isinstance(raw, dict) else {}
    return _StreamState(
        text=str(data.get("text") or ""),
        reasoning=str(data.get("reasoning") or ""),
        index=int(data.get("index") or 0),
        input_tokens=int(data.get("input_tokens") or 0),
        output_tokens=int(data.get("output_tokens") or 0),
        cached_tokens=int(data.get("cached_tokens") or 0),
        cached_write_tokens=int(data.get("cached_write_tokens") or 0),
        finish_reason=str(data.get("finish_reason") or ""),
        model_rounds=int(data.get("model_rounds") or 0),
        first_token_ms=(
            int(data["first_token_ms"])
            if isinstance(data.get("first_token_ms"), int) else None
        ),
    )


def _save_checkpoint(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    turn_id: str,
    run_id: str,
    messages: list[gateway_types.ChatMessage],
    state: _StreamState,
    tool_round: int,
    delegations: int,
    message_id: str,
    model_in_flight: bool,
    pending_calls: list[gateway_types.ToolCallDelta],
    batch_in_flight: bool,
    owner: str | None = None,
    lease_token: str | None = None,
    tail_start: int | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    if owner is not None:
        lease.assert_owned(conn, run_id, owner=owner, token=lease_token)
    payload = {
        "v": 1,
        "turn_id": turn_id,
        "run_id": run_id,
        "messages": _serialize_messages(messages),
        "state": _serialize_state(state),
        "tool_round": tool_round,
        "delegations": delegations,
        "message_id": message_id,
        "model_in_flight": model_in_flight,
        "pending_calls": _serialize_calls(pending_calls),
        "batch_in_flight": batch_in_flight,
        # Index where this run's own exchange begins: a resumed run inherits
        # it so the replay it stores at the end covers the whole exchange.
        "tail_start": tail_start,
    }
    if extra:
        payload.update(extra)
    now = _now()
    row = conn.execute(
        "SELECT COALESCE(MAX(idx), ?) + 1 FROM steps WHERE run_id = ?",
        (CHECKPOINT_IDX_BASE - 1, run_id),
    ).fetchone()
    idx = max(CHECKPOINT_IDX_BASE, int(row[0]) if row else CHECKPOINT_IDX_BASE)
    conn.execute(
        """
        INSERT INTO steps
          (tenant_id, step_id, run_id, idx, kind, status, input_json,
           output_json, started_at, finished_at)
        VALUES (?, ?, ?, ?, ?, 'completed', NULL, ?, ?, ?)
        ON CONFLICT(step_id) DO UPDATE SET
          tenant_id = excluded.tenant_id,
          run_id = excluded.run_id,
          idx = excluded.idx,
          kind = excluded.kind,
          status = excluded.status,
          input_json = excluded.input_json,
          output_json = excluded.output_json,
          started_at = excluded.started_at,
          finished_at = excluded.finished_at
        """,
        (
            tenant_id,
            f"st_{run_id}_cp{idx}",
            run_id,
            idx,
            CHECKPOINT_KIND,
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            now,
            now,
        ),
    )
    if owner is not None:
        sql = (
            "UPDATE runs SET last_step_idx = ? WHERE run_id = ?"
            " AND lease_owner = ?"
        )
        params: list[object] = [idx, run_id, owner]
        if lease_token is not None:
            sql += " AND lease_token = ?"
            params.append(lease_token)
        cur = conn.execute(sql, tuple(params))
        if cur.rowcount != 1:
            conn.rollback()
            raise lease.LeaseLost(f"run {run_id} lost its lease during checkpoint")
    else:
        conn.execute(
            "UPDATE runs SET last_step_idx = ? WHERE run_id = ?",
            (idx, run_id),
        )
    conn.commit()
    if owner:
        try:
            renewed = lease.heartbeat(
                conn, run_id, owner, LEASE_TTL_SECONDS, token=lease_token,
            )
        except sqlite3.Error:
            renewed = True
        if not renewed:
            raise lease.LeaseLost(f"run {run_id} lease lost while checkpointing")


def _load_checkpoint(
    conn: sqlite3.Connection, turn_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT s.output_json
          FROM steps s JOIN runs r ON r.run_id = s.run_id
         WHERE r.turn_id = ? AND s.kind = ?
         ORDER BY s.id DESC LIMIT 1
        """,
        (turn_id, CHECKPOINT_KIND),
    ).fetchone()
    if row is None or not row[0]:
        return None
    try:
        parsed = json.loads(str(row[0]))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _clear_checkpoints(
    conn: sqlite3.Connection, turn_id: str, *, commit: bool = True,
) -> None:
    conn.execute(
        """
        DELETE FROM steps
         WHERE kind = ?
           AND run_id IN (SELECT run_id FROM runs WHERE turn_id = ?)
        """,
        (CHECKPOINT_KIND, turn_id),
    )
    if commit:
        conn.commit()


def _event_message_text(
    store: EventStore, thread_id: str, message_id: str,
) -> str:
    parts: list[str] = []
    for event in store.read(thread_id):
        if event.type != "message.delta":
            continue
        if str(event.payload.get("message_id") or "") != message_id:
            continue
        parts.append(str(event.payload.get("text") or ""))
    return "".join(parts)


def _cleanup_streaming_messages(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    reason: str,
    commit: bool = True,
) -> None:
    rows = conn.execute(
        "SELECT message_id, content FROM messages"
        " WHERE tenant_id = ? AND thread_id = ? AND turn_id = ?"
        " AND role = 'assistant' AND status = 'streaming'",
        (tenant_id, thread_id, turn_id),
    ).fetchall()
    for row in rows:
        message_id = str(row["message_id"])
        text = str(row["content"]) or _event_message_text(
            store, thread_id, message_id
        )
        event = store.append(
            thread_id,
            "message.failed",
            {
                "message_id": message_id,
                "blocks": [{"type": "text", "text": text}],
                "reason": reason,
            },
            tenant_id=tenant_id,
            turn_id=turn_id,
            commit=commit,
        )
        projection.apply(conn, event)
    if rows and commit:
        conn.commit()


def fail_turn(
    conn: sqlite3.Connection,
    store: EventStore,
    turn_id: str,
    *,
    code: str = "INTERNAL_ERROR",
    message: str = "",
    commit: bool = True,
) -> None:
    """Mark a turn and its active run failed and close its projection.

    Safe to call more than once: terminal turns are left untouched. When
    ``commit=False`` the caller owns the surrounding transaction (used by
    atomic recovery so run failure + turn transition + events land together).
    """
    turn = conn.execute(
        "SELECT tenant_id, thread_id, status FROM turns WHERE turn_id = ?",
        (turn_id,),
    ).fetchone()
    if turn is None:
        return
    status = str(turn["status"])
    if status in ("completed", "cancelled", "failed"):
        return
    tenant_id = str(turn["tenant_id"])
    thread_id = str(turn["thread_id"])
    run_row = conn.execute(
        "SELECT run_id FROM runs WHERE turn_id = ? ORDER BY attempt DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    run_id = str(run_row[0]) if run_row is not None else ""
    if run_id:
        lease.stop_heartbeat(run_id)
    now = _now()
    conn.execute(
        "UPDATE runs SET status = 'failed', finished_at = COALESCE(finished_at, ?),"
        " lease_owner = NULL, lease_until = NULL, lease_token = NULL"
        " WHERE turn_id = ? AND status IN ('leased', 'running', 'waiting')",
        (now, turn_id),
    )
    if commit:
        conn.commit()
    _cleanup_streaming_messages(
        conn, store, tenant_id=tenant_id, thread_id=thread_id,
        turn_id=turn_id, reason=code, commit=commit,
    )
    store.append(
        thread_id,
        "turn.finished",
        {
            "turn_id": turn_id,
            "run_id": run_id,
            "status": "failed",
            "duration_ms": 0,
            "finish_reason": "error",
            "error": {
                "code": code,
                "message": message or code,
                "retryable": False,
                "source": "platform",
            },
        },
        tenant_id=tenant_id,
        turn_id=turn_id,
        run_id=run_id or None,
        commit=commit,
    )
    conn.execute(
        "UPDATE turns SET status = 'failed', finished_at = ?, updated_at = ?"
        " WHERE turn_id = ? AND status NOT IN ('completed', 'cancelled', 'failed')",
        (now, now, turn_id),
    )
    if commit:
        conn.commit()
    _clear_checkpoints(conn, turn_id, commit=commit)
    # A failed run has no replay to continue from; its pending retry (if any)
    # must not be picked up by whatever run the user starts next.
    runs.clear_retry(conn, turn_id=turn_id, commit=commit)

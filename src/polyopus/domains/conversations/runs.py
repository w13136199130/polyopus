"""Run attempts, tool steps and single-step retry (G-CHAT-04).

``steps`` rows are the durable trace of a run, but a tool step keeps only the
first 500 characters of its arguments and nothing of the model context the
call sat in. Retrying one step in place needs both, so a finished run stores
a compact *replay* of its own tool exchange as a ``kind='replay'`` step: the
messages the model saw after the current user turn, plus the full arguments
and position of every executed call. A retry turns that into a
``kind='step_retry'`` directive and re-queues the turn; the engine replays
the prefix, re-executes the one call through the normal policy gate as a NEW
run and lets the model continue. The failed run and its steps stay as they
were — history is appended to, never rewritten.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, cast

from polyopus.kernel.models import gateway as gateway_types
from polyopus.kernel.tools.subagent import SUBAGENT_TOOL
from polyopus.platform.errors import AppError

REPLAY_KIND = "replay"
RETRY_KIND = "step_retry"
# Checkpoints number from here up (+1 per save); tool steps count from 1
# below it, so the two never meet on the unique (run_id, idx).
CHECKPOINT_IDX_BASE = 100_000
# Replays and directives sit far above both ranges.
REPLAY_IDX = 90_000_000
RETRY_IDX = 95_000_000
# A replay above this is dropped instead of stored truncated: an incomplete
# prefix would make the model answer from doctored context.
MAX_REPLAY_CHARS = 4_000_000
MAX_LIST_LIMIT = 500


def _now() -> int:
    return int(time.time())


def next_tool_step_idx(conn: sqlite3.Connection, run_id: str) -> int:
    """Execution-order sequence for the next tool step of a run.

    ``(run_id, idx)`` is unique. The executors used to write the round number
    as idx, so every call of a round but the last had its step overwritten —
    a round with three reads left a single row."""
    row = conn.execute(
        "SELECT COALESCE(MAX(idx), 0) + 1 FROM steps"
        " WHERE run_id = ? AND idx < ?",
        (run_id, CHECKPOINT_IDX_BASE),
    ).fetchone()
    return int(row[0]) if row is not None else 1


@dataclass(frozen=True)
class RetryPlan:
    """What the engine needs to continue a turn from one retried call."""

    source_run_id: str
    step_id: str
    call: gateway_types.ToolCallDelta
    tool_round: int
    delegations: int
    prefix: list[gateway_types.ChatMessage]
    followup: list[gateway_types.ChatMessage]
    # Replay entries of the ``followup`` results, re-indexed by the engine so
    # a later retry of the retried call restores them as well.
    followup_calls: list[dict[str, Any]]


# ---- message serialization (shared with the worker checkpoint) ------------


def serialize_messages(
    messages: list[gateway_types.ChatMessage],
) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for message in messages:
        out.append({
            "role": message.role,
            "content": message.content,
            "tool_calls": [
                {
                    "id": call.id,
                    "name": call.name,
                    "arguments_json": call.arguments_json,
                }
                for call in message.tool_calls
            ],
            "tool_call_id": message.tool_call_id,
            "reasoning_content": message.reasoning_content,
            "images": [
                {
                    "mime": image.mime,
                    "data_url": image.data_url,
                    "name": image.name,
                    "attachment_id": image.attachment_id,
                }
                for image in (getattr(message, "images", ()) or ())
            ],
        })
    return out


def deserialize_messages(raw: object) -> list[gateway_types.ChatMessage]:
    out: list[gateway_types.ChatMessage] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        tool_calls = tuple(
            gateway_types.ToolCallMessagePart(
                id=str(call.get("id") or ""),
                name=str(call.get("name") or ""),
                arguments_json=str(call.get("arguments_json") or "{}"),
            )
            for call in item.get("tool_calls") or []
            if isinstance(call, dict)
        )
        role = str(item.get("role") or "user")
        if role not in ("system", "user", "assistant", "tool"):
            role = "user"
        out.append(gateway_types.ChatMessage(
            role=cast(Any, role),
            content=str(item.get("content") or ""),
            tool_calls=tool_calls,
            tool_call_id=(
                str(item["tool_call_id"])
                if item.get("tool_call_id") is not None else None
            ),
            reasoning_content=(
                str(item["reasoning_content"])
                if item.get("reasoning_content") is not None else None
            ),
            images=tuple(
                gateway_types.VisionImage(
                    mime=str(image.get("mime") or "image/png"),
                    data_url=str(image.get("data_url") or ""),
                    name=str(image.get("name") or ""),
                    attachment_id=str(image.get("attachment_id") or ""),
                )
                for image in item.get("images") or []
                if isinstance(image, dict) and image.get("data_url")
            ),
        ))
    return out


# ---- step identity ---------------------------------------------------------


def tool_step_id(
    run_id: str, tool_round: int, call_id: str, *, delegation: bool = False,
) -> str:
    """The step id every executor writes for one tool call (single source)."""
    if delegation:
        return f"st_{run_id}_sub{call_id[-6:]}"
    return f"st_{run_id}_tool{tool_round}_{call_id[-6:]}"


def replay_call(
    *,
    run_id: str,
    call_id: str,
    internal: str,
    tool_round: int,
    call: gateway_types.ToolCallDelta,
    tail_index: int,
) -> dict[str, Any]:
    """One executed call as stored in a replay.

    ``tail_index`` is the position of the call's tool message in the run's
    own message tail; everything before it is the context the model had when
    the call's result arrived, which is exactly the prefix a retry replays.
    """
    delegation = internal == SUBAGENT_TOOL
    return {
        "stepId": tool_step_id(
            run_id, tool_round, call_id, delegation=delegation,
        ),
        "callId": call_id,
        "internal": internal,
        "wireName": call.name,
        "argumentsJson": call.arguments_json,
        "round": tool_round,
        "index": tail_index,
        "prefixLen": tail_index,
        "delegation": delegation,
    }


# ---- replay storage --------------------------------------------------------


def _runs_of_turn_marks() -> str:
    return "run_id IN (SELECT run_id FROM runs WHERE turn_id = ?)"


def _delete_kind(
    conn: sqlite3.Connection, kind: str, turn_id: str, *, commit: bool = False,
) -> None:
    conn.execute(
        f"DELETE FROM steps WHERE kind = ? AND {_runs_of_turn_marks()}",
        (kind, turn_id),
    )
    if commit:
        conn.commit()


def _write_row(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    run_id: str,
    idx: int,
    kind: str,
    step_id: str,
    input_json: str | None,
    payload: dict[str, Any],
) -> bool:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(encoded) > MAX_REPLAY_CHARS:
        return False
    now = _now()
    conn.execute(
        """
        INSERT INTO steps
          (tenant_id, step_id, run_id, idx, kind, status, input_json,
           output_json, started_at, finished_at)
        VALUES (?, ?, ?, ?, ?, 'completed', ?, ?, ?, ?)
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
        (tenant_id, step_id, run_id, idx, kind, input_json, encoded, now, now),
    )
    return True


def load_replay(conn: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    """Parsed replay of a run, or None when it stored none."""
    try:
        row = conn.execute(
            "SELECT output_json FROM steps WHERE run_id = ? AND kind = ?",
            (run_id, REPLAY_KIND),
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None or not row[0]:
        return None
    try:
        parsed = json.loads(str(row[0]))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def save_replay(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    turn_id: str,
    run_id: str,
    tail_start: int | None,
    messages: list[gateway_types.ChatMessage],
    calls: list[dict[str, Any]],
    tool_round: int,
    delegations: int = 0,
) -> bool:
    """Keep the run's own tool exchange for step retry.

    Only the latest run of a turn stays replayable, so this also drops the
    previous runs' replays and any spent retry directive. ``tail_start`` is
    the index in ``messages`` where this run's own exchange begins (the base
    context before it is rebuilt on retry, never stored). Returns False when
    nothing was stored — such a run's steps are simply not retryable.
    """
    try:
        _delete_kind(conn, REPLAY_KIND, turn_id)
        _delete_kind(conn, RETRY_KIND, turn_id)
        stored = False
        if tail_start is not None and 0 <= tail_start <= len(messages):
            stored = _write_row(
                conn, tenant_id=tenant_id, run_id=run_id, idx=REPLAY_IDX,
                kind=REPLAY_KIND, step_id=f"st_{run_id}_replay",
                input_json=None,
                payload={
                    "v": 1,
                    "turnId": turn_id,
                    "toolRound": tool_round,
                    "delegations": int(delegations),
                    "messages": serialize_messages(messages[tail_start:]),
                    "calls": list(calls),
                },
            )
        conn.commit()
        return stored
    except sqlite3.Error:
        # The replay only enables retry; a finished turn must not fail for it.
        return False


def append_replay_exchange(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    turn_id: str,
    run_id: str,
    internal: str,
    tool_round: int,
    call_id: str,
    wire_name: str,
    arguments_json: str,
    exchange: list[gateway_types.ChatMessage],
) -> bool:
    """Add the call ``resume_after_approval`` executed to the run's replay.

    That path builds its final round from the base context plus this single
    exchange, so for this call the exchange is the whole prefix — unlike the
    calls recorded by the main loop, it does not extend their tail.
    """
    try:
        replay = load_replay(conn, run_id)
        tail: list[object] = list(replay.get("messages") or []) if replay else []
        calls: list[dict[str, Any]] = list(replay.get("calls") or []) if replay else []
        entry = replay_call(
            run_id=run_id, call_id=call_id, internal=internal,
            tool_round=tool_round,
            call=gateway_types.ToolCallDelta(
                id=call_id, name=wire_name, arguments_json=arguments_json,
            ),
            tail_index=len(tail) + 1,
        )
        entry["prefixLen"] = 0
        tail.extend(serialize_messages(exchange))
        calls.append(entry)
        stored = _write_row(
            conn, tenant_id=tenant_id, run_id=run_id, idx=REPLAY_IDX,
            kind=REPLAY_KIND, step_id=f"st_{run_id}_replay", input_json=None,
            payload={
                "v": 1, "turnId": turn_id, "toolRound": tool_round,
                "delegations": int((replay or {}).get("delegations") or 0),
                "messages": tail, "calls": calls,
            },
        )
        conn.commit()
        return stored
    except sqlite3.Error:
        return False


# ---- listing ---------------------------------------------------------------


def run_turn_of(
    conn: sqlite3.Connection, *, tenant_id: str, run_id: str,
) -> tuple[str, str] | None:
    """``(turn_id, thread_id)`` of a run in the tenant, or None."""
    row = conn.execute(
        "SELECT r.turn_id, t.thread_id FROM runs r"
        " JOIN turns t ON t.turn_id = r.turn_id"
        " WHERE r.tenant_id = ? AND r.run_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    return (str(row[0]), str(row[1])) if row is not None else None


def _latest_run_id(conn: sqlite3.Connection, turn_id: str) -> str | None:
    row = conn.execute(
        "SELECT run_id FROM runs WHERE turn_id = ? ORDER BY attempt DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    return str(row[0]) if row is not None else None


def _json_object(raw: object) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(str(raw))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _int_or(value: object, default: int) -> int:
    """A stored integer, or ``default`` for anything a damaged row may hold."""
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _step_failed(stored_status: str, output: dict[str, Any] | None) -> bool:
    """Executors wrote failed tool calls as completed-with-error before the
    status was recorded truthfully; the payload still says so."""
    if stored_status == "indeterminate":
        # The side effect may or may not have happened. Retrying would risk a
        # second external effect, so this is never a retry candidate.
        return False
    return stored_status == "failed" or (
        output is not None and ("error" in output or "denied" in output)
    )


def _turn_is_settled(conn: sqlite3.Connection, turn_id: str) -> bool:
    """A completed turn that is still the thread's latest one can be re-run."""
    row = conn.execute(
        "SELECT t.status,"
        " (SELECT MAX(seq) FROM turns WHERE thread_id = t.thread_id) = t.seq"
        " FROM turns t WHERE t.turn_id = ?",
        (turn_id,),
    ).fetchone()
    return row is not None and str(row[0]) == "completed" and bool(row[1])


def list_turn_runs(
    conn: sqlite3.Connection, *, turn_id: str,
    limit: int = 100, cursor: int = 0,
) -> tuple[list[dict[str, object]], int | None]:
    """Execution attempts of a turn, oldest first; ``(items, nextCursor)``."""
    cap = max(1, min(int(limit), MAX_LIST_LIMIT))
    offset = max(0, int(cursor))
    rows = conn.execute(
        "SELECT run_id, turn_id, attempt, status, started_at, finished_at"
        " FROM runs WHERE turn_id = ? ORDER BY attempt LIMIT ? OFFSET ?",
        (turn_id, cap + 1, offset),
    ).fetchall()
    items = [
        {
            "id": row["run_id"],
            "turnId": row["turn_id"],
            "attempt": int(row["attempt"]),
            "status": row["status"],
            "startedAt": row["started_at"],
            "endedAt": row["finished_at"],
        }
        for row in rows[:cap]
    ]
    return items, (offset + cap if len(rows) > cap else None)


def list_run_steps(
    conn: sqlite3.Connection, *, tenant_id: str, run_id: str,
    limit: int = 200, cursor: int = 0,
) -> tuple[list[dict[str, object]], int | None]:
    """Tool steps of a run in execution order; ``(items, nextCursor)``.

    Only the latest run of the thread's latest completed turn carries
    ``retryable`` steps — an older run was superseded, and its call context
    is no longer what the model would continue from.
    """
    run = conn.execute(
        "SELECT turn_id FROM runs WHERE tenant_id = ? AND run_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    if run is None:
        raise AppError(
            "NOT_FOUND", details={"reason": "run_not_found", "runId": run_id},
        )
    turn_id = str(run[0])
    replayable_run = _latest_run_id(conn, turn_id) == run_id
    replay = load_replay(conn, run_id) if replayable_run else None
    by_step: dict[str, dict[str, Any]] = (
        {
            str(call.get("stepId")): call
            for call in replay.get("calls") or []
            if isinstance(call, dict) and call.get("stepId")
        }
        if replay else {}
    )
    turn_settled = bool(by_step) and _turn_is_settled(conn, turn_id)
    cap = max(1, min(int(limit), MAX_LIST_LIMIT))
    offset = max(0, int(cursor))
    rows = conn.execute(
        "SELECT step_id, run_id, idx, status, output_json, started_at,"
        " finished_at FROM steps"
        " WHERE run_id = ? AND kind = 'tool' ORDER BY idx, id LIMIT ? OFFSET ?",
        (run_id, cap + 1, offset),
    ).fetchall()
    items: list[dict[str, object]] = []
    for row in rows[:cap]:
        stored = str(row["status"])
        output = _json_object(row["output_json"])
        failed = _step_failed(stored, output)
        if failed:
            status = "failed"
        elif stored in ("started", "running"):
            status = "running"
        elif stored == "skipped":
            status = "skipped"
        else:
            status = "completed"
        call = by_step.get(str(row["step_id"]))
        error: dict[str, str] | None = None
        if failed:
            error = {
                "code": str(
                    (output or {}).get("error")
                    or ("denied" if (output or {}).get("denied") else "TOOL_FAILED")
                ),
                "message": str(
                    (output or {}).get("message")
                    or (output or {}).get("denied") or ""
                ),
            }
        items.append({
            "id": row["step_id"],
            "runId": row["run_id"],
            "idx": int(row["idx"]),
            "kind": "tool",
            "status": status,
            "startedAt": row["started_at"],
            "endedAt": row["finished_at"],
            "toolCallId": call.get("callId") if call else None,
            "toolKey": call.get("internal") if call else None,
            "error": error,
            "retryable": failed and call is not None and turn_settled,
        })
    return items, (offset + cap if len(rows) > cap else None)


# ---- single-step retry -----------------------------------------------------


def retry_plan_for(
    conn: sqlite3.Connection, *, run_id: str, step_id: str,
) -> dict[str, Any]:
    """Validate that one step can be retried and build its directive.

    Raises ``NOT_FOUND`` for an unknown step and ``CONFLICT`` (with a
    ``reason``) when the step, its run or its stored context makes a retry
    meaningless or unsafe.
    """
    step = conn.execute(
        "SELECT kind, status, output_json FROM steps"
        " WHERE run_id = ? AND step_id = ?",
        (run_id, step_id),
    ).fetchone()
    if step is None or str(step["kind"]) != "tool":
        raise AppError("NOT_FOUND", details={
            "reason": "step_not_found", "runId": run_id, "stepId": step_id,
        })
    if not _step_failed(str(step["status"]), _json_object(step["output_json"])):
        raise AppError("CONFLICT", details={
            "reason": "step_not_failed", "runId": run_id, "stepId": step_id,
        })
    turn = conn.execute(
        "SELECT turn_id FROM runs WHERE run_id = ?", (run_id,),
    ).fetchone()
    if turn is None:
        raise AppError("NOT_FOUND", details={
            "reason": "run_not_found", "runId": run_id,
        })
    turn_id = str(turn[0])
    if _latest_run_id(conn, turn_id) != run_id:
        raise AppError("CONFLICT", details={
            "reason": "run_superseded", "runId": run_id, "stepId": step_id,
        })
    unavailable = AppError("CONFLICT", details={
        "reason": "replay_unavailable", "runId": run_id, "stepId": step_id,
    })
    replay = load_replay(conn, run_id)
    if replay is None:
        raise unavailable
    calls = [c for c in replay.get("calls") or [] if isinstance(c, dict)]
    entry = next((c for c in calls if c.get("stepId") == step_id), None)
    tail = replay.get("messages")
    if entry is None or not isinstance(tail, list):
        raise unavailable
    try:
        index = int(entry["index"])
        prefix_len = int(entry.get("prefixLen", index))
        round_no = int(entry["round"])
    except (KeyError, TypeError, ValueError) as exc:
        raise unavailable from exc
    if not 0 <= prefix_len <= index < len(tail):
        raise unavailable
    # The assistant message before the result lists every call of the round;
    # the siblings that followed this one keep their original results so it
    # stays fully answered without re-running them (they may be writes).
    siblings = sorted(
        (
            s for s in calls
            if _int_or(s.get("round"), -1) == round_no
            and index < _int_or(s.get("index"), -1) < len(tail)
        ),
        key=lambda s: int(s["index"]),
    )
    followup = [tail[int(sibling["index"])] for sibling in siblings]
    latest_attempt = conn.execute(
        "SELECT MAX(attempt) FROM runs WHERE turn_id = ?", (turn_id,),
    ).fetchone()
    return {
        "v": 1,
        "turnId": turn_id,
        "sourceRunId": run_id,
        "sourceStepId": step_id,
        "nextAttempt": int(latest_attempt[0] or 0) + 1,
        "call": {
            "id": str(entry.get("callId") or ""),
            "name": str(entry.get("wireName") or ""),
            "argumentsJson": str(entry.get("argumentsJson") or "{}"),
        },
        "toolRound": round_no,
        "toolKey": str(entry.get("internal") or ""),
        "delegations": int(_int_or(replay.get("delegations"), 0)),
        "prefix": [item for item in tail[:prefix_len] if isinstance(item, dict)],
        "followup": [item for item in followup if isinstance(item, dict)],
        "followupCalls": list(siblings),
    }


def insert_retry(
    conn: sqlite3.Connection, *, tenant_id: str, plan: dict[str, Any],
) -> str:
    """Store the directive the engine consumes when the turn is picked up."""
    turn_id = str(plan["turnId"])
    source_run_id = str(plan["sourceRunId"])
    _delete_kind(conn, RETRY_KIND, turn_id)
    step_id = f"st_{source_run_id}_retry_{secrets.token_hex(4)}"
    _write_row(
        conn, tenant_id=tenant_id, run_id=source_run_id, idx=RETRY_IDX,
        kind=RETRY_KIND, step_id=step_id,
        input_json=json.dumps(
            {"stepId": plan["sourceStepId"], "runId": source_run_id},
            ensure_ascii=False,
        ),
        payload=plan,
    )
    return step_id


def load_retry_plan(
    conn: sqlite3.Connection, *, tenant_id: str, turn_id: str, attempt: int,
) -> RetryPlan | None:
    """The directive waiting for this exact attempt, or None.

    A directive left behind by a retried run that never started (the turn
    was cancelled while queued, then regenerated) names an attempt number a
    different run may reach, so a mismatch is treated as spent and removed.
    """
    row = conn.execute(
        "SELECT output_json FROM steps WHERE kind = ?"
        " AND run_id IN (SELECT run_id FROM runs"
        " WHERE tenant_id = ? AND turn_id = ?)",
        (RETRY_KIND, tenant_id, turn_id),
    ).fetchone()
    if row is None:
        return None
    plan = _json_object(row[0])
    if plan is None:
        _delete_kind(conn, RETRY_KIND, turn_id, commit=True)
        return None
    if _int_or(plan.get("nextAttempt"), -1) != int(attempt):
        _delete_kind(conn, RETRY_KIND, turn_id, commit=True)
        return None
    raw_call = plan.get("call")
    call: dict[str, Any] = raw_call if isinstance(raw_call, dict) else {}
    return RetryPlan(
        source_run_id=str(plan.get("sourceRunId") or ""),
        step_id=str(plan.get("sourceStepId") or ""),
        call=gateway_types.ToolCallDelta(
            id=str(call.get("id") or ""),
            name=str(call.get("name") or ""),
            arguments_json=str(call.get("argumentsJson") or "{}"),
        ),
        tool_round=_int_or(plan.get("toolRound"), 1),
        delegations=_int_or(plan.get("delegations"), 0),
        prefix=deserialize_messages(plan.get("prefix")),
        followup=deserialize_messages(plan.get("followup")),
        followup_calls=[
            item for item in plan.get("followupCalls") or []
            if isinstance(item, dict)
        ],
    )


def clear_retry(
    conn: sqlite3.Connection, *, turn_id: str, commit: bool = True,
) -> None:
    """Drop the turn's retry directive; a no-op when it spent already.

    ``commit=False`` leaves the delete in the caller's transaction, for the
    failure paths that land run, turn and events in one commit."""
    try:
        _delete_kind(conn, RETRY_KIND, turn_id, commit=commit)
    except sqlite3.Error:
        pass

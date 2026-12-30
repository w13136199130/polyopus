"""P1-03 durable inline subagent runtime helpers.

The parent turn parks in ``waiting_children`` after starting children.  Child
runs are claimed by the subagent worker with their own leases; when no child
for a parent remains active the parent is requeued, and the engine resumes its
checkpoint with the child results injected as a system message.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

ACTIVE_CHILD_STATUSES = ("queued", "running", "waiting_approval")


def _loads(raw: object, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if raw is None or raw == "":
        return default
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return default


def active_child_count(
    conn: sqlite3.Connection, *, tenant_id: str, parent_turn_id: str,
) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM subagent_runs WHERE tenant_id = ?"
        " AND parent_turn_id = ? AND status IN ('queued', 'running',"
        " 'waiting_approval')",
        (tenant_id, parent_turn_id),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def _last_assistant_text(raw: object) -> str:
    messages = _loads(raw, [])
    if not isinstance(messages, list):
        return ""
    for message in reversed(messages):
        if (
            isinstance(message, dict)
            and message.get("role") == "assistant"
            and str(message.get("content") or "").strip()
        ):
            return str(message["content"])
    return ""


def child_rows(
    conn: sqlite3.Connection, *, tenant_id: str, parent_turn_id: str,
) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM subagent_runs WHERE tenant_id = ? AND parent_turn_id = ?"
        " ORDER BY id",
        (tenant_id, parent_turn_id),
    ).fetchall()


def child_results_message(
    conn: sqlite3.Connection, *, tenant_id: str, parent_turn_id: str,
) -> str:
    lines: list[str] = ["【子智能体结果】"]
    for row in child_rows(
        conn, tenant_id=tenant_id, parent_turn_id=parent_turn_id,
    ):
        status = str(row["status"])
        if status in ACTIVE_CHILD_STATUSES:
            continue
        result = _loads(row["result_json"], None)
        error = _loads(row["error_json"], None)
        summary = ""
        if isinstance(result, dict):
            summary = str(result.get("summary") or "")
        if not summary:
            summary = _last_assistant_text(row["messages_json"])
        if not summary and isinstance(error, dict):
            summary = str(error.get("message") or "")
        code = ""
        if isinstance(error, dict):
            code = str(error.get("code") or "")
        usage = _loads(row["usage_json"], {})
        usage_text = ""
        if isinstance(usage, dict):
            usage_text = (
                f" usage={int(usage.get('input_tokens') or 0)}+"
                f"{int(usage.get('output_tokens') or 0)}"
            )
        lines.append(
            f"- {row['delegation_id']}（{row['agent_name']}）"
            f" status={status}{' code=' + code if code else ''}{usage_text}\n"
            f"  task: {str(row['task'])[:500]}\n"
            f"  result: {summary[:3000] or '(无文本结果)'}"
        )
    if len(lines) == 1:
        return ""
    return "\n".join(lines)[:12000]


def maybe_resume_parent(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    parent_turn_id: str,
) -> bool:
    """Requeue a parked parent once every child reached a terminal state."""
    turn = conn.execute(
        "SELECT status, thread_id FROM turns WHERE tenant_id = ? AND turn_id = ?",
        (tenant_id, parent_turn_id),
    ).fetchone()
    if turn is None or str(turn["status"]) != "waiting_children":
        return False
    if active_child_count(
        conn, tenant_id=tenant_id, parent_turn_id=parent_turn_id,
    ):
        return False
    now = int(time.time())
    changed = conn.execute(
        "UPDATE turns SET status = 'queued', updated_at = ?"
        " WHERE tenant_id = ? AND turn_id = ? AND status = 'waiting_children'",
        (now, tenant_id, parent_turn_id),
    ).rowcount
    if not changed:
        conn.rollback()
        return False
    conn.commit()
    if store is not None:
        store.append(
            str(turn["thread_id"]),
            "turn.requeued",
            {
                "turn_id": parent_turn_id,
                "reason": "subagents_completed",
            },
            tenant_id=tenant_id,
            turn_id=parent_turn_id,
        )
    return True


def resume_waiting_parents(conn: sqlite3.Connection, store: Any) -> int:
    rows = conn.execute(
        "SELECT tenant_id, turn_id FROM turns"
        " WHERE status = 'waiting_children' ORDER BY id LIMIT 200",
    ).fetchall()
    resumed = 0
    for row in rows:
        try:
            if maybe_resume_parent(
                conn, store, tenant_id=str(row["tenant_id"]),
                parent_turn_id=str(row["turn_id"]),
            ):
                resumed += 1
        except Exception:  # noqa: BLE001 - one parent must not block others
            continue
    return resumed


def cancel_children(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    parent_turn_id: str,
    reason: str = "parent_cancelled",
) -> int:
    now = int(time.time())
    rows = conn.execute(
        "SELECT * FROM subagent_runs WHERE tenant_id = ? AND parent_turn_id = ?"
        " AND status IN ('queued', 'running', 'waiting_approval')",
        (tenant_id, parent_turn_id),
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE subagent_runs SET status = 'cancelled', error_json = ?,"
            " lease_owner = NULL, lease_until = NULL, updated_at = ?"
            " WHERE tenant_id = ? AND delegation_id = ?"
            " AND status IN ('queued', 'running', 'waiting_approval')",
            (
                json.dumps({
                    "code": reason, "message": "父任务已取消",
                }, ensure_ascii=False),
                now, tenant_id, str(row["delegation_id"]),
            ),
        )
        if store is not None:
            store.append(
                str(row["thread_id"]),
                "subagent.cancelled",
                {
                    "tool_call_id": str(row["parent_call_id"]),
                    "task_id": str(row["parent_call_id"]),
                    "delegation_id": str(row["delegation_id"]),
                    "agent_id": str(row["agent_id"]),
                    "agent_name": str(row["agent_name"]),
                    "code": reason,
                },
                tenant_id=tenant_id,
                turn_id=str(row["parent_turn_id"]),
                run_id=str(row["parent_run_id"]),
            )
    conn.commit()
    return len(rows)


def cancel_subagent_run(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    delegation_id: str,
    reason: str = "cancelled",
) -> bool:
    row = conn.execute(
        "SELECT * FROM subagent_runs WHERE tenant_id = ? AND delegation_id = ?",
        (tenant_id, delegation_id),
    ).fetchone()
    if row is None or str(row["status"]) in ("completed", "failed", "cancelled"):
        return False
    now = int(time.time())
    conn.execute(
        "UPDATE subagent_runs SET status = 'cancelled', error_json = ?,"
        " lease_owner = NULL, lease_until = NULL, updated_at = ?"
        " WHERE tenant_id = ? AND delegation_id = ?"
        " AND status IN ('queued', 'running', 'waiting_approval')",
        (
            json.dumps(
                {"code": reason, "message": "任务执行已取消"},
                ensure_ascii=False,
            ),
            now, tenant_id, delegation_id,
        ),
    )
    conn.commit()
    if store is not None:
        store.append(
            str(row["thread_id"]), "subagent.cancelled",
            {
                "tool_call_id": str(row["parent_call_id"]),
                "task_id": str(row["parent_call_id"]),
                "delegation_id": delegation_id,
                "agent_id": str(row["agent_id"]),
                "agent_name": str(row["agent_name"]),
                "code": reason,
            },
            tenant_id=tenant_id,
            turn_id=str(row["parent_turn_id"]),
            run_id=str(row["parent_run_id"]),
        )
    return True

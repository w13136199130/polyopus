"""Relay team-member progress from a child thread into its room thread (O-14)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any


def delegation_context_for_child(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
) -> dict[str, Any] | None:
    """Resolve the active/terminal delegation owning a child thread, if any."""
    if not thread_id:
        return None
    try:
        row = conn.execute(
            "SELECT * FROM delegations WHERE tenant_id = ? AND child_thread_id = ?"
            " ORDER BY id DESC LIMIT 1",
            (tenant_id, thread_id),
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        payload = json.loads(str(row["payload_json"] or "{}"))
    except (TypeError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    room = str(payload.get("room_thread_id") or "")
    if not room:
        return None
    return {
        "delegation_id": str(row["delegation_id"]),
        "parent_run_id": str(row["parent_run_id"]),
        "room_thread_id": room,
        "child_thread_id": thread_id,
        "member_agent_id": str(row["member_agent_id"]),
        "speaker": str(payload.get("speaker") or row["member_agent_id"]),
        "task_id": str(row["task_id"] or ""),
    }


def _base(ctx: dict[str, Any]) -> dict[str, Any]:
    return {
        "delegation_id": ctx["delegation_id"],
        "parent_run_id": ctx["parent_run_id"],
        "room_thread_id": ctx["room_thread_id"],
        "child_thread_id": ctx["child_thread_id"],
        "member_agent_id": ctx["member_agent_id"],
        "speaker": ctx["speaker"],
        "task_id": ctx["task_id"],
    }


def relay_delegation_delta(
    conn: sqlite3.Connection, store: Any, *,
    tenant_id: str, thread_id: str, text: str,
    index: int | None = None, coalesced: bool = False,
) -> None:
    if not text:
        return
    ctx = delegation_context_for_child(
        conn, tenant_id=tenant_id, thread_id=thread_id,
    )
    if ctx is None:
        return
    try:
        store.append(
            ctx["room_thread_id"],
            "delegation.delta",
            {
                **_base(ctx),
                "member_agent_id": ctx["member_agent_id"],
                "speaker": ctx["speaker"],
                "text": text[:4000],
                "index": index,
                "coalesced": coalesced,
            },
            tenant_id=tenant_id,
        )
    except Exception:  # noqa: BLE001 - progress relay is best effort
        pass


def relay_delegation_tool(
    conn: sqlite3.Connection, store: Any, *,
    tenant_id: str, thread_id: str, tool_call_id: str, name: str,
    phase: str, risk: str = "low", code: str | None = None,
    message: str | None = None, args_preview: str | None = None,
) -> None:
    ctx = delegation_context_for_child(
        conn, tenant_id=tenant_id, thread_id=thread_id,
    )
    if ctx is None:
        return
    payload: dict[str, Any] = {
        "delegation_id": ctx["delegation_id"],
        "parent_run_id": ctx["parent_run_id"],
        "room_thread_id": ctx["room_thread_id"],
        "child_thread_id": ctx["child_thread_id"],
        "member_agent_id": ctx["member_agent_id"],
        "speaker": ctx["speaker"],
        "tool_call_id": tool_call_id,
        "name": name,
        "phase": phase,
        "risk": risk,
    }
    if code:
        payload["code"] = code
    if message:
        payload["message"] = message[:500]
    if args_preview:
        payload["args_preview"] = args_preview[:300]
    try:
        store.append(
            ctx["room_thread_id"], "delegation.tool", payload,
            tenant_id=tenant_id,
        )
    except Exception:  # noqa: BLE001
        pass


__all__ = [
    "delegation_context_for_child",
    "relay_delegation_delta",
    "relay_delegation_tool",
]

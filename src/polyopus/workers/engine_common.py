"""Shared engine primitives: run config, exceptions and small turn helpers.

Extracted from ``workers/engine.py`` (P1-09) so engine and delegation modules
can share them without circular imports.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import secrets
import sqlite3
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polyopus.domains.conversations import runs as runs_svc
from polyopus.kernel.models import gateway as gateway_types
from polyopus.kernel.tools import Rule
from polyopus.platform.events.store import EventStore
from polyopus.platform.telemetry import tracing


def _now() -> int:
    return int(time.time())


class _Cancelled(Exception):
    """The turn was cancelled by a human while streaming."""


class _DelegationPaused(Exception):
    """A child write needs a human decision; the parent turn is parked."""


@dataclass(frozen=True)
class EngineConfig:
    chunk_words: int = 4
    delay_seconds: float = 0.0
    model_hint: str | None = None
    workspace: Path | None = None
    # Production turns pass the workspace root and ask the engine to narrow it
    # to users/<owner>/workspaces/agents/<agent>; tests pass a tmp root as-is.
    workspace_scoped: bool = False
    max_tool_rounds: int = 8
    # O-13: inline tool safety controls.
    tool_parallel_readonly: bool = True
    max_duplicate_tool_calls: int = 3
    tool_timeout_seconds: float | None = None
    policy_rules: tuple[Rule, ...] = ()  # empty -> default_rules()
    # v1.1 single-level delegation: cap how many children one turn may spawn
    # and how many model rounds each child gets (read-only tools only).
    max_delegations: int = 3
    subagent_max_rounds: int = 2
    # O-05: child token budget (input+output across rounds) and wall-clock
    # deadline for one child run (including paused/resumed work each run).
    subagent_max_tokens: int = 8000
    subagent_timeout_seconds: float = 120.0
    # P1-03: production workers start durable inline child runs instead of
    # awaiting the whole child inside the parent turn. Direct engine callers
    # (unit tests / scripts) keep the synchronous path unless they opt in.
    durable_subagents: bool = False
    # Test/dev hook: force the gateway used for child agents. Production
    # resolves the child's own model through the registry.
    subagent_model: gateway_types.ModelGateway | None = None


def _cancel_requested(conn: sqlite3.Connection, turn_id: str) -> bool:
    row = conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    return row is not None and str(row[0]) in ("cancel_requested", "cancelled")


def _thread_settings(conn: sqlite3.Connection, thread_id: str) -> dict[str, object]:
    """Per-session composer state (model / KBs / approval policy).

    Missing rows or malformed JSON degrade to `{}` — an old thread must keep
    working after the settings feature ships."""
    row = conn.execute(
        "SELECT settings_json FROM threads WHERE thread_id = ?", (thread_id,)
    ).fetchone()
    if row is None or not row[0]:
        return {}
    try:
        value = json.loads(str(row[0]))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def permission_mode_of(
    session: dict[str, object], *, turn_mode: str = "act",
) -> str:
    """Resolve the single user-facing permission level.

    New sessions persist ``permissionMode``. Legacy sessions derive the same
    three levels from the old mode/approvalPolicy pair so upgrades keep their
    effective access instead of silently widening it.
    """
    raw = str(session.get("permissionMode") or "").strip().lower()
    if raw in ("read", "workspace", "full"):
        return raw
    mode = str(turn_mode or session.get("mode") or "act").lower()
    if mode in ("ask", "plan"):
        return "read"
    if str(session.get("approvalPolicy") or "ask").lower() == "auto":
        return "full"
    return "workspace"


def _dispatch_briefing(session: dict[str, object]) -> str:
    """Per-dispatch briefing stored in thread settings (never chat history)."""
    raw = session.get("dispatchBriefing")
    if not isinstance(raw, str):
        return ""
    return raw.strip()[:4000]


def _with_system_briefing(
    messages: tuple[gateway_types.ChatMessage, ...] | list[gateway_types.ChatMessage],
    briefing: str,
) -> tuple[gateway_types.ChatMessage, ...]:
    """Merge a briefing into the leading system message for one model call.

    The briefing is request-scoped: callers keep their persisted/checkpointed
    messages without it (O-07), avoiding mid-history system messages and
    checkpoint pollution.
    """
    text = (briefing or "").strip()
    items = tuple(messages)
    if not text:
        return items
    if items and items[0].role == "system":
        merged = gateway_types.ChatMessage(
            role="system",
            content=f"{items[0].content}\n\n{text}" if items[0].content else text,
        )
        return (merged, *items[1:])
    return (gateway_types.ChatMessage(role="system", content=text), *items)


def _set_turn_status(
    conn: sqlite3.Connection, turn_id: str, status: str, now: int | None = None
) -> None:
    conn.execute(
        "UPDATE turns SET status = ?, updated_at = COALESCE(?, updated_at) "
        "WHERE turn_id = ?",
        (status, now, turn_id),
    )
    conn.commit()


async def _traced_stream(
    gateway: gateway_types.ModelGateway,
    request: gateway_types.ModelRequest,
    *,
    turn_id: str,
    model: str,
) -> AsyncIterator[Any]:
    with tracing.span("model.stream", turn_id=turn_id, model=model):
        async for delta in gateway.stream(request):
            yield delta


def _record_file_artifact(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    workspace: Path,
    rel_path: str,
) -> None:
    """Register a file written by fs.write as a task/chat artifact."""
    try:
        root = workspace.resolve()
        target = (workspace / rel_path).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return
        exists = conn.execute(
            "SELECT artifact_id FROM artifacts WHERE tenant_id = ? AND thread_id = ?"
            " AND turn_id = ? AND ref = ? LIMIT 1",
            (tenant_id, thread_id, turn_id, rel_path),
        ).fetchone()
        if exists is not None:
            return
        data = target.read_bytes()
        conn.execute(
            "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, turn_id,"
            " run_id, kind, ref, mime, size, sha256, created_at)"
            " VALUES (?, ?, ?, ?, ?, 'file', ?, ?, ?, ?, ?)",
            (
                "ar_" + secrets.token_hex(8), tenant_id, thread_id, turn_id,
                run_id, rel_path,
                mimetypes.guess_type(rel_path)[0] or "application/octet-stream",
                len(data), hashlib.sha256(data).hexdigest(), _now(),
            ),
        )
        conn.commit()
    except (OSError, sqlite3.Error):
        # Artifact registration is advisory; the tool itself already succeeded.
        return


def _refuse_call(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    call_id: str,
    internal: str,
    code: str,
    message: str,
    risk: str,
    run_id: str,
    thread_id: str,
    turn_id: str,
    tenant_id: str,
    tool_round: int,
    arguments_json: str,
    display_name: str | None = None,
    source: str = "builtin",
) -> str:
    store.append(
        thread_id,
        "tool.started",
        {
            "tool_call_id": call_id, "name": display_name or internal,
            "tool_key": internal, "source": source,
            "risk": risk, "args_digest": str(len(arguments_json)),
            "args_preview": arguments_json[:200],
        },
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    store.append(
        thread_id,
        "tool.failed",
        {"tool_call_id": call_id, "code": code, "message": message,
         "retryable": False, "source": source},
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    output_json = json.dumps({"denied": message}, ensure_ascii=False)
    conn.execute(
        """
        INSERT INTO steps
          (tenant_id, step_id, run_id, idx, kind, status, input_json,
           output_json, started_at, finished_at)
        VALUES (?, ?, ?, ?, 'tool', 'failed', ?, ?, ?, ?)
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
        (tenant_id, runs_svc.tool_step_id(run_id, tool_round, call_id), run_id,
         runs_svc.next_tool_step_idx(conn, run_id),
         arguments_json[:500], output_json[:4000], _now(), _now()),
    )
    conn.commit()
    from polyopus.platform.observability import metrics

    metrics.tool_call(internal, "denied")
    return output_json


def _args_of(arguments_json: str) -> dict[str, object]:
    try:
        parsed = json.loads(arguments_json or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}

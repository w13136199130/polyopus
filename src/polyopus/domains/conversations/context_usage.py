"""Context budget usage breakdown for GET /threads/{id}/context (LV2-03)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from polyopus.domains.conversations import context, context_state, token_budget
from polyopus.kernel.models.gateway import ModelCaps


def _session_settings(
    conn: sqlite3.Connection, tenant_id: str, thread_id: str,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT settings_json FROM threads WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    if row is None or not row["settings_json"]:
        return {}
    try:
        parsed = json.loads(str(row["settings_json"]))
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _model_caps(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    agent_model: str | None,
    settings: dict[str, Any],
) -> tuple[ModelCaps, str]:
    hint = (
        str(settings.get("model") or "").strip()
        or (agent_model or "")
    )
    try:
        from polyopus.domains.agents.models import Registry

        resolved = Registry(conn, tenant_id=tenant_id).resolve(hint or None)
        return resolved.caps, resolved.model
    except Exception:  # noqa: BLE001 - context endpoint must work offline
        return ModelCaps(), hint


def _memory_block(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    query: str,
) -> str:
    if not query.strip():
        return ""
    try:
        from polyopus.domains.memory import service as memory_svc

        row = conn.execute(
            "SELECT agent_id FROM threads WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        ).fetchone()
        agent_id = (
            str(row["agent_id"]) if row is not None and row["agent_id"]
            else "agent:default"
        )
        hints = memory_svc.recall(
            conn, tenant_id, agent_id, query,
            owner_id=memory_svc.owner_of_thread(conn, thread_id),
        )
    except Exception:  # noqa: BLE001 - budget display is best effort
        return ""
    if not hints:
        return ""
    lines = "\n".join(f"- [{h['kind']}] {h['text']}" for h in hints)
    return f"已知记忆（供参考）：\n{lines}"


def _knowledge_block(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    settings: dict[str, Any],
    query: str,
) -> str:
    kb_ids = settings.get("kbIds")
    if not isinstance(kb_ids, list) or not kb_ids or not query.strip():
        return ""
    try:
        from polyopus.domains.knowledge import service as kb_service
    except Exception:  # noqa: BLE001
        return ""
    lines: list[str] = []
    for kb_id in [str(item) for item in kb_ids][:8]:
        try:
            result = kb_service.search(
                conn, kb_id, query, tenant_id=tenant_id, top_k=4,
            )
        except Exception:  # noqa: BLE001 - skip unavailable KB
            continue
        if result.get("status") != "ok":
            continue
        kb_name = str((result.get("kb") or {}).get("name") or kb_id)
        for hit in result.get("hits", []):
            content = str(hit.get("content", "")).strip()
            if not content:
                continue
            doc = str(hit.get("doc", ""))
            heading = str(hit.get("heading") or "").strip()
            where = " › ".join(part for part in (doc, heading) if part)
            lines.append(f"- [{kb_name} · {where}] {content[:400]}")
    if not lines:
        return ""
    return (
        "会话已启用知识库，以下是与当前问题最相关的检索依据（回答时优先引用；"
        "依据不足要明确说明）：\n" + "\n".join(lines)
    )


def _tools_tokens(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
) -> int:
    row = conn.execute(
        "SELECT agent_id FROM threads WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    agent_id = str(row["agent_id"]) if row is not None and row["agent_id"] else ""
    try:
        rows = conn.execute(
            "SELECT t.spec_json, t.enabled_global, s.enabled AS agent_enabled"
            " FROM tools t LEFT JOIN tool_settings s"
            "   ON s.tool_key = t.tool_key AND s.tenant_id = ? AND s.agent_id = ?"
            " WHERE t.source = 'builtin' AND t.tool_key != 'skill.read'",
            (tenant_id, agent_id),
        ).fetchall()
    except sqlite3.Error:
        return 0
    total = 0
    for item in rows:
        enabled = (
            bool(item["agent_enabled"])
            if item["agent_enabled"] is not None
            else bool(item["enabled_global"])
        )
        if not enabled:
            continue
        total += token_budget.estimate_text_tokens(str(item["spec_json"] or ""))
    return total


def context_usage(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    data_dir: Path | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    agent_ctx = context.agent_context(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        workspace_root=workspace_root,
    )
    settings = _session_settings(conn, tenant_id, thread_id)
    caps, _model = _model_caps(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        agent_model=agent_ctx.model, settings=settings,
    )
    window = token_budget.context_window(caps)
    reserve = token_budget.output_reserve(caps)
    budget = token_budget.input_budget(caps)
    calibration = token_budget.calibration_ratio(
        conn, tenant_id=tenant_id, model=_model,
    )
    snapshot = context_state.latest_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id, data_dir=data_dir,
    )
    summary = str(snapshot.get("summary") or "") if snapshot else ""
    history = context.message_history(
        conn, tenant_id=tenant_id, thread_id=thread_id, data_dir=data_dir,
    )
    query = ""
    for message in reversed(history):
        if message.role == "user":
            query = message.content
            break
    memory_block = _memory_block(
        conn, tenant_id=tenant_id, thread_id=thread_id, query=query,
    )
    knowledge_block = _knowledge_block(
        conn, tenant_id=tenant_id, settings=settings, query=query,
    )
    system_tokens = token_budget.estimate_tokens(
        agent_ctx.system_prompt, calibration=calibration,
    )
    skills_tokens = 0
    tools_tokens = _tools_tokens(
        conn, tenant_id=tenant_id, thread_id=thread_id,
    )
    memory_tokens = token_budget.estimate_tokens(
        memory_block, calibration=calibration,
    ) if memory_block else 0
    knowledge_tokens = token_budget.estimate_tokens(
        knowledge_block, calibration=calibration,
    ) if knowledge_block else 0
    summary_tokens = token_budget.estimate_tokens(
        summary, calibration=calibration,
    ) if summary else 0
    recent_tokens = token_budget.estimate_messages_tokens(
        history, calibration=calibration,
    )
    used = (
        system_tokens + tools_tokens + skills_tokens + memory_tokens
        + knowledge_tokens + summary_tokens + recent_tokens
    )
    segments = [
        {"name": "system", "tokens": system_tokens, "budget": budget},
        {"name": "tools", "tokens": tools_tokens, "budget": budget},
        {"name": "skills", "tokens": skills_tokens, "budget": budget},
        {"name": "memory", "tokens": memory_tokens, "budget": budget},
        {"name": "knowledge", "tokens": knowledge_tokens, "budget": budget},
        {"name": "summary", "tokens": summary_tokens, "budget": budget},
        {"name": "recent", "tokens": recent_tokens, "budget": budget},
        {"name": "input", "tokens": used, "budget": budget},
        {"name": "output", "tokens": reserve, "budget": reserve},
    ]
    try:
        snapshot_row = conn.execute(
            "SELECT COUNT(*) FROM context_snapshots"
            " WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        ).fetchone()
        snapshot_count = int(snapshot_row[0] or 0) if snapshot_row is not None else 0
    except Exception:  # noqa: BLE001 - older schemas may lack snapshots
        snapshot_count = 0
    return {
        "threadId": thread_id,
        "window": window,
        "used": used,
        "segments": segments,
        "compactedAt": snapshot["createdAt"] if snapshot else None,
        "snapshotCount": snapshot_count,
    }


def compaction_inputs(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    data_dir: Path | None = None,
    workspace_root: Path | None = None,
) -> tuple[dict[str, Any], int, int, int, int]:
    """Return (usage, max_input_tokens, other_tokens, recent_tokens, reserve)."""
    usage = context_usage(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        data_dir=data_dir, workspace_root=workspace_root,
    )
    agent_ctx = context.agent_context(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        workspace_root=workspace_root,
    )
    settings = _session_settings(conn, tenant_id, thread_id)
    caps, _model = _model_caps(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        agent_model=agent_ctx.model, settings=settings,
    )
    recent_tokens = next(
        int(segment["tokens"]) for segment in usage["segments"]
        if segment["name"] == "recent"
    )
    other_tokens = max(0, int(usage["used"]) - recent_tokens)
    return (
        usage, caps.max_input_tokens, other_tokens, recent_tokens,
        token_budget.output_reserve(caps),
    )


__all__ = ["compaction_inputs", "context_usage"]

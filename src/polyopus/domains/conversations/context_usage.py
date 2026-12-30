"""Context budget usage breakdown for GET /threads/{id}/context (LV2-03)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from polyopus.domains.conversations import (
    context,
    context_manifest,
    context_state,
    token_budget,
)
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
        from polyopus.domains.models.router import ModelRouter

        resolved = ModelRouter(conn, tenant_id=tenant_id).resolve(hint or None)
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
        memory_scope = memory_svc.memory_access(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            agent_id=agent_id,
        )
        hints = (
            memory_svc.recall(
                conn, tenant_id, agent_id, query,
                owner_ids=memory_scope.owner_ids,
            )
            if memory_scope.enabled else []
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


def _snapshot_meta(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    data_dir: Path | None,
) -> tuple[dict[str, Any] | None, int]:
    try:
        snapshot = context_state.latest_snapshot(
            conn, tenant_id=tenant_id, thread_id=thread_id, data_dir=data_dir,
        )
    except Exception:  # noqa: BLE001 - older schemas may lack snapshots
        snapshot = None
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM context_snapshots"
            " WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        ).fetchone()
        count = int(row[0] or 0) if row is not None else 0
    except Exception:  # noqa: BLE001
        count = 0
    return snapshot, count


def _manifest_usage(
    thread_id: str,
    manifest: dict[str, Any],
    snapshot: dict[str, Any] | None,
    snapshot_count: int,
) -> dict[str, Any]:
    return {
        "threadId": thread_id,
        "window": int(manifest.get("windowTokens") or 0),
        "used": int(manifest.get("wireInputTokens") or 0),
        "segments": list(manifest.get("segments") or []),
        "compactedAt": snapshot["createdAt"] if snapshot else None,
        "snapshotCount": snapshot_count,
        "source": "manifest",
        "estimated": False,
        "inputBudget": int(manifest.get("inputBudget") or 0),
        "outputReserve": int(manifest.get("outputReserve") or 0),
        "outputLimit": int(manifest.get("outputLimit") or 0),
        "dropped": list(manifest.get("dropped") or []),
        "skipped": list(manifest.get("skipped") or []),
        "manifest": {
            "manifestId": manifest.get("manifestId"),
            "turnId": manifest.get("turnId"),
            "runId": manifest.get("runId"),
            "round": manifest.get("round"),
            "kind": manifest.get("kind"),
            "model": manifest.get("model"),
            "provider": manifest.get("provider"),
            "requestedModel": manifest.get("requestedModel"),
            "parentManifestId": manifest.get("parentManifestId"),
            "createdAt": manifest.get("createdAt"),
            "notice": manifest.get("notice"),
            "degradedReason": manifest.get("degradedReason"),
            "toolsTokens": manifest.get("toolsTokens"),
            "messageCount": len(manifest.get("messageRefs") or []),
            "envelope": manifest.get("envelope") or {},
            "refs": manifest.get("refs") or {},
            "retrieval": manifest.get("retrieval") or {},
            "scopeKind": manifest.get("scopeKind") or "main",
            "scopeId": manifest.get("scopeId") or "",
            "parentScopeId": manifest.get("parentScopeId") or "",
            "policyHash": manifest.get("policyHash") or "",
            "usage": manifest.get("usage") or {},
            "replacedManifestId": manifest.get("replacedManifestId") or "",
        },
    }


def context_usage(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    data_dir: Path | None = None,
    workspace_root: Path | None = None,
    turn_id: str | None = None,
    round_no: int | None = None,
) -> dict[str, Any]:
    snapshot, snapshot_count = _snapshot_meta(
        conn, tenant_id=tenant_id, thread_id=thread_id, data_dir=data_dir,
    )
    manifest = context_manifest.latest_manifest(
        conn,
        tenant_id=tenant_id, thread_id=thread_id,
        turn_id=turn_id, round_no=round_no,
    )
    if manifest is not None:
        return _manifest_usage(thread_id, manifest, snapshot, snapshot_count)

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
        agent_ctx.base_prompt or agent_ctx.system_prompt,
        calibration=calibration,
    )
    skills_tokens = token_budget.estimate_tokens(
        agent_ctx.skills_prompt, calibration=calibration,
    ) if agent_ctx.skills_prompt else 0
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
    return {
        "threadId": thread_id,
        "window": window,
        "used": used,
        "segments": segments,
        "compactedAt": snapshot["createdAt"] if snapshot else None,
        "snapshotCount": snapshot_count,
        "source": "estimate",
        "estimated": True,
        "inputBudget": budget,
        "outputReserve": reserve,
        "outputLimit": reserve,
        "dropped": [],
        "skipped": [],
        "manifest": None,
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

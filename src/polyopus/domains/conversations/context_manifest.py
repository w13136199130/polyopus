"""Immutable manifests of the exact context sent to a model request (P0-04).

A manifest is the source of truth for the context panel: it records the
final wire messages (as hashes/tokens), the actual tool-schema tokens, the
budget, the output reserve/limit, and every item dropped while fitting the
request. Approval resume restores the pre-approval input from its checkpoint
and references the parent manifest instead of rebuilding context from live
settings.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from dataclasses import asdict, dataclass, replace
from typing import Any

from polyopus.domains.conversations import context as context_svc
from polyopus.domains.conversations import runs as runs_svc
from polyopus.domains.conversations import token_budget
from polyopus.domains.security import ai_guard
from polyopus.kernel.models import gateway as gateway_types


def canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str,
    )


def _sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def settings_hash(session: dict[str, Any]) -> str:
    return _sha256(session)


def _message_tokens(message: gateway_types.ChatMessage) -> int:
    return (
        token_budget.estimate_message_tokens(message.content)
        + 256 * len(getattr(message, "images", ()) or ())
    )


def _system_class(content: str) -> str:
    stripped = content.lstrip()
    if stripped.startswith(context_svc.SUMMARY_PREFIX):
        return "summary"
    if stripped.startswith(context_svc.SKILLS_PREFIX):
        return "skills"
    if stripped.startswith("会话已启用知识库"):
        return "knowledge"
    return "system"


def _memory_part(content: str) -> str:
    marker = "\n\n" + context_svc.MEMORY_MARKER
    index = content.rfind(marker)
    if index >= 0:
        return content[index + 2:]
    if content.startswith(context_svc.MEMORY_MARKER):
        return content
    return ""


def _untrusted_kind(message: gateway_types.ChatMessage) -> str:
    if message.role != "user":
        return ""
    head = message.content.split("\n", 1)[0]
    if not head.startswith(ai_guard.UNTRUSTED_OPEN):
        return ""
    for kind in ("knowledge", "memory"):
        if f'tool="{kind}"' in head:
            return kind
    return ""


def build_segments(
    messages: tuple[gateway_types.ChatMessage, ...] | list[gateway_types.ChatMessage],
    tools: Any,
    *,
    output_reserve: int,
    input_budget: int,
) -> tuple[list[dict[str, Any]], int, int]:
    """Return (segments, wire_input_tokens, tools_tokens)."""
    totals = {
        "system": 0,
        "skills": 0,
        "summary": 0,
        "knowledge": 0,
        "memory": 0,
        "recent": 0,
    }
    for message in messages:
        tokens = _message_tokens(message)
        if message.role == "system":
            totals[_system_class(message.content)] += tokens
        else:
            kind = _untrusted_kind(message)
            totals[kind if kind else "recent"] += tokens
    if totals["memory"] == 0:
        # Backward compatibility for manually assembled messages that still
        # carry the legacy inline memory marker.
        for message in reversed(messages):
            if message.role == "system":
                continue
            memory = _memory_part(message.content)
            if memory:
                memory_tokens = min(
                    token_budget.estimate_text_tokens(memory),
                    _message_tokens(message),
                )
                totals["recent"] = max(0, totals["recent"] - memory_tokens)
                totals["memory"] += memory_tokens
                break
    tools_tokens = token_budget.estimate_tool_specs_tokens(tools)
    wire_input = sum(totals.values()) + tools_tokens
    budget = max(512, int(input_budget))
    reserve = max(0, int(output_reserve))
    segments = [
        {"name": "system", "tokens": totals["system"], "budget": budget},
        {"name": "tools", "tokens": tools_tokens, "budget": budget},
        {"name": "skills", "tokens": totals["skills"], "budget": budget},
        {"name": "memory", "tokens": totals["memory"], "budget": budget},
        {"name": "knowledge", "tokens": totals["knowledge"], "budget": budget},
        {"name": "summary", "tokens": totals["summary"], "budget": budget},
        {"name": "recent", "tokens": totals["recent"], "budget": budget},
        {"name": "input", "tokens": wire_input, "budget": budget},
        {"name": "output", "tokens": reserve, "budget": reserve},
    ]
    return segments, wire_input, tools_tokens


def _message_refs(
    messages: tuple[gateway_types.ChatMessage, ...] | list[gateway_types.ChatMessage],
) -> list[dict[str, Any]]:
    refs: list[dict[str, Any]] = []
    for message, wire in zip(
        messages, runs_svc.serialize_messages(list(messages)), strict=True,
    ):
        refs.append({
            "role": message.role,
            "sha256": _sha256(wire),
            "tokens": _message_tokens(message),
            "images": len(getattr(message, "images", ()) or ()),
            "toolCallIds": [call.id for call in message.tool_calls],
            "chars": len(message.content),
        })
    return refs


def _record_drop(
    dropped: list[dict[str, Any]], name: str, *, count: int = 1,
    reason: str = "budget",
) -> None:
    if count <= 0:
        return
    for item in dropped:
        if item.get("name") == name and item.get("reason") == reason:
            item["count"] = int(item.get("count") or 0) + int(count)
            return
    dropped.append({"name": name, "reason": reason, "count": int(count)})


def dropped_from_stats(stats: context_svc.ContextStats) -> list[dict[str, Any]]:
    dropped: list[dict[str, Any]] = []
    if stats.dropped_knowledge:
        _record_drop(dropped, "knowledge")
    if stats.dropped_history:
        _record_drop(dropped, "history", count=int(stats.dropped_history))
    if stats.dropped_memory:
        _record_drop(dropped, "memory")
    if stats.dropped_images:
        _record_drop(dropped, "images", count=int(stats.dropped_images))
    if stats.truncated:
        _record_drop(dropped, "history", reason="truncated")
    return dropped


@dataclass(frozen=True)
class PreparedWire:
    messages: tuple[gateway_types.ChatMessage, ...]
    tools: tuple[Any, ...]
    dropped: tuple[dict[str, Any], ...]
    wire_input_tokens: int
    tools_tokens: int
    over_budget: bool = False


def prepare_wire(
    messages: list[gateway_types.ChatMessage] | tuple[gateway_types.ChatMessage, ...],
    tools: Any,
    *,
    max_input_tokens: int,
    output_reserve: int,
) -> PreparedWire:
    """Hard-check the final wire and drop explicit items until it fits."""
    budget = max(512, int(max_input_tokens) - int(output_reserve))
    msgs = list(messages)
    wire_tools = tuple(tools or ())
    dropped: list[dict[str, Any]] = []

    def total() -> int:
        return (
            token_budget.estimate_messages_tokens(msgs)
            + token_budget.estimate_tool_specs_tokens(wire_tools)
        )

    # 1. Drop the oldest non-system message, always keeping the newest one.
    while total() > budget and len(msgs) > 1:
        index = next(
            (i for i, message in enumerate(msgs)
             if i > 0 and message.role != "system" and i < len(msgs) - 1),
            None,
        )
        if index is None:
            break
        removed = msgs.pop(index)
        kind = _untrusted_kind(removed)
        if kind:
            _record_drop(dropped, kind)
        else:
            _record_drop(dropped, "history")
        if not kind and _memory_part(removed.content):
            _record_drop(dropped, "memory")

    # 2. Drop non-leading system blocks (summary/knowledge/skills) if needed.
    while total() > budget and len(msgs) > 1:
        index = next(
            (i for i, message in enumerate(msgs)
             if i > 0 and message.role == "system"),
            None,
        )
        if index is None:
            break
        removed = msgs.pop(index)
        _record_drop(dropped, _system_class(removed.content))

    # 3. Drop images, oldest first.
    while total() > budget:
        index = next(
            (i for i in range(len(msgs) - 1, -1, -1)
             if getattr(msgs[i], "images", ())),
            None,
        )
        if index is None:
            break
        count = len(msgs[index].images)
        msgs[index] = replace(msgs[index], images=())
        _record_drop(dropped, "images", count=count)

    # 4. Tool schemas are optional for the request; the messages are not.
    if total() > budget and wire_tools:
        wire_tools = ()
        _record_drop(dropped, "tools")

    # 5. Shrink the newest message, then the leading system prompt.
    while total() > budget and msgs:
        last = msgs[-1]
        excess = total() - budget
        new_length = max(
            0, len(last.content) - max(1, excess * 2),
        )
        if new_length >= len(last.content):
            new_length = len(last.content) - max(1, len(last.content) // 10)
        if new_length < 0:
            new_length = 0
        msgs[-1] = replace(last, content=last.content[:new_length])
        _record_drop(dropped, "history", reason="truncated")
        if not msgs[-1].content:
            break

    while total() > budget:
        index = next(
            (i for i, message in enumerate(msgs) if message.role == "system"),
            None,
        )
        if index is None:
            break
        message = msgs[index]
        excess = total() - budget
        new_length = max(0, len(message.content) - max(1, excess * 2))
        if new_length >= len(message.content):
            new_length = len(message.content) - max(1, len(message.content) // 10)
        if new_length <= 0 and len(msgs) > 1 and index > 0:
            msgs.pop(index)
            _record_drop(dropped, _system_class(message.content), reason="truncated")
            continue
        msgs[index] = replace(message, content=message.content[:max(0, new_length)])
        _record_drop(dropped, _system_class(message.content), reason="truncated")
        if not msgs[index].content:
            break

    return PreparedWire(
        messages=tuple(msgs),
        tools=wire_tools,
        dropped=tuple(dropped),
        wire_input_tokens=total(),
        tools_tokens=token_budget.estimate_tool_specs_tokens(wire_tools),
        over_budget=total() > budget,
    )


def merge_dropped(*groups: Any) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for group in groups:
        for item in group or ():
            if not isinstance(item, dict):
                continue
            _record_drop(
                merged,
                str(item.get("name") or "recent"),
                count=int(item.get("count") or 1),
                reason=str(item.get("reason") or "budget"),
            )
    return merged


def _caps_json(caps: Any) -> str:
    if caps is None:
        return ""
    try:
        return json.dumps(asdict(caps), ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 - custom test objects
        return ""


def record_manifest(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    round: int,
    kind: str,
    request: gateway_types.ModelRequest,
    requested_model: str,
    effective_model: str,
    provider: str,
    caps: object | None,
    settings_hash_value: str,
    capabilities_hash: str,
    window_tokens: int,
    input_budget: int,
    output_reserve: int,
    parent_manifest_id: str = "",
    notice: str = "",
    dropped: list[dict[str, Any]] | None = None,
    skipped: list[dict[str, Any]] | None = None,
    degraded_reason: str = "",
    envelope: dict[str, Any] | None = None,
    refs: dict[str, Any] | None = None,
    policy_hash: str = "",
    usage: dict[str, Any] | None = None,
    replaced_manifest_id: str = "",
    scope_kind: str = "main",
    scope_id: str = "",
    parent_scope_id: str = "",
    retrieval: dict[str, Any] | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Persist one immutable manifest and return its public shape."""
    messages = tuple(request.messages)
    wire_tools = tuple(request.tools or ())
    segments, wire_input, tools_tokens = build_segments(
        messages, wire_tools,
        output_reserve=output_reserve, input_budget=input_budget,
    )
    message_refs = _message_refs(messages)
    tools_payload = token_budget.tool_specs_payload(wire_tools)
    serialized = runs_svc.serialize_messages(list(messages))
    tools_hash = _sha256(tools_payload)
    context_hash = _sha256({"messages": serialized, "tools": tools_payload})
    request_hash = _sha256({
        "model": request.model,
        "messages": serialized,
        "tools": tools_payload,
        "max_output_tokens": int(request.max_output_tokens),
        "temperature": float(request.temperature),
        "response_format": request.response_format,
        "reasoning": (
            request.reasoning.effort if request.reasoning is not None else None
        ),
    })
    manifest_id = "cm_" + secrets.token_hex(8)
    now = int(time.time())
    conn.execute(
        """
        INSERT INTO context_manifests
          (tenant_id, manifest_id, thread_id, turn_id, run_id, round, kind,
           requested_model, model, provider, caps_json, settings_hash,
           capabilities_hash, parent_manifest_id, context_hash, request_hash,
           tools_hash, tools_tokens, window_tokens, input_budget,
           output_reserve, output_limit, wire_input_tokens, segments_json,
           dropped_json, skipped_json, message_refs_json, notice, degraded_reason,
           envelope_json, refs_json, retrieval_json, scope_kind, scope_id,
           parent_scope_id, policy_hash, usage_json, replaced_manifest_id,
           created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?)
        """,
        (
            tenant_id, manifest_id, thread_id, turn_id, run_id, int(round),
            kind, requested_model or effective_model, effective_model, provider,
            _caps_json(caps), settings_hash_value, capabilities_hash,
            parent_manifest_id, context_hash, request_hash, tools_hash,
            tools_tokens, int(window_tokens), int(input_budget),
            int(output_reserve), int(request.max_output_tokens), wire_input,
            json.dumps(segments, ensure_ascii=False),
            json.dumps(merge_dropped(dropped), ensure_ascii=False),
            json.dumps(merge_dropped(skipped), ensure_ascii=False),
            json.dumps(message_refs, ensure_ascii=False),
            notice, degraded_reason,
            json.dumps(envelope or {}, ensure_ascii=False),
            json.dumps(refs or {}, ensure_ascii=False),
            json.dumps(retrieval or {}, ensure_ascii=False),
            scope_kind, scope_id, parent_scope_id, policy_hash,
            json.dumps(usage or {}, ensure_ascii=False),
            replaced_manifest_id, now,
        ),
    )
    if commit:
        conn.commit()
    return {
        "manifestId": manifest_id,
        "tenantId": tenant_id,
        "threadId": thread_id,
        "turnId": turn_id,
        "runId": run_id,
        "round": int(round),
        "kind": kind,
        "requestedModel": requested_model or effective_model,
        "model": effective_model,
        "provider": provider,
        "parentManifestId": parent_manifest_id,
        "contextHash": context_hash,
        "requestHash": request_hash,
        "toolsHash": tools_hash,
        "toolsTokens": tools_tokens,
        "windowTokens": int(window_tokens),
        "inputBudget": int(input_budget),
        "outputReserve": int(output_reserve),
        "outputLimit": int(request.max_output_tokens),
        "wireInputTokens": wire_input,
        "segments": segments,
        "dropped": merge_dropped(dropped),
        "skipped": merge_dropped(skipped),
        "messageRefs": message_refs,
        "notice": notice,
        "degradedReason": degraded_reason,
        "envelope": envelope or {},
        "refs": refs or {},
        "retrieval": retrieval or {},
        "scopeKind": scope_kind,
        "scopeId": scope_id,
        "parentScopeId": parent_scope_id,
        "policyHash": policy_hash,
        "usage": usage or {},
        "replacedManifestId": replaced_manifest_id,
        "createdAt": now,
    }


def latest_manifest(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str | None = None,
    round_no: int | None = None,
    kinds: tuple[str, ...] = ("chat", "approval"),
) -> dict[str, Any] | None:
    """Read the latest actual request manifest for a thread/turn/round."""
    if not kinds:
        return None
    placeholders = ",".join("?" for _ in kinds)
    sql = (
        "SELECT * FROM context_manifests"
        " WHERE tenant_id = ? AND thread_id = ?"
        f" AND kind IN ({placeholders})"
    )
    params: list[object] = [tenant_id, thread_id, *kinds]
    if turn_id:
        sql += " AND turn_id = ?"
        params.append(turn_id)
    if round_no is not None:
        sql += " AND round = ?"
        params.append(int(round_no))
    sql += " ORDER BY id DESC LIMIT 1"
    try:
        row = conn.execute(sql, tuple(params)).fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    try:
        segments = json.loads(str(row["segments_json"] or "[]"))
    except ValueError:
        segments = []
    try:
        dropped = json.loads(str(row["dropped_json"] or "[]"))
    except ValueError:
        dropped = []
    try:
        skipped = json.loads(str(row["skipped_json"] or "[]"))
    except (ValueError, KeyError):
        skipped = []
    try:
        refs = json.loads(str(row["message_refs_json"] or "[]"))
    except ValueError:
        refs = []
    def _json_column(name: str, default: Any) -> Any:
        try:
            raw = row[name] if name in row.keys() else None
        except (KeyError, IndexError):
            raw = None
        if raw in (None, ""):
            return default
        try:
            return json.loads(str(raw))
        except ValueError:
            return default
    return {
        "manifestId": str(row["manifest_id"]),
        "tenantId": str(row["tenant_id"]),
        "threadId": str(row["thread_id"]),
        "turnId": str(row["turn_id"] or ""),
        "runId": str(row["run_id"] or ""),
        "round": int(row["round"] or 0),
        "kind": str(row["kind"]),
        "requestedModel": str(row["requested_model"] or ""),
        "model": str(row["model"] or ""),
        "provider": str(row["provider"] or ""),
        "parentManifestId": str(row["parent_manifest_id"] or ""),
        "contextHash": str(row["context_hash"] or ""),
        "requestHash": str(row["request_hash"] or ""),
        "toolsHash": str(row["tools_hash"] or ""),
        "toolsTokens": int(row["tools_tokens"] or 0),
        "windowTokens": int(row["window_tokens"] or 0),
        "inputBudget": int(row["input_budget"] or 0),
        "outputReserve": int(row["output_reserve"] or 0),
        "outputLimit": int(row["output_limit"] or 0),
        "wireInputTokens": int(row["wire_input_tokens"] or 0),
        "segments": segments if isinstance(segments, list) else [],
        "dropped": dropped if isinstance(dropped, list) else [],
        "skipped": skipped if isinstance(skipped, list) else [],
        "messageRefs": refs if isinstance(refs, list) else [],
        "notice": str(row["notice"] or ""),
        "degradedReason": str(row["degraded_reason"] or ""),
        "envelope": _json_column("envelope_json", {}),
        "refs": _json_column("refs_json", {}),
        "retrieval": _json_column("retrieval_json", {}),
        "scopeKind": str(row["scope_kind"] or "main"),
        "scopeId": str(row["scope_id"] or ""),
        "parentScopeId": str(row["parent_scope_id"] or ""),
        "policyHash": str(row["policy_hash"] or ""),
        "usage": _json_column("usage_json", {}),
        "replacedManifestId": str(row["replaced_manifest_id"] or ""),
        "createdAt": int(row["created_at"]),
    }


def attach_usage(
    conn: sqlite3.Connection,
    *,
    manifest_id: str,
    usage: dict[str, Any],
    commit: bool = True,
) -> None:
    """Attach the completed attempt's usage exactly once."""
    conn.execute(
        "UPDATE context_manifests SET usage_json = ?"
        " WHERE manifest_id = ? AND (usage_json = '' OR usage_json = '{}')",
        (json.dumps(usage, ensure_ascii=False), manifest_id),
    )
    if commit:
        conn.commit()


__all__ = [
    "PreparedWire",
    "build_segments",
    "canonical_json",
    "dropped_from_stats",
    "latest_manifest",
    "merge_dropped",
    "prepare_wire",
    "record_manifest",
    "attach_usage",
    "settings_hash",
]

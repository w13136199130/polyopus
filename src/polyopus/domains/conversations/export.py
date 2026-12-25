"""Conversation export (G-CHAT-04): Markdown or JSON, built server-side.

An export leaves the product boundary, so it carries what a reader of the
thread sees — visible messages with each turn's tool calls and knowledge
citations — and runs the tenant's secret redaction over tool arguments and
outputs again. The stream was redacted as it was recorded, but that setting
may have been off at the time; a download is where it matters.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from typing import Any

from polyopus.domains.conversations import service as conversations
from polyopus.platform.errors import AppError

FORMATS = ("markdown", "json")
MAX_MESSAGES = 5_000
MAX_TOOL_OUTPUT_CHARS = 2_000
# Guard against a pathological thread producing an unusable download.
MAX_EXPORT_CHARS = 8_000_000
_UNSAFE_FILENAME = re.compile(r"[\\/:*?\"<>|\x00-\x1f]+")

_TRACE_EVENT_TYPES = (
    "tool.started", "tool.completed", "tool.failed",
    "context.knowledge", "turn.requeued",
)


def _iso(ts: Any) -> str:
    try:
        moment = datetime.fromtimestamp(int(ts), tz=UTC)  # noqa: DTZ004 - the value is a UTC epoch
    except (TypeError, ValueError, OSError, OverflowError):
        return ""
    return moment.strftime("%Y-%m-%d %H:%M:%S") + " UTC"


def _redact(conn: sqlite3.Connection, tenant_id: str, text: str) -> str:
    from polyopus.domains.security import service as security_service

    return security_service.redact_arguments_json(conn, tenant_id, text)


def _compact(value: object, limit: int) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, default=str,
    )
    return text if len(text) <= limit else f"{text[:limit]}…"


def filename_for(title: str, fmt: str) -> str:
    stem = _UNSAFE_FILENAME.sub("-", (title or "对话").strip())[:80].strip(". ") or "对话"
    return f"{stem}.{'md' if fmt == 'markdown' else 'json'}"


def _turn_decorations(conn: sqlite3.Connection, tenant_id: str, thread_id: str) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Tool calls and citations per turn, for the turn's latest attempt.

    Regenerate and step retry append to the event log under the same turn id;
    like the chat view, the export shows what the latest attempt did."""
    by_turn: dict[str, dict[str, list[dict[str, Any]]]] = {}
    open_calls: dict[str, dict[str, Any]] = {}
    rows = conn.execute(
        "SELECT type, ts, turn_id, payload_json FROM events"
        " WHERE thread_id = ? AND type IN ("
        + ",".join("?" for _ in _TRACE_EVENT_TYPES) + ") ORDER BY seq",
        (thread_id, *_TRACE_EVENT_TYPES),
    ).fetchall()
    for row in rows:
        turn_id = str(row["turn_id"] or "")
        if not turn_id:
            continue
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        kind = str(row["type"])
        if kind == "turn.requeued":
            by_turn.pop(turn_id, None)
            for call_id in [
                key for key, call in open_calls.items()
                if call["_turnId"] == turn_id
            ]:
                del open_calls[call_id]
            continue
        decoration = by_turn.setdefault(turn_id, {"tools": [], "citations": []})
        if kind == "tool.started":
            call_id = str(payload.get("tool_call_id") or "")
            call = {
                "callId": call_id,
                "name": str(payload.get("name") or "tool"),
                "toolKey": payload.get("tool_key"),
                "args": _redact(
                    conn, tenant_id, str(payload.get("args_preview") or ""),
                ),
                "status": "running",
                "durationMs": None,
                "output": "",
                "_started": int(row["ts"] or 0),
                "_turnId": turn_id,
            }
            if call_id:
                open_calls[call_id] = call
                decoration["tools"].append(call)
        elif kind in ("tool.completed", "tool.failed"):
            call_id = str(payload.get("tool_call_id") or "")
            settled = open_calls.pop(call_id) if call_id in open_calls else None
            if settled is None:
                continue
            settled["status"] = "ok" if kind == "tool.completed" else "failed"
            elapsed = int(row["ts"] or 0) - int(settled["_started"])
            settled["durationMs"] = max(0, elapsed) * 1000
            if kind == "tool.completed":
                settled["output"] = _redact(
                    conn, tenant_id,
                    _compact(payload.get("output"), MAX_TOOL_OUTPUT_CHARS),
                )
            else:
                settled["output"] = _redact(
                    conn, tenant_id,
                    str(payload.get("message") or payload.get("code") or ""),
                )
        elif kind == "context.knowledge":
            for item in payload.get("citations") or []:
                if not isinstance(item, dict):
                    continue
                decoration["citations"].append({
                    "kb": str(item.get("kb") or ""),
                    "doc": str(item.get("doc") or ""),
                    "heading": str(item.get("heading") or ""),
                    "kbId": item.get("kbId"),
                    "docId": item.get("docId"),
                    "chunkId": item.get("chunkId"),
                    "span": item.get("span"),
                    "score": item.get("score"),
                })
    # A call whose completion never arrived (the run was cancelled) is
    # reported as interrupted rather than left "running" in a static file.
    for call in open_calls.values():
        call["status"] = "interrupted"
    return by_turn


def _entries(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
) -> list[dict[str, Any]]:
    """Export rows in reading order: one per visible message, each answer
    followed by what its turn did.

    A turn whose answer never landed (failed, cancelled mid-run) still shows
    the tool calls it made, in place, as an answer-less entry."""
    messages = conversations.list_messages(
        conn, thread_id=thread_id, limit=MAX_MESSAGES, tenant_id=tenant_id,
    )
    decorations = _turn_decorations(conn, tenant_id, thread_id)
    entries: list[dict[str, Any]] = []
    current = ""
    answered = False

    def close_turn() -> None:
        if (
            current in decorations and not answered
            and decorations[current]["tools"]
        ):
            entries.append({
                "role": "assistant", "content": "", "createdAt": None,
                "turnId": current, "messageId": None,
                "tools": decorations[current]["tools"],
                "citations": decorations[current]["citations"],
            })

    for message in messages:
        turn_id = str(message["turnId"] or "")
        if turn_id != current:
            close_turn()
            current, answered = turn_id, False
        blocks = message["blocks"] if isinstance(message["blocks"], list) else []
        reasoning = "\n".join(
            str(block.get("text") or "") for block in blocks
            if isinstance(block, dict) and block.get("type") == "reasoning"
        ).strip()
        entry: dict[str, Any] = {
            "role": str(message["role"]),
            "content": str(message["content"] or ""),
            "createdAt": message["createdAt"],
            "turnId": turn_id or None,
            "messageId": message["messageId"],
        }
        if reasoning:
            entry["reasoning"] = reasoning
        if message["role"] == "assistant":
            answered = True
            if turn_id in decorations:
                entry["tools"] = decorations[turn_id]["tools"]
                entry["citations"] = decorations[turn_id]["citations"]
        entries.append(entry)
    close_turn()
    for entry in entries:
        for call in entry.get("tools") or []:
            call.pop("_started", None)
            call.pop("_turnId", None)
    return entries


def build_export(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str, fmt: str,
) -> dict[str, Any]:
    """``{"filename", "contentType", "body"}`` for one thread's export.

    The caller checks who may read the thread; this raises ``NOT_FOUND`` for
    a thread outside the tenant and ``VALIDATION_FAILED`` for an unknown
    format or a conversation too large to download."""
    if fmt not in FORMATS:
        raise AppError("VALIDATION_FAILED", details={
            "fields": {"format": f"must be one of {', '.join(FORMATS)}"},
        })
    row = conn.execute(
        "SELECT title, created_at FROM threads WHERE tenant_id = ?"
        " AND thread_id = ? AND deleted_at IS NULL",
        (tenant_id, thread_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"reason": "hidden"})
    title = str(row["title"] or "对话")
    entries = _entries(conn, tenant_id=tenant_id, thread_id=thread_id)
    exported_at = _iso(int(datetime.now(UTC).timestamp()))

    document = {
        "threadId": thread_id,
        "title": title,
        "exportedAt": exported_at,
        "messageCount": len(entries),
        "messages": entries,
    }
    if fmt == "json":
        body = json.dumps(document, ensure_ascii=False, indent=2)
        content_type = "application/json"
    else:
        body = _markdown(document)
        content_type = "text/markdown"
    if len(body) > MAX_EXPORT_CHARS:
        raise AppError("VALIDATION_FAILED", details={
            "fields": {"thread": "conversation too large to export"},
        })
    return {
        "filename": filename_for(title, fmt),
        "contentType": f"{content_type}; charset=utf-8",
        "body": body,
    }


def _cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def _citation_label(item: dict[str, Any]) -> str:
    parts = [str(item.get("kb") or ""), str(item.get("doc") or "")]
    label = " · ".join(part for part in parts if part)
    heading = str(item.get("heading") or "")
    return f"{label} › {heading}" if heading else label


def _markdown(document: dict[str, Any]) -> str:
    lines: list[str] = [
        f"# {document['title']}",
        "",
        f"> 导出时间：{document['exportedAt']} · 共 {document['messageCount']} 条消息"
        " · 由 PolyOpus 导出",
        "",
    ]
    role_label = {"user": "我", "assistant": "助手", "system": "系统"}
    for entry in document["messages"]:
        lines.append("---")
        lines.append("")
        when = _iso(entry["createdAt"]) if entry["createdAt"] else ""
        lines.append(f"## {role_label.get(entry['role'], entry['role'])}{f' · {when}' if when else ''}")
        lines.append("")
        if entry.get("reasoning"):
            lines.append("<details><summary>思考过程</summary>")
            lines.append("")
            lines.append(entry["reasoning"])
            lines.append("")
            lines.append("</details>")
            lines.append("")
        lines.append(entry["content"] or "（无文字内容）")
        lines.append("")
        tools = entry.get("tools") or []
        if tools:
            lines.append(f"### 工具调用 · {len(tools)}")
            lines.append("")
            lines.append("| 状态 | 工具 | 参数 | 耗时 |")
            lines.append("| --- | --- | --- | --- |")
            for call in tools:
                mark = {"ok": "✓", "failed": "×"}.get(str(call["status"]), "◌")
                seconds = (
                    f"{call['durationMs'] / 1000:.1f}s"
                    if call.get("durationMs") is not None else ""
                )
                lines.append(
                    f"| {mark} | {_cell(call['name'])} | {_cell(call['args'])} | {seconds} |"
                )
            lines.append("")
            for call in tools:
                if not call.get("output"):
                    continue
                lines.append(
                    f"<details><summary>输出 · {_cell(call['name'])}"
                    f" {_cell(call['args'])}</summary>"
                )
                lines.append("")
                lines.append("```")
                lines.append(str(call["output"]))
                lines.append("```")
                lines.append("")
                lines.append("</details>")
                lines.append("")
        citations = entry.get("citations") or []
        if citations:
            lines.append("### 引用")
            lines.append("")
            for item in citations:
                lines.append(f"- {_citation_label(item)}")
            lines.append("")
    lines.append("---")
    lines.append("")
    return "\n".join(lines)

"""Outbound message/card queuing and reply helpers (P1-09 split, P2-10 adapter)."""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any, cast

from polyopus.domains.channels.adapters import get_adapter
from polyopus.domains.channels.adapters.base import ChannelAdapter
from polyopus.domains.channels.transport import (
    _channel,
    _now,
    _record_message,
)
from polyopus.domains.channels.transport import (
    _deliver as _deliver,
)
from polyopus.platform.errors import AppError


def _adapter_of(
    conn: sqlite3.Connection, tenant_id: str, channel_id: str,
) -> ChannelAdapter | None:
    row = conn.execute(
        "SELECT kind FROM channels WHERE tenant_id = ? AND channel_id = ?",
        (tenant_id, channel_id),
    ).fetchone()
    if row is None:
        return None
    return get_adapter(str(row[0]))


def send_text(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    channel_id: str,
    chat_id: str,
    text: str,
    ticket_id: str | None = None,
    thread_id: str | None = None,
) -> dict[str, Any]:
    row = _channel(conn, tenant_id, channel_id)
    delivery = get_adapter(str(row["kind"])).send(
        row, chat_id=chat_id, text=text,
    )
    ok, message_id, error = delivery.ok, delivery.message_id, delivery.error
    _record_message(
        conn, tenant_id=tenant_id, channel_id=channel_id,
        direction="outbound",
        external_id=message_id or "out_" + secrets.token_hex(8),
        thread_id=thread_id, ticket_id=ticket_id, actor_id=None, actor_kind="bot",
        payload={"chat_id": chat_id, "text": text},
        status="sent" if ok else "failed",
        error_code=error,
    )
    if not ok:
        raise AppError("CHANNEL_SEND_FAILED", details={"reason": error or "send failed"})
    return {"ok": True, "messageId": message_id}


def enqueue_text(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    channel_id: str,
    chat_id: str,
    text: str,
    ticket_id: str | None = None,
    thread_id: str | None = None,
) -> str:
    """Queue one outbound text; the channel worker delivers it later."""
    message_id = "cm_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO channel_messages"
        " (message_id, tenant_id, channel_id, direction, external_id,"
        "  thread_id, ticket_id, actor_id, actor_kind, payload_json, status,"
        "  error_code, created_at)"
        " VALUES (?, ?, ?, 'outbound', ?, ?, ?, NULL, 'bot', ?, 'queued', NULL, ?)",
        (
            message_id, tenant_id, channel_id, "out_" + secrets.token_hex(8),
            thread_id, ticket_id,
            json.dumps({"chat_id": chat_id, "text": text}, ensure_ascii=False),
            _now(),
        ),
    )
    conn.commit()
    return message_id


def enqueue_card(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    channel_id: str,
    chat_id: str,
    card: dict[str, Any],
    ticket_id: str | None = None,
    thread_id: str | None = None,
    kind: str = "card",
    update_message_id: str = "",
) -> str:
    """Queue one interactive card; the channel worker delivers it later.

    `kind` marks approval cards so a finished ticket can turn the card the
    user just clicked into the result card instead of adding a second one.
    When `update_message_id` is set the worker edits that message in place
    and only falls back to a new message if Feishu refuses the update.
    """
    message_id = "cm_" + secrets.token_hex(8)
    payload: dict[str, Any] = {"chat_id": chat_id, "card": card, "kind": kind}
    if update_message_id:
        payload["update_message_id"] = update_message_id
    conn.execute(
        "INSERT INTO channel_messages"
        " (message_id, tenant_id, channel_id, direction, external_id,"
        "  thread_id, ticket_id, actor_id, actor_kind, payload_json, status,"
        "  error_code, created_at)"
        " VALUES (?, ?, ?, 'outbound', ?, ?, ?, NULL, 'bot', ?, 'queued', NULL, ?)",
        (
            message_id, tenant_id, channel_id, "out_" + secrets.token_hex(8),
            thread_id, ticket_id,
            json.dumps(payload, ensure_ascii=False),
            _now(),
        ),
    )
    conn.commit()
    return message_id


def _db_file(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("PRAGMA database_list").fetchone()
    path = str(row[2]) if row is not None and row[2] else ""
    return path or None


def _origin_inbound(
    conn: sqlite3.Connection, ticket_id: str,
) -> sqlite3.Row | None:
    return cast(sqlite3.Row | None, conn.execute(
        """
        SELECT tenant_id, channel_id, thread_id, payload_json
        FROM channel_messages
        WHERE direction = 'inbound' AND ticket_id = ?
        ORDER BY id DESC LIMIT 1
        """,
        (ticket_id,),
    ).fetchone())


def _chat_id_of(payload_json: object) -> str:
    try:
        payload = json.loads(str(payload_json or "{}"))
        return str(
            ((payload.get("event") or {}).get("message") or {}).get("chat_id") or ""
        )
    except ValueError:
        return ""


def _approval_parts(payload: dict[str, Any]) -> tuple[str, str, str]:
    """(tool label, tool key, args preview) from an approval attention payload."""
    actions = payload.get("actions")
    first = (
        actions[0]
        if isinstance(actions, list) and actions and isinstance(actions[0], dict)
        else {}
    )
    label = str(
        payload.get("tool_label") or payload.get("tool")
        or first.get("tool_label") or first.get("tool") or "工具操作"
    )
    tool_key = str(first.get("tool") or payload.get("tool") or "")
    preview = str(first.get("args_preview") or "")
    return label, tool_key, preview


def _approval_risk(payload: dict[str, Any]) -> str:
    actions = payload.get("actions")
    first = (
        actions[0]
        if isinstance(actions, list) and actions and isinstance(actions[0], dict)
        else {}
    )
    return str(first.get("risk") or "high")


def enqueue_approval_request(
    conn: sqlite3.Connection, *, ticket_id: str,
) -> str | None:
    """Tell the origin chat that a tool call is waiting for /approve."""
    inbound = _origin_inbound(conn, ticket_id)
    if inbound is None:
        return None
    chat_id = _chat_id_of(inbound["payload_json"])
    if not chat_id:
        return None
    pending = conn.execute(
        "SELECT attention_id, payload_json FROM attentions"
        " WHERE tenant_id = ? AND ticket_id = ? AND status = 'pending'"
        " AND source_type = 'approval' ORDER BY id DESC LIMIT 1",
        (inbound["tenant_id"], ticket_id),
    ).fetchone()
    if pending is None:
        return None
    try:
        payload = json.loads(str(pending["payload_json"] or "{}"))
    except ValueError:
        payload = {}
    label, tool_key, preview = _approval_parts(payload)
    risk = _approval_risk(payload)
    adapter = _adapter_of(
        conn, str(inbound["tenant_id"]), str(inbound["channel_id"]),
    )
    if adapter is None:
        return None
    title_row = conn.execute(
        "SELECT title FROM tickets WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()
    card = adapter.approval_card(
        ticket_title=str(title_row[0] if title_row is not None else "任务"),
        tool_label=label,
        tool_key=tool_key,
        args_preview=preview,
        attention_id=str(pending["attention_id"]),
        ticket_id=ticket_id,
        allow_session=risk not in ("high", "critical"),
    )
    return enqueue_card(
        conn, tenant_id=str(inbound["tenant_id"]),
        channel_id=str(inbound["channel_id"]), chat_id=chat_id,
        card=card, ticket_id=ticket_id,
        thread_id=inbound["thread_id"], kind="approval",
    )


def _ticket_url(ticket_id: str) -> str:
    """Absolute PolyOpus task link for cards (empty when not configured)."""
    if not ticket_id:
        return ""
    try:
        from polyopus.config import load_settings

        base = str(load_settings().public_base_url or "").rstrip("/")
    except Exception:  # noqa: BLE001 - a broken link must not drop the card
        return ""
    return f"{base}/tasks?ticketId={ticket_id}" if base else ""


def enqueue_ticket_reply(
    conn: sqlite3.Connection,
    *,
    ticket_id: str,
    state: str,
    summary: str = "",
) -> str | None:
    """Send the ticket's latest assistant answer back to the origin chat."""
    inbound = _origin_inbound(conn, ticket_id)
    if inbound is None:
        return None
    chat_id = _chat_id_of(inbound["payload_json"])
    if not chat_id:
        return None
    thread_id = inbound["thread_id"]
    answer = ""
    if state == "ready" and thread_id:
        answer_row = conn.execute(
            "SELECT content FROM messages WHERE thread_id = ? AND role = 'assistant'"
            " AND content <> '' ORDER BY seq DESC LIMIT 1",
            (thread_id,),
        ).fetchone()
        if answer_row is not None:
            answer = str(answer_row[0] or "").strip()
    # Only a completed run deserves the model's full answer; terminal cards
    # (expired/denied/blocked/failed) use the short report summary instead of
    # dumping the follow-up assistant message into the chat.
    body = answer or summary
    adapter = _adapter_of(
        conn, str(inbound["tenant_id"]), str(inbound["channel_id"]),
    )
    if adapter is None:
        return None
    title_row = conn.execute(
        "SELECT title FROM tickets WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()
    card = adapter.result_card(
        state=state, summary=body,
        ticket_title=str(title_row[0] if title_row is not None else ""),
        ticket_id=ticket_id,
        ticket_url=_ticket_url(ticket_id),
    )
    # One task, one card: whatever the user just clicked becomes the result.
    approval = conn.execute(
        "SELECT id, message_id, external_id, status FROM channel_messages"
        " WHERE direction = 'outbound' AND ticket_id = ?"
        " AND status IN ('queued', 'sent')"
        " AND json_extract(payload_json, '$.kind') = 'approval'"
        " ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    if approval is not None and str(approval["status"]) == "queued":
        conn.execute(
            "UPDATE channel_messages SET payload_json = ? WHERE id = ?",
            (
                json.dumps(
                    {"chat_id": chat_id, "card": card, "kind": "result"},
                    ensure_ascii=False,
                ),
                approval["id"],
            ),
        )
        conn.commit()
        return str(approval["message_id"])
    update_message_id = (
        str(approval["external_id"] or "").strip()
        if approval is not None else ""
    )
    return enqueue_card(
        conn, tenant_id=str(inbound["tenant_id"]),
        channel_id=str(inbound["channel_id"]), chat_id=chat_id,
        card=card, ticket_id=ticket_id,
        thread_id=thread_id, kind="result",
        update_message_id=update_message_id,
    )

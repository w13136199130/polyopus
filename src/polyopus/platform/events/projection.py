"""Minimal projection: events -> messages (M0-15).

Payloads follow docs/11: `message.started` carries role/index; text arrives as
blocks on `message.completed`.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from polyopus.platform.events.store import Event, EventStore

MESSAGE_EVENTS = {"message.started", "message.completed", "message.failed"}


def _text_of(blocks: Any) -> str:
    if not isinstance(blocks, list):
        return ""
    parts = [
        str(b.get("text", ""))
        for b in blocks
        if isinstance(b, dict) and b.get("type") == "text"
    ]
    return "".join(parts)


def apply(conn: sqlite3.Connection, event: Event) -> bool:
    """Apply one event; returns True when it touched a projection."""
    if event.type not in MESSAGE_EVENTS:
        return False
    payload: dict[str, Any] = event.payload
    message_id = payload.get("message_id")
    if not message_id:
        return False

    role = payload.get("role")
    blocks = payload.get("blocks")
    content_json = (
        json.dumps(blocks, ensure_ascii=False)
        if isinstance(blocks, list) else None
    )
    if event.type == "message.completed":
        content = _text_of(blocks)
        status = "completed"
    elif event.type == "message.started":
        content = ""
        status = "streaming"
    else:
        content = _text_of(blocks)
        status = "failed"
    now = int(time.time())
    # messages.seq is unique per thread; the event seq already guarantees that.
    seq = event.seq
    finish_reason = str(payload.get("finish_reason") or "")

    conn.execute(
        """
        INSERT INTO messages
          (tenant_id, message_id, thread_id, turn_id, role, content, content_json,
           status, seq, created_at, updated_at, finish_reason)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(message_id) DO UPDATE SET
          content = excluded.content,
          content_json = excluded.content_json,
          status = excluded.status,
          role = COALESCE(excluded.role, messages.role),
          updated_at = excluded.updated_at,
          finish_reason = CASE WHEN excluded.finish_reason <> ''
            THEN excluded.finish_reason ELSE messages.finish_reason END
        """,
        (
            event.tenant_id,
            message_id,
            event.thread_id,
            event.turn_id,
            role or "assistant",
            content,
            content_json,
            status,
            seq,
            now,
            now,
            finish_reason,
        ),
    )
    if event.type == "message.completed" and (role or "assistant") == "assistant":
        # CHAT-016: a completed assistant message bumps the conversation's
        # unread badge; POST /threads/{id}/read clears it idempotently.
        conn.execute(
            "UPDATE threads SET unread_count = unread_count + 1,"
            " last_message_at = ?, updated_at = ?"
            " WHERE tenant_id = ? AND thread_id = ?",
            (now, now, event.tenant_id, event.thread_id),
        )
    return True


def rebuild(conn: sqlite3.Connection, store: EventStore, thread_id: str) -> int:
    conn.execute("DELETE FROM messages WHERE thread_id = ?", (thread_id,))
    applied = 0
    for event in store.read(thread_id):
        applied += 1 if apply(conn, event) else 0
    return applied

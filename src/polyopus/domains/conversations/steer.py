"""Persistent mid-turn steering queue (LV2-04 / CHAT-005).

Steers are stored in ``steer_queue`` (not process memory) so a refresh or a
worker restart never loses a queued interjection. The engine drains queued
items only at safe boundaries: before a model round starts and before a turn
would finish naturally. Status transitions are ack/drained/removed/rejected,
each mirrored as a ``steer.*`` event on the conversation stream.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from typing import Any, cast

from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

MAX_DEPTH = 10
MAX_TOTAL_BYTES = 256 * 1024
MAX_TEXT_CHARS = 20_000
STEER_KINDS = ("text", "image", "file")


def _now() -> int:
    return int(time.time())


def _turn_row(
    conn: sqlite3.Connection, *, tenant_id: str, turn_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT turn_id, thread_id, tenant_id, status FROM turns"
        " WHERE tenant_id = ? AND turn_id = ?",
        (tenant_id, turn_id),
    ).fetchone()
    if row is None:
        raise AppError("TURN_NOT_FOUND", details={"turnId": turn_id})
    return cast(sqlite3.Row, row)


def _parse_payload(raw: object) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _view(row: sqlite3.Row) -> dict[str, Any]:
    payload = _parse_payload(row["payload_json"])
    text = str(payload.get("text") or "")
    return {
        "id": str(row["steer_id"]),
        "steerId": str(row["steer_id"]),
        "turnId": str(row["turn_id"]),
        "kind": str(row["kind"]),
        "content": payload.get("content", text),
        "text": text,
        "status": str(row["status"]),
        "clientPendingId": payload.get("clientPendingId"),
        "payload": payload,
        "createdAt": int(row["created_at"]),
        "drainedAt": row["drained_at"],
    }


def normalize_content(kind: str, content: Any) -> tuple[str, dict[str, Any]]:
    """Validate a steer request and return (injected_text, payload)."""
    clean_kind = (kind or "text").strip().lower()
    if clean_kind not in STEER_KINDS:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "kind"},
        )
    payload: dict[str, Any] = {}
    if clean_kind == "text":
        if isinstance(content, str):
            text = content
            payload["content"] = content
        elif isinstance(content, dict):
            raw = content.get("text")
            if raw is None:
                raw = content.get("content")
            if not isinstance(raw, str):
                raise AppError(
                    "VALIDATION_FAILED", details={"field": "content"},
                )
            text = raw
            payload["content"] = content
        else:
            raise AppError(
                "VALIDATION_FAILED", details={"field": "content"},
            )
        if not text.strip():
            raise AppError(
                "VALIDATION_FAILED", details={"fields": {"content": "required"}},
            )
        if len(text) > MAX_TEXT_CHARS:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "content", "maxLength": MAX_TEXT_CHARS},
            )
        payload["text"] = text
        return text, payload
    if isinstance(content, str):
        if not content.strip():
            raise AppError(
                "VALIDATION_FAILED", details={"fields": {"content": "required"}},
            )
        payload["content"] = content
        inject = content
    elif isinstance(content, dict):
        if not content:
            raise AppError(
                "VALIDATION_FAILED", details={"fields": {"content": "required"}},
            )
        payload["content"] = content
        raw_text = content.get("text")
        if isinstance(raw_text, str) and raw_text.strip():
            inject = raw_text
        else:
            label = "图片" if clean_kind == "image" else "文件"
            ref = (
                content.get("attachmentId")
                or content.get("artifactId")
                or content.get("name")
                or content.get("path")
                or ""
            )
            inject = f"[{label}插话: {ref}]" if ref else f"[{label}插话]"
    else:
        raise AppError("VALIDATION_FAILED", details={"field": "content"})
    payload["text"] = inject
    return inject, payload


def enqueue(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    turn_id: str,
    kind: str = "text",
    content: Any,
    client_pending_id: str | None = None,
    actor_id: str | None = None,
) -> dict[str, Any]:
    """Queue one steer on a running turn; returns the ack view."""
    turn = _turn_row(conn, tenant_id=tenant_id, turn_id=turn_id)
    status = str(turn["status"])
    if status == "waiting_approval":
        raise AppError(
            "STEER_REJECTED",
            details={"reason": "awaiting_approval", "turnId": turn_id},
        )
    if status != "running":
        raise AppError(
            "STEER_REJECTED",
            details={"reason": "turn_not_running", "status": status,
                     "turnId": turn_id},
        )
    thread_id = str(turn["thread_id"])
    inject_text, payload = normalize_content(kind, content)
    client_id = (client_pending_id or "").strip() or None
    if client_id:
        payload["clientPendingId"] = client_id[:120]
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    if len(body.encode("utf-8")) > MAX_TOTAL_BYTES:
        raise AppError(
            "STEER_REJECTED",
            details={"reason": "too_large", "limitBytes": MAX_TOTAL_BYTES},
        )
    queued_rows = conn.execute(
        "SELECT payload_json FROM steer_queue"
        " WHERE tenant_id = ? AND turn_id = ? AND status = 'queued'",
        (tenant_id, turn_id),
    ).fetchall()
    if len(queued_rows) >= MAX_DEPTH:
        raise AppError(
            "STEER_REJECTED",
            details={"reason": "queue_full", "limit": MAX_DEPTH},
        )
    used_bytes = sum(
        len(str(row["payload_json"] or "").encode("utf-8"))
        for row in queued_rows
    )
    if used_bytes + len(body.encode("utf-8")) > MAX_TOTAL_BYTES:
        raise AppError(
            "STEER_REJECTED",
            details={"reason": "too_large", "limitBytes": MAX_TOTAL_BYTES},
        )
    steer_id = "st_" + secrets.token_hex(8)
    now = _now()
    with transaction(conn):
        conn.execute(
            "INSERT INTO steer_queue"
            " (steer_id, tenant_id, turn_id, kind, payload_json, status,"
            "  created_at, drained_at)"
            " VALUES (?, ?, ?, ?, ?, 'queued', ?, NULL)",
            (steer_id, tenant_id, turn_id, str(kind or "text").lower(),
             body, now),
        )
    event_payload: dict[str, Any] = {
        "steer_id": steer_id,
        "turn_id": turn_id,
        "kind": str(kind or "text").lower(),
        "text": inject_text,
        "status": "queued",
    }
    if client_id:
        event_payload["clientPendingId"] = client_id
    if actor_id:
        event_payload["actor_id"] = actor_id
    store.append(
        thread_id,
        "steer.queued",
        event_payload,
        tenant_id=tenant_id,
        turn_id=turn_id,
    )
    row = conn.execute(
        "SELECT * FROM steer_queue WHERE steer_id = ?", (steer_id,),
    ).fetchone()
    assert row is not None
    return _view(row)


def list_for_turn(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    turn_id: str,
    status: str | None = None,
) -> list[dict[str, Any]]:
    _turn_row(conn, tenant_id=tenant_id, turn_id=turn_id)
    if status is None:
        rows = conn.execute(
            "SELECT * FROM steer_queue WHERE tenant_id = ? AND turn_id = ?"
            " ORDER BY created_at, id",
            (tenant_id, turn_id),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM steer_queue"
            " WHERE tenant_id = ? AND turn_id = ? AND status = ?"
            " ORDER BY created_at, id",
            (tenant_id, turn_id, status),
        ).fetchall()
    return [_view(row) for row in rows]


def remove(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    turn_id: str,
    steer_id: str,
) -> dict[str, Any]:
    """Withdraw a still-queued steer (CAS queued -> removed)."""
    turn = _turn_row(conn, tenant_id=tenant_id, turn_id=turn_id)
    row = conn.execute(
        "SELECT * FROM steer_queue"
        " WHERE tenant_id = ? AND turn_id = ? AND steer_id = ?",
        (tenant_id, turn_id, steer_id),
    ).fetchone()
    if row is None or str(row["status"]) != "queued":
        raise AppError(
            "STEER_NOT_FOUND", details={"steerId": steer_id},
        )
    with transaction(conn):
        cur = conn.execute(
            "UPDATE steer_queue SET status = 'removed'"
            " WHERE steer_id = ? AND tenant_id = ? AND status = 'queued'",
            (steer_id, tenant_id),
        )
        if cur.rowcount != 1:
            raise AppError(
                "STEER_NOT_FOUND", details={"steerId": steer_id},
            )
    store.append(
        str(turn["thread_id"]),
        "steer.removed",
        {"steer_id": steer_id, "turn_id": turn_id, "status": "removed"},
        tenant_id=tenant_id,
        turn_id=turn_id,
    )
    updated = conn.execute(
        "SELECT * FROM steer_queue WHERE steer_id = ?", (steer_id,),
    ).fetchone()
    assert updated is not None
    return _view(updated)


def drain_pending(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
) -> list[dict[str, Any]]:
    """Claim every queued steer for this turn and materialize user messages.

    Returns the drained items (order preserved). The row CAS prevents two
    workers/races from injecting the same steer twice.
    """
    rows = conn.execute(
        "SELECT * FROM steer_queue"
        " WHERE tenant_id = ? AND turn_id = ? AND status = 'queued'"
        " ORDER BY created_at, id",
        (tenant_id, turn_id),
    ).fetchall()
    if not rows:
        return []
    drained: list[dict[str, Any]] = []
    now = _now()
    with transaction(conn):
        for row in rows:
            steer_id = str(row["steer_id"])
            cur = conn.execute(
                "UPDATE steer_queue SET status = 'drained', drained_at = ?"
                " WHERE steer_id = ? AND tenant_id = ? AND status = 'queued'",
                (now, steer_id, tenant_id),
            )
            if cur.rowcount != 1:
                continue
            payload = _parse_payload(row["payload_json"])
            text = str(payload.get("text") or "")
            message_id = "msg_" + secrets.token_hex(8)
            seq = int(conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages"
                " WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()[0])
            blocks = [
                {"type": "text", "text": text},
                {"type": "steer", "steerId": steer_id},
            ]
            conn.execute(
                "INSERT INTO messages"
                " (tenant_id, message_id, thread_id, turn_id, role, content,"
                "  content_json, status, seq, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, 'user', ?, ?, 'completed', ?, ?, ?)",
                (
                    tenant_id, message_id, thread_id, turn_id, text,
                    json.dumps(blocks, ensure_ascii=False), seq, now, now,
                ),
            )
            drained.append({
                "steer_id": steer_id,
                "turn_id": turn_id,
                "kind": str(row["kind"]),
                "text": text,
                "content": payload.get("content"),
                "message_id": message_id,
                "clientPendingId": payload.get("clientPendingId"),
            })
    if not drained:
        return []
    for item in drained:
        event_payload: dict[str, Any] = {
            "steer_id": item["steer_id"],
            "turn_id": turn_id,
            "status": "drained",
            "text": item["text"],
            "messageId": item["message_id"],
        }
        if item.get("clientPendingId"):
            event_payload["clientPendingId"] = item["clientPendingId"]
        store.append(
            thread_id,
            "steer.drained",
            event_payload,
            tenant_id=tenant_id,
            turn_id=turn_id,
        )
    return drained


def reject_pending(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    reason: str = "turn_finished",
) -> int:
    """Terminal cleanup: queued steers that never reached a boundary."""
    rows = conn.execute(
        "SELECT steer_id, payload_json FROM steer_queue"
        " WHERE tenant_id = ? AND turn_id = ? AND status = 'queued'",
        (tenant_id, turn_id),
    ).fetchall()
    if not rows:
        return 0
    rejected: list[str] = []
    with transaction(conn):
        for row in rows:
            cur = conn.execute(
                "UPDATE steer_queue SET status = 'rejected'"
                " WHERE steer_id = ? AND tenant_id = ? AND status = 'queued'",
                (str(row["steer_id"]), tenant_id),
            )
            if cur.rowcount == 1:
                rejected.append(str(row["steer_id"]))
    for steer_id in rejected:
        store.append(
            thread_id,
            "steer.rejected",
            {"steer_id": steer_id, "turn_id": turn_id,
             "status": "rejected", "reason": reason},
            tenant_id=tenant_id,
            turn_id=turn_id,
        )
    return len(rejected)


__all__ = [
    "MAX_DEPTH",
    "MAX_TEXT_CHARS",
    "MAX_TOTAL_BYTES",
    "STEER_KINDS",
    "drain_pending",
    "enqueue",
    "list_for_turn",
    "normalize_content",
    "reject_pending",
    "remove",
]

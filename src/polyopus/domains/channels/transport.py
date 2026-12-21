"""Feishu transport primitives shared by channel modules (P1-09 split).

Contains credential encryption, row views, DB helpers, token exchange and the
low-level message/card HTTP calls.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from typing import Any, cast

import httpx

from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.platform.security import secretbox
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.channels")

FEISHU_BASE = "https://open.feishu.cn"


def _now() -> int:
    return int(time.time())


def _base_url() -> str:
    return os.environ.get("POLY_FEISHU_BASE", FEISHU_BASE).rstrip("/")


def _secret_key() -> str:
    from polyopus.config import load_settings

    return str(load_settings().secret_key)


def _encrypt(credentials: dict[str, Any]) -> str:
    return secretbox.encrypt(
        json.dumps(credentials, ensure_ascii=False), _secret_key(),
        purpose="channel",
    )


def _decrypt(token: str) -> dict[str, Any]:
    try:
        value = json.loads(secretbox.decrypt(token, _secret_key(), purpose="channel"))
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _config(row: sqlite3.Row) -> dict[str, Any]:
    try:
        value = json.loads(str(row["config_json"] or "{}"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _normalize_approvers(values: list[str] | None) -> list[str]:
    seen: list[str] = []
    for value in values or []:
        item = str(value).strip()
        if item and item not in seen:
            seen.append(item)
    return seen


def _credential_flags(row: sqlite3.Row) -> dict[str, bool]:
    """Which write-only credentials are set — never their values."""
    creds = _decrypt(str(row["credential_ref"] or ""))
    return {
        "appSecret": bool(creds.get("app_secret")),
        "verificationToken": bool(creds.get("verification_token")),
        "encryptKey": bool(creds.get("encrypt_key")),
    }


def _view(row: sqlite3.Row) -> dict[str, Any]:
    cfg = _config(row)
    return {
        "channelId": row["channel_id"],
        "kind": row["kind"],
        "displayName": row["display_name"],
        "status": row["status"],
        "appId": cfg.get("app_id"),
        "sourceId": cfg.get("source_id"),
        "approvers": cfg.get("approvers") or [],
        "credentialsSet": _credential_flags(row),
        "webhookPath": f"/api/v1/channels/{row['kind']}/{row['channel_id']}/events",
        "lastError": row["last_error"],
        "createdBy": str(row["created_by"] or ""),
        "visibility": str(row["visibility"] or "owner"),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _channel(
    conn: sqlite3.Connection, tenant_id: str, channel_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM channels WHERE tenant_id = ? AND channel_id = ?",
        (tenant_id, channel_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"channelId": channel_id})
    return cast(sqlite3.Row, row)


def _tenant_token(row: sqlite3.Row) -> str:
    cfg = _config(row)
    creds = _decrypt(str(row["credential_ref"] or ""))
    app_id = str(cfg.get("app_id") or "")
    app_secret = str(creds.get("app_secret") or "")
    if not app_id or not app_secret:
        raise AppError("CHANNEL_NOT_CONFIGURED")
    try:
        response = httpx.post(
            f"{_base_url()}/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
            timeout=10,
        )
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise AppError(
            "CHANNEL_AUTH_FAILED", details={"reason": str(exc)},
        ) from exc
    if int(payload.get("code") or 0) != 0:
        raise AppError("CHANNEL_AUTH_FAILED", details={
            "reason": payload.get("msg") or "tenant_access_token failed",
        })
    return str(payload.get("tenant_access_token") or "")


def _deliver(
    row: sqlite3.Row, *, chat_id: str, text: str = "",
    card: dict[str, Any] | None = None,
) -> tuple[bool, str, str | None]:
    token = _tenant_token(row)
    msg_type = "interactive" if card is not None else "text"
    content = card if card is not None else {"text": text}
    try:
        response = httpx.post(
            f"{_base_url()}/open-apis/im/v1/messages",
            params={"receive_id_type": "chat_id"},
            headers={"Authorization": f"Bearer {token}"},
            json={
                "receive_id": chat_id,
                "msg_type": msg_type,
                "content": json.dumps(content, ensure_ascii=False),
            },
            timeout=15,
        )
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        return False, "", str(exc)
    ok = int(payload.get("code") or 0) == 0
    message_id = str((payload.get("data") or {}).get("message_id") or "")
    return ok, message_id, None if ok else str(payload.get("msg") or "send failed")


def _update_card(
    row: sqlite3.Row, *, message_id: str, card: dict[str, Any],
) -> tuple[bool, str | None]:
    """Edit a card message the bot already sent (needs config.update_multi)."""
    token = _tenant_token(row)
    try:
        response = httpx.patch(
            f"{_base_url()}/open-apis/im/v1/messages/{message_id}",
            headers={"Authorization": f"Bearer {token}"},
            json={"content": json.dumps(card, ensure_ascii=False)},
            timeout=15,
        )
        payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        return False, str(exc)
    ok = int(payload.get("code") or 0) == 0
    return ok, None if ok else str(payload.get("msg") or "update failed")


def _emit_channel_event(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    kind: str,
    *,
    external_id: str = "",
    error: str | None = None,
) -> None:
    """Record a terminal delivery outcome on the ticket thread (best effort)."""
    thread_id = str(row["thread_id"] or "")
    ticket_id = str(row["ticket_id"] or "")
    if not thread_id or (kind == "channel.sent" and not ticket_id):
        return
    payload: dict[str, Any] = {"channel_id": str(row["channel_id"])}
    if kind == "channel.sent":
        payload.update({
            "ticket_id": ticket_id,
            "target": {"kind": "feishu", "id": str(row["channel_id"])},
            "external_id": external_id,
            "idem_key": str(row["message_id"]),
        })
    else:
        payload.update({
            "code": "delivery_failed",
            "message": str(error or "send failed"),
            "retryable": False,
        })
    try:
        EventStore(conn).append(
            thread_id, kind, payload, tenant_id=str(row["tenant_id"]),
        )
    except Exception as exc:  # noqa: BLE001 - events must not break delivery
        tlog.log(
            logger, 30, "channel.event_append_failed",
            kind=kind, error=str(exc),
        )


def _fail_outbound(conn: sqlite3.Connection, row: sqlite3.Row, error: str) -> None:
    """Dead-letter an outbound row that retrying cannot fix."""
    conn.execute(
        "UPDATE channel_messages SET status = 'failed', error_code = ?,"
        " attempts = attempts + 1, next_retry_at = NULL WHERE id = ?",
        (error, row["id"]),
    )
    conn.commit()
    _emit_channel_event(conn, row, "channel.failed", error=error)


def _record_message(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    channel_id: str,
    direction: str,
    external_id: str,
    thread_id: str | None,
    ticket_id: str | None,
    actor_id: str | None,
    actor_kind: str | None,
    payload: dict[str, Any],
    status: str,
    error_code: str | None = None,
) -> bool:
    try:
        conn.execute(
            "INSERT INTO channel_messages"
            " (message_id, tenant_id, channel_id, direction, external_id,"
            "  thread_id, ticket_id, actor_id, actor_kind, payload_json, status,"
            "  error_code, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "cm_" + secrets.token_hex(8), tenant_id, channel_id, direction,
                external_id, thread_id, ticket_id, actor_id, actor_kind,
                json.dumps(payload, ensure_ascii=False)[:20000], status,
                error_code, _now(),
            ),
        )
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        conn.rollback()
        return False

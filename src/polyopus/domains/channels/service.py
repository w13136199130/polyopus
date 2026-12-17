"""v1.1 channels: Feishu ingress/egress over the existing intake pipeline.

A channel owns a hidden backing source (`kind=channel_feishu`), so inbound
messages reuse the Gate, dedupe, ticket and subscription machinery instead of
creating a parallel task path.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import httpx
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from polyopus.domains.audit import service as audit
from polyopus.domains.channels import cards as cardkit
from polyopus.domains.channels import routing as channel_routing
from polyopus.domains.intake import service as intake
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.platform.security import secretbox
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.channels")

TENANT = "default"
SUPPORTED_KINDS = ("feishu",)
SOURCE_KIND = "channel_feishu"
FEISHU_BASE = "https://open.feishu.cn"
# Outbound delivery: bounded retries with backoff (CHAN-003). Dead-lettered
# rows stay `failed` with error_code so operators can see what was lost.
MAX_DELIVERY_ATTEMPTS = 3
RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 300
# Feishu event callbacks older than this are rejected (replay window).
EVENT_MAX_AGE_SECONDS = 600


def _now() -> int:
    return int(time.time())


def _base_url() -> str:
    return os.environ.get("POLY_FEISHU_BASE", FEISHU_BASE).rstrip("/")


def _secret_key() -> str:
    from polyopus.config import load_settings

    return str(load_settings().secret_key)


def _encrypt(credentials: dict[str, Any]) -> str:
    return secretbox.encrypt(
        json.dumps(credentials, ensure_ascii=False), _secret_key()
    )


def _decrypt(token: str) -> dict[str, Any]:
    try:
        value = json.loads(secretbox.decrypt(token, _secret_key()))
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


def ensure_access(
    conn: sqlite3.Connection, *, tenant_id: str, channel_id: str,
    user_id: str, write: bool = False,
) -> sqlite3.Row:
    """Owner edits; shared/all/group-granted channels are read-only."""
    row = _channel(conn, tenant_id, channel_id)
    owner = str(row["created_by"] or "")
    visibility = str(row["visibility"] or "owner")
    if write:
        allowed = owner == user_id
    else:
        allowed = owner == user_id or visibility == "all"
        if not allowed:
            from polyopus.domains.identity import grants as grant_service

            allowed = grant_service.has_view(
                conn, tenant_id=tenant_id, resource_type="channel",
                resource_key=channel_id, user_id=user_id,
            )
    if not allowed:
        raise AppError("NOT_FOUND", details={"channelId": channel_id})
    return row


def list_channels(
    conn: sqlite3.Connection, *, tenant_id: str,
    viewer_id: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM channels WHERE tenant_id = ?"
        " ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
        (tenant_id, max(1, min(limit, 500)), max(0, offset)),
    ).fetchall()
    if viewer_id is None:
        return [_view(row) for row in rows]
    from polyopus.domains.identity import grants as grant_service

    granted = grant_service.viewable_keys(
        conn, tenant_id=tenant_id, resource_type="channel", user_id=viewer_id,
    )
    return [
        _view(row) for row in rows
        if str(row["created_by"] or "") == viewer_id
        or str(row["visibility"] or "owner") == "all"
        or str(row["channel_id"]) in granted
    ]


def list_agent_channels(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    viewer_id: str | None = None,
) -> list[dict[str, Any]]:
    """Channels plus whether each one routes to this expert."""
    rows = conn.execute(
        """
        SELECT c.*, ac.agent_id AS bound_agent_id,
               COALESCE(a.name, '') AS bound_agent_name
        FROM channels c
        LEFT JOIN agent_channels ac
          ON ac.tenant_id = c.tenant_id AND ac.channel_id = c.channel_id
        LEFT JOIN agents a
          ON a.tenant_id = ac.tenant_id AND a.agent_id = ac.agent_id
         AND a.deleted_at IS NULL
        WHERE c.tenant_id = ?
        ORDER BY c.updated_at DESC, c.id DESC
        """,
        (tenant_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        if viewer_id is not None and str(row["created_by"] or "") != viewer_id:
            # Only the channel owner may bind an expert to it.
            continue
        view = _view(row)
        bound = str(row["bound_agent_id"] or "")
        view["enabled"] = bound == agent_id
        view["agentId"] = bound or None
        view["boundAgentName"] = str(row["bound_agent_name"] or "")
        out.append(view)
    return out


def set_agent_channels(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    channel_ids: list[str],
    by: str = "system",
) -> list[dict[str, Any]]:
    """Bind selected channels to one expert (a channel has one owner)."""
    agent = conn.execute(
        "SELECT 1 FROM agents WHERE tenant_id = ? AND agent_id = ?"
        " AND deleted_at IS NULL",
        (tenant_id, agent_id),
    ).fetchone()
    if agent is None:
        raise AppError("NOT_FOUND", details={"agentId": agent_id})
    before = [
        channel["channelId"]
        for channel in list_agent_channels(
            conn, tenant_id=tenant_id, agent_id=agent_id,
        )
        if channel["enabled"]
    ]
    wanted: list[str] = []
    for raw in channel_ids:
        item = str(raw).strip()
        if item and item not in wanted:
            wanted.append(item)
    for channel_id in wanted:
        row = _channel(conn, tenant_id, channel_id)
        if by != "system" and str(row["created_by"] or "") != by:
            raise AppError("NOT_FOUND", details={"channelId": channel_id})
    now = _now()
    conn.execute(
        "DELETE FROM agent_channels WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    )
    for channel_id in wanted:
        conn.execute(
            "DELETE FROM agent_channels WHERE tenant_id = ? AND channel_id = ?",
            (tenant_id, channel_id),
        )
        conn.execute(
            "INSERT INTO agent_channels"
            " (tenant_id, agent_id, channel_id, enabled, created_at, updated_at)"
            " VALUES (?, ?, ?, 1, ?, ?)",
            (tenant_id, agent_id, channel_id, now, now),
        )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="channel.bind_agent", result="ok",
        actor_id=by, resource_type="agent", resource_id=agent_id,
        detail={
            "channelIds": wanted,
            "beforeHash": audit.capability_digest(before),
            "afterHash": audit.capability_digest(wanted),
        },
    )
    return list_agent_channels(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        viewer_id=by if by != "system" else None,
    )


def create_channel(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    kind: str,
    display_name: str,
    app_id: str,
    app_secret: str,
    verification_token: str | None = None,
    encrypt_key: str | None = None,
    approvers: list[str] | None = None,
    by: str = "system",
) -> dict[str, Any]:
    if kind not in SUPPORTED_KINDS:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "kind", "reason": "unsupported channel"},
        )
    name = display_name.strip()
    if not name or not app_id.strip() or not app_secret.strip():
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "appId/appSecret", "reason": "required"},
        )
    verification_clean = (verification_token or "").strip()
    if not verification_clean:
        from polyopus.config import is_dev_env, load_settings

        if not is_dev_env(load_settings().env):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "verificationToken", "reason": "required"},
            )
    channel_id = "ch_" + secrets.token_hex(8)
    source_id = "src_" + secrets.token_hex(8)
    now = _now()
    credentials = {
        "app_secret": app_secret.strip(),
        "verification_token": (verification_token or "").strip(),
        "encrypt_key": (encrypt_key or "").strip(),
    }
    source_name = f"飞书 · {name}"
    config = {
        "app_id": app_id.strip(),
        "source_id": source_id,
        "approvers": _normalize_approvers(approvers),
    }
    try:
        conn.execute(
            "INSERT INTO channels"
            " (channel_id, tenant_id, kind, display_name, config_json,"
            "  credential_ref, status, created_by, visibility,"
            "  created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'active', ?, 'owner', ?, ?)",
            (channel_id, tenant_id, kind, name,
             json.dumps(config, ensure_ascii=False),
             _encrypt(credentials), by, now, now),
        )
        conn.execute(
            "INSERT INTO sources"
            " (tenant_id, source_id, kind, name, config_json, status,"
            "  created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?)",
            (
                tenant_id, source_id, SOURCE_KIND, source_name,
                json.dumps({
                    "allow_actors": [],
                    "explicit_patterns": [],
                    "default_scope": ["workspace:default", "fs:write"],
                    "reply_style": "full",
                    "channel_id": channel_id,
                    "hidden": True,
                }, ensure_ascii=False),
                by, now, now,
            ),
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise AppError(
            "CONFLICT", details={"reason": "channel_name_taken"},
        ) from exc
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="channel.create", result="ok",
        actor_id=by, resource_type="channel", resource_id=channel_id,
        detail={"kind": kind, "displayName": name},
    )
    return _view(_channel(conn, tenant_id, channel_id))


def update_channel(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    channel_id: str,
    display_name: str | None = None,
    config: dict[str, Any] | None = None,
    credentials: dict[str, Any] | None = None,
    approvers: list[str] | None = None,
    status: str | None = None,
    by: str = "system",
) -> dict[str, Any]:
    row = _channel(conn, tenant_id, channel_id)
    cfg = _config(row)
    if approvers is not None:
        cfg["approvers"] = _normalize_approvers(approvers)
        config = {**(config or {}), "approvers": cfg["approvers"]}
    updates: list[str] = []
    params: list[object] = []
    if display_name is not None:
        name = display_name.strip()
        if not name:
            raise AppError("VALIDATION_FAILED", details={"field": "displayName"})
        updates.append("display_name = ?")
        params.append(name)
        source_id = str(cfg.get("source_id") or "")
        if source_id:
            conn.execute(
                "UPDATE sources SET name = ?, updated_at = ? WHERE source_id = ?",
                (f"飞书 · {name}", _now(), source_id),
            )
    if config:
        cfg.update(config)
        updates.append("config_json = ?")
        params.append(json.dumps(cfg, ensure_ascii=False))
    if credentials:
        current = _decrypt(str(row["credential_ref"] or ""))
        current.update({key: str(value).strip() for key, value in credentials.items()})
        updates.append("credential_ref = ?")
        params.append(_encrypt(current))
    if status is not None:
        if status not in ("active", "disabled", "error", "expired"):
            raise AppError("VALIDATION_FAILED", details={"field": "status"})
        updates.append("status = ?")
        params.append(status)
        source_id = str(cfg.get("source_id") or "")
        if source_id:
            conn.execute(
                "UPDATE sources SET status = ?, updated_at = ? WHERE source_id = ?",
                ("active" if status == "active" else "paused", _now(), source_id),
            )
    if not updates:
        return _view(row)
    updates.append("updated_at = ?")
    params.extend([_now(), tenant_id, channel_id])
    try:
        conn.execute(
            f"UPDATE channels SET {', '.join(updates)}"
            " WHERE tenant_id = ? AND channel_id = ?", params,
        )
    except sqlite3.IntegrityError as exc:
        conn.commit()
        raise AppError("CONFLICT", details={"reason": "channel_name_taken"}) from exc
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="channel.update", result="ok",
        actor_id=by, resource_type="channel", resource_id=channel_id,
        detail={"status": status, "displayName": display_name},
    )
    return _view(_channel(conn, tenant_id, channel_id))


def delete_channel(
    conn: sqlite3.Connection, *, tenant_id: str, channel_id: str, by: str = "system",
) -> None:
    row = _channel(conn, tenant_id, channel_id)
    cfg = _config(row)
    conn.execute(
        "DELETE FROM channels WHERE tenant_id = ? AND channel_id = ?",
        (tenant_id, channel_id),
    )
    source_id = str(cfg.get("source_id") or "")
    if source_id:
        conn.execute(
            "UPDATE sources SET status = 'paused', updated_at = ? WHERE source_id = ?",
            (_now(), source_id),
        )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="channel.delete", result="ok",
        actor_id=by, resource_type="channel", resource_id=channel_id,
        detail={"displayName": row["display_name"]},
    )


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


def probe(
    conn: sqlite3.Connection, *, tenant_id: str, channel_id: str,
) -> dict[str, Any]:
    row = _channel(conn, tenant_id, channel_id)
    try:
        token = _tenant_token(row)
        ok = bool(token)
        error = None if ok else "empty tenant_access_token"
    except AppError as exc:
        ok, error = False, str(exc)
    status = "active" if ok else "error"
    conn.execute(
        "UPDATE channels SET status = ?, last_error = ?, updated_at = ?"
        " WHERE tenant_id = ? AND channel_id = ?",
        (status, error, _now(), tenant_id, channel_id),
    )
    conn.commit()
    result = _view(_channel(conn, tenant_id, channel_id))
    result.update({"ok": ok, "error": error})
    return result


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


def _retry_delay(attempts: int) -> int:
    """Backoff after `attempts` failures: 30s, 120s, capped at 5 min."""
    delay = RETRY_BASE_SECONDS * (4 ** max(0, attempts - 1))
    return min(RETRY_MAX_SECONDS, int(delay))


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
    ok, message_id, error = _deliver(row, chat_id=chat_id, text=text)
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
    title_row = conn.execute(
        "SELECT title FROM tickets WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()
    card = cardkit.approval_card(
        ticket_title=str(title_row[0] if title_row is not None else "任务"),
        tool_label=label,
        tool_key=tool_key,
        args_preview=preview,
        attention_id=str(pending["attention_id"]),
        ticket_id=ticket_id,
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
    title_row = conn.execute(
        "SELECT title FROM tickets WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()
    card = cardkit.result_card(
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


def deliver_queued(conn: sqlite3.Connection, *, limit: int = 10) -> int:
    """Deliver queued outbound rows; returns how many reached Feishu.

    Transient failures stay `queued` with a backoff gate (`next_retry_at`)
    instead of being dropped; after MAX_DELIVERY_ATTEMPTS the row becomes a
    dead letter (`failed`) and a `channel.failed` event is recorded.
    """
    now = _now()
    rows = conn.execute(
        "SELECT * FROM channel_messages WHERE direction = 'outbound'"
        " AND status = 'queued'"
        " AND (next_retry_at IS NULL OR next_retry_at <= ?)"
        " ORDER BY id LIMIT ?", (now, max(1, limit)),
    ).fetchall()
    delivered = 0
    for queued in rows:
        # P0-08: claim with a visibility timeout before sending so two
        # workers/processes never deliver the same outbound row twice.
        lease_until = now + 30
        claimed = conn.execute(
            "UPDATE channel_messages SET next_retry_at = ?"
            " WHERE id = ? AND status = 'queued'"
            " AND (next_retry_at IS NULL OR next_retry_at <= ?)",
            (lease_until, queued["id"], now),
        )
        conn.commit()
        if claimed.rowcount != 1:
            continue
        channel = conn.execute(
            "SELECT * FROM channels WHERE tenant_id = ? AND channel_id = ?",
            (queued["tenant_id"], queued["channel_id"]),
        ).fetchone()
        if channel is None or str(channel["status"]) != "active":
            _fail_outbound(
                conn, queued,
                "channel missing" if channel is None else "channel disabled",
            )
            continue
        try:
            payload = json.loads(str(queued["payload_json"] or "{}"))
        except ValueError:
            payload = {}
        chat_id = str(payload.get("chat_id") or "")
        text = str(payload.get("text") or "")
        raw_card = payload.get("card")
        card = raw_card if isinstance(raw_card, dict) else None
        target = str(payload.get("update_message_id") or "")
        if target and card is not None:
            try:
                ok, error = _update_card(channel, message_id=target, card=card)
            except Exception as exc:  # noqa: BLE001 - token/transport failures
                ok, error = False, str(exc)
            if ok:
                conn.execute(
                    "UPDATE channel_messages SET status = 'sent', error_code = NULL,"
                    " attempts = attempts + 1, next_retry_at = NULL,"
                    " payload_json = ? WHERE id = ?",
                    (
                        json.dumps(
                            {"chat_id": chat_id, "card": card, "kind": "result"},
                            ensure_ascii=False,
                        ),
                        queued["id"],
                    ),
                )
                conn.commit()
                _emit_channel_event(
                    conn, queued, "channel.sent", external_id=target,
                )
                delivered += 1
                continue
            tlog.log(
                logger, 30, "channel.card_update_failed",
                channel_id=queued["channel_id"], message_id=target, error=error,
            )
            # Card could not be edited (older message or missing update_multi):
            # degrade to a fresh message instead of losing the result.
            conn.execute(
                "UPDATE channel_messages SET payload_json = ? WHERE id = ?",
                (
                    json.dumps(
                        {"chat_id": chat_id, "card": card, "kind": "result"},
                        ensure_ascii=False,
                    ),
                    queued["id"],
                ),
            )
            conn.commit()
        if not chat_id or (not text and card is None):
            _fail_outbound(conn, queued, "missing chat_id/text")
            continue
        try:
            ok, message_id, error = _deliver(
                channel, chat_id=chat_id, text=text, card=card,
            )
        except Exception as exc:  # noqa: BLE001 - token/transport failures
            ok, message_id, error = False, "", str(exc)
        if ok:
            conn.execute(
                "UPDATE channel_messages SET status = 'sent', error_code = NULL,"
                " attempts = attempts + 1, next_retry_at = NULL,"
                " external_id = CASE WHEN ? <> '' THEN ? ELSE external_id END"
                " WHERE id = ?",
                (message_id, message_id, queued["id"]),
            )
            conn.commit()
            _emit_channel_event(conn, queued, "channel.sent", external_id=message_id)
            delivered += 1
            continue

        attempts = int(queued["attempts"] or 0) + 1
        if attempts >= MAX_DELIVERY_ATTEMPTS:
            _fail_outbound(conn, queued, str(error or "send failed"))
            tlog.log(
                logger, 30, "channel.delivery_dead",
                channel_id=queued["channel_id"], message_id=queued["message_id"],
                attempts=attempts, error=error,
            )
            continue
        retry_at = _now() + _retry_delay(attempts)
        conn.execute(
            "UPDATE channel_messages SET attempts = ?, next_retry_at = ?,"
            " error_code = ? WHERE id = ?",
            (attempts, retry_at, error, queued["id"]),
        )
        conn.commit()
        tlog.log(
            logger, 20, "channel.delivery_retry",
            channel_id=queued["channel_id"], message_id=queued["message_id"],
            attempts=attempts, retry_at=retry_at, error=error,
        )
    return delivered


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


def _source_of(
    conn: sqlite3.Connection, tenant_id: str, row: sqlite3.Row,
) -> sqlite3.Row:
    source_id = str(_config(row).get("source_id") or "")
    source = conn.execute(
        "SELECT * FROM sources WHERE tenant_id = ? AND source_id = ?",
        (tenant_id, source_id),
    ).fetchone()
    if source is None:
        raise AppError("CHANNEL_NOT_CONFIGURED", details={"reason": "source"})
    return cast(sqlite3.Row, source)


def _event_token(body: dict[str, Any]) -> str:
    return str(
        body.get("token")
        or (body.get("header") or {}).get("token")
        or ""
    )


def _decrypt_event(body: dict[str, Any], encrypt_key: str) -> dict[str, Any]:
    """Feishu encrypt-key callback: AES-256-CBC, SHA256(key) as key."""
    raw = str(body.get("encrypt") or "")
    try:
        blob = base64.b64decode(raw.encode("ascii"))
        if len(blob) <= 16 or len(blob) % 16 != 0:
            raise ValueError("bad ciphertext")
        key = hashlib.sha256(encrypt_key.encode()).digest()
        iv, data = blob[:16], blob[16:]
        decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        padded = decryptor.update(data) + decryptor.finalize()
        pad = padded[-1]
        if not 1 <= pad <= 16 or padded[-pad:] != bytes([pad]) * pad:
            raise ValueError("bad padding")
        value = json.loads(padded[:-pad].decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise AppError("UNAUTHORIZED", details={"reason": "encrypt"}) from exc
    if not isinstance(value, dict):
        raise AppError("UNAUTHORIZED", details={"reason": "encrypt"})
    return value


def _workspace() -> Path:
    from polyopus.config import load_settings

    return load_settings().workspace_dir


def _clean_text(text: str) -> str:
    """Strip Feishu mention placeholders (`@_user_1`) before building titles."""
    return re.sub(r"\s+", " ", re.sub(r"@_user_\d+", " ", text)).strip()


def _parse_command(text: str) -> tuple[str, str | None] | None:
    cleaned = re.sub(r"^(?:@\S+\s+)+", "", text.strip())
    parts = cleaned.split()
    if not parts:
        return None
    decision = {
        "/approve": "approved",
        "/reject": "denied",
        "/批准": "approved",
        "/拒绝": "denied",
    }.get(parts[0].lower())
    if decision is None:
        return None
    return decision, parts[1] if len(parts) > 1 else None


def _latest_ticket_for_chat(
    conn: sqlite3.Connection, *, tenant_id: str, channel_id: str, chat_id: str,
) -> sqlite3.Row | None:
    return cast(sqlite3.Row | None, conn.execute(
        """
        SELECT ticket_id, thread_id FROM channel_messages
        WHERE tenant_id = ? AND channel_id = ? AND direction = 'inbound'
          AND ticket_id IS NOT NULL
          AND json_extract(payload_json, '$.event.message.chat_id') = ?
        ORDER BY id DESC LIMIT 1
        """,
        (tenant_id, channel_id, chat_id),
    ).fetchone())


def _ticket_creator(conn: sqlite3.Connection, ticket_id: str) -> str | None:
    """Open id of the sender whose message opened the ticket."""
    row = conn.execute(
        "SELECT actor_id FROM channel_messages"
        " WHERE direction = 'inbound' AND ticket_id = ?"
        " ORDER BY id ASC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    value = str(row["actor_id"] or "") if row is not None else ""
    return value or None


def _approver_check(
    conn: sqlite3.Connection, row: sqlite3.Row, ticket_id: str, actor: str,
) -> tuple[bool, str | None]:
    configured = _config(row).get("approvers")
    approvers = set(_normalize_approvers(
        configured if isinstance(configured, list) else None
    ))
    creator = _ticket_creator(conn, ticket_id)
    allowed = actor not in ("", "unknown") and (
        actor in approvers or actor == creator
    )
    return allowed, creator


def _handle_command(
    conn: sqlite3.Connection,
    store: EventStore,
    row: sqlite3.Row,
    *,
    tenant_id: str,
    channel_id: str,
    chat_id: str,
    actor: str,
    text: str,
    body: dict[str, Any],
    external_id: str,
) -> dict[str, Any]:
    parsed = _parse_command(text)
    assert parsed is not None
    decision, target = parsed
    inserted = _record_message(
        conn, tenant_id=tenant_id, channel_id=channel_id,
        direction="inbound", external_id=external_id,
        thread_id=None, ticket_id=None, actor_id=actor, actor_kind="user",
        payload=body, status="command",
    )
    if not inserted:
        return {"duplicate": True, "externalId": external_id}

    found = _latest_ticket_for_chat(
        conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
    )
    if found is None:
        enqueue_text(
            conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
            text="当前没有待处理审批。",
        )
        return {"ignored": "no_ticket"}

    ticket_id = str(found["ticket_id"])
    thread_id = str(found["thread_id"] or "")
    allowed, creator = _approver_check(conn, row, ticket_id, actor)
    if not allowed:
        audit.record(
            conn, tenant_id=tenant_id, action="channel.approval_denied",
            result="denied", actor_id=actor, resource_type="ticket",
            resource_id=ticket_id,
            detail={"channelId": channel_id, "creator": creator},
        )
        enqueue_text(
            conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
            text="你没有审批权限：只有任务创建人或通道审批人可以处理该审批。",
            ticket_id=ticket_id, thread_id=thread_id or None,
        )
        return {"denied": "not_approver", "ticketId": ticket_id}
    pending = conn.execute(
        "SELECT attention_id, source_id, turn_id FROM attentions"
        " WHERE tenant_id = ? AND ticket_id = ? AND status = 'pending'"
        " AND source_type = 'approval' ORDER BY id DESC",
        (tenant_id, ticket_id),
    ).fetchall()
    attention = None
    if target:
        attention = next(
            (item for item in pending if str(item["attention_id"]) == target), None,
        )
    elif pending:
        attention = pending[0]
    if attention is None:
        enqueue_text(
            conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
            text=f"没有匹配的待处理审批{f'：{target}' if target else '。'}",
            ticket_id=ticket_id, thread_id=thread_id or None,
        )
        return {"ignored": "no_attention", "ticketId": ticket_id}

    from polyopus.domains.attention import service as attention_svc
    from polyopus.domains.tickets import service as tickets
    from polyopus.workers import engine

    effective_decision = decision
    try:
        effective_decision = attention_svc.resolve(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            approval_id=str(attention["source_id"]), decision=decision,
            by=actor,
        )
        status = engine.resume_after_approval(
            conn, store, str(attention["turn_id"]), owner="channel",
            decision=effective_decision,
            config=engine.EngineConfig(workspace=_workspace(), workspace_scoped=True),
        )
        expired = effective_decision == "denied" and decision == "approved"
        if expired:
            ack = "审批已过期，已按拒绝处理。"
        elif effective_decision.startswith("approved") and status == "waiting_approval":
            ack = "已批准，还有一个审批待处理。"
        elif effective_decision.startswith("approved"):
            ack = "已批准，任务继续。"
        else:
            ack = "已拒绝，任务结束。"
        enqueue_text(
            conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
            text=ack, ticket_id=ticket_id, thread_id=thread_id or None,
        )
        if status != "waiting_approval":
            tickets.finish_after_attention(
                conn, store, ticket_id, decision=effective_decision,
                expired=expired,
            )
    except Exception as exc:  # noqa: BLE001 - reply with a readable failure
        enqueue_text(
            conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
            text=f"审批处理失败：{exc}", ticket_id=ticket_id,
            thread_id=thread_id or None,
        )
    return {
        "ticketId": ticket_id,
        "attentionId": attention["attention_id"],
        "decision": effective_decision,
    }


def _resume_after_card(
    db_path: str | None, tenant_id: str, turn_id: str,
    decision: str, ticket_id: str, *, expired: bool = False,
) -> None:
    """Continue the paused turn after a card decision (runs post-response)."""
    from polyopus.config import load_settings
    from polyopus.domains.tickets import service as tickets
    from polyopus.platform.db.migrator import connect
    from polyopus.workers import engine

    conn = None
    try:
        target = Path(db_path) if db_path else load_settings().resolved_db_path()
        conn = connect(target)
        store = EventStore(conn)
        status = engine.resume_after_approval(
            conn, store, turn_id, owner="channel-card", decision=decision,
            config=engine.EngineConfig(workspace=_workspace(), workspace_scoped=True),
        )
        if status != "waiting_approval":
            tickets.finish_after_attention(
                conn, store, ticket_id, decision=decision, expired=expired,
            )
    except Exception as exc:  # noqa: BLE001 - card ack already returned
        tlog.log(
            logger, 40, "channel.card_resume_failed",
            tenant_id=tenant_id, ticket_id=ticket_id, error=str(exc),
        )
    finally:
        if conn is not None:
            conn.close()


def _approval_state(
    conn: sqlite3.Connection, tenant_id: str, approval_id: str,
) -> str:
    """Terminal card state for an approval row: approved/denied/expired/closed."""
    row = conn.execute(
        "SELECT status FROM approvals WHERE tenant_id = ? AND approval_id = ?",
        (tenant_id, approval_id),
    ).fetchone()
    if row is None:
        return "closed"
    state = str(row["status"])
    if state in ("approved", "approved_session"):
        return state
    if state == "denied":
        return "denied"
    return "expired" if state == "expired" else "closed"


def _handle_retry_action(
    conn: sqlite3.Connection,
    store: EventStore,
    row: sqlite3.Row,
    *,
    tenant_id: str,
    channel_id: str,
    event: dict[str, Any],
    value: dict[str, Any],
) -> dict[str, Any]:
    """Re-queue a blocked/failed ticket from its result card."""
    operator = str(((event.get("operator") or {}).get("open_id")) or "unknown")
    ticket_id = str(value.get("ticketId") or "")
    if not ticket_id:
        return {"toast": {"type": "error", "content": "无法识别的任务操作"}}
    ticket = conn.execute(
        "SELECT title, state FROM tickets WHERE tenant_id = ? AND ticket_id = ?",
        (tenant_id, ticket_id),
    ).fetchone()
    if ticket is None:
        return {"toast": {"type": "error", "content": "任务不存在或已删除"}}
    ticket_title = str(ticket["title"] or "")
    if str(ticket["state"]) != "open":
        return {"toast": {"type": "info", "content": "任务已结束。"}}

    allowed, creator = _approver_check(conn, row, ticket_id, operator)
    if not allowed:
        audit.record(
            conn, tenant_id=tenant_id, action="channel.retry_denied",
            result="denied", actor_id=operator, resource_type="ticket",
            resource_id=ticket_id,
            detail={"channelId": channel_id, "creator": creator, "via": "card"},
        )
        return {"toast": {"type": "error", "content": "你没有权限重新运行该任务"}}

    from polyopus.domains.attention import service as attention
    from polyopus.domains.tickets import service as tickets

    try:
        thread_id = tickets.thread_of_ticket(conn, ticket_id)
        # reassign refuses while an attention is pending: the blocker that
        # produced this card must be closed first.
        attention.dismiss_for_ticket(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            ticket_id=ticket_id, by=operator,
        )
        tickets.reassign(conn, store, ticket_id, by=operator, tenant_id=tenant_id)
    except Exception as exc:  # noqa: BLE001 - report a readable toast
        tlog.log(
            logger, 30, "channel.retry_failed",
            ticket_id=ticket_id, error=str(exc),
        )
        return {"toast": {"type": "error", "content": "重新运行失败，请到任务页处理"}}

    return {
        "toast": {"type": "success", "content": "已重新排队，任务将继续执行。"},
        "card": {
            "type": "raw",
            "data": cardkit.result_card(
                state="queued",
                summary="已按你的操作重新排队。",
                ticket_title=ticket_title,
                ticket_url=_ticket_url(ticket_id),
            ),
        },
    }


def _handle_stop_action(
    conn: sqlite3.Connection,
    store: EventStore,
    row: sqlite3.Row,
    *,
    tenant_id: str,
    channel_id: str,
    event: dict[str, Any],
    value: dict[str, Any],
) -> dict[str, Any]:
    """Stop a blocked/failed ticket from its result card (confirm on client)."""
    operator = str(((event.get("operator") or {}).get("open_id")) or "unknown")
    ticket_id = str(value.get("ticketId") or "")
    if not ticket_id:
        return {"toast": {"type": "error", "content": "无法识别的任务操作"}}
    ticket = conn.execute(
        "SELECT title, state FROM tickets WHERE tenant_id = ? AND ticket_id = ?",
        (tenant_id, ticket_id),
    ).fetchone()
    if ticket is None:
        return {"toast": {"type": "error", "content": "任务不存在或已删除"}}
    ticket_title = str(ticket["title"] or "")
    if str(ticket["state"]) != "open":
        return {"toast": {"type": "info", "content": "任务已结束。"}}

    allowed, creator = _approver_check(conn, row, ticket_id, operator)
    if not allowed:
        audit.record(
            conn, tenant_id=tenant_id, action="channel.stop_denied",
            result="denied", actor_id=operator, resource_type="ticket",
            resource_id=ticket_id,
            detail={"channelId": channel_id, "creator": creator, "via": "card"},
        )
        return {"toast": {"type": "error", "content": "你没有权限停止该任务"}}

    from polyopus.domains.tickets import service as tickets

    try:
        tickets.stop(conn, store, ticket_id, by=operator, tenant_id=tenant_id)
    except Exception as exc:  # noqa: BLE001 - report a readable toast
        tlog.log(
            logger, 30, "channel.stop_failed",
            ticket_id=ticket_id, error=str(exc),
        )
        return {"toast": {"type": "error", "content": "停止任务失败"}}

    return {
        "toast": {"type": "success", "content": "任务已停止。"},
        "card": {
            "type": "raw",
            "data": cardkit.result_card(
                state="cancelled",
                summary="已按你的操作停止任务。",
                ticket_title=ticket_title,
                ticket_url=_ticket_url(ticket_id),
            ),
        },
    }


def _handle_card_action(
    conn: sqlite3.Connection,
    store: EventStore,
    row: sqlite3.Row,
    *,
    tenant_id: str,
    channel_id: str,
    event: dict[str, Any],
    schedule: Callable[..., None] | None,
) -> dict[str, Any]:
    """Approve/deny from an interactive card button."""
    operator = str(((event.get("operator") or {}).get("open_id")) or "unknown")
    raw_value = (event.get("action") or {}).get("value")
    value = raw_value if isinstance(raw_value, dict) else {}
    action = str(value.get("action") or "")
    if action == "stop":
        return _handle_stop_action(
            conn, store, row,
            tenant_id=tenant_id, channel_id=channel_id, event=event, value=value,
        )
    if action == "retry":
        return _handle_retry_action(
            conn, store, row,
            tenant_id=tenant_id, channel_id=channel_id, event=event, value=value,
        )
    decision = str(value.get("decision") or "")
    attention_id = str(value.get("attentionId") or "")
    if decision not in ("approved", "approved_session", "denied") or not attention_id:
        return {"toast": {"type": "error", "content": "无法识别的审批操作"}}

    attention = conn.execute(
        "SELECT attention_id, ticket_id, turn_id, source_id, status, payload_json"
        " FROM attentions WHERE tenant_id = ? AND attention_id = ?"
        " AND source_type = 'approval' ORDER BY id DESC LIMIT 1",
        (tenant_id, attention_id),
    ).fetchone()
    if attention is None:
        return {"toast": {"type": "error", "content": "无法识别的审批操作"}}

    ticket_id = str(attention["ticket_id"] or "")
    title_row = conn.execute(
        "SELECT title FROM tickets WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()
    ticket_title = str(title_row[0] if title_row is not None else "")
    try:
        payload_value = json.loads(str(attention["payload_json"] or "{}"))
    except ValueError:
        payload_value = {}
    label, tool_key, preview = _approval_parts(
        payload_value if isinstance(payload_value, dict) else {}
    )

    def response(state: str, toast_type: str, content: str) -> dict[str, Any]:
        return {
            "toast": {"type": toast_type, "content": content},
            # card.action.trigger must reply with {"type": "raw", "data": card},
            # otherwise Feishu reports 200673 and the card is never refreshed.
            "card": {
                "type": "raw",
                "data": cardkit.closed_card(
                    ticket_title=ticket_title, state=state,
                    tool_label=label, tool_key=tool_key, args_preview=preview,
                ),
            },
        }

    attention_status = str(attention["status"])
    if attention_status != "pending":
        ticket = conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,),
        ).fetchone()
        ended = ticket is not None and str(ticket["state"]) == "ended"
        if attention_status == "dismissed" and ended:
            # A human stop closed the ticket and dismissed the approval; the
            # card still shows buttons only when the click was late.
            return {
                "toast": {"type": "info", "content": "任务已停止。"},
                "card": {
                    "type": "raw",
                    "data": cardkit.result_card(
                        state="cancelled",
                        summary="任务已停止。",
                        ticket_title=ticket_title,
                        ticket_url=_ticket_url(ticket_id),
                    ),
                },
            }
        state = (
            "expired" if attention_status == "expired"
            else _approval_state(conn, tenant_id, str(attention["source_id"]))
        )
        if state == "expired":
            return response("expired", "warning", "该审批已过期，已按拒绝处理。")
        if ended:
            # The result card may already own this message; never downgrade it
            # back to a decision card, the toast is enough.
            return {"toast": {"type": "info", "content": "该审批已处理。"}}
        return response(state, "info", "该审批已处理。")

    inbound = _origin_inbound(conn, ticket_id) if ticket_id else None
    thread_id = str(inbound["thread_id"] or "") if inbound is not None else ""
    allowed, creator = _approver_check(conn, row, ticket_id, operator)
    if not allowed:
        audit.record(
            conn, tenant_id=tenant_id, action="channel.approval_denied",
            result="denied", actor_id=operator, resource_type="ticket",
            resource_id=ticket_id,
            detail={"channelId": channel_id, "creator": creator, "via": "card"},
        )
        return {"toast": {"type": "error", "content": "你没有审批权限"}}

    from polyopus.domains.attention import service as attention_svc

    try:
        effective = attention_svc.resolve(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            approval_id=str(attention["source_id"]), decision=decision,
            by=operator,
        )
    except AppError as exc:
        if exc.normalized_code() == "ATTENTION_ALREADY_RESOLVED":
            return response(
                _approval_state(conn, tenant_id, str(attention["source_id"])),
                "info", "该审批已处理。",
            )
        tlog.log(
            logger, 30, "channel.card_resolve_failed",
            attention_id=attention_id, error=str(exc),
        )
        return {"toast": {"type": "error", "content": "审批处理失败"}}
    except Exception as exc:  # noqa: BLE001 - report a readable toast
        tlog.log(
            logger, 30, "channel.card_resolve_failed",
            attention_id=attention_id, error=str(exc),
        )
        return {"toast": {"type": "error", "content": "审批处理失败"}}

    # A pending approval past its deadline resolves to `denied` even when the
    # button said approve; resume and report must follow the actual decision.
    expired = effective == "denied" and decision != "denied"
    db_path = _db_file(conn)
    if schedule is None:
        _resume_after_card(
            db_path, tenant_id, str(attention["turn_id"]), effective, ticket_id,
            expired=expired,
        )
    else:
        schedule(
            _resume_after_card,
            db_path, tenant_id, str(attention["turn_id"]), effective, ticket_id,
            expired=expired,
        )
    if expired:
        return response("expired", "warning", "审批已过期，已按拒绝处理。")
    if effective == "approved_session":
        return response(
            "approved_session", "success", "已允许，本会话内不再询问该工具。",
        )
    if effective.startswith("approved"):
        return response("approved", "success", "已批准，任务继续。")
    return response("denied", "success", "已拒绝，任务结束。")


def _stale_event(header: dict[str, Any], *, now: int | None = None) -> bool:
    """True when Feishu's create_time is outside the replay window.

    Feishu puts millisecond timestamps on every v2 event; a request that old
    is either a replay or a retry from a long-dead connection. Events without
    a parseable create_time are accepted (older payload shapes / tests).
    """
    raw = header.get("create_time")
    try:
        created_ms = int(str(raw))
    except (TypeError, ValueError):
        return False
    if created_ms <= 0:
        return False
    ts = created_ms // 1000
    return ts < (now if now is not None else _now()) - EVENT_MAX_AGE_SECONDS


def handle_event(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    channel_id: str,
    body: dict[str, Any],
    schedule: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """Feishu event subscription entrypoint (challenge + message receive)."""
    row = _channel(conn, tenant_id, channel_id)
    if str(row["status"]) != "active":
        raise AppError("CHANNEL_DISABLED")
    tlog.log(
        logger, 20, "channel.event_in",
        channel_id=channel_id,
        keys=",".join(sorted(body.keys()))[:120],
        encrypted="encrypt" in body,
    )
    creds = _decrypt(str(row["credential_ref"] or ""))
    encrypt_key = str(creds.get("encrypt_key") or "")
    if "encrypt" in body:
        if not encrypt_key:
            tlog.log(logger, 30, "channel.decrypt_failed",
                     channel_id=channel_id, reason="no_key")
            raise AppError("UNAUTHORIZED", details={"reason": "encrypt"})
        try:
            body = _decrypt_event(body, encrypt_key)
        except AppError:
            tlog.log(logger, 30, "channel.decrypt_failed",
                     channel_id=channel_id, reason="bad_ciphertext")
            raise
    expected = str(creds.get("verification_token") or "")
    token = _event_token(body)
    if expected:
        if not hmac.compare_digest(token, expected):
            tlog.log(logger, 30, "channel.token_mismatch",
                     channel_id=channel_id, has_token=bool(token))
            raise AppError("UNAUTHORIZED")
    else:
        from polyopus.config import is_dev_env, load_settings

        if not is_dev_env(load_settings().env):
            tlog.log(logger, 30, "channel.token_missing",
                     channel_id=channel_id)
            raise AppError("UNAUTHORIZED", details={"reason": "token_required"})
    if body.get("type") == "url_verification":
        tlog.log(logger, 20, "channel.challenge_ok", channel_id=channel_id)
        return {"challenge": str(body.get("challenge") or "")}

    header = body.get("header") or {}
    event_type = str(header.get("event_type") or body.get("type") or "")
    if event_type == "card.action.trigger" and _stale_event(header):
        # Only state-mutating clicks need the freshness window: inbound
        # messages are idempotent by message_id and a retry after downtime
        # must not be dropped.
        tlog.log(
            logger, 30, "channel.stale_event",
            channel_id=channel_id,
            event_type=event_type,
            create_time=str(header.get("create_time") or ""),
        )
        raise AppError("UNAUTHORIZED", details={"reason": "stale_event"})
    if event_type == "card.action.trigger":
        return _handle_card_action(
            conn, store, row,
            tenant_id=tenant_id, channel_id=channel_id,
            event=body.get("event") or {}, schedule=schedule,
        )
    if event_type != "im.message.receive_v1":
        return {"ignored": "unsupported_event", "eventType": event_type}
    event = body.get("event") or {}
    message = event.get("message") or {}
    if str(message.get("message_type") or "") != "text":
        return {"ignored": "unsupported_message"}
    chat_id = str(message.get("chat_id") or "")
    external_id = str(message.get("message_id") or "")
    actor = str(
        ((event.get("sender") or {}).get("sender_id") or {}).get("open_id")
        or "unknown"
    )
    try:
        content = json.loads(str(message.get("content") or "{}"))
    except ValueError:
        content = {}
    text = _clean_text(str(content.get("text") or ""))
    if not text or not chat_id or not external_id:
        return {"ignored": "empty_message"}
    chat_type = str(message.get("chat_type") or "p2p")
    mentions = message.get("mentions") or []
    if chat_type != "p2p" and not mentions:
        _record_message(
            conn, tenant_id=tenant_id, channel_id=channel_id,
            direction="inbound", external_id=external_id,
            thread_id=None, ticket_id=None, actor_id=actor, actor_kind="user",
            payload=body, status="ignored", error_code="no_mention",
        )
        return {"ignored": "no_mention"}

    if _parse_command(text) is not None:
        return _handle_command(
            conn, store, row,
            tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
            actor=actor, text=text, body=body, external_id=external_id,
        )

    inserted = _record_message(
        conn, tenant_id=tenant_id, channel_id=channel_id,
        direction="inbound", external_id=external_id,
        thread_id=None, ticket_id=None, actor_id=actor, actor_kind="user",
        payload=body, status="received",
    )
    if not inserted:
        return {"duplicate": True, "externalId": external_id}

    mention_values: list[str] = []
    for item in mentions:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name:
            mention_values.append(name)
        identity = item.get("id") if isinstance(item.get("id"), dict) else {}
        for key in ("open_id", "user_id", "union_id"):
            value = str((identity or {}).get(key) or "").strip()
            if value:
                mention_values.append(value)
    route = channel_routing.resolve(
        conn, tenant_id=tenant_id, channel_id=channel_id,
        thread_key=chat_id, text=text, actor=actor,
        mentions=tuple(mention_values),
    )

    source = _source_of(conn, tenant_id, row)
    trigger_body = {
        "kind": "feishu.message",
        "external_id": external_id,
        "thread_key": chat_id,
        "actor": {"id": actor, "kind": "user"},
        "text": text,
        "raw": body,
        "routing": route.to_dict(),
    }
    trigger_id, _key, duplicate = intake.receive(
        conn, store, source, trigger_body, headers_actor=actor,
    )
    if duplicate:
        return {"duplicate": True, "triggerId": trigger_id}
    ticket_id = intake.process(conn, store, source, trigger_id)
    thread_id = None
    if ticket_id:
        from polyopus.domains.tickets import service as tickets

        try:
            thread_id = tickets.thread_of_ticket(conn, ticket_id)
        except AppError:
            thread_id = None
        conn.execute(
            "UPDATE channel_messages SET ticket_id = ?, thread_id = ?"
            " WHERE tenant_id = ? AND channel_id = ? AND external_id = ?",
            (ticket_id, thread_id, tenant_id, channel_id, external_id),
        )
        conn.commit()
    return {
        "triggerId": trigger_id,
        "ticketId": ticket_id,
        "threadId": thread_id,
        "duplicate": False,
    }

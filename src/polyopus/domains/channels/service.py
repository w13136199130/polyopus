"""v1.1 channels: Feishu ingress/egress over the existing intake pipeline.

A channel owns a hidden backing source (`kind=channel_feishu`), so inbound
messages reuse the Gate, dedupe, ticket and subscription machinery instead of
creating a parallel task path.

P1-09 split: command/card handling lives in ``commands.py`` and Feishu event
ingress in ``events.py``. Their names are re-exported here so existing
callers and tests keep using ``channels.service`` as the facade.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from pathlib import Path
from typing import Any

import httpx  # noqa: F401 - re-exported for tests patching channels.httpx

from polyopus.domains.audit import service as audit
from polyopus.domains.channels.adapters import (
    adapter_capabilities as adapter_capabilities,
)
from polyopus.domains.channels.adapters import (
    get_adapter,
    supported_kinds,
)
from polyopus.domains.channels.commands import (
    _approval_state as _approval_state,
)
from polyopus.domains.channels.commands import (
    _approver_check as _approver_check,
)
from polyopus.domains.channels.commands import (
    _handle_card_action as _handle_card_action,
)
from polyopus.domains.channels.commands import (
    _handle_command as _handle_command,
)
from polyopus.domains.channels.commands import (
    _handle_retry_action as _handle_retry_action,
)
from polyopus.domains.channels.commands import (
    _handle_stop_action as _handle_stop_action,
)
from polyopus.domains.channels.commands import (
    _latest_ticket_for_chat as _latest_ticket_for_chat,
)
from polyopus.domains.channels.commands import (
    _parse_command as _parse_command,
)
from polyopus.domains.channels.commands import (
    _resume_after_card as _resume_after_card,
)
from polyopus.domains.channels.commands import (
    _ticket_creator as _ticket_creator,
)
from polyopus.domains.channels.events import (
    EVENT_MAX_AGE_SECONDS as EVENT_MAX_AGE_SECONDS,
)
from polyopus.domains.channels.events import (
    _clean_text as _clean_text,
)
from polyopus.domains.channels.events import (
    _decrypt_event as _decrypt_event,
)
from polyopus.domains.channels.events import (
    _event_token as _event_token,
)
from polyopus.domains.channels.events import (
    _source_of as _source_of,
)
from polyopus.domains.channels.events import (
    _stale_event as _stale_event,
)
from polyopus.domains.channels.events import (
    handle_event as handle_event,
)
from polyopus.domains.channels.outbound import (
    enqueue_approval_request as enqueue_approval_request,
)
from polyopus.domains.channels.outbound import (
    enqueue_card as enqueue_card,
)
from polyopus.domains.channels.outbound import (
    enqueue_text as enqueue_text,
)
from polyopus.domains.channels.outbound import (
    enqueue_ticket_reply as enqueue_ticket_reply,
)
from polyopus.domains.channels.outbound import (
    send_text as send_text,
)
from polyopus.domains.channels.transport import (
    _channel,
    _config,
    _decrypt,
    _emit_channel_event,
    _encrypt,
    _fail_outbound,
    _normalize_approvers,
    _now,
    _view,
)
from polyopus.domains.channels.transport import (
    _deliver as _deliver,
)
from polyopus.domains.channels.transport import (
    _tenant_token as _tenant_token,
)
from polyopus.domains.channels.transport import (
    _update_card as _update_card,
)
from polyopus.platform.errors import AppError
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.channels")

TENANT = "default"
SUPPORTED_KINDS = supported_kinds()
SOURCE_KIND = "channel_feishu"
# Outbound delivery: bounded retries with backoff (CHAN-003). Dead-lettered
# rows stay `failed` with error_code so operators can see what was lost.
MAX_DELIVERY_ATTEMPTS = 3
RETRY_BASE_SECONDS = 30
RETRY_MAX_SECONDS = 300






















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
        "SELECT channel_id, kind, display_name, status, config_json,"
        " credential_ref, last_error, created_by, visibility, created_at,"
        " updated_at FROM channels WHERE tenant_id = ?"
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
        SELECT c.channel_id, c.kind, c.display_name, c.status, c.config_json,
               c.credential_ref, c.last_error, c.created_by, c.visibility,
               c.created_at, c.updated_at,
               ac.agent_id AS bound_agent_id,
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
    adapter = get_adapter(kind)
    name = display_name.strip()
    if not name:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "displayName", "reason": "required"},
        )
    adapter.validate_create(
        app_id=app_id, app_secret=app_secret,
        verification_token=verification_token or "",
    )
    channel_id = "ch_" + secrets.token_hex(8)
    source_id = "src_" + secrets.token_hex(8)
    now = _now()
    credentials = adapter.build_credentials(
        app_secret=app_secret.strip(),
        verification_token=(verification_token or "").strip(),
        encrypt_key=(encrypt_key or "").strip(),
    )
    source_name = adapter.source_name(name)
    config = adapter.build_config(
        app_id=app_id.strip(), source_id=source_id,
        approvers=_normalize_approvers(approvers),
    )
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
                tenant_id, source_id, adapter.source_kind, source_name,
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
    adapter = get_adapter(str(row["kind"]))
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
                (adapter.source_name(name), _now(), source_id),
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




def probe(
    conn: sqlite3.Connection, *, tenant_id: str, channel_id: str,
) -> dict[str, Any]:
    row = _channel(conn, tenant_id, channel_id)
    delivery = get_adapter(str(row["kind"])).probe(row)
    ok, error = delivery.ok, delivery.error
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






def _retry_delay(attempts: int) -> int:
    """Backoff after `attempts` failures: 30s, 120s, capped at 5 min."""
    delay = RETRY_BASE_SECONDS * (4 ** max(0, attempts - 1))
    return min(RETRY_MAX_SECONDS, int(delay))


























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
            adapter = get_adapter(str(channel["kind"]))
        except AppError as exc:
            _fail_outbound(conn, queued, str(exc))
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
                updated = adapter.update_card(
                    channel, message_id=target, card=card,
                )
                ok, error = updated.ok, updated.error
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
            sent = adapter.send(
                channel, chat_id=chat_id, text=text, card=card,
            )
            ok, message_id, error = sent.ok, sent.message_id, sent.error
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






def _workspace() -> Path:
    from polyopus.config import load_settings

    return load_settings().workspace_dir

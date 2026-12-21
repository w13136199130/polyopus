"""Channel management (v1.1) + the public Feishu event callback."""

from __future__ import annotations

import json
from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Query
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from polyopus.api.deps import get_db, get_store, require_permission
from polyopus.domains.channels import routing as channel_routing
from polyopus.domains.channels import service
from polyopus.domains.identity.service import User
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

router = APIRouter(prefix="/channels", tags=["channels"])


class ChannelCreateBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    kind: str = "feishu"
    display_name: str = Field(
        min_length=1, max_length=100,
        validation_alias=AliasChoices("displayName", "display_name"),
    )
    app_id: str = Field(
        min_length=1, validation_alias=AliasChoices("appId", "app_id"),
    )
    app_secret: str = Field(
        min_length=1, validation_alias=AliasChoices("appSecret", "app_secret"),
    )
    verification_token: str | None = Field(
        default=None,
        validation_alias=AliasChoices("verificationToken", "verification_token"),
    )
    encrypt_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("encryptKey", "encrypt_key"),
    )
    approvers: list[str] | None = None


class ChannelPatchBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    display_name: str | None = Field(
        default=None,
        validation_alias=AliasChoices("displayName", "display_name"),
    )
    app_id: str | None = Field(
        default=None, validation_alias=AliasChoices("appId", "app_id"),
    )
    app_secret: str | None = Field(
        default=None, validation_alias=AliasChoices("appSecret", "app_secret"),
    )
    verification_token: str | None = Field(
        default=None,
        validation_alias=AliasChoices("verificationToken", "verification_token"),
    )
    encrypt_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("encryptKey", "encrypt_key"),
    )
    approvers: list[str] | None = None
    status: str | None = None


class ChannelRouteItem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    priority: int = 100
    match_type: str = Field(
        validation_alias=AliasChoices("matchType", "match_type"),
    )
    pattern: str = ""
    agent_id: str = Field(
        validation_alias=AliasChoices("agentId", "agent_id"),
    )
    enabled: bool = True


class ChannelRoutesBody(BaseModel):
    items: list[ChannelRouteItem]


class ChannelRouteTestBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    text: str
    actor: str = ""
    thread_key: str = Field(
        default="", validation_alias=AliasChoices("threadKey", "thread_key"),
    )
    mentions: list[str] = Field(default_factory=list)


@router.get("")
def list_channels(
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_permission("channel:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": service.list_channels(
            conn, tenant_id=user.tenant_id, viewer_id=user.user_id,
            limit=limit, offset=offset,
        ),
        "supported": list(service.SUPPORTED_KINDS),
        "adapters": service.adapter_capabilities(),
    }


@router.post("", status_code=201)
def create_channel(
    body: ChannelCreateBody,
    user: User = Depends(require_permission("channel:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.create_channel(
        conn, tenant_id=user.tenant_id, kind=body.kind,
        display_name=body.display_name, app_id=body.app_id,
        app_secret=body.app_secret,
        verification_token=body.verification_token,
        encrypt_key=body.encrypt_key, approvers=body.approvers, by=user.user_id,
    )


@router.patch("/{channel_id}")
def update_channel(
    channel_id: str,
    body: ChannelPatchBody,
    user: User = Depends(require_permission("channel:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, channel_id=channel_id,
        user_id=user.user_id, write=True,
    )
    credentials: dict[str, Any] = {}
    if body.app_secret is not None:
        credentials["app_secret"] = body.app_secret
    if body.verification_token is not None:
        credentials["verification_token"] = body.verification_token
    if body.encrypt_key is not None:
        credentials["encrypt_key"] = body.encrypt_key
    config = {"app_id": body.app_id} if body.app_id is not None else None
    return service.update_channel(
        conn, tenant_id=user.tenant_id, channel_id=channel_id,
        display_name=body.display_name, config=config,
        credentials=credentials or None, approvers=body.approvers,
        status=body.status, by=user.user_id,
    )


@router.delete("/{channel_id}")
def delete_channel(
    channel_id: str,
    user: User = Depends(require_permission("channel:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, channel_id=channel_id,
        user_id=user.user_id, write=True,
    )
    service.delete_channel(
        conn, tenant_id=user.tenant_id, channel_id=channel_id,
        by=user.user_id,
    )
    return {"ok": True, "channelId": channel_id}


@router.post("/{channel_id}/probe")
def probe_channel(
    channel_id: str,
    user: User = Depends(require_permission("channel:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, channel_id=channel_id,
        user_id=user.user_id, write=True,
    )
    return service.probe(
        conn, tenant_id=user.tenant_id, channel_id=channel_id,
    )


@router.get("/{channel_id}/routes")
def list_channel_routes(
    channel_id: str,
    user: User = Depends(require_permission("channel:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, channel_id=channel_id,
        user_id=user.user_id, write=False,
    )
    return {
        "items": channel_routing.list_routes(
            conn, tenant_id=user.tenant_id, channel_id=channel_id,
        )
    }


@router.put("/{channel_id}/routes")
def set_channel_routes(
    channel_id: str,
    body: ChannelRoutesBody,
    user: User = Depends(require_permission("channel:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, channel_id=channel_id,
        user_id=user.user_id, write=True,
    )
    return {
        "items": channel_routing.set_routes(
            conn, tenant_id=user.tenant_id, channel_id=channel_id,
            items=[item.model_dump() for item in body.items],
            by=user.user_id,
        )
    }


@router.post("/{channel_id}/routes/test")
def test_channel_route(
    channel_id: str,
    body: ChannelRouteTestBody,
    user: User = Depends(require_permission("channel:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, channel_id=channel_id,
        user_id=user.user_id, write=False,
    )
    return channel_routing.test_route(
        conn, tenant_id=user.tenant_id, channel_id=channel_id,
        thread_key=body.thread_key or "preview", text=body.text,
        actor=body.actor, mentions=body.mentions,
    )


@router.post("/{kind}/{channel_id}/events")
def feishu_events(
    kind: str,
    channel_id: str,
    background: BackgroundTasks,
    body: dict[str, Any] = Body(default_factory=dict),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    """Public callback. Feishu verifies via the channel's verification token."""
    if kind not in service.SUPPORTED_KINDS:
        raise AppError("NOT_FOUND", details={"kind": kind})
    row = conn.execute(
        "SELECT tenant_id FROM channels WHERE channel_id = ? AND kind = ?",
        (channel_id, kind),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"channelId": channel_id})
    return service.handle_event(
        conn, store, tenant_id=str(row[0]), channel_id=channel_id, body=body,
        schedule=background.add_task,
    )


# ---- channel message debug listing (LV2-04) --------------------------------
channel_messages_router = APIRouter(tags=["channels"])


@channel_messages_router.get("/channel-messages")
def list_channel_messages(
    channel_id: str | None = Query(default=None, alias="channelId"),
    thread_id: str | None = Query(default=None, alias="threadId"),
    status: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(require_permission("channel:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Debug listing of inbound/outbound channel messages (contract list)."""
    from polyopus.domains.identity import grants

    if channel_id:
        service.ensure_access(
            conn, tenant_id=user.tenant_id, channel_id=channel_id,
            user_id=user.user_id, write=False,
        )
        targets = [channel_id]
    else:
        granted = grants.viewable_keys(
            conn, tenant_id=user.tenant_id, resource_type="channel",
            user_id=user.user_id,
        )
        rows = conn.execute(
            "SELECT channel_id, created_by, visibility FROM channels"
            " WHERE tenant_id = ?",
            (user.tenant_id,),
        ).fetchall()
        targets = [
            str(row["channel_id"]) for row in rows
            if str(row["created_by"] or "") == user.user_id
            or str(row["visibility"] or "owner") == "all"
            or str(row["channel_id"]) in granted
        ]
    if not targets:
        return {"items": [], "nextCursor": None}
    placeholders = ",".join("?" for _ in targets)
    clauses = ["tenant_id = ?", f"channel_id IN ({placeholders})"]
    params: list[object] = [user.tenant_id, *targets]
    if thread_id:
        clauses.append("thread_id = ?")
        params.append(thread_id)
    if status:
        if status == "received":
            clauses.append("status IN ('received', 'queued', 'ignored')")
        elif status == "sent":
            clauses.append("status = 'sent'")
        elif status == "failed":
            clauses.append("status = 'failed'")
        else:
            clauses.append("status = ?")
            params.append(status)
    if cursor:
        try:
            cursor_id = int(cursor)
        except ValueError as exc:
            raise AppError(
                "VALIDATION_FAILED", details={"field": "cursor"},
            ) from exc
        clauses.append("id < ?")
        params.append(cursor_id)
    params.append(limit + 1)
    rows = conn.execute(
        "SELECT * FROM channel_messages"
        f" WHERE {' AND '.join(clauses)}"
        " ORDER BY id DESC LIMIT ?",
        tuple(params),
    ).fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]
    items: list[dict[str, object]] = []
    for row in rows:
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except ValueError:
            payload = {}
        items.append({
            "id": row["message_id"],
            "messageId": row["message_id"],
            "channelId": row["channel_id"],
            "direction": row["direction"],
            "externalId": row["external_id"],
            "threadId": row["thread_id"],
            "ticketId": row["ticket_id"],
            "actorId": row["actor_id"],
            "actorKind": row["actor_kind"],
            "status": row["status"],
            "errorCode": row["error_code"],
            "attempts": int(row["attempts"] or 0),
            "nextRetryAt": row["next_retry_at"],
            "payload": payload,
            "createdAt": row["created_at"],
        })
    next_cursor = str(rows[-1]["id"]) if has_more and rows else None
    return {"items": items, "nextCursor": next_cursor}

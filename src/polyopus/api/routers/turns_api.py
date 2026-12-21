"""Turn-scoped steering endpoints (LV2-04 / CHAT-005)."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from polyopus.api.deps import get_db, get_store, require_permission
from polyopus.domains.conversations import service as conversations
from polyopus.domains.conversations import steer as steer_svc
from polyopus.domains.identity.service import User
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

router = APIRouter(prefix="/turns", tags=["turns"])


class SteerBody(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    kind: str = "text"
    content: Any = None
    client_pending_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "clientPendingId", "client_pending_id", "clientMsgId",
            "client_message_id",
        ),
    )


def _turn_context(
    conn: Connection, *, tenant_id: str, turn_id: str,
) -> tuple[str, str]:
    row = conn.execute(
        "SELECT thread_id, status FROM turns WHERE tenant_id = ? AND turn_id = ?",
        (tenant_id, turn_id),
    ).fetchone()
    if row is None:
        raise AppError("TURN_NOT_FOUND", details={"turnId": turn_id})
    return str(row["thread_id"]), str(row["status"])


@router.get("/{turn_id}/steer")
def list_steers(
    turn_id: str,
    status: str | None = Query(default=None),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    thread_id, _status = _turn_context(
        conn, tenant_id=user.tenant_id, turn_id=turn_id,
    )
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    items = steer_svc.list_for_turn(
        conn, tenant_id=user.tenant_id, turn_id=turn_id, status=status,
    )
    return {"turnId": turn_id, "items": items}


@router.post("/{turn_id}/steer")
def steer_turn(
    turn_id: str,
    body: SteerBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    thread_id, _status = _turn_context(
        conn, tenant_id=user.tenant_id, turn_id=turn_id,
    )
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=True,
    )
    content = body.content
    if content is None and isinstance(body.model_extra, dict):
        content = body.model_extra.get("text", body.model_extra.get("content"))
    return steer_svc.enqueue(
        conn, store,
        tenant_id=user.tenant_id,
        turn_id=turn_id,
        kind=body.kind,
        content=content,
        client_pending_id=body.client_pending_id,
        actor_id=user.user_id,
    )


@router.delete("/{turn_id}/steer/{steer_id}")
def remove_steer(
    turn_id: str,
    steer_id: str,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    thread_id, _status = _turn_context(
        conn, tenant_id=user.tenant_id, turn_id=turn_id,
    )
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=True,
    )
    view = steer_svc.remove(
        conn, store, tenant_id=user.tenant_id, turn_id=turn_id,
        steer_id=steer_id,
    )
    return {
        "ok": True,
        "id": view["id"],
        "steerId": view["steerId"],
        "status": view["status"],
    }

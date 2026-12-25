"""Turn-scoped steering endpoints (LV2-04 / CHAT-005), plus run attempts,
tool steps and single-step retry (G-CHAT-04)."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from polyopus.api.deps import get_db, get_store, require_permission
from polyopus.domains.conversations import runs as runs_svc
from polyopus.domains.conversations import service as conversations
from polyopus.domains.conversations import steer as steer_svc
from polyopus.domains.identity.service import User
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

router = APIRouter(prefix="/turns", tags=["turns"])
runs_router = APIRouter(prefix="/runs", tags=["turns"])


def _offset(cursor: str | None) -> int:
    """List cursors are plain offsets; anything else starts from the top."""
    return int(cursor) if cursor and cursor.isdigit() else 0


def _run_context(
    conn: Connection, *, tenant_id: str, run_id: str,
) -> tuple[str, str]:
    located = runs_svc.run_turn_of(conn, tenant_id=tenant_id, run_id=run_id)
    if located is None:
        raise AppError(
            "NOT_FOUND", details={"reason": "run_not_found", "runId": run_id},
        )
    return located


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


@router.get("/{turn_id}/runs")
def list_turn_runs(
    turn_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    cursor: str | None = Query(default=None),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Execution attempts of a turn, oldest first (regenerate and step retry
    each add one)."""
    thread_id, _status = _turn_context(
        conn, tenant_id=user.tenant_id, turn_id=turn_id,
    )
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    items, next_cursor = runs_svc.list_turn_runs(
        conn, turn_id=turn_id, limit=limit, cursor=_offset(cursor),
    )
    return {
        "items": items,
        "nextCursor": str(next_cursor) if next_cursor is not None else None,
    }


@runs_router.get("/{run_id}/steps")
def list_run_steps(
    run_id: str,
    limit: int = Query(default=200, ge=1, le=500),
    cursor: str | None = Query(default=None),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Tool steps of one run in execution order, with error and retryability."""
    _turn_id, thread_id = _run_context(
        conn, tenant_id=user.tenant_id, run_id=run_id,
    )
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    items, next_cursor = runs_svc.list_run_steps(
        conn, tenant_id=user.tenant_id, run_id=run_id,
        limit=limit, cursor=_offset(cursor),
    )
    return {
        "items": items,
        "nextCursor": str(next_cursor) if next_cursor is not None else None,
    }


@runs_router.post("/{run_id}/steps/{step_id}/retry", status_code=202)
def retry_run_step(
    run_id: str,
    step_id: str,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    """Re-run one failed tool step of the thread's latest turn.

    The step's call runs again as a new attempt under the current policy
    (an approval-gated tool asks again) and the answer continues from its
    result; the failed run keeps its steps and events."""
    _turn_id, thread_id = _run_context(
        conn, tenant_id=user.tenant_id, run_id=run_id,
    )
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=True,
    )
    turn_id, event_seq = conversations.retry_step(
        conn, store, tenant_id=user.tenant_id, owner_id=user.user_id,
        thread_id=thread_id, run_id=run_id, step_id=step_id,
    )
    return {
        "turnId": turn_id, "status": "queued", "eventSeq": event_seq,
        "runId": run_id, "stepId": step_id,
    }

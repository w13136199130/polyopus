"""Auto-dispatch decision queries and opt-in controls (P1-04)."""

from __future__ import annotations

from pathlib import Path
from sqlite3 import Connection

from fastapi import APIRouter, Depends, Query, Request

from polyopus.api.deps import get_db, get_store, require_permission
from polyopus.domains.conversations import service as conversations
from polyopus.domains.identity.service import User
from polyopus.domains.orchestration import auto_dispatch
from polyopus.platform.events.store import EventStore

router = APIRouter(tags=["orchestration"])


@router.get("/threads/{thread_id}/orchestration/policy")
def get_orchestration_policy(
    thread_id: str,
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    policy = auto_dispatch.get_policy(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
    )
    return {
        "mode": policy["mode"],
        "budget": policy["budget"],
        "source": "thread",
    }


@router.get("/threads/{thread_id}/orchestration/decisions")
def list_orchestration_decisions(
    thread_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    offset = int(cursor) if cursor and cursor.isdigit() else 0
    items, next_cursor = auto_dispatch.list_decisions(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        limit=limit, cursor=offset,
    )
    return {
        "items": items,
        "nextCursor": str(next_cursor) if next_cursor is not None else None,
    }


@router.post(
    "/threads/{thread_id}/orchestration/decisions/{decision_id}/confirm",
)
def confirm_orchestration_decision(
    thread_id: str,
    decision_id: str,
    request: Request,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=True,
    )
    workspace = Path(request.app.state.settings.workspace_dir)
    workspace.mkdir(parents=True, exist_ok=True)
    return auto_dispatch.confirm_decision(
        conn, store, tenant_id=user.tenant_id, thread_id=thread_id,
        decision_id=decision_id, by=user.user_id, workspace=workspace,
    )


@router.post(
    "/threads/{thread_id}/orchestration/decisions/{decision_id}/dismiss",
)
def dismiss_orchestration_decision(
    thread_id: str,
    decision_id: str,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=True,
    )
    return auto_dispatch.dismiss_decision(
        conn, store, tenant_id=user.tenant_id, thread_id=thread_id,
        decision_id=decision_id, by=user.user_id,
    )


@router.post("/threads/{thread_id}/orchestration/stop")
def stop_orchestration(
    thread_id: str,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=True,
    )
    return auto_dispatch.stop_thread_orchestration(
        conn, store, tenant_id=user.tenant_id, thread_id=thread_id,
        by=user.user_id,
    )

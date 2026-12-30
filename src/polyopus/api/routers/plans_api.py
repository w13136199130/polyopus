"""Structured plan endpoints (P1-02): submit, revise, execute and cancel."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from polyopus.api.deps import get_db, get_store, require_permission
from polyopus.domains.conversations import service as conversations
from polyopus.domains.identity.service import User
from polyopus.domains.plans import service as plans
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

router = APIRouter(prefix="/plans", tags=["plans"])
thread_router = APIRouter(prefix="/threads", tags=["plans"])


class PlanPayloadBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    title: str = ""
    summary: str = ""
    budget: dict[str, Any] = Field(default_factory=dict)
    tasks: list[dict[str, Any]] = Field(default_factory=list)
    source_turn_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("sourceTurnId", "source_turn_id"),
    )


class PlanReviseBody(PlanPayloadBody):
    base_revision: int = Field(
        ge=1, validation_alias=AliasChoices("baseRevision", "base_revision"),
    )


class PlanExecuteBody(BaseModel):
    revision: int = Field(ge=1)


class PlanCancelBody(BaseModel):
    revision: int | None = Field(default=None, ge=1)


def _plan_thread(conn: Connection, *, tenant_id: str, plan_id: str) -> str:
    row = conn.execute(
        "SELECT thread_id FROM plans WHERE tenant_id = ? AND plan_id = ?",
        (tenant_id, plan_id),
    ).fetchone()
    if row is None:
        raise AppError(
            "NOT_FOUND",
            details={"reason": "plan_not_found", "planId": plan_id},
        )
    return str(row["thread_id"])


def _authorize(
    conn: Connection, *, user: User, plan_id: str, write: bool,
) -> str:
    thread_id = _plan_thread(
        conn, tenant_id=user.tenant_id, plan_id=plan_id,
    )
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=write,
    )
    return thread_id


@thread_router.get("/{thread_id}/plans")
def list_thread_plans(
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
    items, next_cursor = plans.list_plans(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        limit=limit, cursor=offset,
    )
    return {
        "items": items,
        "nextCursor": str(next_cursor) if next_cursor is not None else None,
    }


@thread_router.post("/{thread_id}/plans", status_code=201)
def create_thread_plan(
    thread_id: str,
    body: PlanPayloadBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    conversations.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=True,
    )
    return plans.submit_plan(
        conn, store, tenant_id=user.tenant_id, thread_id=thread_id,
        owner_id=user.user_id, payload=body.model_dump(exclude_none=True),
        by=user.user_id, source_turn_id=body.source_turn_id,
    )


@router.get("/{plan_id}")
def get_plan(
    plan_id: str,
    revision: int | None = Query(default=None, ge=1),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _authorize(conn, user=user, plan_id=plan_id, write=False)
    return plans.get_plan(
        conn, tenant_id=user.tenant_id, plan_id=plan_id, revision=revision,
    )


@router.post("/{plan_id}/revisions", status_code=201)
def revise_plan(
    plan_id: str,
    body: PlanReviseBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    _authorize(conn, user=user, plan_id=plan_id, write=True)
    return plans.revise_plan(
        conn, store, tenant_id=user.tenant_id, plan_id=plan_id,
        base_revision=body.base_revision,
        payload=body.model_dump(exclude_none=True), by=user.user_id,
    )


@router.post("/{plan_id}/execute")
def execute_plan(
    plan_id: str,
    body: PlanExecuteBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    _authorize(conn, user=user, plan_id=plan_id, write=True)
    return plans.execute_plan(
        conn, store, tenant_id=user.tenant_id, plan_id=plan_id,
        revision=body.revision, by=user.user_id,
    )


@router.post("/{plan_id}/cancel")
def cancel_plan(
    plan_id: str,
    body: PlanCancelBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    _authorize(conn, user=user, plan_id=plan_id, write=True)
    return plans.cancel_plan(
        conn, store, tenant_id=user.tenant_id, plan_id=plan_id,
        revision=body.revision, by=user.user_id,
    )

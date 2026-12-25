"""Admin quota limits (V1-05)."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.usage import quota

router = APIRouter(prefix="/admin/quotas", tags=["admin"])


class UpdateQuotaBody(BaseModel):
    limit: int = Field(ge=0)


class CreateQuotaBody(BaseModel):
    scope: str = Field(pattern="^(tenant|user|model|user_agent|agent)$")
    scope_id: str = Field(
        min_length=1, max_length=128,
        validation_alias=AliasChoices("scopeId", "scope_id"),
    )
    subject_id: str = Field(
        default="", max_length=128,
        validation_alias=AliasChoices("subjectId", "subject_id"),
    )
    metric: str = Field(pattern="^(tokens|cost|requests)$")
    limit: int = Field(ge=0)
    window: str = Field(pattern="^(day|month|absolute)$")


class BatchQuotaItem(CreateQuotaBody):
    pass


class BatchQuotaBody(BaseModel):
    items: list[BatchQuotaItem] = Field(min_length=1, max_length=500)


class QuotaCsvBody(BaseModel):
    csv: str = Field(min_length=1, max_length=2_000_000)


@router.get("")
def list_quotas(
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_permission("usage:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": quota.list_limits(
            conn, user.tenant_id, limit=limit, offset=offset,
        )
    }


@router.post("", status_code=201)
def create_quota(
    body: CreateQuotaBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """P2-7: create/replace a limit from the admin console (upsert by
    scope+scope_id+subject_id+metric+window, matching the table's unique key)."""
    quota.set_limit(
        conn, tenant_id=user.tenant_id, scope=body.scope,
        scope_id=body.scope_id, subject_id=body.subject_id,
        metric=body.metric, limit_value=body.limit, window=body.window,
    )
    limits = [
        row for row in quota.list_limits(conn, user.tenant_id)
        if row["scope"] == body.scope and row["scopeId"] == body.scope_id
        and row["subjectId"] == body.subject_id
        and row["metric"] == body.metric and row["window"] == body.window
    ]
    assert limits, "upserted limit not listed"
    return limits[0]


@router.get("/matrix")
def quota_matrix(
    q: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_permission("usage:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """CAP-22b: user × expert pairs with a limit or usage in the last 30d."""
    return quota.matrix(
        conn, user.tenant_id, q=q, limit=limit, offset=offset,
    )


@router.get("/matrix/export")
def export_quota_matrix(
    q: str = Query(default=""),
    user: User = Depends(require_permission("usage:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, Any]:
    return quota.matrix_csv(conn, user.tenant_id, q=q)


@router.post("/matrix/import")
def import_quota_matrix(
    body: QuotaCsvBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, Any]:
    return quota.import_csv(conn, user.tenant_id, text=body.csv)


@router.post("/batch")
def batch_quotas(
    body: BatchQuotaBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, Any]:
    return quota.set_limits(
        conn, tenant_id=user.tenant_id,
        items=[item.model_dump() for item in body.items],
    )


@router.get("/explain")
def explain_quota(
    user_id: str = Query(alias="userId", min_length=1),
    agent_id: str = Query(alias="agentId", min_length=1),
    user: User = Depends(require_permission("usage:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return quota.explain(
        conn, tenant_id=user.tenant_id, user_id=user_id, agent_id=agent_id,
        model=quota.default_model(conn, tenant_id=user.tenant_id),
    )


@router.patch("/{quota_id}")
def update_quota(
    quota_id: str,
    body: UpdateQuotaBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return quota.update_limit(conn, user.tenant_id, quota_id, body.limit)

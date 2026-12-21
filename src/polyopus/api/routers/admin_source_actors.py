"""Admin external identity mapping API (D-01: source_actors)."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity import source_actors
from polyopus.domains.identity.service import User

router = APIRouter(prefix="/admin/source-actors", tags=["admin"])


class SourceActorCreateBody(BaseModel):
    source_kind: str = Field(
        min_length=1, max_length=64,
        validation_alias=AliasChoices("sourceKind", "source_kind"),
    )
    external_id: str = Field(
        min_length=1, max_length=256,
        validation_alias=AliasChoices("externalId", "external_id"),
    )
    display_name: str | None = Field(
        default=None, max_length=128,
        validation_alias=AliasChoices("displayName", "display_name"),
    )
    kind: Literal["human", "bot", "system"] = "human"
    linked_user_id: str | None = Field(
        default=None, max_length=128,
        validation_alias=AliasChoices("linkedUserId", "linked_user_id"),
    )
    actor_id: str | None = Field(
        default=None, max_length=128,
        validation_alias=AliasChoices("actorId", "actor_id"),
    )
    status: Literal["active", "merged", "deleted"] = "active"


class SourceActorUpdateBody(BaseModel):
    display_name: str | None = Field(
        default=None, max_length=128,
        validation_alias=AliasChoices("displayName", "display_name"),
    )
    linked_user_id: str | None = Field(
        default=None, max_length=128,
        validation_alias=AliasChoices("linkedUserId", "linked_user_id"),
    )
    kind: Literal["human", "bot", "system"] | None = None
    status: Literal["active", "merged", "deleted"] | None = None
    metadata: dict[str, Any] | None = None


@router.get("")
def list_source_actors(
    q: str | None = Query(default=None, max_length=200),
    source_kind: str | None = Query(
        default=None, max_length=64, alias="sourceKind",
    ),
    status: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_permission("user:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": source_actors.list_actors(
            conn, user.tenant_id, q=q, source_kind=source_kind,
            status=status, limit=limit, offset=offset,
        ),
    }


@router.post("", status_code=201)
def create_source_actor(
    body: SourceActorCreateBody,
    user: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return source_actors.create_actor(
        conn, tenant_id=user.tenant_id,
        source_kind=body.source_kind, external_id=body.external_id,
        display_name=body.display_name, kind=body.kind,
        linked_user_id=body.linked_user_id, status=body.status,
        actor_id=body.actor_id, by=user.user_id,
    )


@router.patch("/{actor_id}")
def update_source_actor(
    actor_id: str,
    body: SourceActorUpdateBody,
    user: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    fields = body.model_fields_set
    kwargs: dict[str, Any] = {}
    if "display_name" in fields:
        kwargs["display_name"] = body.display_name
    if "linked_user_id" in fields:
        kwargs["linked_user_id"] = body.linked_user_id
    if "metadata" in fields:
        kwargs["metadata"] = body.metadata
    return source_actors.update_actor(
        conn, tenant_id=user.tenant_id, actor_id=actor_id,
        kind=body.kind, status=body.status, by=user.user_id, **kwargs,
    )


@router.delete("/{actor_id}")
def delete_source_actor(
    actor_id: str,
    user: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    source_actors.delete_actor(
        conn, tenant_id=user.tenant_id, actor_id=actor_id, by=user.user_id,
    )
    return {"actorId": actor_id, "deleted": True, "status": "deleted"}

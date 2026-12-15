"""Admin user groups: list/create/update/delete and membership."""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity import grants, groups
from polyopus.domains.identity.service import User

router = APIRouter(prefix="/groups", tags=["groups"])


class GroupCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=500)
    user_ids: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("userIds", "user_ids"),
    )


class GroupUpdateBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=500)
    user_ids: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("userIds", "user_ids"),
    )


class GroupMembersBody(BaseModel):
    user_ids: list[str] = Field(
        validation_alias=AliasChoices("userIds", "user_ids"),
    )


@router.get("")
def list_groups(
    user: User = Depends(require_permission("user:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {"items": groups.list_groups(conn, user.tenant_id)}


@router.post("", status_code=201)
def create_group(
    body: GroupCreateBody,
    user: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return groups.create_group(
        conn, tenant_id=user.tenant_id, name=body.name,
        description=body.description, user_ids=body.user_ids, by=user.user_id,
    )


@router.get("/options")
def group_options(
    user: User = Depends(require_permission("settings:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Group names for resource sharing; members may not list memberships."""
    return {"items": grants.group_options(conn, user.tenant_id)}


@router.get("/access-summary")
def group_access_summary(
    user: User = Depends(require_permission("user:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Per-group resource grant summary for admin governance."""
    return {"items": grants.group_access_summary(conn, user.tenant_id)}


@router.get("/{group_id}")
def get_group(
    group_id: str,
    user: User = Depends(require_permission("user:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return groups.get_group(conn, user.tenant_id, group_id)


@router.patch("/{group_id}")
def update_group(
    group_id: str,
    body: GroupUpdateBody,
    user: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return groups.update_group(
        conn, tenant_id=user.tenant_id, group_id=group_id,
        name=body.name, description=body.description,
        user_ids=body.user_ids, by=user.user_id,
    )


@router.delete("/{group_id}")
def delete_group(
    group_id: str,
    user: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    groups.delete_group(
        conn, tenant_id=user.tenant_id, group_id=group_id, by=user.user_id,
    )
    return {"groupId": group_id, "deleted": True}


@router.get("/{group_id}/members")
def list_group_members(
    group_id: str,
    user: User = Depends(require_permission("user:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": groups.list_members(conn, user.tenant_id, group_id),
    }


@router.post("/{group_id}/members")
def set_group_members(
    group_id: str,
    body: GroupMembersBody,
    user: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return groups.set_members(
        conn, tenant_id=user.tenant_id, group_id=group_id,
        user_ids=body.user_ids, by=user.user_id,
    )

"""User management API (V1-04)."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity import admin
from polyopus.domains.identity.service import User

router = APIRouter(prefix="/users", tags=["users"])


class CreateUserBody(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    display_name: str | None = Field(
        default=None, max_length=100,
        validation_alias=AliasChoices("displayName", "display_name"),
    )
    email: str | None = Field(default=None, max_length=200)
    avatar: str | None = Field(default=None, max_length=700_000)
    password: str = Field(min_length=8, max_length=200)
    roles: list[str] = Field(default_factory=lambda: ["member"])
    permissions: list[str] | None = None
    max_agents: int | None = Field(
        default=None, ge=0,
        validation_alias=AliasChoices("maxAgents", "max_agents"),
    )
    default_agent_id: str | None = Field(
        default=None, max_length=128,
        validation_alias=AliasChoices("defaultAgentId", "default_agent_id"),
    )


class UpdateUserBody(BaseModel):
    display_name: str | None = Field(
        default=None, max_length=100,
        validation_alias=AliasChoices("displayName", "display_name"),
    )
    email: str | None = Field(default=None, max_length=200)
    avatar: str | None = Field(default=None, max_length=700_000)
    status: Literal["active", "disabled"] | None = None
    roles: list[str] | None = None
    permissions: list[str] | None = None
    max_agents: int | None = Field(
        default=None, ge=0,
        validation_alias=AliasChoices("maxAgents", "max_agents"),
    )
    default_agent_id: str | None = Field(
        default=None, max_length=128,
        validation_alias=AliasChoices("defaultAgentId", "default_agent_id"),
    )


class BatchUsersBody(BaseModel):
    user_ids: list[str] = Field(
        min_length=1, max_length=500,
        validation_alias=AliasChoices("userIds", "user_ids"),
    )
    action: Literal["enable", "disable", "delete"]


class ImportUsersBody(BaseModel):
    csv_base64: str = Field(
        min_length=1, max_length=2_000_000,
        validation_alias=AliasChoices("csvBase64", "csv_base64"),
    )
    dry_run: bool = Field(
        default=False, validation_alias=AliasChoices("dryRun", "dry_run"),
    )


@router.get("")
def list_users(
    user: User = Depends(require_permission("user:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {"items": admin.list_users(conn, user.tenant_id)}


@router.post("", status_code=201)
def create_user(
    body: CreateUserBody,
    user: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return admin.create_user(
        conn, tenant_id=user.tenant_id, username=body.username,
        display_name=body.display_name, email=body.email,
        avatar=body.avatar, password=body.password, roles=body.roles,
        permissions=body.permissions, max_agents=body.max_agents,
        default_agent_id=body.default_agent_id, by=user.user_id,
    )


@router.post("/batch")
def batch_users(
    body: BatchUsersBody,
    actor: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return admin.batch_users(
        conn, tenant_id=actor.tenant_id, user_ids=body.user_ids,
        action=body.action, actor_id=actor.user_id,
    )


@router.post("/import")
def import_users(
    body: ImportUsersBody,
    actor: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return admin.import_users_csv(
        conn, tenant_id=actor.tenant_id, csv_base64=body.csv_base64,
        dry_run=body.dry_run, by=actor.user_id,
    )


@router.patch("/{user_id}")
def update_user(
    user_id: str,
    body: UpdateUserBody,
    actor: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return admin.update_user(
        conn, tenant_id=actor.tenant_id, user_id=user_id,
        display_name=body.display_name, email=body.email, avatar=body.avatar,
        status=body.status, roles=body.roles, permissions=body.permissions,
        max_agents=body.max_agents, default_agent_id=body.default_agent_id,
        by=actor.user_id,
    )


@router.post("/{user_id}/reset-password")
def reset_user_password(
    user_id: str,
    actor: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return admin.reset_password(
        conn, tenant_id=actor.tenant_id, user_id=user_id, by=actor.user_id,
    )


@router.post("/{user_id}/unlock-login")
def unlock_user_login(
    user_id: str,
    actor: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return admin.unlock_login(
        conn, tenant_id=actor.tenant_id, user_id=user_id, by=actor.user_id,
    )


@router.delete("/{user_id}")
def delete_user(
    user_id: str,
    actor: User = Depends(require_permission("user:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    admin.delete_user(
        conn, tenant_id=actor.tenant_id, user_id=user_id, actor_id=actor.user_id
    )
    return {"userId": user_id, "deleted": True}

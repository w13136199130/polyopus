"""Per-expert subagent definitions + built-in catalog."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.subagents import catalog as catalog_service
from polyopus.domains.subagents import service

router = APIRouter(prefix="/agents", tags=["subagents"])
catalog_router = APIRouter(prefix="/subagent-catalog", tags=["subagents"])


class SubagentCreateBody(BaseModel):
    slug: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    instructions: str = ""
    emoji: str = Field(default="", max_length=16)
    color: str = Field(default="", max_length=7)
    model: str | None = None
    capabilities: dict[str, Any] | None = None


class SubagentPatchBody(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    instructions: str | None = None
    emoji: str | None = Field(default=None, max_length=16)
    color: str | None = Field(default=None, max_length=7)
    model: str | None = None
    capabilities: dict[str, Any] | None = None


class SubagentInstallBody(BaseModel):
    catalog_id: str = Field(
        min_length=1,
        validation_alias=AliasChoices("catalogId", "catalog_id"),
    )


@router.get("/{agent_id}/subagents")
def list_subagents(
    agent_id: str,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": service.list_subagents(
            conn, tenant_id=user.tenant_id, agent_id=agent_id,
        )
    }


@router.post("/{agent_id}/subagents", status_code=201)
def create_subagent(
    agent_id: str,
    body: SubagentCreateBody,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.create_subagent(
        conn,
        tenant_id=user.tenant_id,
        agent_id=agent_id,
        slug=body.slug,
        name=body.name,
        description=body.description,
        instructions=body.instructions,
        emoji=body.emoji,
        color=body.color,
        model=body.model,
        capabilities=body.capabilities,
        by=user.user_id,
    )


@router.post("/{agent_id}/subagents/install", status_code=201)
def install_subagent(
    agent_id: str,
    body: SubagentInstallBody,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.install_catalog(
        conn,
        tenant_id=user.tenant_id,
        agent_id=agent_id,
        catalog_id=body.catalog_id,
        by=user.user_id,
    )


@router.get("/{agent_id}/subagents/upgrades")
def list_subagent_upgrades(
    agent_id: str,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": service.upgradable_subagents(
            conn, tenant_id=user.tenant_id, agent_id=agent_id,
        )
    }


@router.post("/{agent_id}/subagents/{subagent_id}/upgrade")
def upgrade_subagent(
    agent_id: str,
    subagent_id: str,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.upgrade_catalog(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        subagent_id=subagent_id, by=user.user_id,
    )


@router.patch("/{agent_id}/subagents/{subagent_id}")
def update_subagent(
    agent_id: str,
    subagent_id: str,
    body: SubagentPatchBody,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.update_subagent(
        conn,
        tenant_id=user.tenant_id,
        agent_id=agent_id,
        subagent_id=subagent_id,
        name=body.name,
        description=body.description,
        instructions=body.instructions,
        emoji=body.emoji,
        color=body.color,
        model=body.model,
        capabilities=body.capabilities,
        by=user.user_id,
    )


@router.delete("/{agent_id}/subagents/{subagent_id}")
def delete_subagent(
    agent_id: str,
    subagent_id: str,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.delete_subagent(
        conn,
        tenant_id=user.tenant_id,
        agent_id=agent_id,
        subagent_id=subagent_id,
        by=user.user_id,
    )
    return {"ok": True, "subagentId": subagent_id}


@catalog_router.get("")
def list_subagent_catalog(
    q: str = "",
    category: str = "",
    _user: User = Depends(require_permission("agent:read")),
) -> dict[str, object]:
    return catalog_service.catalog_payload(query=q, category=category)

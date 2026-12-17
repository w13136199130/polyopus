"""Expert package catalog and import endpoints."""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends, Request

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.experts import market
from polyopus.domains.identity.authz import is_admin
from polyopus.domains.identity.service import User

router = APIRouter(prefix="/expert-market", tags=["skills"])


@router.get("")
def list_expert_market(
    request: Request,
    q: str = "",
    scene: str = "",
    user: User = Depends(require_permission("agent:read")),
) -> dict[str, object]:
    settings = request.app.state.settings
    return {"items": market.list_experts(
        settings.expert_market_origin,
        query=q,
        scene=scene,
        timeout=settings.expert_market_timeout_seconds,
    )}


@router.post("/{slug}/install", status_code=201)
def install_expert_agent(
    slug: str,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    entry = market.find_expert(
        settings.expert_market_origin,
        slug,
        timeout=settings.expert_market_timeout_seconds,
    )
    return market.install_agent(
        conn,
        settings.workspace_dir,
        tenant_id=user.tenant_id,
        entry=entry,
        market_origin=settings.skill_market_origin,
        created_by=user.user_id,
        owner_name=user.display_name or user.username,
        download_timeout=settings.skill_hub_download_timeout_seconds,
    )


@router.delete("/installations/{agent_id}")
def uninstall_expert_agent(
    agent_id: str,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    market.uninstall_agent(
        conn,
        request.app.state.settings.workspace_dir,
        tenant_id=user.tenant_id,
        agent_id=agent_id,
        user_id=user.user_id,
        admin=is_admin(user),
    )
    return {"ok": True}


@router.post("/{slug}/import", status_code=201)
def import_expert_package(
    slug: str,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
) -> dict[str, object]:
    settings = request.app.state.settings
    entry = market.find_expert(
        settings.expert_market_origin,
        slug,
        timeout=settings.expert_market_timeout_seconds,
    )
    return market.import_pack(
        settings.workspace_dir,
        tenant_id=user.tenant_id,
        entry=entry,
        market_origin=settings.skill_market_origin,
        owner_id=user.user_id,
        owner_name=user.display_name or user.username,
        download_timeout=settings.skill_hub_download_timeout_seconds,
    )

"""Reusable skill packs (tenant library) and their skills."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from polyopus.api.deps import require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.skills import service

router = APIRouter(prefix="/skill-packs", tags=["skills"])
catalog_router = APIRouter(prefix="/skills", tags=["skills"])


class PackCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    shared: bool = False


class PackPatchBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    shared: bool | None = None


class SkillCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    emoji: str = ""
    content: str = Field(min_length=1, max_length=200_000)


class SkillPatchBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    emoji: str | None = None
    content: str | None = Field(default=None, max_length=200_000)


@router.get("")
def list_packs(
    request: Request,
    user: User = Depends(require_permission("agent:read")),
) -> dict[str, object]:
    return {"items": service.list_packs(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
    )}


@router.post("", status_code=201)
def create_pack(
    body: PackCreateBody,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
) -> dict[str, object]:
    return service.create_pack(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        name=body.name, description=body.description, shared=body.shared,
        owner_id=user.user_id,
        owner_name=user.display_name or user.username,
    )


@router.get("/{pack_id}")
def get_pack(
    pack_id: str,
    request: Request,
    user: User = Depends(require_permission("agent:read")),
) -> dict[str, object]:
    return service.get_pack(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id,
    )


@router.patch("/{pack_id}")
def update_pack(
    pack_id: str,
    body: PackPatchBody,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
) -> dict[str, object]:
    return service.update_pack(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id, name=body.name, description=body.description,
        shared=body.shared,
    )


@router.delete("/{pack_id}")
def delete_pack(
    pack_id: str,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
) -> dict[str, object]:
    service.delete_pack(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id,
    )
    return {"ok": True, "packId": pack_id}


@router.get("/{pack_id}/skills")
def list_skills(
    pack_id: str,
    request: Request,
    user: User = Depends(require_permission("agent:read")),
) -> dict[str, object]:
    return {"items": service.list_skills(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id,
    )}


@router.post("/{pack_id}/skills", status_code=201)
def create_skill(
    pack_id: str,
    body: SkillCreateBody,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
) -> dict[str, object]:
    return service.create_skill(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id, name=body.name, description=body.description,
        emoji=body.emoji, content=body.content,
    )


@router.get("/{pack_id}/skills/{skill_id}")
def get_skill(
    pack_id: str,
    skill_id: str,
    request: Request,
    user: User = Depends(require_permission("agent:read")),
) -> dict[str, object]:
    return service.get_skill(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id, skill_id=skill_id,
    )


@router.put("/{pack_id}/skills/{skill_id}")
def update_skill(
    pack_id: str,
    skill_id: str,
    body: SkillPatchBody,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
) -> dict[str, object]:
    return service.update_skill(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id, skill_id=skill_id, name=body.name,
        description=body.description, emoji=body.emoji, content=body.content,
    )


@router.delete("/{pack_id}/skills/{skill_id}")
def delete_skill(
    pack_id: str,
    skill_id: str,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
) -> dict[str, object]:
    service.delete_skill(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id, skill_id=skill_id,
    )
    return {"ok": True, "skillId": skill_id}


@catalog_router.get("")
def list_all_skills(
    request: Request,
    user: User = Depends(require_permission("agent:read")),
) -> dict[str, object]:
    items = service.all_skills(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
    )
    return {"items": list(items.values())}

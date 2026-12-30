"""Reusable skill packs (tenant library) and their skills."""

from __future__ import annotations

import base64
import binascii
import re
import time
from sqlite3 import Connection
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request, Response
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.agents import service as agents_service
from polyopus.domains.identity import grants as grant_service
from polyopus.domains.identity.service import User
from polyopus.domains.models.router import ModelRouter
from polyopus.domains.skills import hub, market, service, usage
from polyopus.kernel.models.gateway import (
    ChatMessage,
    FinishDelta,
    ModelRequest,
    ModelUnavailableError,
    TextDelta,
    UsageDelta,
)
from polyopus.platform.errors import AppError

router = APIRouter(prefix="/skill-packs", tags=["skills"])
catalog_router = APIRouter(prefix="/skills", tags=["skills"])
market_router = APIRouter(prefix="/skill-market", tags=["skills"])


def _pack_access(
    request: Request, conn: Connection, user: User, pack_id: str, *,
    write: bool,
) -> None:
    service.ensure_access(
        request.app.state.settings.workspace_dir,
        tenant_id=user.tenant_id, pack_id=pack_id,
        user_id=user.user_id, write=write, conn=conn,
    )


class PackCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    shared: bool = False


class PackPatchBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    shared: bool | None = None


class PackImportBody(BaseModel):
    content_base64: str = Field(
        validation_alias=AliasChoices("contentBase64", "content_base64"),
    )
    filename: str | None = Field(default=None, max_length=200)
    name: str | None = Field(default=None, min_length=1, max_length=120)


class SkillCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    emoji: str = ""
    content: str = Field(min_length=1, max_length=200_000)
    display: dict[str, dict[str, str]] | None = None
    metadata: dict[str, str] | None = None
    version: str | None = Field(default=None, max_length=40)
    dependencies: list[str] | None = None
    allowed_tools: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("allowedTools", "allowed_tools"),
    )


class SkillPatchBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = None
    emoji: str | None = None
    content: str | None = Field(default=None, max_length=200_000)
    display: dict[str, dict[str, str]] | None = None
    metadata: dict[str, str] | None = None
    version: str | None = Field(default=None, max_length=40)
    dependencies: list[str] | None = None
    allowed_tools: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("allowedTools", "allowed_tools"),
    )


class SkillPolishBody(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    field: Literal["description", "displayName", "displayDescription", "content"] = "description"
    locale: Literal["zh", "en"] = "zh"


@router.get("")
def list_packs(
    request: Request,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {"items": service.list_packs(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        viewer_id=user.user_id,
        granted_ids=grant_service.viewable_keys(
            conn, tenant_id=user.tenant_id, resource_type="skill_pack",
            user_id=user.user_id,
        ),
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


@router.post("/import", status_code=201)
def import_pack(
    body: PackImportBody,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
) -> dict[str, object]:
    try:
        data = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "contentBase64"},
        ) from exc
    return service.import_pack(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        data=data, filename=body.filename, name=body.name,
        owner_id=user.user_id, owner_name=user.display_name or user.username,
    )


@router.get("/{pack_id}/export")
def export_pack(
    pack_id: str,
    request: Request,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> Response:
    _pack_access(request, conn, user, pack_id, write=False)
    filename, data = service.export_pack(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id,
    )
    return Response(
        content=data, media_type="application/zip",
        headers={
            "Content-Disposition":
                f"attachment; filename*=UTF-8''{quote(filename)}",
        },
    )


@router.get("/{pack_id}")
def get_pack(
    pack_id: str,
    request: Request,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _pack_access(request, conn, user, pack_id, write=False)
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
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _pack_access(request, conn, user, pack_id, write=True)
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
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _pack_access(request, conn, user, pack_id, write=True)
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
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _pack_access(request, conn, user, pack_id, write=False)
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
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _pack_access(request, conn, user, pack_id, write=True)
    return service.create_skill(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id, name=body.name, description=body.description,
        emoji=body.emoji, content=body.content,
        display=body.display, metadata=body.metadata,
        version=body.version, dependencies=body.dependencies,
        allowed_tools=body.allowed_tools,
    )


def _markdown_structure(text: str) -> tuple[object, ...]:
    """Structural fingerprint used to reject AI rewrites that change format."""
    headings = tuple(
        len(match.group(1))
        for match in re.finditer(r"^(#{1,6})\s+", text, re.MULTILINE)
    )
    fences = len(re.findall(r"^(```|~~~)", text, re.MULTILINE))
    lists = tuple(
        match.group(1)
        for match in re.finditer(r"^\s*([-*+]|\d+\.)\s+", text, re.MULTILINE)
    )
    tables = len(re.findall(r"^\s*\|?\s*:?-{3,}", text, re.MULTILINE))
    return headings, fences, lists, tables


@router.post("/{pack_id}/skills/polish")
async def polish_skill(
    pack_id: str,
    body: SkillPolishBody,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _pack_access(request, conn, user, pack_id, write=True)
    registry = ModelRouter(conn, tenant_id=user.tenant_id)
    resolved = registry.resolve()
    if resolved.fake:
        raise AppError(
            "MODEL_NOT_CONFIGURED",
            details={"reason": "configure a model provider first"},
        )
    system = (
        "你是技能库编辑。只返回润色后的文本，不要解释、不要引号、不要 Markdown 代码块。"
        "保留原意和事实，语言自然、具体、简洁。"
    )
    prompt = f"字段：{body.field}；语言：{body.locale}\n\n{body.text}"
    req = ModelRequest(
        model=resolved.model,
        messages=(
            ChatMessage(role="system", content=system),
            ChatMessage(role="user", content=prompt),
        ),
        temperature=0.3,
        max_output_tokens=600,
        tenant_id=user.tenant_id,
    )
    chunks: list[str] = []
    input_tokens = output_tokens = 0
    cached_tokens = cached_write_tokens = 0
    finish_reason = "error"
    attempt_status = "failed"
    started = time.monotonic()
    try:
        async for delta in resolved.gateway.stream(req):
            if isinstance(delta, TextDelta):
                chunks.append(delta.text)
            elif isinstance(delta, UsageDelta):
                input_tokens += int(delta.input_tokens or 0)
                output_tokens += int(delta.output_tokens or 0)
                cached_tokens += int(delta.cached_tokens or 0)
                cached_write_tokens += int(delta.cached_write_tokens or 0)
            elif isinstance(delta, FinishDelta):
                finish_reason = str(delta.reason or "stop")
        attempt_status = "completed"
        if finish_reason == "error":
            attempt_status = "failed"
    except ModelUnavailableError as exc:
        raise AppError(
            "MODEL_NOT_AVAILABLE", details={"reason": exc.code},
        ) from exc
    finally:
        from polyopus.domains.usage import service as usage_svc

        usage_svc.record_model_attempt(
            conn,
            gateway=resolved.gateway,
            request=req,
            source="skill_polish",
            tenant_id=user.tenant_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            cached_write_tokens=cached_write_tokens,
            finish_reason=finish_reason,
            attempt_status=attempt_status,
            duration_ms=int((time.monotonic() - started) * 1000),
            user_id=user.user_id,
            requested_model=resolved.model,
            provider=str(getattr(resolved, "provider_id", "") or ""),
        )
    text = "".join(chunks).strip()
    if not text:
        raise AppError("MODEL_NOT_AVAILABLE", details={"reason": "empty_output"})
    if body.field == "content" and _markdown_structure(text) != _markdown_structure(body.text):
        raise AppError(
            "POLISH_STRUCTURE_CHANGED",
            details={"reason": "markdown_structure_changed"},
        )
    return {"text": text}


@router.get("/{pack_id}/skills/{skill_id}")
def get_skill(
    pack_id: str,
    skill_id: str,
    request: Request,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _pack_access(request, conn, user, pack_id, write=False)
    workspace = request.app.state.settings.workspace_dir
    skill = service.get_skill(
        workspace, tenant_id=user.tenant_id,
        pack_id=pack_id, skill_id=skill_id,
    )
    granted_ids = grant_service.viewable_keys(
        conn, tenant_id=user.tenant_id, resource_type="skill_pack",
        user_id=user.user_id,
    )
    library = service.all_skills(
        workspace, tenant_id=user.tenant_id, viewer_id=user.user_id,
        granted_ids=granted_ids,
    )
    disabled = service.disabled_skills(workspace, user.tenant_id)
    report = service.dependency_report(
        workspace, tenant_id=user.tenant_id, skill_id=skill_id,
        conn=conn, library=library, disabled=disabled,
    )
    skill["dependencyStatus"] = {
        "ok": report["ok"],
        "missingDependencies": report["missingDependencies"],
        "issues": report["issues"],
    }
    return skill


@router.put("/{pack_id}/skills/{skill_id}")
def update_skill(
    pack_id: str,
    skill_id: str,
    body: SkillPatchBody,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _pack_access(request, conn, user, pack_id, write=True)
    return service.update_skill(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id, skill_id=skill_id, name=body.name,
        description=body.description, emoji=body.emoji, content=body.content,
        display=body.display, metadata=body.metadata,
        version=body.version, dependencies=body.dependencies,
        allowed_tools=body.allowed_tools,
    )


@router.delete("/{pack_id}/skills/{skill_id}")
def delete_skill(
    pack_id: str,
    skill_id: str,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _pack_access(request, conn, user, pack_id, write=True)
    service.delete_skill(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        pack_id=pack_id, skill_id=skill_id,
    )
    return {"ok": True, "skillId": skill_id}


@catalog_router.get("")
def list_all_skills(
    request: Request,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    items = list(service.all_skills(
        request.app.state.settings.workspace_dir, tenant_id=user.tenant_id,
        viewer_id=user.user_id,
        granted_ids=grant_service.viewable_keys(
            conn, tenant_id=user.tenant_id, resource_type="skill_pack",
            user_id=user.user_id,
        ),
    ).values())
    workspace = request.app.state.settings.workspace_dir
    disabled = service.disabled_skills(workspace, user.tenant_id)
    library = {str(item["skillId"]): item for item in items}
    for item in items:
        skill_id = str(item["skillId"])
        item["enabled"] = skill_id not in disabled
        report = service.dependency_report(
            workspace, tenant_id=user.tenant_id, skill_id=skill_id,
            conn=conn, library=library, disabled=disabled,
        )
        item["dependencyStatus"] = {
            "ok": report["ok"],
            "missingDependencies": report["missingDependencies"],
            "issues": report["issues"],
        }
    return {"items": items}


@market_router.get("")
def list_market(
    request: Request,
    category: str = "",
    q: str = "",
    user: User = Depends(require_permission("agent:read")),
) -> dict[str, object]:
    settings = request.app.state.settings
    if settings.skill_market_mode == "hub":
        return {
            "items": hub.list_entries(
                settings.skill_market_origin,
                category=category,
                query=q,
                timeout=settings.skill_hub_timeout_seconds,
            ),
            "statsSource": "hub",
        }
    root = market.catalog_root(settings.skill_market_dir)
    return {
        "items": market.list_entries(root, category=category, query=q),
        "statsSource": "none",
    }


@market_router.post("/{entry_id}/install", status_code=201)
def install_market_entry(
    entry_id: str,
    request: Request,
    name: str = "",
    agent_id: str = "",
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if agent_id:
        agents_service.ensure_access(
            conn, tenant_id=user.tenant_id, agent_id=agent_id,
            user_id=user.user_id, write=True,
        )
    settings = request.app.state.settings
    if entry_id.startswith("hub:"):
        if settings.skill_market_mode != "hub":
            raise AppError("NOT_FOUND", details={"entryId": entry_id})
        pack = hub.install_skill(
            settings.workspace_dir,
            tenant_id=user.tenant_id,
            entry_id=entry_id,
            origin=settings.skill_market_origin,
            owner_id=user.user_id,
            owner_name=user.display_name or user.username,
            download_timeout=settings.skill_hub_download_timeout_seconds,
            display_name=name,
        )
    else:
        if settings.skill_market_mode != "local":
            raise AppError("NOT_FOUND", details={"entryId": entry_id})
        root = market.catalog_root(settings.skill_market_dir)
        pack = market.install_entry(
            root, settings.workspace_dir,
            tenant_id=user.tenant_id, entry_id=entry_id,
            owner_id=user.user_id, owner_name=user.display_name or user.username,
        )
    if agent_id:
        try:
            library = service.all_skills(
                settings.workspace_dir, tenant_id=user.tenant_id,
            )
            existing = [
                skill_id for skill_id in service.read_bindings(
                    conn, tenant_id=user.tenant_id, agent_id=agent_id,
                    workspace_root=settings.workspace_dir,
                )
                if skill_id in library
            ]
            added = [
                str(skill["skillId"])
                for skill in service.list_skills(
                    settings.workspace_dir, tenant_id=user.tenant_id,
                    pack_id=str(pack["packId"]),
                )
            ]
            merged = existing + [skill_id for skill_id in added if skill_id not in existing]
            service.set_agent_bindings(
                conn, tenant_id=user.tenant_id, agent_id=agent_id,
                skill_ids=merged, by=user.user_id,
                workspace_root=settings.workspace_dir,
            )
            agents_service.publish_agent(
                conn, tenant_id=user.tenant_id, agent_id=agent_id,
                by=user.user_id, workspace_root=settings.workspace_dir,
            )
        except Exception:
            service.delete_pack(
                settings.workspace_dir, tenant_id=user.tenant_id,
                pack_id=str(pack["packId"]),
            )
            raise
    return pack


@catalog_router.get("/{skill_id}")
def get_catalog_skill(
    skill_id: str,
    request: Request,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    workspace = request.app.state.settings.workspace_dir
    granted_ids = grant_service.viewable_keys(
        conn, tenant_id=user.tenant_id, resource_type="skill_pack",
        user_id=user.user_id,
    )
    skill = service.get_any_skill(
        workspace, tenant_id=user.tenant_id,
        skill_id=skill_id, viewer_id=user.user_id,
        granted_ids=granted_ids,
    )
    disabled = service.disabled_skills(workspace, user.tenant_id)
    skill["enabled"] = skill_id not in disabled
    library = service.all_skills(
        workspace, tenant_id=user.tenant_id, viewer_id=user.user_id,
        granted_ids=granted_ids,
    )
    report = service.dependency_report(
        workspace, tenant_id=user.tenant_id, skill_id=skill_id,
        conn=conn, library=library, disabled=disabled,
    )
    skill["dependencyStatus"] = {
        "ok": report["ok"],
        "missingDependencies": report["missingDependencies"],
        "issues": report["issues"],
    }
    return skill


@catalog_router.get("/{skill_id}/usage")
def get_skill_usage(
    skill_id: str,
    request: Request,
    limit: int = 20,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    workspace = request.app.state.settings.workspace_dir
    # Access check: raises NOT_FOUND for packs the caller cannot see.
    service.get_any_skill(
        workspace, tenant_id=user.tenant_id, skill_id=skill_id,
        viewer_id=user.user_id,
        granted_ids=grant_service.viewable_keys(
            conn, tenant_id=user.tenant_id, resource_type="skill_pack",
            user_id=user.user_id,
        ),
    )
    result = usage.list_for_skill(
        conn, tenant_id=user.tenant_id, skill_id=skill_id,
        limit=max(1, min(limit, 100)),
    )
    return result


class SkillEnabledBody(BaseModel):
    enabled: bool


@catalog_router.put("/{skill_id}/enabled")
def set_skill_enabled(
    skill_id: str,
    body: SkillEnabledBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    enabled = service.set_skill_enabled(
        request.app.state.settings.workspace_dir,
        tenant_id=user.tenant_id, skill_id=skill_id, enabled=body.enabled,
        conn=conn,
    )
    return {"skillId": skill_id, "enabled": enabled}

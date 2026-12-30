"""Expert/agent endpoints (V1-11): CRUD, publish, draft test."""

from __future__ import annotations

import json
import re
from sqlite3 import Connection, Row
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, get_store, require_permission
from polyopus.domains.agents import bundle as agent_bundle
from polyopus.domains.agents import config_transfer, service
from polyopus.domains.agents import files as files_service
from polyopus.domains.agents import templates as templates_service
from polyopus.domains.audit import service as audit
from polyopus.domains.capabilities import explain as capability_explain
from polyopus.domains.capabilities import resolver as capability_resolver
from polyopus.domains.channels import service as channel_service
from polyopus.domains.conversations import service as conversations
from polyopus.domains.identity.service import User
from polyopus.domains.skills import service as skills_service
from polyopus.domains.storage import scope as storage_scope
from polyopus.domains.storage import service as storage_service
from polyopus.domains.usage import quota as quota_service
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.platform.security import secretbox

router = APIRouter(prefix="/agents", tags=["agents"])
experts_router = APIRouter(prefix="/experts", tags=["agents"])


def _agent_row(
    conn: Connection, user: User, agent_id: str, *, write: bool,
) -> Row:
    return service.ensure_access(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        user_id=user.user_id, write=write,
    )


def readable_agent(
    agent_id: str,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> User:
    _agent_row(conn, user, agent_id, write=False)
    return user


def writable_agent(
    agent_id: str,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> User:
    _agent_row(conn, user, agent_id, write=True)
    return user


class AgentCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    model: str | None = None
    system_prompt: str | None = Field(
        default=None,
        validation_alias=AliasChoices("systemPrompt", "system_prompt"),
    )
    storage_backend_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("storageBackendId", "storage_backend_id"),
    )
    orchestration_mode: str | None = Field(
        default=None,
        validation_alias=AliasChoices("orchestrationMode", "orchestration_mode"),
    )
    orchestration_budget: dict[str, object] | None = Field(
        default=None,
        validation_alias=AliasChoices("orchestrationBudget", "orchestration_budget"),
    )


class AgentBundleImportBody(BaseModel):
    bundle: dict[str, Any]
    name: str | None = Field(default=None, max_length=100)


class AgentBudgetLimit(BaseModel):
    metric: Literal["tokens", "cost", "requests"]
    window: Literal["day", "month", "absolute"]
    limit: int = Field(ge=0)


class AgentBudgetUpdate(BaseModel):
    limits: list[AgentBudgetLimit] = Field(default_factory=list, max_length=50)


class AgentFromTemplateRequest(BaseModel):
    template_id: str = Field(
        min_length=1, max_length=120,
        validation_alias=AliasChoices("templateId", "template_id"),
    )
    name: str | None = Field(default=None, max_length=100)
    description: str | None = None
    model: str | None = None
    storage_backend_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("storageBackendId", "storage_backend_id"),
    )


class ExpertTemplateImportRequest(BaseModel):
    template: dict[str, Any]
    template_id: str | None = Field(
        default=None, max_length=120,
        validation_alias=AliasChoices("templateId", "template_id"),
    )
    name: str | None = Field(default=None, max_length=120)
    overwrite: bool = False


class AgentPatchBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None
    model: str | None = None
    system_prompt: str | None = Field(
        default=None,
        validation_alias=AliasChoices("systemPrompt", "system_prompt"),
    )
    status: str | None = None
    avatar: str | None = None
    color: str | None = None
    tagline: str | None = None
    mbti: str | None = None
    visibility: str | None = None
    knowledge: list[str] | None = None
    storage_backend_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("storageBackendId", "storage_backend_id"),
    )
    orchestration_mode: str | None = Field(
        default=None,
        validation_alias=AliasChoices("orchestrationMode", "orchestration_mode"),
    )
    orchestration_budget: dict[str, object] | None = Field(
        default=None,
        validation_alias=AliasChoices("orchestrationBudget", "orchestration_budget"),
    )


def _decorate_storage(
    view: dict[str, object],
    request: Request,
    user: User,
    conn: Connection,
) -> dict[str, object]:
    settings = request.app.state.settings
    agent_id = str(view["agentId"])
    try:
        row = storage_service.resolve_agent_backend(
            conn, tenant_id=user.tenant_id, agent_id=agent_id,
            workspace_dir=settings.workspace_dir,
        )
    except AppError:
        view.setdefault("storageBackendId", "")
        view.setdefault("storageBackend", "不可用")
        view["storageRoot"] = ""
        view["workspaceDir"] = ""
        return view
    # Keep an empty binding empty: "" means "follow the instance default".
    view["storageBackendId"] = str(view.get("storageBackendId") or "")
    view["storageBackend"] = str(row["name"])
    view["storageRoot"] = storage_service.root_hint(row)
    view["workspaceDir"] = storage_scope.workspace_dir_hint(
        row, tenant_id=user.tenant_id, user_id=user.user_id, agent_id=agent_id,
    )
    return view




def _decorate_storage_many(
    items: list[dict[str, object]],
    request: Request,
    user: User,
    conn: Connection,
) -> list[dict[str, object]]:
    """Batch version of _decorate_storage for list endpoints (P1-08)."""
    settings = request.app.state.settings
    try:
        default_row = storage_service.ensure_default(
            conn, tenant_id=user.tenant_id,
            workspace_dir=settings.workspace_dir,
        )
    except AppError:
        default_row = None
    backend_rows = conn.execute(
        "SELECT backend_id, tenant_id, name, kind, config_json, status,"
        " is_default, created_at, updated_at FROM storage_backends"
        " WHERE tenant_id = ?",
        (user.tenant_id,),
    ).fetchall()
    by_id = {str(row["backend_id"]): row for row in backend_rows}
    out: list[dict[str, object]] = []
    for view in items:
        agent_id = str(view["agentId"])
        backend_id = str(view.get("storageBackendId") or "")
        row = None
        if backend_id:
            candidate = by_id.get(backend_id)
            if candidate is not None and (
                str(candidate["status"]) == "active" or bool(candidate["is_default"])
            ):
                row = candidate
        else:
            row = default_row
        if row is None:
            view.setdefault("storageBackendId", "")
            view.setdefault("storageBackend", "不可用")
            view["storageRoot"] = ""
            view["workspaceDir"] = ""
        else:
            view["storageBackendId"] = str(view.get("storageBackendId") or "")
            view["storageBackend"] = str(row["name"])
            view["storageRoot"] = storage_service.root_hint(row)
            view["workspaceDir"] = storage_scope.workspace_dir_hint(
                row, tenant_id=user.tenant_id,
                user_id=user.user_id, agent_id=agent_id,
            )
        out.append(view)
    return out


class AgentTestBody(BaseModel):
    message: str = Field(min_length=1)


class AgentConfigCopyBody(BaseModel):
    source_agent_id: str = Field(
        min_length=1,
        validation_alias=AliasChoices("sourceAgentId", "source_agent_id"),
    )
    modules: list[str] = Field(min_length=1)


class AgentConfigResetBody(BaseModel):
    module: str = Field(min_length=1)


@router.get("")
def list_agents(
    request: Request,
    status: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    items = service.list_agents(
        conn, tenant_id=user.tenant_id, status=status, q=q, limit=limit,
        viewer_id=user.user_id,
    )
    return {
        "items": _decorate_storage_many(items, request, user, conn),
        "templates": templates_service.list_templates(conn),
        "tiers": list(agent_bundle.CAPABILITY_TIERS),
    }


@experts_router.get("/templates")
def list_expert_templates(
    q: str = Query(default=""),
    tag: str = Query(default=""),
    _user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Persisted expert template library, filterable by text and tag."""
    return {"items": templates_service.list_templates(conn, q=q, tag=tag)}


@experts_router.get("/templates/{template_id}/export")
def export_expert_template(
    template_id: str,
    _user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Download one template as a JSON exchange envelope."""
    return templates_service.export_template(conn, template_id)


@experts_router.post("/templates/import", status_code=201)
def import_expert_template(
    body: ExpertTemplateImportRequest,
    _user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Import a template envelope/JSON; built-in templates stay immutable."""
    return templates_service.import_template(
        conn, payload=body.template, template_id=body.template_id,
        name=body.name, overwrite=body.overwrite,
    )


@router.post("", status_code=201)
def create_agent(
    body: AgentCreateBody,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return _decorate_storage(service.create_agent(
        conn, tenant_id=user.tenant_id, created_by=user.user_id,
        name=body.name, description=body.description, model=body.model,
        system_prompt=body.system_prompt,
        storage_backend_id=body.storage_backend_id,
        orchestration_mode=body.orchestration_mode,
        orchestration_budget=body.orchestration_budget,
        workspace_root=request.app.state.settings.workspace_dir,
    ), request, user, conn)


@router.post("/from-template", status_code=201)
def create_agent_from_template(
    body: AgentFromTemplateRequest,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Create a draft expert copied from one template row (G-EXP-01)."""
    return _decorate_storage(templates_service.create_agent_from_template(
        conn, tenant_id=user.tenant_id, created_by=user.user_id,
        template_id=body.template_id, name=body.name,
        description=body.description, model=body.model,
        storage_backend_id=body.storage_backend_id,
        workspace_root=request.app.state.settings.workspace_dir,
    ), request, user, conn)


@router.get("/{agent_id}/budget")
def get_agent_budget(
    agent_id: str,
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Agent-scoped limits and live usage (G-EXP-03)."""
    return quota_service.agent_budget(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
    )


@router.put("/{agent_id}/budget")
def put_agent_budget(
    agent_id: str,
    body: AgentBudgetUpdate,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Replace agent-scoped limits; empty list clears them."""
    result = quota_service.set_agent_budget(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        limits=[item.model_dump() for item in body.limits],
    )
    audit.record(
        conn, tenant_id=user.tenant_id, action="agent.budget.update", result="ok",
        actor_id=user.user_id, resource_type="agent", resource_id=agent_id,
        detail={"limits": [
            f"{item['metric']}:{item['window']}={item['limit']}"
            for item in result["limits"]
        ]},
    )
    conn.commit()
    return result


@router.get("/{agent_id}/bundle")
def export_agent_bundle(
    agent_id: str,
    request: Request,
    version_id: str | None = Query(default=None, alias="versionId"),
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    bundle = agent_bundle.export_bundle(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        version_id=version_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )
    return agent_bundle.sign_bundle(
        bundle, secretbox.Keyring.from_settings(request.app.state.settings),
    )


@router.post("/import-bundle", status_code=201)
def import_agent_bundle(
    body: AgentBundleImportBody,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return agent_bundle.import_bundle(
        conn, tenant_id=user.tenant_id, bundle=body.bundle,
        created_by=user.user_id, name=body.name, by=user.user_id,
        workspace_root=request.app.state.settings.workspace_dir,
        keyring=secretbox.Keyring.from_settings(request.app.state.settings),
    )


@router.get("/{agent_id}/export")
def export_agent_poly(
    agent_id: str,
    request: Request,
    version_id: str | None = Query(default=None, alias="versionId"),
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> Response:
    """Download one expert as a ``.poly`` package (G-EXP-02)."""
    bundle = agent_bundle.export_bundle(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        version_id=version_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )
    bundle = agent_bundle.sign_bundle(
        bundle, secretbox.Keyring.from_settings(request.app.state.settings),
    )
    body = json.dumps(bundle, ensure_ascii=False, indent=2)
    audit.record(
        conn, tenant_id=user.tenant_id, action="agent.export", result="ok",
        actor_id=user.user_id, resource_type="agent", resource_id=agent_id,
        detail={"filename": "poly", "bytes": len(body)},
    )
    conn.commit()
    raw_name = str(bundle["agent"]["name"] or agent_id)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_name).strip("._") or agent_id
    return Response(
        content=body,
        media_type="application/vnd.polyopus.expert+json",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{safe}.poly"; '
                f"filename*=UTF-8''{quote(raw_name + '.poly')}"
            ),
            "Cache-Control": "no-store",
        },
    )


@router.post("/import", status_code=201)
def import_agent_poly(
    body: AgentBundleImportBody,
    request: Request,
    user: User = Depends(require_permission("agent:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Import a ``.poly`` package and publish it (G-EXP-02)."""
    result = agent_bundle.import_bundle(
        conn, tenant_id=user.tenant_id, bundle=body.bundle,
        created_by=user.user_id, name=body.name, by=user.user_id,
        workspace_root=request.app.state.settings.workspace_dir,
        keyring=secretbox.Keyring.from_settings(request.app.state.settings),
        require_signature=True,
    )
    audit.record(
        conn, tenant_id=user.tenant_id, action="agent.import", result="ok",
        actor_id=user.user_id, resource_type="agent",
        resource_id=str(result["agentId"]),
        detail={"hashMatched": bool(result["hashMatched"])},
    )
    conn.commit()
    return result


@router.get("/{agent_id}")
def get_agent(
    agent_id: str,
    request: Request,
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return _decorate_storage(
        service.get_agent(conn, tenant_id=user.tenant_id, agent_id=agent_id),
        request, user, conn,
    )


def _thread_overrides(
    conn: Connection, user: User, thread_id: str | None,
) -> tuple[dict[str, object], str | None]:
    if not thread_id:
        return {}, None
    thread = conversations.get_thread(
        conn, tenant_id=user.tenant_id, owner_id=user.user_id,
        thread_id=thread_id,
    )
    return thread.settings, thread.agent_version_id


@router.get("/{agent_id}/effective")
def get_agent_effective(
    agent_id: str,
    request: Request,
    thread_id: str | None = Query(default=None, alias="threadId"),
    version_id: str | None = Query(default=None, alias="versionId"),
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings, pinned = _thread_overrides(conn, user, thread_id)
    resolved = capability_resolver.resolve_capabilities(
        conn,
        tenant_id=user.tenant_id,
        agent_id=agent_id,
        settings=settings,
        version_id=version_id or pinned,
        user_id=user.user_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )
    return resolved.to_dict()


@router.get("/{agent_id}/explain")
def explain_agent_capability(
    agent_id: str,
    request: Request,
    capability: str = Query(...),
    item: str | None = Query(default=None),
    thread_id: str | None = Query(default=None, alias="threadId"),
    version_id: str | None = Query(default=None, alias="versionId"),
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings, pinned = _thread_overrides(conn, user, thread_id)
    explanation = capability_explain.explain_capability(
        conn,
        tenant_id=user.tenant_id,
        agent_id=agent_id,
        capability=capability,
        item=item,
        settings=settings,
        version_id=version_id or pinned,
        user_id=user.user_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )
    return explanation.to_dict()


@router.get("/{agent_id}/publish-diff")
def get_publish_diff(
    agent_id: str,
    request: Request,
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.publish_diff(
        conn,
        tenant_id=user.tenant_id,
        agent_id=agent_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )


@router.patch("/{agent_id}")
def update_agent(
    agent_id: str,
    body: AgentPatchBody,
    request: Request,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return _decorate_storage(service.update_agent(
        conn, tenant_id=user.tenant_id, agent_id=agent_id, name=body.name,
        description=body.description, model=body.model,
        system_prompt=body.system_prompt, status=body.status,
        avatar=body.avatar, color=body.color, tagline=body.tagline,
        mbti=body.mbti, visibility=body.visibility,
        knowledge=body.knowledge,
        storage_backend_id=body.storage_backend_id,
        orchestration_mode=body.orchestration_mode,
        orchestration_budget=body.orchestration_budget,
        by=user.user_id,
    ), request, user, conn)


@router.delete("/{agent_id}")
def delete_agent(
    agent_id: str,
    request: Request,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.delete_agent(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        workspace_root=request.app.state.settings.workspace_dir,
        by=user.user_id,
    )
    return {"ok": True, "agentId": agent_id}


@router.get("/{agent_id}/channels")
def list_agent_channels(
    agent_id: str,
    user: User = Depends(readable_agent),
    _channel: User = Depends(require_permission("channel:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.get_agent(conn, tenant_id=user.tenant_id, agent_id=agent_id)
    return {
        "items": channel_service.list_agent_channels(
            conn, tenant_id=user.tenant_id, agent_id=agent_id,
            viewer_id=user.user_id,
        )
    }


@router.put("/{agent_id}/channels")
def set_agent_channels(
    agent_id: str,
    body: AgentChannelsBody,
    user: User = Depends(writable_agent),
    _channel: User = Depends(require_permission("channel:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.get_agent(conn, tenant_id=user.tenant_id, agent_id=agent_id)
    return {
        "items": channel_service.set_agent_channels(
            conn, tenant_id=user.tenant_id, agent_id=agent_id,
            channel_ids=body.channel_ids, by=user.user_id,
        )
    }


@router.post("/{agent_id}/publish")
def publish_agent(
    agent_id: str,
    request: Request,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.publish_agent(
        conn, tenant_id=user.tenant_id, agent_id=agent_id, by=user.user_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )


@router.post("/{agent_id}/test")
def test_agent(
    agent_id: str,
    body: AgentTestBody,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    service.get_agent(conn, tenant_id=user.tenant_id, agent_id=agent_id)
    thread = conversations.create_thread(
        conn, tenant_id=user.tenant_id, owner_id=user.user_id,
        title=f"测试 {agent_id}", agent_id=agent_id,
        viewer_id=user.user_id,
    )
    turn_id, message_id = conversations.post_turn(
        conn, store, tenant_id=user.tenant_id, owner_id=user.user_id,
        thread_id=thread.thread_id, content=body.message,
    )
    return {
        "id": turn_id, "turnId": turn_id, "threadId": thread.thread_id,
        "messageId": message_id, "status": "queued",
        "input": {"content": body.message},
    }


@router.post("/{agent_id}/config/copy")
def copy_agent_config(
    agent_id: str,
    body: AgentConfigCopyBody,
    request: Request,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _agent_row(conn, user, body.source_agent_id, write=False)
    return config_transfer.copy_config(
        conn,
        tenant_id=user.tenant_id,
        target_agent_id=agent_id,
        source_agent_id=body.source_agent_id,
        modules=body.modules,
        workspace_root=request.app.state.settings.workspace_dir,
        user_id=user.user_id,
        by=user.user_id,
    )


@router.post("/{agent_id}/config/reset")
def reset_agent_config(
    agent_id: str,
    body: AgentConfigResetBody,
    request: Request,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return config_transfer.reset_module(
        conn,
        tenant_id=user.tenant_id,
        agent_id=agent_id,
        module=body.module,
        workspace_root=request.app.state.settings.workspace_dir,
        user_id=user.user_id,
        by=user.user_id,
    )


class AgentFileWriteBody(BaseModel):
    content: str = Field(max_length=200_000)


class AgentSkillItemBody(BaseModel):
    skill_id: str = Field(
        validation_alias=AliasChoices("skillId", "skill_id"),
    )
    enabled: bool = True


class AgentBindingsBody(BaseModel):
    skill_ids: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("skillIds", "skill_ids"),
    )
    items: list[AgentSkillItemBody] = Field(default_factory=list)


class AgentChannelsBody(BaseModel):
    channel_ids: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("channelIds", "channel_ids"),
    )


class AgentFileRenameBody(BaseModel):
    to: str = Field(min_length=1, max_length=100)


class AgentRollbackBody(BaseModel):
    version: int = Field(ge=1)


@router.get("/{agent_id}/files")
def list_agent_files(
    agent_id: str,
    request: Request,
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {"agentId": agent_id, "items": files_service.list_files(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )}


@router.get("/{agent_id}/files/{name}")
def get_agent_file(
    agent_id: str,
    name: str,
    request: Request,
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return files_service.get_file(
        conn, tenant_id=user.tenant_id, agent_id=agent_id, name=name,
        workspace_root=request.app.state.settings.workspace_dir,
    )


@router.put("/{agent_id}/files/{name}")
def put_agent_file(
    agent_id: str,
    name: str,
    body: AgentFileWriteBody,
    request: Request,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return files_service.put_file(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        name=name, content=body.content, by=user.user_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )


@router.delete("/{agent_id}/files/{name}")
def delete_agent_file(
    agent_id: str,
    name: str,
    request: Request,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    files_service.delete_file(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        name=name, by=user.user_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )
    return {"ok": True, "name": name}


@router.post("/{agent_id}/files/{name}/rename")
def rename_agent_file(
    agent_id: str,
    name: str,
    body: AgentFileRenameBody,
    request: Request,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return files_service.rename_file(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        name=name, new_name=body.to, by=user.user_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )


@router.get("/{agent_id}/skills")
def list_agent_skills(
    agent_id: str,
    request: Request,
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {"items": skills_service.agent_bindings(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )}


@router.put("/{agent_id}/skills")
def set_agent_skills(
    agent_id: str,
    body: AgentBindingsBody,
    request: Request,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if body.items:
        skill_ids = [item.skill_id for item in body.items]
        enabled = {item.skill_id: item.enabled for item in body.items}
    else:
        skill_ids = body.skill_ids
        enabled = None
    return {"items": skills_service.set_agent_bindings(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        skill_ids=skill_ids, enabled=enabled, by=user.user_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )}


@router.get("/{agent_id}/versions")
def list_agent_versions(
    agent_id: str,
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {"items": files_service.list_versions(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
    )}


@router.get("/{agent_id}/versions/{version}")
def get_agent_version(
    agent_id: str,
    version: int,
    user: User = Depends(readable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return files_service.get_version(
        conn, tenant_id=user.tenant_id, agent_id=agent_id, version=version,
    )


@router.post("/{agent_id}/rollback")
def rollback_agent(
    agent_id: str,
    body: AgentRollbackBody,
    request: Request,
    user: User = Depends(writable_agent),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return files_service.rollback_agent(
        conn, tenant_id=user.tenant_id, agent_id=agent_id,
        version=body.version, by=user.user_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )

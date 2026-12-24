"""Connector catalog/instance/OAuth API (V1-14)."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.connectors import service, tool_catalog
from polyopus.domains.identity.service import User
from polyopus.platform.errors import AppError

router = APIRouter(prefix="/connectors", tags=["connectors"])


class InstanceCreateBody(BaseModel):
    kind: str = Field(min_length=1)
    display_name: str = Field(
        min_length=1, max_length=120,
        validation_alias=AliasChoices("displayName", "display_name"),
    )
    config: dict[str, Any] = Field(default_factory=dict)
    auth_kind: str | None = Field(
        default=None, validation_alias=AliasChoices("authKind", "auth_kind")
    )
    shared: bool = False
    default_open: bool = Field(
        default=False, validation_alias=AliasChoices("defaultOpen", "default_open")
    )


class InstancePatchBody(BaseModel):
    display_name: str | None = Field(
        default=None, validation_alias=AliasChoices("displayName", "display_name")
    )
    config: dict[str, Any] | None = None
    shared: bool | None = None
    default_open: bool | None = Field(
        default=None, validation_alias=AliasChoices("defaultOpen", "default_open")
    )
    status: str | None = None


class ToolToggleBody(BaseModel):
    tool_key: str = Field(
        min_length=1, max_length=300,
        validation_alias=AliasChoices("toolKey", "tool_key"),
    )
    enabled: bool


class OpenApiImportBody(BaseModel):
    url: str | None = None
    spec: Any = None
    auth: Any = None
    name: str | None = Field(default=None, max_length=120)
    base_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("baseUrl", "base_url"),
    )
    allow_private_network: bool = Field(
        default=False,
        validation_alias=AliasChoices(
            "allowPrivateNetwork", "allow_private_network",
        ),
    )
    shared: bool | None = None
    default_open: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("defaultOpen", "default_open"),
    )


class OAuthStartBody(BaseModel):
    kind: str = Field(min_length=1)
    instance_id: str | None = Field(
        default=None, validation_alias=AliasChoices("instanceId", "instance_id"),
    )
    redirect_uri: str | None = Field(
        default=None, validation_alias=AliasChoices("redirectUri", "redirect_uri"),
    )
    scopes: list[str] | None = None


def _secret(request: Request) -> str:
    return str(request.app.state.settings.secret_key)


def _is_admin(user: User) -> bool:
    return "*" in user.permissions


def _instance_kind(
    conn: Connection, *, tenant_id: str, instance_id: str,
) -> str | None:
    row = conn.execute(
        "SELECT kind FROM connector_instances WHERE tenant_id = ? AND instance_id = ?",
        (tenant_id, instance_id),
    ).fetchone()
    return str(row["kind"]) if row is not None else None


def _forbid_dangerous_kind(user: User, kind: str | None) -> None:
    """MCP connectors can spawn local processes or reach arbitrary URLs.

    Creating/configuring/discovering them is an administrative operation;
    regular members may still use non-executing credential records.
    """
    if kind == "mcp" and not _is_admin(user):
        raise AppError(
            "FORBIDDEN",
            details={"reason": "mcp_requires_admin", "kind": "mcp"},
        )


@router.get("/catalog")
def list_catalog(
    q: str | None = Query(default=None),
    category: str | None = Query(default=None),
    _user: User = Depends(require_permission("connector:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {"items": service.list_catalog(conn, q=q, category=category)}


@router.post("/openapi/import")
def import_openapi_tools(
    body: OpenApiImportBody,
    request: Request,
    user: User = Depends(require_permission("connector:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    auth = body.auth if isinstance(body.auth, dict) else {}
    allow_private = bool(
        body.allow_private_network
        or auth.get("allowPrivateNetwork")
        or auth.get("allow_private_network")
    )
    if allow_private and not _is_admin(user):
        raise AppError(
            "FORBIDDEN",
            details={"reason": "openapi_private_network_requires_admin"},
        )
    return service.import_openapi(
        conn,
        tenant_id=user.tenant_id,
        owner_id=user.user_id,
        url=body.url,
        spec=body.spec,
        auth=body.auth,
        name=body.name,
        base_url=body.base_url,
        allow_private_network=allow_private,
        shared=body.shared,
        default_open=body.default_open,
        secret_key=_secret(request),
        actor_id=user.user_id,
    )


@router.get("/instances")
def list_instances(
    user: User = Depends(require_permission("connector:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {"items": service.list_instances(
        conn, tenant_id=user.tenant_id, viewer_id=user.user_id,
    )}


@router.post("/instances", status_code=201)
def create_instance(
    body: InstanceCreateBody,
    request: Request,
    user: User = Depends(require_permission("connector:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _forbid_dangerous_kind(user, body.kind)
    return service.create_instance(
        conn, tenant_id=user.tenant_id, owner_id=user.user_id, kind=body.kind,
        display_name=body.display_name, config=body.config,
        auth_kind=body.auth_kind, shared=body.shared,
        default_open=body.default_open, secret_key=_secret(request),
    )


@router.post("/instances/{instance_id}/discover")
def discover_instance_tools(
    instance_id: str,
    request: Request,
    user: User = Depends(require_permission("connector:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        user_id=user.user_id, write=True,
    )
    _forbid_dangerous_kind(
        user, _instance_kind(conn, tenant_id=user.tenant_id, instance_id=instance_id),
    )
    return tool_catalog.discover_instance(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        secret_key=_secret(request), actor_id=user.user_id,
    )


@router.get("/instances/{instance_id}/tools")
def instance_tools(
    instance_id: str,
    user: User = Depends(require_permission("connector:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        user_id=user.user_id, write=False,
    )
    return {
        "items": tool_catalog.list_instance_tools(
            conn, tenant_id=user.tenant_id, instance_id=instance_id
        )
    }


@router.patch("/instances/{instance_id}/tools")
def toggle_instance_tool(
    instance_id: str,
    body: ToolToggleBody,
    user: User = Depends(require_permission("connector:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        user_id=user.user_id, write=True,
    )
    _forbid_dangerous_kind(
        user, _instance_kind(conn, tenant_id=user.tenant_id, instance_id=instance_id),
    )
    return tool_catalog.set_tool_enabled(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        tool_key=body.tool_key, enabled=body.enabled,
    )


@router.patch("/instances/{instance_id}")
def update_instance(
    instance_id: str,
    body: InstancePatchBody,
    request: Request,
    user: User = Depends(require_permission("connector:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        user_id=user.user_id, write=True,
    )
    _forbid_dangerous_kind(
        user, _instance_kind(conn, tenant_id=user.tenant_id, instance_id=instance_id),
    )
    return service.update_instance(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        display_name=body.display_name, config=body.config, shared=body.shared,
        default_open=body.default_open, status=body.status,
        secret_key=_secret(request), actor_id=user.user_id,
    )


@router.delete("/instances/{instance_id}")
def delete_instance(
    instance_id: str,
    user: User = Depends(require_permission("connector:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        user_id=user.user_id, write=True,
    )
    _forbid_dangerous_kind(
        user, _instance_kind(conn, tenant_id=user.tenant_id, instance_id=instance_id),
    )
    service.delete_instance(
        conn, tenant_id=user.tenant_id, instance_id=instance_id
    )
    return {"ok": True, "instanceId": instance_id}


@router.post("/instances/{instance_id}/probe")
def probe_instance(
    instance_id: str,
    request: Request,
    user: User = Depends(require_permission("connector:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        user_id=user.user_id, write=True,
    )
    _forbid_dangerous_kind(
        user, _instance_kind(conn, tenant_id=user.tenant_id, instance_id=instance_id),
    )
    return service.probe(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        secret_key=_secret(request), actor_id=user.user_id,
    )


@router.post("/oauth/start")
def oauth_start(
    body: OAuthStartBody,
    request: Request,
    user: User = Depends(require_permission("connector:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if body.instance_id:
        service.ensure_access(
            conn, tenant_id=user.tenant_id, instance_id=body.instance_id,
            user_id=user.user_id, write=True,
        )
    settings = request.app.state.settings
    redirect = body.redirect_uri or (
        f"{settings.public_base_url.rstrip('/')}/api/v1/connectors/oauth/callback"
    )
    return service.oauth_start(
        conn, tenant_id=user.tenant_id, kind=body.kind,
        secret_key=_secret(request), instance_id=body.instance_id,
        scopes=body.scopes, redirect_uri=redirect, owner_id=user.user_id,
    )


@router.get("/oauth/pending/{state_id}")
def oauth_pending(
    state_id: str,
    user: User = Depends(require_permission("connector:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.oauth_pending(
        conn, tenant_id=user.tenant_id, state_id=state_id
    )


@router.get("/oauth/callback")
def oauth_callback(
    request: Request,
    state: str = Query(min_length=1),
    code: str = Query(default=""),
    error: str | None = Query(default=None),
    user: User = Depends(require_permission("connector:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.oauth_callback(
        conn, tenant_id=user.tenant_id, state_id=state, code=code,
        error=error, secret_key=_secret(request), actor_id=user.user_id,
    )


@router.post("/instances/{instance_id}/oauth/refresh")
def oauth_refresh(
    instance_id: str,
    request: Request,
    user: User = Depends(require_permission("connector:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        user_id=user.user_id, write=True,
    )
    return service.oauth_refresh(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        secret_key=_secret(request), actor_id=user.user_id,
    )


@router.post("/instances/{instance_id}/oauth/revoke")
def oauth_revoke(
    instance_id: str,
    request: Request,
    user: User = Depends(require_permission("connector:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        user_id=user.user_id, write=True,
    )
    return service.oauth_revoke(
        conn, tenant_id=user.tenant_id, instance_id=instance_id,
        secret_key=_secret(request), actor_id=user.user_id,
    )

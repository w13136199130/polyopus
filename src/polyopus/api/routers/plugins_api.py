"""Plugin registry endpoints (V1-15)."""

from __future__ import annotations

from pathlib import Path
from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.plugins import service

router = APIRouter(prefix="/plugins", tags=["plugins"])


class InstallBody(BaseModel):
    manifest: dict[str, Any]
    signature: str | None = None
    signer: str = "local"


class ZipInstallBody(BaseModel):
    filename: str = ""
    content_base64: str = Field(
        validation_alias=AliasChoices("contentBase64", "content_base64"),
    )
    overwrite: bool = False


class PluginPatchBody(BaseModel):
    enabled: bool


def _secret(request: Request) -> str:
    return str(request.app.state.settings.secret_key)


def _plugins_dir(request: Request) -> Path:
    return Path(request.app.state.settings.data_dir).expanduser().resolve() / "plugins"


@router.get("")
def list_plugins(
    user: User = Depends(require_permission("extension:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {"items": service.list_plugins(conn, tenant_id=user.tenant_id)}


@router.get("/market")
def list_market(
    user: User = Depends(require_permission("extension:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.list_market_plugins(conn, tenant_id=user.tenant_id)


@router.post("/market/{plugin_id}/install")
def install_market_plugin(
    plugin_id: str,
    request: Request,
    overwrite: bool = Query(default=False),
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.install_market_plugin(
        conn, tenant_id=user.tenant_id, plugin_id=plugin_id,
        secret_key=_secret(request), plugins_dir=_plugins_dir(request),
        overwrite=overwrite,
    )


@router.post("/reload")
def reload_plugins(
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": service.reload_plugins(
            conn, tenant_id=user.tenant_id, secret_key=_secret(request),
        ),
    }


@router.post("/install-zip")
def install_zip_plugin(
    body: ZipInstallBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.install_zip_plugin(
        conn, tenant_id=user.tenant_id,
        content_base64=body.content_base64,
        secret_key=_secret(request),
        plugins_dir=_plugins_dir(request),
        overwrite=body.overwrite,
    )


@router.post("/examples/install")
def install_examples(
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": service.install_examples(
            conn, tenant_id=user.tenant_id, secret_key=_secret(request),
            plugins_dir=_plugins_dir(request),
        )
    }


@router.post("/examples/install-runtime")
def install_runtime_example(
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.install_runtime_example(
        conn, tenant_id=user.tenant_id, secret_key=_secret(request),
    )


@router.post("/{plugin_id}/install")
def install_plugin(
    plugin_id: str,
    body: InstallBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    manifest = dict(body.manifest)
    if str(manifest.get("id") or "") != plugin_id:
        manifest["id"] = plugin_id
    return service.install_plugin(
        conn, tenant_id=user.tenant_id, manifest=manifest,
        signature=body.signature, secret_key=_secret(request), signer=body.signer,
    )


@router.patch("/{plugin_id}")
def update_plugin(
    plugin_id: str,
    body: PluginPatchBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.set_enabled(
        conn, tenant_id=user.tenant_id, plugin_id=plugin_id,
        enabled=body.enabled,
    )


@router.delete("/{plugin_id}")
def uninstall_plugin(
    plugin_id: str,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.uninstall_plugin(
        conn, tenant_id=user.tenant_id, plugin_id=plugin_id,
        plugins_dir=_plugins_dir(request),
    )
    return {"ok": True, "pluginId": plugin_id}

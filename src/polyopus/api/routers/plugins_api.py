"""Plugin registry endpoints (V1-15)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.plugins import package_storage, service, ui_assets
from polyopus.platform.errors import AppError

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
    signature: str | None = None
    signer: str = "local"


class PackageValidateBody(BaseModel):
    filename: str = ""
    content_base64: str = Field(
        validation_alias=AliasChoices("contentBase64", "content_base64"),
    )
    signature: str | None = None
    signer: str = "local"


class PluginPatchBody(BaseModel):
    enabled: bool | None = None
    revoked: bool | None = None
    version: str = ""
    reason: str = ""


def _secret(request: Request) -> str:
    return str(request.app.state.settings.secret_key)


def _trusted_keys(request: Request) -> str:
    return str(getattr(request.app.state.settings, "plugin_trusted_keys", "") or "")


def _plugins_dir(request: Request) -> Path:
    return Path(request.app.state.settings.data_dir).expanduser().resolve() / "plugins"


def _publish_installed(
    request: Request, conn: Connection, user: User,
    result: Mapping[str, object],
) -> dict[str, object]:
    """Mirror installed plugin packages when the tenant default backend is S3."""
    ids: set[str] = set()
    if result.get("pluginId"):
        ids.add(str(result["pluginId"]))
    items = result.get("items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and item.get("pluginId"):
                ids.add(str(item["pluginId"]))
    for plugin_id in ids:
        package_storage.publish_plugin_package(
            conn,
            tenant_id=user.tenant_id,
            plugin_id=plugin_id,
            plugins_dir=_plugins_dir(request),
            settings=request.app.state.settings,
        )
    return dict(result)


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


@router.get("/{plugin_id}/ui")
@router.get("/{plugin_id}/ui/{asset_path:path}")
def get_plugin_ui_asset(
    plugin_id: str,
    request: Request,
    asset_path: str = "",
    user: User = Depends(require_permission("extension:read")),
    conn: Connection = Depends(get_db),
) -> Response:
    """Serve the installed plugin's manifest UI entry and sibling assets."""
    row = conn.execute(
        "SELECT manifest_json FROM plugins WHERE tenant_id = ? AND plugin_id = ?",
        (user.tenant_id, plugin_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"pluginId": plugin_id})
    try:
        manifest = json.loads(str(row["manifest_json"] or "{}"))
    except ValueError:
        manifest = {}
    manifest = manifest if isinstance(manifest, dict) else {}
    raw_package = str(manifest.get("packagePath") or "").strip()
    package_root = Path(raw_package) if raw_package else _plugins_dir(request) / plugin_id
    if not package_root.is_dir():
        package_root = _plugins_dir(request) / plugin_id
    package_root = package_storage.ensure_plugin_package(
        conn,
        tenant_id=user.tenant_id,
        plugin_id=plugin_id,
        manifest=manifest,
        package_root=package_root,
        plugins_dir=_plugins_dir(request),
        settings=request.app.state.settings,
    )
    content, media_type = ui_assets.read_ui_asset(
        manifest, package_root, asset_path=asset_path or None,
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Cache-Control": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/market/validate")
def validate_market_plugin_package(
    body: PackageValidateBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
) -> dict[str, object]:
    del user
    return service.validate_plugin_package(
        content_base64=body.content_base64,
        secret_key=_secret(request),
        signature=body.signature,
        signer=body.signer,
        trusted_keys=_trusted_keys(request),
    )


@router.post("/market/{plugin_id}/install")
def install_market_plugin(
    plugin_id: str,
    request: Request,
    overwrite: bool = Query(default=False),
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    result = service.install_market_plugin(
        conn, tenant_id=user.tenant_id, plugin_id=plugin_id,
        secret_key=_secret(request), plugins_dir=_plugins_dir(request),
        overwrite=overwrite,
    )
    return _publish_installed(request, conn, user, result)


@router.post("/reload")
def reload_plugins(
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": service.reload_plugins(
            conn, tenant_id=user.tenant_id, secret_key=_secret(request),
            trusted_keys=_trusted_keys(request),
        ),
    }


@router.post("/install-zip")
def install_zip_plugin(
    body: ZipInstallBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    result = service.install_zip_plugin(
        conn, tenant_id=user.tenant_id,
        content_base64=body.content_base64,
        secret_key=_secret(request),
        plugins_dir=_plugins_dir(request),
        overwrite=body.overwrite,
        signature=body.signature,
        signer=body.signer,
        trusted_keys=_trusted_keys(request),
    )
    return _publish_installed(request, conn, user, result)


@router.post("/examples/install")
def install_examples(
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    result = {
        "items": service.install_examples(
            conn, tenant_id=user.tenant_id, secret_key=_secret(request),
            plugins_dir=_plugins_dir(request),
        )
    }
    return _publish_installed(request, conn, user, result)


@router.post("/examples/install-runtime")
def install_runtime_example(
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    result = service.install_runtime_example(
        conn, tenant_id=user.tenant_id, secret_key=_secret(request),
    )
    return _publish_installed(request, conn, user, result)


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
    result = service.install_plugin(
        conn, tenant_id=user.tenant_id, manifest=manifest,
        signature=body.signature, secret_key=_secret(request),
        signer=body.signer, trusted_keys=_trusted_keys(request),
        plugins_dir=_plugins_dir(request),
    )
    return _publish_installed(request, conn, user, result)


@router.patch("/{plugin_id}")
def update_plugin(
    plugin_id: str,
    body: PluginPatchBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if body.enabled is None and body.revoked is None:
        raise AppError(
            "VALIDATION_FAILED",
            details={"fields": {"enabled": "enabled or revoked required"}},
        )
    result: dict[str, Any] | None = None
    if body.revoked is True:
        result = service.revoke_plugin(
            conn, tenant_id=user.tenant_id, plugin_id=plugin_id,
            version=body.version, reason=body.reason, by=user.user_id,
        )
    elif body.revoked is False:
        result = service.unrevoke_plugin(
            conn, tenant_id=user.tenant_id, plugin_id=plugin_id,
            version=body.version, by=user.user_id,
        )
    if body.enabled is not None:
        result = service.set_enabled(
            conn, tenant_id=user.tenant_id, plugin_id=plugin_id,
            enabled=body.enabled,
        )
    assert result is not None
    return result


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
    package_storage.delete_plugin_package(
        conn,
        tenant_id=user.tenant_id,
        plugin_id=plugin_id,
        plugins_dir=_plugins_dir(request),
        settings=request.app.state.settings,
    )
    return {"ok": True, "pluginId": plugin_id}

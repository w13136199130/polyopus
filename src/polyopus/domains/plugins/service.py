"""Plugin registry v1 (V1-15): signed manifests and hot tool toggles.

Only manifests signed by a local trusted signer are installed. `api_version`
major must match 1. Enabling/disabling flips the plugin's tools in the global
registry, which the engine reads on the next turn (no restart).
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from polyopus.domains.audit import service as audit
from polyopus.domains.plugins import (
    catalog,
    dependencies,
    integrity,
    permissions,
    revocations,
    runtime,
    trust,
    ui_assets,
)
from polyopus.domains.plugins.archive import (
    MAX_ZIP_BYTES as MAX_ZIP_BYTES,
)
from polyopus.domains.plugins.archive import (
    MAX_ZIP_FILES as MAX_ZIP_FILES,
)
from polyopus.domains.plugins.archive import (
    MAX_ZIP_UNPACKED_BYTES as MAX_ZIP_UNPACKED_BYTES,
)
from polyopus.domains.plugins.archive import (
    install_zip_plugin as install_zip_plugin,
)
from polyopus.domains.plugins.archive import (
    validate_plugin_package as validate_plugin_package,
)
from polyopus.domains.plugins.manifest import (
    _ENV_NAME as _ENV_NAME,
)
from polyopus.domains.plugins.manifest import (
    _PLUGIN_ID as _PLUGIN_ID,
)
from polyopus.domains.plugins.manifest import (
    API_MAJOR as API_MAJOR,
)
from polyopus.domains.plugins.manifest import (
    DANGEROUS_ENV_NAMES as DANGEROUS_ENV_NAMES,
)
from polyopus.domains.plugins.manifest import (
    MAX_ARGS as MAX_ARGS,
)
from polyopus.domains.plugins.manifest import (
    MAX_ENV_ENTRIES as MAX_ENV_ENTRIES,
)
from polyopus.domains.plugins.manifest import (
    MAX_ENV_VARS as MAX_ENV_VARS,
)
from polyopus.domains.plugins.manifest import (
    RUNTIME_API_MAJOR as RUNTIME_API_MAJOR,
)
from polyopus.domains.plugins.manifest import (
    SUPPORTED_PERMISSIONS as SUPPORTED_PERMISSIONS,
)
from polyopus.domains.plugins.manifest import (
    _canonical as _canonical,
)
from polyopus.domains.plugins.manifest import (
    _check_plugin_id as _check_plugin_id,
)
from polyopus.domains.plugins.manifest import (
    _now as _now,
)
from polyopus.domains.plugins.manifest import (
    _package_dir as _package_dir,
)
from polyopus.domains.plugins.manifest import (
    _validate as _validate,
)
from polyopus.domains.plugins.manifest import (
    market_manifest as market_manifest,
)
from polyopus.domains.plugins.manifest import (
    sign_manifest as sign_manifest,
)
from polyopus.domains.plugins.views import _view as _view
from polyopus.domains.storage import barrier, outbox
from polyopus.platform.errors import AppError

TENANT = "default"


def list_plugins(
    conn: sqlite3.Connection, *, tenant_id: str = TENANT,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM plugins WHERE tenant_id = ?"
        " ORDER BY installed_at DESC LIMIT 500",
        (tenant_id,),
    ).fetchall()
    return [_view(conn, row) for row in rows]


def _validate_install_runtime_paths(
    manifest: dict[str, Any], plugin_id: str, plugins_dir: Path | None,
) -> None:
    runtime_cfg = manifest.get("runtime")
    if not isinstance(runtime_cfg, dict):
        return
    transport = str(runtime_cfg.get("transport") or "stdio")
    if transport not in ("stdio", "wasm"):
        return
    package_root = _package_dir(plugins_dir, plugin_id)
    cwd = str(runtime_cfg.get("cwd") or "").strip()
    command = str(runtime_cfg.get("command") or "").strip()
    module_raw = str(
        runtime_cfg.get("wasmModule") or runtime_cfg.get("module") or ""
    ).strip()
    if transport == "wasm" and package_root is not None:
        base = package_root.resolve()
        if not module_raw:
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"reason": "wasm_module_required"},
            )
        candidate = Path(module_raw)
        if candidate.is_absolute() or not (base / candidate).resolve().is_relative_to(base):
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"reason": "unsafe_runtime_module"},
            )
        if cwd:
            cwd_candidate = Path(cwd)
            if not cwd_candidate.is_absolute():
                cwd_candidate = base / cwd_candidate
            if not cwd_candidate.resolve().is_relative_to(base):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={"reason": "unsafe_runtime_cwd"},
                )
        return
    if transport != "stdio":
        return
    if package_root is not None:
        base = package_root.resolve()
        if cwd:
            candidate = Path(cwd)
            if not candidate.is_absolute():
                candidate = base / candidate
            if not candidate.resolve().is_relative_to(base):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={"reason": "unsafe_runtime_cwd"},
                )
        if (
            command
            and not Path(command).is_absolute()
            and ("/" in command or "\\" in command)
        ):
            if not (base / command).resolve().is_relative_to(base):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={"reason": "unsafe_runtime_command"},
                )
        return
    if not cwd or not Path(cwd).is_absolute():
        return
    try:
        from polyopus.config import load_settings

        settings = load_settings()
    except Exception:  # noqa: BLE001 - config is optional for domain tests
        return
    resolved = Path(cwd).expanduser().resolve()
    for sensitive in (settings.data_dir, settings.workspace_dir):
        root = Path(sensitive).expanduser().resolve()
        if resolved == root or resolved.is_relative_to(root):
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"reason": "unsafe_runtime_cwd"},
            )


def install_plugin(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    manifest: dict[str, Any],
    signature: str | None,
    secret_key: str,
    signer: str = "local",
    overwrite: bool = False,
    trusted_keys: str | Mapping[str, str] | None = None,
    plugins_dir: Path | None = None,
) -> dict[str, Any]:
    barrier.assert_writes_allowed(conn, tenant_id=tenant_id)
    _validate(manifest)
    keys = trust.trusted_public_keys(secret_key, trusted_keys)
    trust.verify_manifest_signature(manifest, signature, signer, keys)
    stored_signature = trust.store_signature(signature or "")
    public_key = keys.get(signer, "")
    plugin_id = _check_plugin_id(str(manifest["id"]))
    _validate_install_runtime_paths(manifest, plugin_id, plugins_dir)
    package_root = _package_dir(plugins_dir, plugin_id)
    if package_root is not None and package_root.is_dir():
        integrity.verify_package_directory(
            manifest, package_root,
            required=integrity.requires_digest(manifest),
        )
    if package_root is not None and package_root.is_dir():
        ui_assets.validate_ui_manifest(manifest, package_root=package_root)
    else:
        ui_assets.validate_ui_manifest(manifest)
    version = str(manifest["version"])
    major = str(manifest["apiVersion"]).split(".")[0]
    revoked = revocations.find_revocation(conn, tenant_id, plugin_id, version)
    if revoked is not None:
        raise AppError(
            "PLUGIN_REVOKED",
            details={
                "pluginId": plugin_id, "version": version,
                "reason": str(revoked["reason"] or ""),
            },
        )
    dependencies.check_dependencies(
        conn, tenant_id=tenant_id, plugin_id=plugin_id, manifest=manifest,
    )
    isolation = runtime.resolve_isolation(
        plugin_id, manifest, signer=signer, raise_on_block=True,
    ) if major == RUNTIME_API_MAJOR else {
        "requested": runtime.requested_sandbox_mode(),
        "sandboxMode": "none", "isolationLevel": "none",
        "osSandboxed": False, "blocked": False, "blockedReason": "",
    }
    existing = conn.execute(
        "SELECT * FROM plugins WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, plugin_id),
    ).fetchone()
    if (
        existing is not None
        and str(existing["version"]) == version
        and not overwrite
    ):
        raise AppError("PLUGIN_ALREADY_EXISTS", details={"pluginId": plugin_id})
    was_disabled = existing is not None and str(existing["status"]) == "disabled"
    parsed_perms = permissions.parse_permissions(manifest)
    extra_env: dict[str, str] = {}
    if major == RUNTIME_API_MAJOR and (
        parsed_perms.env_all or parsed_perms.env_names
    ):
        from polyopus.domains.app_settings import service as app_settings

        extra_env = app_settings.runtime_env(conn, tenant_id, secret_key)
    discovered = (
        runtime.discover_tools(
            plugin_id, manifest, extra_env=extra_env, signer=signer,
        )
        if major == RUNTIME_API_MAJOR else None
    )
    now = _now()
    if discovered is not None:
        status = "disabled" if was_disabled else "ready"
        runtime_kind = "mcp"
    else:
        status = "disabled" if was_disabled else "enabled"
        runtime_kind = "none"
    conn.execute(
        "INSERT INTO plugins (plugin_id, tenant_id, version, manifest_json,"
        " status, signature, runtime_kind, discovered_at, last_error,"
        " installed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)"
        " ON CONFLICT(plugin_id) DO UPDATE SET version = excluded.version,"
        " manifest_json = excluded.manifest_json, status = excluded.status,"
        " signature = excluded.signature,"
        " runtime_kind = excluded.runtime_kind,"
        " discovered_at = excluded.discovered_at, last_error = NULL,"
        " installed_at = excluded.installed_at",
        (plugin_id, tenant_id, version,
         json.dumps(manifest, ensure_ascii=False), status, stored_signature,
         runtime_kind, now if discovered is not None else None, now),
    )
    digest = hashlib.sha256(_canonical(manifest).encode()).hexdigest()
    conn.execute(
        "INSERT INTO plugin_signatures (plugin_id, version, sha256, signer,"
        " public_key, signed_at) VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(plugin_id, version) DO UPDATE SET sha256 = excluded.sha256,"
        " signer = excluded.signer, public_key = excluded.public_key,"
        " signed_at = excluded.signed_at",
        (plugin_id, version, digest, signer, public_key, now),
    )
    if discovered is not None:
        _register_runtime_tools(
            conn, tenant_id, plugin_id, version, discovered,
            enabled=not was_disabled,
        )
    else:
        _register_tools(
            conn, tenant_id, plugin_id, version, manifest,
            enabled=not was_disabled,
        )
    conn.commit()
    audit.record(
        conn,
        action="plugin.installed",
        result="ok",
        tenant_id=tenant_id,
        resource_type="plugin",
        resource_id=plugin_id,
        detail={
            "pluginId": plugin_id,
            "version": version,
            "signer": signer,
            "permissions": list(parsed_perms.raw),
            "sandboxMode": isolation["sandboxMode"],
            "isolationLevel": isolation["isolationLevel"],
            "trustState": "verified",
        },
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM plugins WHERE plugin_id = ?", (plugin_id,)
    ).fetchone()
    assert row is not None
    return _view(conn, row)


def _register_runtime_tools(
    conn: sqlite3.Connection,
    tenant_id: str,
    plugin_id: str,
    version: str,
    discovered: list[Any],
    *,
    enabled: bool = True,
) -> None:
    now = _now()
    keys: set[str] = set()
    names: set[str] = set()
    for tool in discovered:
        key = runtime.tool_key(plugin_id, tool.name)
        wire = runtime.wire_name(plugin_id, tool.name)
        keys.add(key)
        names.add(tool.name)
        conn.execute(
            "INSERT INTO plugin_tools (tenant_id, plugin_id, tool_name,"
            " tool_key, wire_name, description, input_schema_json, enabled,"
            " discovered_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(tenant_id, plugin_id, tool_name) DO UPDATE SET"
            " tool_key = excluded.tool_key, wire_name = excluded.wire_name,"
            " description = excluded.description,"
            " input_schema_json = excluded.input_schema_json,"
            " enabled = excluded.enabled,"
            " updated_at = excluded.updated_at",
            (
                tenant_id, plugin_id, tool.name, key, wire,
                tool.description, json.dumps(tool.input_schema, ensure_ascii=False),
                int(enabled), now, now,
            ),
        )
        spec = {
            "name": wire,
            "description": tool.description or f"Plugin tool {tool.name}",
            "inputSchema": tool.input_schema,
            "renderer": "default",
            "risk": "high",
            "sideEffects": True,
            "idempotent": False,
            "scopes": [],
            "pluginId": plugin_id,
            "pluginTool": tool.name,
            "wireName": wire,
        }
        conn.execute(
            "INSERT INTO tools (tool_key, source, version, spec_json,"
            " enabled_global, created_at, updated_at) VALUES (?, 'plugin', ?,"
            " ?, ?, ?, ?) ON CONFLICT(tool_key) DO UPDATE SET"
            " version = excluded.version, spec_json = excluded.spec_json,"
            " enabled_global = excluded.enabled_global,"
            " updated_at = excluded.updated_at",
            (key, version, json.dumps(spec, ensure_ascii=False),
             int(enabled), now, now),
        )
    stale = conn.execute(
        "SELECT tool_name FROM plugin_tools WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, plugin_id),
    ).fetchall()
    for row in stale:
        if str(row[0]) not in names:
            conn.execute(
                "DELETE FROM plugin_tools WHERE tenant_id = ? AND plugin_id = ?"
                " AND tool_name = ?", (tenant_id, plugin_id, str(row[0])),
            )
    known = conn.execute(
        "SELECT tool_key FROM tools WHERE source = 'plugin'"
        " AND json_extract(spec_json, '$.pluginId') = ?", (plugin_id,),
    ).fetchall()
    for row in known:
        if str(row[0]) not in keys:
            conn.execute(
                "UPDATE tools SET enabled_global = 0, updated_at = ?"
                " WHERE tool_key = ?", (now, str(row[0])),
            )


def _register_tools(
    conn: sqlite3.Connection, tenant_id: str, plugin_id: str, version: str,
    manifest: dict[str, Any], *, enabled: bool,
) -> None:
    now = _now()
    for tool in manifest.get("tools") or []:
        if not isinstance(tool, dict):
            continue
        key = str(tool["key"])
        try:
            cache_ttl = max(0.0, float(tool.get("cacheTtlSeconds") or 0))
        except (TypeError, ValueError):
            cache_ttl = 0.0
        try:
            rate_limit = max(0, int(tool.get("rateLimitPerMinute") or 0))
        except (TypeError, ValueError):
            rate_limit = 0
        try:
            cost_micros = max(0, int(tool.get("costMicros") or 0))
        except (TypeError, ValueError):
            cost_micros = 0
        spec = {
            "name": tool.get("name") or key,
            "description": tool.get("description") or "",
            "inputSchema": tool.get("inputSchema") or {},
            "outputSchema": tool.get("outputSchema"),
            "renderer": tool.get("renderer") or "default",
            "risk": tool.get("risk") or "medium",
            "sideEffects": bool(tool.get("sideEffects")),
            "idempotent": not bool(tool.get("sideEffects")),
            "scopes": list(tool.get("scopes") or []),
            "cacheTtlSeconds": cache_ttl,
            "rateLimitPerMinute": rate_limit,
            "costMicros": cost_micros,
            "pluginId": plugin_id,
        }
        conn.execute(
            "INSERT INTO tools (tool_key, source, version, spec_json,"
            " enabled_global, created_at, updated_at) VALUES (?, 'plugin', ?,"
            " ?, ?, ?, ?) ON CONFLICT(tool_key) DO UPDATE SET"
            " version = excluded.version, spec_json = excluded.spec_json,"
            " enabled_global = excluded.enabled_global,"
            " updated_at = excluded.updated_at",
            (key, version, json.dumps(spec, ensure_ascii=False),
             int(enabled), now, now),
        )


def set_enabled(
    conn: sqlite3.Connection, *,
    tenant_id: str, plugin_id: str, enabled: bool,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT p.*, ps.signer AS signer, ps.public_key AS public_key"
        " FROM plugins p LEFT JOIN plugin_signatures ps"
        "  ON ps.plugin_id = p.plugin_id AND ps.version = p.version"
        " WHERE p.tenant_id = ? AND p.plugin_id = ?",
        (tenant_id, plugin_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"pluginId": plugin_id})
    manifest = json.loads(row["manifest_json"] or "{}")
    signer = str(row["signer"] or "")
    isolation = runtime.resolve_isolation(
        plugin_id, manifest, signer=signer, raise_on_block=False,
    )
    if enabled:
        revoked = revocations.find_revocation(
            conn, tenant_id, plugin_id, str(row["version"]),
        )
        if revoked is not None:
            raise AppError(
                "PLUGIN_REVOKED",
                details={
                    "pluginId": plugin_id, "version": str(row["version"]),
                    "reason": str(revoked["reason"] or ""),
                },
            )
        runtime.verify_row_signature(row, manifest)
        dependencies.check_dependencies(
            conn, tenant_id=tenant_id, plugin_id=plugin_id, manifest=manifest,
        )
        isolation = runtime.resolve_isolation(
            plugin_id, manifest, signer=signer, raise_on_block=True,
        )
    runtime_kind = (
        str(row["runtime_kind"] or "none") if "runtime_kind" in row.keys()
        else "none"
    )
    if runtime_kind == "mcp":
        status = "ready" if enabled else "disabled"
        keys = [
            str(item[0]) for item in conn.execute(
                "SELECT tool_key FROM plugin_tools WHERE tenant_id = ?"
                " AND plugin_id = ?", (tenant_id, plugin_id),
            ).fetchall()
        ]
    else:
        status = "enabled" if enabled else "disabled"
        keys = [
            str(tool["key"]) for tool in manifest.get("tools") or []
            if isinstance(tool, dict) and tool.get("key")
        ]
    now = _now()
    conn.execute(
        "UPDATE plugins SET status = ? WHERE tenant_id = ? AND plugin_id = ?",
        (status, tenant_id, plugin_id),
    )
    conn.execute(
        "UPDATE plugin_tools SET enabled = ?, updated_at = ?"
        " WHERE tenant_id = ? AND plugin_id = ?",
        (int(enabled), now, tenant_id, plugin_id),
    )
    for key in keys:
        conn.execute(
            "UPDATE tools SET enabled_global = ?, updated_at = ?"
            " WHERE tool_key = ?", (int(enabled), now, key),
        )
    audit.record(
        conn,
        action="plugin.updated",
        result="ok",
        tenant_id=tenant_id,
        resource_type="plugin",
        resource_id=plugin_id,
        detail={
            "pluginId": plugin_id,
            "enabled": bool(enabled),
            "sandboxMode": isolation["sandboxMode"],
            "isolationLevel": isolation["isolationLevel"],
            "signer": signer,
        },
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM plugins WHERE plugin_id = ?", (plugin_id,)
    ).fetchone()
    assert row is not None
    return _view(conn, row)


def revoke_plugin(
    conn: sqlite3.Connection, *,
    tenant_id: str, plugin_id: str, version: str = "",
    reason: str = "", by: str = "",
) -> dict[str, Any]:
    result = revocations.revoke_plugin(
        conn, tenant_id=tenant_id, plugin_id=plugin_id,
        version=version, reason=reason, by=by,
    )
    row = conn.execute(
        "SELECT * FROM plugins WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, plugin_id),
    ).fetchone()
    manifest = json.loads(row["manifest_json"] or "{}") if row is not None else {}
    signer_row = conn.execute(
        "SELECT signer FROM plugin_signatures WHERE plugin_id = ?"
        " ORDER BY signed_at DESC LIMIT 1", (plugin_id,),
    ).fetchone()
    signer = str(signer_row[0] or "") if signer_row is not None else ""
    isolation = runtime.resolve_isolation(
        plugin_id, manifest, signer=signer, raise_on_block=False,
    )
    audit.record(
        conn,
        action="plugin.revoked",
        result="ok",
        tenant_id=tenant_id,
        actor_id=by or None,
        resource_type="plugin",
        resource_id=plugin_id,
        detail={
            **result,
            "sandboxMode": isolation["sandboxMode"],
            "isolationLevel": isolation["isolationLevel"],
            "signer": signer,
        },
    )
    conn.commit()
    if row is not None:
        refreshed = conn.execute(
            "SELECT * FROM plugins WHERE tenant_id = ? AND plugin_id = ?",
            (tenant_id, plugin_id),
        ).fetchone()
        if refreshed is not None:
            return _view(conn, refreshed)
    return {
        "pluginId": plugin_id,
        "revoked": True,
        **{k: result[k] for k in (
            "version", "reason", "revokedBy", "revokedAt", "applied",
        )},
        "sandboxMode": isolation["sandboxMode"],
        "isolationLevel": isolation["isolationLevel"],
    }


def unrevoke_plugin(
    conn: sqlite3.Connection, *,
    tenant_id: str, plugin_id: str, version: str = "", by: str = "",
) -> dict[str, Any]:
    result = revocations.unrevoke_plugin(
        conn, tenant_id=tenant_id, plugin_id=plugin_id,
        version=version, by=by,
    )
    audit.record(
        conn,
        action="plugin.unrevoked",
        result="ok",
        tenant_id=tenant_id,
        actor_id=by or None,
        resource_type="plugin",
        resource_id=plugin_id,
        detail=result,
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM plugins WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, plugin_id),
    ).fetchone()
    if row is not None:
        return _view(conn, row)
    return {
        "pluginId": plugin_id,
        "revoked": False,
        **result,
    }

def uninstall_plugin(
    conn: sqlite3.Connection, *, tenant_id: str, plugin_id: str,
    plugins_dir: Path | None = None,
) -> None:
    barrier.assert_writes_allowed(conn, tenant_id=tenant_id)
    row = conn.execute(
        "SELECT * FROM plugins WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, plugin_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"pluginId": plugin_id})
    manifest = json.loads(row["manifest_json"] or "{}")
    keys = [
        str(item[0]) for item in conn.execute(
            "SELECT tool_key FROM plugin_tools WHERE tenant_id = ?"
            " AND plugin_id = ?", (tenant_id, plugin_id),
        ).fetchall()
    ]
    keys.extend(
        str(tool["key"]) for tool in manifest.get("tools") or []
        if isinstance(tool, dict) and tool.get("key")
    )
    for key in set(keys):
        conn.execute(
            "UPDATE tools SET enabled_global = 0, updated_at = ?"
            " WHERE tool_key = ?", (_now(), key),
        )
    conn.execute(
        "DELETE FROM plugin_tools WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, plugin_id),
    )
    conn.execute(
        "DELETE FROM plugins WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, plugin_id),
    )
    conn.execute(
        "DELETE FROM plugin_signatures WHERE plugin_id = ?", (plugin_id,)
    )
    conn.commit()
    package = _package_dir(plugins_dir, plugin_id)
    if package is not None and package.is_dir():
        for path in sorted(package.rglob("*")):
            if path.is_file():
                rel = path.relative_to(package).as_posix()
                outbox.record_change(
                    conn,
                    tenant_id=tenant_id,
                    category="plugins",
                    key=f"{plugin_id}/{rel}",
                    action="delete",
                    source="plugin.uninstall",
                )
        shutil.rmtree(package, ignore_errors=True)


def list_market_plugins(
    conn: sqlite3.Connection, *, tenant_id: str,
) -> dict[str, Any]:
    installed = {
        str(row["plugin_id"]): row
        for row in conn.execute(
            "SELECT plugin_id, version, status FROM plugins WHERE tenant_id = ?",
            (tenant_id,),
        ).fetchall()
    }
    items: list[dict[str, Any]] = []
    for entry in catalog.MARKET_PLUGINS:
        plugin_id = str(entry["id"])
        row = installed.get(plugin_id)
        latest_version = str(entry["version"])
        installed_version = str(row["version"]) if row is not None else None
        update_available = False
        if installed_version is not None:
            try:
                update_available = (
                    dependencies.parse_version(latest_version)
                    > dependencies.parse_version(installed_version)
                )
            except ValueError:
                update_available = latest_version != installed_version
        items.append({
            "id": plugin_id,
            "pluginId": plugin_id,
            "name": entry["name"],
            "description": entry.get("description") or "",
            "category": entry.get("category") or "工具",
            "icon": entry.get("icon") or "🧩",
            "color": entry.get("color") or "#6366f1",
            "version": latest_version,
            "latestVersion": latest_version,
            "permissions": list(entry.get("permissions") or []),
            "requiresNetwork": "network" in (entry.get("permissions") or []),
            "tools": [tool["name"] for tool in entry.get("tools") or []],
            "toolCount": len(entry.get("tools") or []),
            "installed": row is not None,
            "installedVersion": installed_version,
            "installedStatus": str(row["status"]) if row is not None else None,
            "updateAvailable": update_available,
        })
    return {"items": items, "categories": list(catalog.MARKET_CATEGORIES)}


def install_market_plugin(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    plugin_id: str,
    secret_key: str,
    plugins_dir: Path | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    barrier.assert_writes_allowed(conn, tenant_id=tenant_id)
    entry = catalog.find_market_plugin(plugin_id)
    if entry is None:
        raise AppError("NOT_FOUND", details={"pluginId": plugin_id})
    existing = conn.execute(
        "SELECT 1 FROM plugins WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, plugin_id),
    ).fetchone()
    if existing is not None and not overwrite:
        raise AppError(
            "PLUGIN_ALREADY_EXISTS", details={"pluginId": plugin_id},
        )
    package = _package_dir(plugins_dir, plugin_id)
    created = package is not None and not package.exists()
    if package is not None:
        package.mkdir(parents=True, exist_ok=True)
    manifest = market_manifest(entry, package_path=package)
    try:
        result = install_plugin(
            conn, tenant_id=tenant_id, manifest=manifest,
            signature=sign_manifest(manifest, secret_key),
            secret_key=secret_key, overwrite=overwrite,
            plugins_dir=plugins_dir,
        )
    except Exception:
        if package is not None and created:
            shutil.rmtree(package, ignore_errors=True)
        raise
    if package is not None:
        (package / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return result



def _disable_plugin_tools(
    conn: sqlite3.Connection, tenant_id: str, plugin_id: str,
) -> None:
    now = _now()
    conn.execute(
        "UPDATE plugin_tools SET enabled = 0, updated_at = ?"
        " WHERE tenant_id = ? AND plugin_id = ?",
        (now, tenant_id, plugin_id),
    )
    conn.execute(
        "UPDATE tools SET enabled_global = 0, updated_at = ?"
        " WHERE source = 'plugin'"
        " AND json_extract(spec_json, '$.pluginId') = ?",
        (now, plugin_id),
    )


def reload_plugins(
    conn: sqlite3.Connection, *, tenant_id: str, secret_key: str = "",
    trusted_keys: str | Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM plugins WHERE tenant_id = ? ORDER BY installed_at DESC",
        (tenant_id,),
    ).fetchall()
    now = _now()
    keys = trust.trusted_public_keys(secret_key, trusted_keys)
    for row in rows:
        plugin_id = str(row["plugin_id"])
        try:
            manifest = json.loads(str(row["manifest_json"] or "{}"))
        except ValueError:
            manifest = {}
        if not isinstance(manifest.get("runtime"), dict):
            continue
        was_disabled = str(row["status"]) == "disabled"
        version = str(row["version"])
        stored = trust.split_stored_signature(row["signature"])
        signer_row = conn.execute(
            "SELECT signer, public_key FROM plugin_signatures"
            " WHERE plugin_id = ? AND version = ?"
            " ORDER BY signed_at DESC LIMIT 1",
            (plugin_id, version),
        ).fetchone()
        signer = str(signer_row[0] or "") if signer_row is not None else ""
        public_key = str(signer_row[1] or "") if signer_row is not None else ""
        revoked = revocations.find_revocation(
            conn, tenant_id, plugin_id, version,
        )
        if revoked is not None:
            reason = str(revoked["reason"] or "policy")
            conn.execute(
                "UPDATE plugins SET status = 'disabled', last_error = ?"
                " WHERE tenant_id = ? AND plugin_id = ?",
                (f"revoked:{reason}", tenant_id, plugin_id),
            )
            _disable_plugin_tools(conn, tenant_id, plugin_id)
            continue
        signature_error = ""
        if stored is None or not signer:
            signature_error = "signature_invalid:missing_or_legacy"
        else:
            try:
                trust.verify_manifest_signature(
                    manifest, stored[1], signer, keys,
                )
                public_key = keys.get(signer, public_key)
            except AppError as exc:
                signature_error = (
                    "signature_invalid:"
                    + str(exc.details.get("reason") or exc.code)
                )
        if signature_error:
            conn.execute(
                "UPDATE plugins SET status = 'failed', last_error = ?"
                " WHERE tenant_id = ? AND plugin_id = ?",
                (signature_error, tenant_id, plugin_id),
            )
            _disable_plugin_tools(conn, tenant_id, plugin_id)
            continue
        try:
            package_path = str(manifest.get("packagePath") or "").strip()
            if package_path and Path(package_path).is_dir():
                integrity.verify_package_directory(
                    manifest, Path(package_path),
                    required=integrity.requires_digest(manifest),
                )
            dependencies.check_dependencies(
                conn, tenant_id=tenant_id, plugin_id=plugin_id,
                manifest=manifest,
            )
            runtime.resolve_isolation(
                plugin_id, manifest, signer=signer, raise_on_block=True,
            )
        except AppError as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            error = str(details.get("reason") or exc.code)
            conn.execute(
                "UPDATE plugins SET status = ?, last_error = ?"
                " WHERE tenant_id = ? AND plugin_id = ?",
                ("disabled" if was_disabled else "failed", error,
                 tenant_id, plugin_id),
            )
            if not was_disabled:
                _disable_plugin_tools(conn, tenant_id, plugin_id)
            continue
        parsed_perms = permissions.parse_permissions(manifest)
        extra_env: dict[str, str] = {}
        if secret_key and (parsed_perms.env_all or parsed_perms.env_names):
            from polyopus.domains.app_settings import service as app_settings

            extra_env = app_settings.runtime_env(conn, tenant_id, secret_key)
        try:
            discovered = runtime.discover_tools(
                plugin_id, manifest, extra_env=extra_env, signer=signer,
            )
        except AppError as exc:
            status = "disabled" if was_disabled else "failed"
            conn.execute(
                "UPDATE plugins SET status = ?, last_error = ?"
                " WHERE tenant_id = ? AND plugin_id = ?",
                (status, str(exc.details.get("message") or exc.code),
                 tenant_id, plugin_id),
            )
            if not was_disabled:
                _disable_plugin_tools(conn, tenant_id, plugin_id)
            continue
        _register_runtime_tools(
            conn, tenant_id, plugin_id, version, discovered,
            enabled=not was_disabled,
        )
        conn.execute(
            "UPDATE plugin_signatures SET public_key = ?"
            " WHERE plugin_id = ? AND version = ?",
            (public_key, plugin_id, version),
        )
        conn.execute(
            "UPDATE plugins SET runtime_kind = 'mcp', discovered_at = ?,"
            " last_error = NULL, status = ?"
            " WHERE tenant_id = ? AND plugin_id = ?",
            (now, "disabled" if was_disabled else "ready", tenant_id, plugin_id),
        )
    conn.commit()
    return list_plugins(conn, tenant_id=tenant_id)

def install_examples(
    conn: sqlite3.Connection, *, tenant_id: str, secret_key: str,
    plugins_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Deprecated starter install: install the first real marketplace plugins."""
    installed = []
    for entry in catalog.MARKET_PLUGINS[:3]:
        try:
            installed.append(install_market_plugin(
                conn, tenant_id=tenant_id, plugin_id=str(entry["id"]),
                secret_key=secret_key, plugins_dir=plugins_dir,
            ))
        except AppError as exc:
            if exc.code != "PLUGIN_ALREADY_EXISTS":
                raise
    return installed


def runtime_example_manifest() -> dict[str, Any]:
    """A signed example that proves the D3 MCP path end-to-end."""
    return {
        "id": "example.runtime.echo",
        "name": "Echo Runtime",
        "version": "1.0.0",
        "apiVersion": "2.0",
        "description": "用于验证自定义 MCP 插件运行时的最小示例。",
        "category": "工具",
        "icon": "🔧",
        "color": "#64748b",
        "source": "manual",
        "permissions": ["tools:call"],
        "runtime": {
            "transport": "stdio",
            "command": sys.executable,
            "args": ["-m", "polyopus.domains.plugins.example_mcp"],
            "timeoutSeconds": 15,
        },
        "tools": ["echo"],
    }


def install_runtime_example(
    conn: sqlite3.Connection, *, tenant_id: str, secret_key: str,
) -> dict[str, Any]:
    manifest = runtime_example_manifest()
    try:
        return install_plugin(
            conn, tenant_id=tenant_id, manifest=manifest,
            signature=sign_manifest(manifest, secret_key),
            secret_key=secret_key,
        )
    except AppError as exc:
        if exc.code != "PLUGIN_ALREADY_EXISTS":
            raise
        row = conn.execute(
            "SELECT * FROM plugins WHERE tenant_id = ? AND plugin_id = ?",
            (tenant_id, manifest["id"]),
        ).fetchone()
        assert row is not None
        return _view(conn, row)

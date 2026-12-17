"""Plugin registry v1 (V1-15): signed manifests and hot tool toggles.

Only manifests signed by a local trusted signer are installed. `api_version`
major must match 1. Enabling/disabling flips the plugin's tools in the global
registry, which the engine reads on the next turn (no restart).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from polyopus.domains.plugins import catalog, runtime
from polyopus.platform.errors import AppError

TENANT = "default"
API_MAJOR = "1"
RUNTIME_API_MAJOR = runtime.RUNTIME_API_MAJOR
TRUSTED_SIGNERS = ("local",)
MAX_ZIP_BYTES = 8_000_000
MAX_ZIP_FILES = 500
MAX_ZIP_UNPACKED_BYTES = 30_000_000
SUPPORTED_PERMISSIONS = ("network", "tools:call")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PLUGIN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _check_plugin_id(plugin_id: str) -> str:
    clean = (plugin_id or "").strip()
    if not _PLUGIN_ID.match(clean):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "pluginId", "reason": "invalid"},
        )
    return clean


def _package_dir(plugins_dir: Path | None, plugin_id: str) -> Path | None:
    if plugins_dir is None:
        return None
    return Path(plugins_dir).expanduser().resolve() / _check_plugin_id(plugin_id)


def market_manifest(
    entry: dict[str, Any], *, package_path: Path | None = None,
) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "id": entry["id"],
        "name": entry["name"],
        "version": entry["version"],
        "apiVersion": "2.0",
        "description": entry.get("description") or "",
        "category": entry.get("category") or "工具",
        "icon": entry.get("icon") or "🧩",
        "color": entry.get("color") or "#6366f1",
        "permissions": list(entry.get("permissions") or ["tools:call"]),
        "source": "market",
        "runtime": {
            "transport": "stdio",
            "command": sys.executable,
            "args": [
                "-m", "polyopus.domains.plugins.marketplace_mcp",
                "--plugin", str(entry["id"]),
            ],
            "timeoutSeconds": 25,
        },
        "tools": [tool["name"] for tool in entry.get("tools") or []],
    }
    if package_path is not None:
        manifest["packagePath"] = str(package_path)
        manifest["runtime"]["cwd"] = str(package_path)
    return manifest


def _now() -> int:
    return int(time.time())


def _canonical(manifest: dict[str, Any]) -> str:
    return json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def sign_manifest(
    manifest: dict[str, Any], secret_key: str, signer: str = "local",
) -> str:
    return hmac.new(
        secret_key.encode(), f"{signer}:{_canonical(manifest)}".encode(),
        hashlib.sha256,
    ).hexdigest()


def _validate(manifest: dict[str, Any]) -> None:
    if not isinstance(manifest, dict):
        raise AppError("PLUGIN_INVALID_ARCHIVE", details={"reason": "manifest"})
    for key in ("id", "name", "version", "apiVersion"):
        if not str(manifest.get(key) or "").strip():
            raise AppError("PLUGIN_INVALID_ARCHIVE", details={"field": key})
    if not _PLUGIN_ID.match(str(manifest.get("id") or "")):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "id", "reason": "invalid_plugin_id"},
        )
    major = str(manifest["apiVersion"]).split(".")[0]
    if major not in (API_MAJOR, RUNTIME_API_MAJOR):
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "api_version_incompatible",
                     "expected": f"{API_MAJOR}|{RUNTIME_API_MAJOR}",
                     "actual": manifest["apiVersion"]},
        )
    if major == RUNTIME_API_MAJOR and not isinstance(
        manifest.get("runtime"), dict
    ):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "runtime", "reason": "required_for_v2"},
        )
    permissions = manifest.get("permissions")
    if permissions is None:
        permissions = []
    if not isinstance(permissions, list) or any(
        not isinstance(item, str) for item in permissions
    ):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "permissions", "reason": "must_be_list_of_strings"},
        )
    unsupported = [item for item in permissions if item not in SUPPORTED_PERMISSIONS]
    if unsupported:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={
                "field": "permissions",
                "reason": "unsupported_permission",
                "permission": unsupported[0],
                "supported": list(SUPPORTED_PERMISSIONS),
            },
        )
    runtime_cfg = manifest.get("runtime")
    if isinstance(runtime_cfg, dict):
        transport = str(runtime_cfg.get("transport") or "stdio")
        if transport not in ("stdio", "http"):
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"field": "runtime.transport", "reason": "unsupported"},
            )
        if transport == "http" and "network" not in permissions:
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={
                    "field": "permissions",
                    "reason": "network_permission_required",
                    "transport": "http",
                },
            )
        if "tools:call" not in permissions:
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={
                    "field": "permissions",
                    "reason": "tool_call_permission_required",
                },
            )
        env_vars = runtime_cfg.get("envVars")
        if env_vars is not None:
            if not isinstance(env_vars, list) or any(
                not isinstance(item, str) or not _ENV_NAME.match(item)
                for item in env_vars
            ):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "runtime.envVars",
                        "reason": "invalid_env_name",
                    },
                )
        env = runtime_cfg.get("env")
        if env is not None and (
            not isinstance(env, dict)
            or any(not isinstance(k, str) or not isinstance(v, str)
                   for k, v in env.items())
        ):
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"field": "runtime.env", "reason": "must_be_string_map"},
            )
    tools = manifest.get("tools") or []
    if not isinstance(tools, list):
        raise AppError("PLUGIN_INVALID_ARCHIVE", details={"field": "tools"})
    for tool in tools:
        if not isinstance(tool, dict):
            continue  # v2 may declare names only; discovery fills details
        key = str(tool.get("key") or "")
        if key and not key.startswith("plugin."):
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"tool": key or "?", "reason": "plugin. prefix required"},
            )


def _view(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    manifest = json.loads(row["manifest_json"] or "{}")
    keys = row.keys()
    runtime_kind = (
        str(row["runtime_kind"] or "none") if "runtime_kind" in keys else "none"
    )
    tool_rows = conn.execute(
        "SELECT tool_key, tool_name, description FROM plugin_tools"
        " WHERE tenant_id = ? AND plugin_id = ? ORDER BY tool_name",
        (row["tenant_id"], row["plugin_id"]),
    ).fetchall()
    discovered = [str(item[0]) for item in tool_rows]
    tools = discovered or [
        str(tool.get("key")) for tool in manifest.get("tools") or []
        if isinstance(tool, dict) and tool.get("key")
    ]
    if tool_rows:
        tool_details = [
            {
                "toolKey": str(item["tool_key"]),
                "name": str(item["tool_name"]),
                "description": str(item["description"] or ""),
            }
            for item in tool_rows
        ]
    else:
        tool_details = [
            {
                "toolKey": str(tool.get("key")),
                "name": str(tool.get("name") or tool.get("key")),
                "description": str(tool.get("description") or ""),
            }
            for tool in manifest.get("tools") or []
            if isinstance(tool, dict) and tool.get("key")
        ]
    permissions = list(manifest.get("permissions") or [])
    runtime_cfg = manifest.get("runtime")
    runtime_transport = (
        str(runtime_cfg.get("transport") or "stdio")
        if isinstance(runtime_cfg, dict) else ""
    )
    runtime_env_vars = (
        [str(item) for item in runtime_cfg.get("envVars") or []]
        if isinstance(runtime_cfg, dict)
        and isinstance(runtime_cfg.get("envVars"), list) else []
    )
    return {
        "id": row["plugin_id"],
        "pluginId": row["plugin_id"],
        "name": manifest.get("name") or row["plugin_id"],
        "description": manifest.get("description") or "",
        "category": manifest.get("category") or "工具",
        "icon": manifest.get("icon") or "🧩",
        "color": manifest.get("color") or "#6366f1",
        "source": manifest.get("source") or "manual",
        "packagePath": manifest.get("packagePath") or "",
        "ui": manifest.get("ui") or "",
        "version": row["version"],
        "apiVersion": manifest.get("apiVersion"),
        "status": row["status"],
        "permissions": permissions,
        "requiresNetwork": "network" in permissions,
        "tools": tools,
        "toolDetails": tool_details,
        "toolCount": len(tools),
        "runtimeKind": runtime_kind,
        "runtimeTransport": runtime_transport,
        "runtimeEnvVars": runtime_env_vars,
        "runtimeReady": (
            runtime_kind == "mcp"
            and isinstance(manifest.get("runtime"), dict)
        ),
        "discoveredAt": (
            row["discovered_at"] if "discovered_at" in keys else None
        ),
        "lastError": row["last_error"] if "last_error" in keys else None,
        "signed": bool(row["signature"]),
        "installedAt": row["installed_at"],
    }


def list_plugins(
    conn: sqlite3.Connection, *, tenant_id: str = TENANT,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM plugins WHERE tenant_id = ?"
        " ORDER BY installed_at DESC LIMIT 500",
        (tenant_id,),
    ).fetchall()
    return [_view(conn, row) for row in rows]


def install_plugin(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    manifest: dict[str, Any],
    signature: str | None,
    secret_key: str,
    signer: str = "local",
    overwrite: bool = False,
) -> dict[str, Any]:
    _validate(manifest)
    expected = sign_manifest(manifest, secret_key, signer)
    if signer not in TRUSTED_SIGNERS or not signature or not hmac.compare_digest(
        expected, signature
    ):
        raise AppError(
            "PLUGIN_SIGNATURE_INVALID",
            details={"signer": signer, "trusted": list(TRUSTED_SIGNERS)},
        )
    plugin_id = _check_plugin_id(str(manifest["id"]))
    version = str(manifest["version"])
    major = str(manifest["apiVersion"]).split(".")[0]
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
    extra_env: dict[str, str] = {}
    if major == RUNTIME_API_MAJOR:
        from polyopus.domains.app_settings import service as app_settings

        extra_env = app_settings.runtime_env(conn, tenant_id, secret_key)
    discovered = (
        runtime.discover_tools(plugin_id, manifest, extra_env=extra_env)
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
         json.dumps(manifest, ensure_ascii=False), status, signature,
         runtime_kind, now if discovered is not None else None, now),
    )
    digest = hashlib.sha256(_canonical(manifest).encode()).hexdigest()
    conn.execute(
        "INSERT INTO plugin_signatures (plugin_id, version, sha256, signer,"
        " signed_at) VALUES (?, ?, ?, ?, ?)"
        " ON CONFLICT(plugin_id, version) DO UPDATE SET sha256 = excluded.sha256,"
        " signer = excluded.signer, signed_at = excluded.signed_at",
        (plugin_id, version, digest, signer, now),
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
        "SELECT * FROM plugins WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, plugin_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"pluginId": plugin_id})
    manifest = json.loads(row["manifest_json"] or "{}")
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
    conn.commit()
    row = conn.execute(
        "SELECT * FROM plugins WHERE plugin_id = ?", (plugin_id,)
    ).fetchone()
    assert row is not None
    return _view(conn, row)


def uninstall_plugin(
    conn: sqlite3.Connection, *, tenant_id: str, plugin_id: str,
    plugins_dir: Path | None = None,
) -> None:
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
        items.append({
            "id": plugin_id,
            "pluginId": plugin_id,
            "name": entry["name"],
            "description": entry.get("description") or "",
            "category": entry.get("category") or "工具",
            "icon": entry.get("icon") or "🧩",
            "color": entry.get("color") or "#6366f1",
            "version": entry["version"],
            "permissions": list(entry.get("permissions") or []),
            "requiresNetwork": "network" in (entry.get("permissions") or []),
            "tools": [tool["name"] for tool in entry.get("tools") or []],
            "toolCount": len(entry.get("tools") or []),
            "installed": row is not None,
            "installedVersion": str(row["version"]) if row is not None else None,
            "installedStatus": str(row["status"]) if row is not None else None,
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


def _safe_zip_rel(name: str) -> str:
    clean = name.replace("\\", "/")
    if clean.startswith("/") or re.match(r"^[A-Za-z]:", clean):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"reason": "unsafe_path", "path": clean[:120]},
        )
    parts = clean.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"reason": "unsafe_path", "path": clean[:120]},
        )
    return "/".join(parts)


def _zip_manifest(archive: zipfile.ZipFile) -> tuple[dict[str, Any], str]:
    candidates: list[str] = []
    for info in archive.infolist():
        if info.is_dir():
            continue
        name = info.filename.replace("\\", "/")
        if "__MACOSX/" in name or name.startswith("."):
            continue
        parts = name.split("/")
        if parts[-1] == "manifest.json" and len(parts) <= 2:
            candidates.append(name)
    if not candidates:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "manifest", "reason": "manifest_missing"},
        )
    chosen = sorted(candidates, key=len)[0]
    try:
        raw = json.loads(archive.read(chosen).decode("utf-8-sig"))
    except (KeyError, ValueError, UnicodeDecodeError) as exc:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "manifest", "reason": "invalid_json"},
        ) from exc
    if not isinstance(raw, dict):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "manifest", "reason": "not_object"},
        )
    prefix = chosen[: -len("manifest.json")]
    return raw, prefix


def install_zip_plugin(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    content_base64: str,
    secret_key: str,
    plugins_dir: Path,
    overwrite: bool = False,
) -> dict[str, Any]:
    try:
        payload = base64.b64decode(content_base64, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE", details={"reason": "base64"},
        ) from exc
    if not payload or len(payload) > MAX_ZIP_BYTES:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"reason": "size", "limit": MAX_ZIP_BYTES},
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE", details={"reason": "zip"},
        ) from exc
    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if len(infos) > MAX_ZIP_FILES:
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"reason": "too_many_files", "limit": MAX_ZIP_FILES},
            )
        total = sum(max(0, int(info.file_size)) for info in infos)
        if total > MAX_ZIP_UNPACKED_BYTES:
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"reason": "unpacked_too_large", "limit": MAX_ZIP_UNPACKED_BYTES},
            )
        manifest, prefix = _zip_manifest(archive)
        _validate(manifest)
        plugin_id = _check_plugin_id(str(manifest["id"]))
        major = str(manifest["apiVersion"]).split(".")[0]
        if major != RUNTIME_API_MAJOR or not isinstance(manifest.get("runtime"), dict):
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={
                    "field": "runtime",
                    "reason": "runtime_required",
                    "expected": f"{RUNTIME_API_MAJOR}.0",
                },
            )
        root = Path(plugins_dir).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        final = root / plugin_id
        if final.exists() and not overwrite:
            raise AppError(
                "PLUGIN_ALREADY_EXISTS", details={"pluginId": plugin_id},
            )
        temp_dir = Path(tempfile.mkdtemp(dir=root, prefix=f".tmp-{plugin_id}-"))
        try:
            for info in infos:
                raw_name = info.filename.replace("\\", "/")
                if "__MACOSX/" in raw_name or raw_name.startswith("."):
                    continue
                if prefix and not raw_name.startswith(prefix):
                    continue
                rel_raw = raw_name[len(prefix):] if prefix else raw_name
                if not rel_raw:
                    continue
                rel = _safe_zip_rel(rel_raw)
                target = (temp_dir / rel).resolve()
                if not target.is_relative_to(temp_dir.resolve()):
                    raise AppError(
                        "PLUGIN_INVALID_ARCHIVE",
                        details={"reason": "unsafe_path", "path": rel[:120]},
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(info))
            runtime_cfg = dict(manifest["runtime"])
            if runtime_cfg.get("transport", "stdio") == "stdio":
                cwd_raw = str(runtime_cfg.get("cwd") or "").strip()
                if not cwd_raw:
                    runtime_cfg["cwd"] = str(final)
                elif Path(cwd_raw).is_absolute():
                    # Uploaded packages cannot point cwd at the server
                    # workspace/data or any path outside their own package.
                    raise AppError(
                        "PLUGIN_INVALID_ARCHIVE",
                        details={"reason": "unsafe_runtime_cwd"},
                    )
                else:
                    resolved_cwd = (final / cwd_raw).resolve()
                    if not resolved_cwd.is_relative_to(final):
                        raise AppError(
                            "PLUGIN_INVALID_ARCHIVE",
                            details={"reason": "unsafe_runtime_cwd"},
                        )
                    runtime_cfg["cwd"] = str(resolved_cwd)
                command = str(runtime_cfg.get("command") or "").strip()
                if (
                    command
                    and not Path(command).is_absolute()
                    and ("/" in command or "\\" in command)
                    and (temp_dir / command).is_file()
                ):
                    runtime_cfg["command"] = str(final / command)
            manifest = dict(manifest)
            manifest["runtime"] = runtime_cfg
            manifest["source"] = "zip"
            manifest["packagePath"] = str(final)
            manifest.setdefault("category", "工具")
            manifest.setdefault("icon", "🧩")
            manifest.setdefault("color", "#6366f1")
            manifest.setdefault("description", "")
            (temp_dir / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            backup: Path | None = None
            if final.exists():
                backup = root / f".backup-{plugin_id}-{_now()}"
                final.replace(backup)
            try:
                temp_dir.replace(final)
                try:
                    return install_plugin(
                        conn, tenant_id=tenant_id, manifest=manifest,
                        signature=sign_manifest(manifest, secret_key),
                        secret_key=secret_key, overwrite=overwrite,
                    )
                except Exception:
                    shutil.rmtree(final, ignore_errors=True)
                    if backup is not None and backup.exists():
                        backup.replace(final)
                    raise
                else:
                    if backup is not None:
                        shutil.rmtree(backup, ignore_errors=True)
            except Exception:
                if backup is not None and backup.exists() and not final.exists():
                    backup.replace(final)
                raise
        finally:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)


def reload_plugins(
    conn: sqlite3.Connection, *, tenant_id: str, secret_key: str = "",
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM plugins WHERE tenant_id = ? ORDER BY installed_at DESC",
        (tenant_id,),
    ).fetchall()
    now = _now()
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
        extra_env: dict[str, str] = {}
        if secret_key:
            from polyopus.domains.app_settings import service as app_settings

            extra_env = app_settings.runtime_env(conn, tenant_id, secret_key)
        try:
            discovered = runtime.discover_tools(
                plugin_id, manifest, extra_env=extra_env,
            )
        except AppError as exc:
            status = "disabled" if was_disabled else "failed"
            conn.execute(
                "UPDATE plugins SET status = ?, last_error = ?"
                " WHERE tenant_id = ? AND plugin_id = ?",
                (status, str(exc.details.get("message") or exc.code),
                 tenant_id, plugin_id),
            )
            continue
        _register_runtime_tools(
            conn, tenant_id, plugin_id, version, discovered,
            enabled=not was_disabled,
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

"""Plugin registry v1 (V1-15): signed manifests and hot tool toggles.

Only manifests signed by a local trusted signer are installed. `api_version`
major must match 1. Enabling/disabling flips the plugin's tools in the global
registry, which the engine reads on the next turn (no restart).
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from polyopus.domains.audit import service as audit
from polyopus.domains.plugins import (
    catalog,
    dependencies,
    permissions,
    revocations,
    runtime,
    trust,
)
from polyopus.platform.errors import AppError

TENANT = "default"
API_MAJOR = "1"
RUNTIME_API_MAJOR = runtime.RUNTIME_API_MAJOR
MAX_ZIP_BYTES = 8_000_000
MAX_ZIP_FILES = 500
MAX_ZIP_UNPACKED_BYTES = 30_000_000
SUPPORTED_PERMISSIONS = permissions.SUPPORTED_PERMISSIONS
MAX_ENV_ENTRIES = 64
MAX_ENV_VARS = 32
MAX_ARGS = 64
DANGEROUS_ENV_NAMES = frozenset({
    "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES",
    "DYLD_LIBRARY_PATH", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONHOME",
    "NODE_OPTIONS", "RUBYOPT", "PERL5OPT",
})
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
    manifest: dict[str, Any], signing_key: str, signer: str = "local",
) -> str:
    """Sign a manifest with Ed25519 (local secret or publisher private key)."""
    return trust.sign_manifest(manifest, signing_key, signer)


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
    if not dependencies.is_valid_version(str(manifest.get("version") or "")):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "version", "reason": "invalid_version"},
        )
    try:
        dependencies.parse_dependencies(manifest)
    except ValueError as exc:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "dependencies", "reason": "invalid_dependencies",
                     "message": str(exc)[:200]},
        ) from exc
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
    parsed_permissions = permissions.parse_permissions(manifest)
    runtime_cfg = manifest.get("runtime")
    if isinstance(runtime_cfg, dict):
        transport = str(runtime_cfg.get("transport") or "stdio")
        if transport not in ("stdio", "http", "wasm"):
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"field": "runtime.transport", "reason": "unsupported"},
            )
        if transport == "http" and not parsed_permissions.network:
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={
                    "field": "permissions",
                    "reason": "network_permission_required",
                    "transport": "http",
                },
            )
        if transport == "wasm":
            module_raw = (
                runtime_cfg.get("wasmModule")
                if runtime_cfg.get("wasmModule") is not None
                else runtime_cfg.get("module")
            )
            if not isinstance(module_raw, str) or not module_raw.strip():
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "runtime.wasmModule",
                        "reason": "wasm_module_required",
                    },
                )
            module_clean = module_raw.strip()
            module_path = Path(module_clean)
            if (
                len(module_clean) > 500
                or "\x00" in module_clean
                or module_path.is_absolute()
                or ".." in module_path.parts
            ):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "runtime.wasmModule",
                        "reason": "unsafe_runtime_module",
                    },
                )
            if parsed_permissions.network:
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "permissions",
                        "reason": "wasm_network_unsupported",
                    },
                )
        if not parsed_permissions.tools_call:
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
            if len(env_vars) > MAX_ENV_VARS:
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "runtime.envVars",
                        "reason": "too_many_env_vars",
                        "limit": MAX_ENV_VARS,
                    },
                )
            if any(item.upper() in DANGEROUS_ENV_NAMES for item in env_vars):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "runtime.envVars",
                        "reason": "dangerous_env_name",
                    },
                )
            missing_env = [
                item for item in env_vars
                if not parsed_permissions.allows_env(item)
            ]
            if missing_env:
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "permissions",
                        "reason": "env_permission_required",
                        "envVar": missing_env[0],
                        "requiredPermission": f"env:{missing_env[0]}",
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
        if isinstance(env, dict):
            if len(env) > MAX_ENV_ENTRIES:
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "runtime.env",
                        "reason": "too_many_env_entries",
                        "limit": MAX_ENV_ENTRIES,
                    },
                )
            if any(
                not _ENV_NAME.match(str(key))
                or str(key).upper() in DANGEROUS_ENV_NAMES
                for key in env
            ):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "runtime.env",
                        "reason": "dangerous_env_name",
                    },
                )
            missing_env = [
                str(key) for key in env
                if not parsed_permissions.allows_env(str(key))
            ]
            if missing_env:
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "permissions",
                        "reason": "env_permission_required",
                        "envVar": missing_env[0],
                        "requiredPermission": f"env:{missing_env[0]}",
                    },
                )
            if any(len(str(value)) > 4096 for value in env.values()):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={"field": "runtime.env", "reason": "value_too_long"},
                )
        args = runtime_cfg.get("args")
        if args is not None:
            if not isinstance(args, list) or any(
                not isinstance(item, str) for item in args
            ):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={"field": "runtime.args", "reason": "must_be_string_list"},
                )
            if len(args) > MAX_ARGS or any(len(item) > 4096 for item in args):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={"field": "runtime.args", "reason": "too_many_or_too_long"},
                )
        for field in ("command", "cwd"):
            value = runtime_cfg.get(field)
            if value is not None and (
                not isinstance(value, str)
                or len(value) > 1000
                or "\x00" in value
            ):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={"field": f"runtime.{field}", "reason": "invalid"},
                )
        if "timeoutSeconds" in runtime_cfg and runtime_cfg.get("timeoutSeconds") is not None:
            try:
                timeout_value = float(runtime_cfg["timeoutSeconds"])
            except (TypeError, ValueError) as exc:
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={"field": "runtime.timeoutSeconds", "reason": "invalid"},
                ) from exc
            if (
                not math.isfinite(timeout_value)
                or timeout_value < runtime.MIN_TIMEOUT_SECONDS
                or timeout_value > runtime.MAX_TIMEOUT_SECONDS
            ):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "runtime.timeoutSeconds",
                        "reason": "out_of_range",
                        "min": runtime.MIN_TIMEOUT_SECONDS,
                        "max": runtime.MAX_TIMEOUT_SECONDS,
                    },
                )
    try:
        missing_fs = permissions.missing_fs_permissions(
            manifest, parsed_permissions,
        )
    except AppError:
        raise
    if missing_fs:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={
                "field": "permissions",
                "reason": "fs_permission_required",
                "permission": missing_fs[0],
            },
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
    raw_permissions = list(manifest.get("permissions") or [])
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
    runtime_timeout = None
    if isinstance(runtime_cfg, dict) and runtime_cfg.get("timeoutSeconds") is not None:
        try:
            runtime_timeout = float(runtime_cfg["timeoutSeconds"])
        except (TypeError, ValueError):
            runtime_timeout = None
    signature_raw = str(row["signature"] or "")
    signer_row = conn.execute(
        "SELECT signer, public_key FROM plugin_signatures"
        " WHERE plugin_id = ? AND version = ?"
        " ORDER BY signed_at DESC LIMIT 1",
        (row["plugin_id"], row["version"]),
    ).fetchone()
    signer = str(signer_row[0] or "") if signer_row is not None else ""
    revocation = revocations.find_revocation(
        conn, str(row["tenant_id"]), str(row["plugin_id"]), str(row["version"]),
    )
    try:
        parsed_perms: permissions.PluginPermissions | None = (
            permissions.parse_permissions(manifest)
        )
    except AppError:
        parsed_perms = None
    try:
        isolation = runtime.resolve_isolation(
            str(row["plugin_id"]), manifest, signer=signer,
            raise_on_block=False,
        )
    except AppError:
        isolation = {
            "requested": runtime.requested_sandbox_mode(),
            "sandboxMode": "unavailable", "isolationLevel": "none",
            "osSandboxed": False, "blocked": True, "blockedReason": "error",
        }
    try:
        declared_deps = dependencies.parse_dependencies(manifest)
    except ValueError:
        declared_deps = {}
    last_error = str(row["last_error"] or "") if "last_error" in keys else ""
    failed_signature = last_error.startswith("signature_")
    signature_verified = bool(
        trust.split_stored_signature(signature_raw)
        and signer
        and not failed_signature
    )
    if signature_verified:
        trust_state = "verified"
    elif signature_raw:
        trust_state = "untrusted"
    else:
        trust_state = "unsigned"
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
        "permissions": raw_permissions,
        "requiresNetwork": bool(parsed_perms and parsed_perms.network)
        if parsed_perms is not None else "network" in raw_permissions,
        "permissionSummary": (
            permissions.permission_summary(parsed_perms)
            if parsed_perms is not None else {}
        ),
        "networkAllowlist": (
            list(parsed_perms.network_hosts)
            if parsed_perms is not None else []
        ),
        "dependencies": declared_deps,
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
        "signed": bool(signature_raw),
        "signatureAlgorithm": (
            trust.SIGNATURE_ALGORITHM if signature_verified
            else ("legacy" if signature_raw else "none")
        ),
        "signer": signer,
        "signatureVerified": signature_verified,
        "trustState": trust_state,
        "runtimeTimeoutSeconds": runtime_timeout,
        "sandboxMode": isolation["sandboxMode"],
        "sandboxRequestedMode": isolation["requested"],
        "isolationLevel": isolation["isolationLevel"],
        "sandboxBlockedReason": isolation.get("blockedReason") or "",
        "osSandboxed": bool(isolation["osSandboxed"]),
        "revoked": revocation is not None,
        "revokedAt": (
            int(revocation["revoked_at"]) if revocation is not None else None
        ),
        "revocationReason": (
            str(revocation["reason"] or "")
            if revocation is not None else ""
        ),
        "revocationVersion": (
            str(revocation["version"] or "")
            if revocation is not None else ""
        ),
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
    _validate(manifest)
    keys = trust.trusted_public_keys(secret_key, trusted_keys)
    trust.verify_manifest_signature(manifest, signature, signer, keys)
    stored_signature = trust.store_signature(signature or "")
    public_key = keys.get(signer, "")
    plugin_id = _check_plugin_id(str(manifest["id"]))
    _validate_install_runtime_paths(manifest, plugin_id, plugins_dir)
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


def validate_plugin_package(
    *,
    content_base64: str,
    secret_key: str,
    signature: str | None = None,
    signer: str = "local",
    trusted_keys: str | Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Preflight a native market plugin ZIP without touching the database."""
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
                details={
                    "reason": "unpacked_too_large",
                    "limit": MAX_ZIP_UNPACKED_BYTES,
                },
            )
        manifest, prefix = _zip_manifest(archive)
        _validate(manifest)
        keys = trust.trusted_public_keys(secret_key, trusted_keys)
        trust.verify_manifest_signature(manifest, signature, signer, keys)
        plugin_id = _check_plugin_id(str(manifest["id"]))
        major = str(manifest["apiVersion"]).split(".")[0]
        runtime_cfg = manifest.get("runtime")
        if major != RUNTIME_API_MAJOR or not isinstance(runtime_cfg, dict):
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={
                    "field": "runtime",
                    "reason": "runtime_required",
                    "expected": f"{RUNTIME_API_MAJOR}.0",
                },
            )
        files: list[str] = []
        for info in infos:
            raw_name = info.filename.replace("\\", "/")
            if "__MACOSX/" in raw_name or raw_name.startswith("."):
                continue
            if prefix and not raw_name.startswith(prefix):
                continue
            rel_raw = raw_name[len(prefix):] if prefix else raw_name
            if not rel_raw:
                continue
            files.append(_safe_zip_rel(rel_raw))
        transport = str(runtime_cfg.get("transport") or "stdio")
        if transport == "wasm":
            module_raw = str(
                runtime_cfg.get("wasmModule")
                or runtime_cfg.get("module")
                or ""
            ).strip()
            module_rel = module_raw.replace("\\", "/")
            while module_rel.startswith("./"):
                module_rel = module_rel[2:]
            if module_rel not in files:
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "runtime.wasmModule",
                        "reason": "runtime_file_missing",
                        "path": module_raw[:120],
                    },
                )
        isolation = runtime.resolve_isolation(
            plugin_id, manifest, signer=signer, raise_on_block=False,
        )
        parsed_perms = permissions.parse_permissions(manifest)
        tool_names: list[str] = []
        for tool in manifest.get("tools") or []:
            if isinstance(tool, dict) and tool.get("name"):
                tool_names.append(str(tool["name"]))
            elif isinstance(tool, str):
                tool_names.append(tool)
        return {
            "valid": True,
            "pluginId": plugin_id,
            "name": str(manifest.get("name") or plugin_id),
            "version": str(manifest["version"]),
            "apiVersion": str(manifest["apiVersion"]),
            "description": str(manifest.get("description") or ""),
            "category": str(manifest.get("category") or "工具"),
            "permissions": list(parsed_perms.raw),
            "tools": tool_names,
            "runtimeTransport": transport,
            "files": len(files),
            "unpackedBytes": total,
            "archiveSha256": hashlib.sha256(payload).hexdigest(),
            "manifestSha256": hashlib.sha256(
                _canonical(manifest).encode()
            ).hexdigest(),
            "signatureVerified": True,
            "signer": signer,
            "publicKey": keys.get(signer, ""),
            "sandboxMode": isolation["sandboxMode"],
            "isolationLevel": isolation["isolationLevel"],
            "osSandboxed": bool(isolation["osSandboxed"]),
            "sandboxBlockedReason": isolation.get("blockedReason") or "",
            "sandboxBackend": isolation.get("backend", ""),
        }


def install_zip_plugin(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    content_base64: str,
    secret_key: str,
    plugins_dir: Path,
    overwrite: bool = False,
    signature: str | None = None,
    signer: str = "local",
    trusted_keys: str | Mapping[str, str] | None = None,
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
        keys = trust.trusted_public_keys(secret_key, trusted_keys)
        trust.verify_manifest_signature(manifest, signature, signer, keys)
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
        runtime_cfg = manifest["runtime"]
        if str(runtime_cfg.get("transport") or "stdio") == "stdio":
            cwd_raw = str(runtime_cfg.get("cwd") or "").strip()
            if cwd_raw:
                if Path(cwd_raw).is_absolute():
                    raise AppError(
                        "PLUGIN_INVALID_ARCHIVE",
                        details={"reason": "unsafe_runtime_cwd"},
                    )
                resolved_cwd = (final / cwd_raw).resolve()
                if not resolved_cwd.is_relative_to(final):
                    raise AppError(
                        "PLUGIN_INVALID_ARCHIVE",
                        details={"reason": "unsafe_runtime_cwd"},
                    )
            command = str(runtime_cfg.get("command") or "").strip()
            if (
                command
                and not Path(command).is_absolute()
                and ("/" in command or "\\" in command)
                and not (final / command).resolve().is_relative_to(final)
            ):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={"reason": "unsafe_runtime_command"},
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
            manifest = dict(manifest)
            manifest["source"] = "zip"
            manifest["packagePath"] = str(final)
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
                        signature=signature, signer=signer,
                        secret_key=secret_key, overwrite=overwrite,
                        trusted_keys=trusted_keys, plugins_dir=root,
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

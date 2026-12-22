"""Plugin manifest constants, signing and validation."""

from __future__ import annotations

import json
import math
import re
import sys
import time
from pathlib import Path
from typing import Any

from polyopus.domains.plugins import dependencies, permissions, runtime, trust
from polyopus.platform.errors import AppError

API_MAJOR = "1"
RUNTIME_API_MAJOR = runtime.RUNTIME_API_MAJOR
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



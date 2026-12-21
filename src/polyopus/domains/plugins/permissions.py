"""Plugin manifest permission model (LV1-06A).

Supported permission entries:

- ``tools:call`` (required for executable v2 runtimes)
- ``network`` (legacy broad declaration) and ``network:<host>[,<host>]``
- ``networkAllowlist`` top-level/runtime host list for scoped network access
- ``env`` / ``env:<NAME>`` for tenant env-var injection
- ``fs:plugin:read`` (plugin package read-only), ``fs:workspace:read`` and
  ``fs:workspace:write`` (explicit task workspace access)

Unknown entries fail closed with ``unsupported_permission``.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from typing import Any

from polyopus.platform.errors import AppError

TOOLS_CALL = "tools:call"
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_HOST_PATTERN = re.compile(r"^[A-Za-z0-9*._-]{1,253}$")

SUPPORTED_PERMISSIONS = (
    "tools:call",
    "network",
    "network:<host>",
    "env",
    "env:<NAME>",
    "fs:plugin:read",
    "fs:workspace:read",
    "fs:workspace:write",
)


@dataclass(frozen=True)
class PluginPermissions:
    raw: tuple[str, ...]
    tools_call: bool = False
    network: bool = False
    network_hosts: tuple[str, ...] = ()
    env_all: bool = False
    env_names: frozenset[str] = frozenset()
    fs_plugin_read: bool = False
    fs_workspace_read: bool = False
    fs_workspace_write: bool = False

    def allows_network(self) -> bool:
        return self.network

    def allows_network_host(self, host: str) -> bool:
        if not self.network:
            return False
        if not self.network_hosts:
            return True  # legacy bare "network" declaration
        clean = (host or "").strip().lower().rstrip(".")
        if not clean:
            return False
        return any(
            fnmatch.fnmatch(clean, pattern.lower().rstrip("."))
            for pattern in self.network_hosts
        )

    def allows_env(self, name: str) -> bool:
        return self.env_all or name in self.env_names

    def allows_env_names(self) -> tuple[str, ...]:
        return tuple(sorted(self.env_names))


def _bad(details: dict[str, Any]) -> AppError:
    return AppError("PLUGIN_INVALID_ARCHIVE", details=details)


def _network_patterns(value: Any, field: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise _bad({"field": field, "reason": "must_be_list_of_strings"})
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise _bad({"field": field, "reason": "must_be_list_of_strings"})
        pattern = item.strip().lower().rstrip(".")
        if not pattern or not _HOST_PATTERN.match(pattern):
            raise _bad({
                "field": field,
                "reason": "invalid_network_allowlist",
                "host": str(item)[:120],
            })
        if pattern not in out:
            out.append(pattern)
    return tuple(out)


def parse_permissions(manifest: dict[str, Any]) -> PluginPermissions:
    raw_value = manifest.get("permissions")
    if raw_value is None:
        raw_value = []
    if not isinstance(raw_value, list) or any(
        not isinstance(item, str) for item in raw_value
    ):
        raise _bad({
            "field": "permissions",
            "reason": "must_be_list_of_strings",
        })
    raw = tuple(str(item).strip() for item in raw_value)
    tools_call = False
    network = False
    hosts: list[str] = []
    env_all = False
    env_names: set[str] = set()
    fs_plugin_read = False
    fs_workspace_read = False
    fs_workspace_write = False
    unsupported: list[str] = []
    for item in raw:
        if not item:
            continue
        if item == TOOLS_CALL:
            tools_call = True
        elif item == "network":
            network = True
        elif item.startswith("network:"):
            network = True
            values = [
                part.strip().lower().rstrip(".")
                for part in re.split(r"[,\s]+", item[len("network:"):])
                if part.strip()
            ]
            if not values:
                raise _bad({
                    "field": "permissions",
                    "reason": "invalid_permission",
                    "permission": item,
                })
            for value in values:
                if not _HOST_PATTERN.match(value):
                    raise _bad({
                        "field": "permissions",
                        "reason": "invalid_permission",
                        "permission": item,
                    })
                if value not in hosts:
                    hosts.append(value)
        elif item == "env":
            env_all = True
        elif item.startswith("env:"):
            name = item[len("env:"):].strip()
            if not _ENV_NAME.match(name):
                raise _bad({
                    "field": "permissions",
                    "reason": "invalid_permission",
                    "permission": item,
                })
            env_names.add(name)
        elif item in ("fs:plugin:read", "fs:read"):
            fs_plugin_read = True
        elif item == "fs:workspace:read":
            fs_workspace_read = True
        elif item in ("fs:workspace:write", "fs:write"):
            fs_workspace_write = True
            fs_workspace_read = True
        else:
            unsupported.append(item)
    if unsupported:
        raise _bad({
            "field": "permissions",
            "reason": "unsupported_permission",
            "permission": unsupported[0][:120],
            "supported": list(SUPPORTED_PERMISSIONS),
        })
    runtime_cfg = manifest.get("runtime")
    runtime_allow = (
        runtime_cfg.get("networkAllowlist")
        if isinstance(runtime_cfg, dict) else None
    )
    extra_hosts = _network_patterns(
        manifest.get("networkAllowlist"), "networkAllowlist",
    ) + _network_patterns(
        runtime_allow, "runtime.networkAllowlist",
    )
    for pattern in extra_hosts:
        if pattern not in hosts:
            hosts.append(pattern)
    return PluginPermissions(
        raw=raw,
        tools_call=tools_call,
        network=network,
        network_hosts=tuple(hosts),
        env_all=env_all,
        env_names=frozenset(env_names),
        fs_plugin_read=fs_plugin_read,
        fs_workspace_read=fs_workspace_read,
        fs_workspace_write=fs_workspace_write,
    )


def required_env_names(manifest: dict[str, Any]) -> tuple[str, ...]:
    runtime_cfg = manifest.get("runtime")
    if not isinstance(runtime_cfg, dict):
        return ()
    names: list[str] = []
    env_vars = runtime_cfg.get("envVars")
    if isinstance(env_vars, list):
        for name in env_vars:
            if isinstance(name, str) and name not in names:
                names.append(name)
    env = runtime_cfg.get("env")
    if isinstance(env, dict):
        for name in env:
            clean = str(name)
            if clean not in names:
                names.append(clean)
    return tuple(names)


def missing_env_permissions(
    manifest: dict[str, Any], permissions: PluginPermissions,
) -> tuple[str, ...]:
    return tuple(
        name for name in required_env_names(manifest)
        if not permissions.allows_env(name)
    )


def workspace_access(manifest: dict[str, Any]) -> str:
    """Return declared task workspace access: none|read|write."""
    runtime_cfg = manifest.get("runtime")
    raw_access = ""
    if isinstance(runtime_cfg, dict):
        raw_access = str(runtime_cfg.get("workspaceAccess") or "")
    if not raw_access:
        raw_access = str(manifest.get("workspaceAccess") or "")
    access = raw_access.strip().lower() or "none"
    if access not in ("none", "read", "write"):
        raise _bad({
            "field": "runtime.workspaceAccess",
            "reason": "invalid_workspace_access",
        })
    if isinstance(runtime_cfg, dict):
        if runtime_cfg.get("workspaceWrite") is True:
            access = "write"
        elif runtime_cfg.get("workspaceRead") is True and access == "none":
            access = "read"
    return access


def missing_fs_permissions(
    manifest: dict[str, Any], permissions: PluginPermissions,
) -> tuple[str, ...]:
    access = workspace_access(manifest)
    missing: list[str] = []
    if access in ("read", "write") and not permissions.fs_workspace_read:
        missing.append("fs:workspace:read")
    if access == "write" and not permissions.fs_workspace_write:
        missing.append("fs:workspace:write")
    return tuple(missing)


def permission_summary(permissions: PluginPermissions) -> dict[str, Any]:
    return {
        "toolsCall": permissions.tools_call,
        "network": permissions.network,
        "networkAllowlist": list(permissions.network_hosts),
        "envAll": permissions.env_all,
        "envVars": list(permissions.allows_env_names()),
        "fsPluginRead": True,
        "fsWorkspaceRead": permissions.fs_workspace_read,
        "fsWorkspaceWrite": permissions.fs_workspace_write,
    }


__all__ = [
    "PluginPermissions",
    "SUPPORTED_PERMISSIONS",
    "TOOLS_CALL",
    "missing_env_permissions",
    "missing_fs_permissions",
    "parse_permissions",
    "permission_summary",
    "required_env_names",
    "workspace_access",
]

"""D3 plugin runtime: signed MCP descriptor executed in an isolated child.

A plugin has no separate RPC: its manifest declares an MCP ``runtime``, tools
are discovered at install time, and every call goes through the connector
JSON-RPC client. LV1-06A adds manifest permission enforcement, revocation and
call-time signature checks, sandbox-mode gating and redacted call audit; OS
level sandbox backends arrive in LV1-06B/C.
"""

from __future__ import annotations

import json
import math
import sqlite3
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polyopus.domains.audit import service as audit
from polyopus.domains.connectors import mcp
from polyopus.domains.plugins import (
    dependencies,
    integrity,
    permissions,
    revocations,
    sandbox,
    trust,
)
from polyopus.platform.errors import AppError

RUNTIME_API_MAJOR = "2"
MAX_TIMEOUT_SECONDS = 120.0
MIN_TIMEOUT_SECONDS = 1.0
DANGEROUS_ENV_NAMES = frozenset({
    "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES",
    "DYLD_LIBRARY_PATH", "PYTHONSTARTUP", "PYTHONINSPECT", "PYTHONHOME",
    "NODE_OPTIONS", "RUBYOPT", "PERL5OPT",
})
SANDBOX_MODES = ("auto", "process", "container", "wasm")
_SANDBOX_MODE: str | None = None


@dataclass(frozen=True)
class PluginToolBinding:
    plugin_id: str
    plugin_name: str
    tool_name: str
    tool_key: str
    wire_name: str
    description: str
    input_schema: dict[str, Any]
    cache_ttl_seconds: float = 0.0
    rate_limit_per_minute: int = 0
    cost_micros: int = 0


def tool_key(plugin_id: str, tool_name: str) -> str:
    return f"plugin.{plugin_id}.{tool_name}"


def wire_name(plugin_id: str, tool_name: str) -> str:
    return mcp.wire_name(tool_key(plugin_id, tool_name), "plugin", tool_name)


def runtime_of(manifest: dict[str, Any]) -> dict[str, Any] | None:
    runtime = manifest.get("runtime")
    return runtime if isinstance(runtime, dict) else None


def configure_sandbox_mode(mode: str | None = None) -> str:
    """Configure requested sandbox mode (called from app startup/tests)."""
    global _SANDBOX_MODE
    value = str(mode or "").strip().lower()
    if value not in SANDBOX_MODES:
        value = "auto"
    _SANDBOX_MODE = value
    return value


def requested_sandbox_mode() -> str:
    if _SANDBOX_MODE is not None:
        return _SANDBOX_MODE
    try:
        from polyopus.config import load_settings

        configured = str(getattr(
            load_settings(), "plugin_sandbox_mode", "auto",
        ) or "auto").strip().lower()
        if configured in SANDBOX_MODES:
            return configured
    except Exception:  # noqa: BLE001 - config is optional in tests
        pass
    return "auto"


def sandbox_backend_available(mode: str) -> bool:
    if mode == "process":
        return True
    return sandbox.sandbox_backend_available(mode)


def request_wasm_mismatch(requested: str, transport: str) -> bool:
    return (requested or "").strip().lower() == "wasm" and transport != "wasm"


def resolve_isolation(
    plugin_id: str,
    manifest: dict[str, Any],
    *,
    signer: str,
    raise_on_block: bool = True,
) -> dict[str, Any]:
    """Resolve requested sandboxMode -> effective mode + isolationLevel."""
    requested = requested_sandbox_mode()
    runtime_cfg = runtime_of(manifest)
    if runtime_cfg is None:
        return {
            "requested": requested,
            "sandboxMode": "none",
            "isolationLevel": "none",
            "osSandboxed": False,
            "blocked": False,
            "blockedReason": "",
        }
    transport = str(runtime_cfg.get("transport") or "stdio")
    if transport == "wasm":
        requested = "wasm"
    internal = (signer or "") == "local"
    if request_wasm_mismatch(requested, transport):
        mode, backend, isolation = "wasm", "", "none"
        blocked_reason = "wasm_transport_required"
    else:
        mode, backend, isolation, blocked_reason = sandbox.effective_backend(
            requested, internal=internal,
        )
    available = sandbox.available_sandbox_modes()
    details: dict[str, Any] = {
        "pluginId": plugin_id,
        "requestedSandboxMode": requested,
        "required": ["container", "wasm"],
        "available": available,
        "thirdParty": not internal,
        "backend": backend,
    }
    if blocked_reason:
        details["reason"] = blocked_reason
        if raise_on_block:
            raise AppError("PLUGIN_RUNTIME_UNAVAILABLE", details=details)
        return {
            "requested": requested,
            "sandboxMode": requested if requested != "auto" else "unavailable",
            "isolationLevel": "none",
            "osSandboxed": False,
            "blocked": True,
            "blockedReason": blocked_reason,
            "backend": backend,
        }
    return {
        "requested": requested,
        "sandboxMode": mode,
        "isolationLevel": isolation,
        "osSandboxed": isolation in (
            "container", "namespace", "seatbelt", "gvisor", "vm", "wasm",
        ),
        "blocked": False,
        "blockedReason": "",
        "backend": backend,
    }


def _require_permission(
    plugin_id: str, manifest: dict[str, Any], permission: str,
) -> None:
    permissions_raw = manifest.get("permissions")
    if not isinstance(permissions_raw, list) or permission not in permissions_raw:
        raise AppError(
            "FORBIDDEN",
            details={
                "reason": "plugin_permission_missing",
                "permission": permission,
                "pluginId": plugin_id,
            },
        )


def _url_host(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def server_of(
    plugin_id: str, manifest: dict[str, Any], *,
    extra_env: dict[str, str] | None = None,
    signer: str = "local",
    workspace: str | Path | None = None,
) -> mcp.McpServer:
    runtime = runtime_of(manifest)
    if runtime is None:
        raise AppError(
            "PLUGIN_RUNTIME_UNAVAILABLE",
            details={"pluginId": plugin_id, "reason": "runtime_missing"},
        )
    transport = str(runtime.get("transport") or "stdio")
    if transport not in ("stdio", "http", "wasm"):
        raise AppError(
            "PLUGIN_RUNTIME_UNAVAILABLE",
            details={"pluginId": plugin_id, "reason": "transport"},
        )
    try:
        perms = permissions.parse_permissions(manifest)
    except AppError as exc:
        raise AppError(
            "FORBIDDEN",
            details={
                "reason": "plugin_permission_invalid",
                "pluginId": plugin_id,
                "detail": dict(exc.details),
            },
        ) from exc
    if not perms.tools_call:
        _require_permission(plugin_id, manifest, "tools:call")
    if transport == "http" and not perms.network:
        _require_permission(plugin_id, manifest, "network")
    resolve_isolation(plugin_id, manifest, signer=signer, raise_on_block=True)
    raw_timeout = runtime.get("timeoutSeconds")
    if raw_timeout is None:
        timeout = mcp.TIMEOUT_SECONDS
    else:
        try:
            timeout = float(raw_timeout)
        except (TypeError, ValueError) as exc:
            raise AppError(
                "PLUGIN_RUNTIME_UNAVAILABLE",
                details={"pluginId": plugin_id, "reason": "invalid_timeout"},
            ) from exc
        if (
            not math.isfinite(timeout)
            or timeout < MIN_TIMEOUT_SECONDS
            or timeout > MAX_TIMEOUT_SECONDS
        ):
            raise AppError(
                "PLUGIN_RUNTIME_UNAVAILABLE",
                details={"pluginId": plugin_id, "reason": "invalid_timeout"},
            )
    env = runtime.get("env")
    headers = runtime.get("headers")
    args = runtime.get("args")
    allowed_env = runtime.get("envVars")
    merged_env: dict[str, str] = {}
    if isinstance(allowed_env, list):
        available = extra_env or {}
        for name in allowed_env:
            if not isinstance(name, str):
                continue
            if name.upper() in DANGEROUS_ENV_NAMES:
                raise AppError(
                    "PLUGIN_RUNTIME_UNAVAILABLE",
                    details={"pluginId": plugin_id, "reason": "dangerous_env_name"},
                )
            if not perms.allows_env(name):
                raise AppError(
                    "FORBIDDEN",
                    details={
                        "reason": "plugin_permission_missing",
                        "permission": f"env:{name}",
                        "pluginId": plugin_id,
                    },
                )
            if name in available:
                merged_env[name] = str(available[name])
    if isinstance(env, dict):
        for key, value in env.items():
            name = str(key)
            if name.upper() in DANGEROUS_ENV_NAMES:
                raise AppError(
                    "PLUGIN_RUNTIME_UNAVAILABLE",
                    details={"pluginId": plugin_id, "reason": "dangerous_env_name"},
                )
            if not perms.allows_env(name):
                raise AppError(
                    "FORBIDDEN",
                    details={
                        "reason": "plugin_permission_missing",
                        "permission": f"env:{name}",
                        "pluginId": plugin_id,
                    },
                )
            merged_env[name] = str(value)
    missing_fs = permissions.missing_fs_permissions(manifest, perms)
    if missing_fs:
        raise AppError(
            "FORBIDDEN",
            details={
                "reason": "plugin_permission_missing",
                "permission": missing_fs[0],
                "pluginId": plugin_id,
            },
        )
    allowed_hosts: tuple[str, ...] = ()
    if transport == "http":
        url = str(runtime.get("url") or "")
        host = _url_host(url)
        if not host:
            raise AppError(
                "PLUGIN_RUNTIME_UNAVAILABLE",
                details={"pluginId": plugin_id, "reason": "invalid_url"},
            )
        if not perms.network_hosts:
            raise AppError(
                "FORBIDDEN",
                details={
                    "reason": "network_allowlist_required",
                    "permission": "network",
                    "pluginId": plugin_id,
                },
            )
        if not perms.allows_network_host(host):
            raise AppError(
                "FORBIDDEN",
                details={
                    "reason": "network_host_not_allowed",
                    "permission": "network",
                    "pluginId": plugin_id,
                    "host": host,
                    "allowlist": list(perms.network_hosts),
                },
            )
        allowed_hosts = perms.network_hosts
    package_path = str(manifest.get("packagePath") or "").strip()
    command = str(runtime.get("command") or "")
    cwd = str(runtime.get("cwd") or "")
    if transport == "wasm":
        module_raw = str(
            runtime.get("wasmModule") or runtime.get("module") or ""
        ).strip()
        if not module_raw:
            raise AppError(
                "PLUGIN_RUNTIME_UNAVAILABLE",
                details={"pluginId": plugin_id, "reason": "wasm_module_required"},
            )
        if not package_path:
            raise AppError(
                "PLUGIN_RUNTIME_UNAVAILABLE",
                details={"pluginId": plugin_id, "reason": "wasm_package_required"},
            )
        base = Path(package_path).expanduser().resolve()
        module_candidate = Path(module_raw)
        if module_candidate.is_absolute():
            raise AppError(
                "PLUGIN_RUNTIME_UNAVAILABLE",
                details={"pluginId": plugin_id, "reason": "unsafe_runtime_module"},
            )
        resolved_module = (base / module_candidate).resolve()
        if not resolved_module.is_relative_to(base):
            raise AppError(
                "PLUGIN_RUNTIME_UNAVAILABLE",
                details={"pluginId": plugin_id, "reason": "unsafe_runtime_module"},
            )
        if not resolved_module.is_file():
            raise AppError(
                "PLUGIN_RUNTIME_UNAVAILABLE",
                details={"pluginId": plugin_id, "reason": "wasm_module_missing"},
            )
        if cwd:
            cwd_candidate = Path(cwd)
            if not cwd_candidate.is_absolute():
                cwd_candidate = base / cwd_candidate
            resolved_cwd = cwd_candidate.resolve()
            if not resolved_cwd.is_relative_to(base):
                raise AppError(
                    "PLUGIN_RUNTIME_UNAVAILABLE",
                    details={"pluginId": plugin_id, "reason": "unsafe_runtime_cwd"},
                )
            cwd = str(resolved_cwd)
        else:
            cwd = str(base)
        command = str(resolved_module)
    elif package_path and transport == "stdio":
        base = Path(package_path).expanduser().resolve()
        if cwd:
            candidate = Path(cwd)
            if not candidate.is_absolute():
                candidate = base / candidate
            resolved_cwd = candidate.resolve()
            if not resolved_cwd.is_relative_to(base):
                raise AppError(
                    "PLUGIN_RUNTIME_UNAVAILABLE",
                    details={"pluginId": plugin_id, "reason": "unsafe_runtime_cwd"},
                )
            cwd = str(resolved_cwd)
        else:
            cwd = str(base)
        if (
            command
            and not Path(command).is_absolute()
            and ("/" in command or "\\" in command)
        ):
            resolved_command = (base / command).resolve()
            if not resolved_command.is_relative_to(base):
                raise AppError(
                    "PLUGIN_RUNTIME_UNAVAILABLE",
                    details={"pluginId": plugin_id, "reason": "unsafe_runtime_command"},
                )
            if resolved_command.is_file():
                command = str(resolved_command)
    elif transport == "stdio" and cwd and Path(cwd).is_absolute():
        try:
            from polyopus.config import load_settings

            settings = load_settings()
            target = Path(cwd).expanduser().resolve()
            for sensitive in (settings.data_dir, settings.workspace_dir):
                root = Path(sensitive).expanduser().resolve()
                if target == root or target.is_relative_to(root):
                    raise AppError(
                        "PLUGIN_RUNTIME_UNAVAILABLE",
                        details={"pluginId": plugin_id, "reason": "unsafe_runtime_cwd"},
                    )
        except AppError:
            raise
        except Exception:  # noqa: BLE001 - config is optional in tests
            pass
    sandbox_runner: Any = None
    sandbox_policy: Any = None
    if transport in ("stdio", "wasm"):
        package_dir = (
            Path(package_path).expanduser().resolve()
            if package_path else None
        )
        workspace_dir = (
            Path(workspace).expanduser().resolve()
            if workspace is not None and str(workspace).strip() else None
        )
        sandbox_runner, sandbox_policy = sandbox.runner_for_plugin(
            plugin_id, manifest, signer=signer,
            package_dir=package_dir, workspace_dir=workspace_dir,
        )
    return mcp.McpServer(
        name=f"plugin:{plugin_id}",
        transport="stdio" if transport == "wasm" else transport,
        url=str(runtime.get("url") or ""),
        command=command,
        args=tuple(str(item) for item in args) if isinstance(args, list) else (),
        env=merged_env,
        headers={str(k): str(v) for k, v in headers.items()}
        if isinstance(headers, dict) else {},
        cwd=cwd,
        timeout_seconds=timeout,
        isolate_env=True,
        sandbox=True,
        allowed_hosts=allowed_hosts,
        sandbox_runner=sandbox_runner,
        sandbox_policy=sandbox_policy,
    )


def discover_tools(
    plugin_id: str, manifest: dict[str, Any], *,
    extra_env: dict[str, str] | None = None,
    signer: str = "local",
    workspace: str | Path | None = None,
) -> list[mcp.McpTool]:
    try:
        return mcp.discover(server_of(
            plugin_id, manifest, extra_env=extra_env, signer=signer,
            workspace=workspace,
        ))
    except AppError:
        raise
    except (mcp.McpError, OSError) as exc:
        raise AppError(
            "PLUGIN_INSTALL_FAILED",
            details={"pluginId": plugin_id, "reason": "discovery_failed",
                     "message": str(exc)},
        ) from exc


def verify_row_signature(
    row: sqlite3.Row, manifest: dict[str, Any],
) -> str:
    stored = trust.split_stored_signature(row["signature"])
    keys = row.keys()
    signer = str(row["signer"] or "") if "signer" in keys else ""
    if stored is None or not signer:
        raise AppError(
            "PLUGIN_SIGNATURE_INVALID",
            details={"pluginId": str(row["plugin_id"]),
                     "reason": "untrusted_signature"},
        )
    public_key = str(row["public_key"] or "") if "public_key" in keys else ""
    if not public_key:
        try:
            from polyopus.config import load_settings

            settings = load_settings()
            configured = trust.trusted_public_keys(
                str(settings.secret_key),
                getattr(settings, "plugin_trusted_keys", ""),
            )
            public_key = configured.get(signer, "")
        except Exception:  # noqa: BLE001 - legacy rows without stored key
            public_key = ""
    if not public_key:
        raise AppError(
            "PLUGIN_SIGNATURE_INVALID",
            details={"pluginId": str(row["plugin_id"]),
                     "signer": signer, "reason": "untrusted_signer"},
        )
    trust.verify_manifest_signature(
        manifest, stored[1], signer, {signer: public_key},
    )
    package_path = str(manifest.get("packagePath") or "").strip()
    if package_path and Path(package_path).is_dir():
        integrity.verify_package_directory(
            manifest, Path(package_path),
            required=integrity.requires_digest(manifest),
        )
    return signer


def _audit_call(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plugin_id: str,
    tool_name: str,
    result: str,
    manifest: dict[str, Any],
    perms: permissions.PluginPermissions | None,
    signer: str,
    trust_state: str,
    isolation: dict[str, Any],
    reason: str = "",
    error_code: str = "",
) -> None:
    detail: dict[str, Any] = {
        "pluginId": plugin_id,
        "tool": tool_name,
        "signer": signer,
        "trustState": trust_state,
        "sandboxMode": isolation.get("sandboxMode", "none"),
        "requestedSandboxMode": isolation.get("requested", "auto"),
        "isolationLevel": isolation.get("isolationLevel", "none"),
        "osSandboxed": bool(isolation.get("osSandboxed", False)),
        "sandboxBackend": isolation.get("backend", ""),
        "permissions": list(perms.raw) if perms is not None else [],
    }
    if perms is not None:
        detail["permissionSummary"] = permissions.permission_summary(perms)
    if reason:
        detail["reason"] = reason[:200]
    if error_code:
        detail["errorCode"] = error_code
    audit.record(
        conn,
        action="plugin.call",
        result=result,
        tenant_id=tenant_id,
        resource_type="plugin",
        resource_id=plugin_id,
        detail=detail,
    )
    try:
        conn.commit()
    except sqlite3.Error:
        pass


def _materialize_manifest_package(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plugin_id: str,
    manifest: dict[str, Any],
) -> dict[str, Any]:
    """Ensure a packaged runtime plugin is available on this instance."""
    runtime = runtime_of(manifest)
    if runtime is None:
        return manifest
    transport = str(runtime.get("transport") or "stdio")
    if transport == "http":
        return manifest
    package_path = str(manifest.get("packagePath") or "").strip()
    if not package_path:
        return manifest
    from polyopus.config import load_settings
    from polyopus.domains.plugins import package_storage

    settings = load_settings()
    plugins_dir = Path(settings.data_dir).expanduser().resolve() / "plugins"
    root = package_storage.ensure_plugin_package(
        conn,
        tenant_id=tenant_id,
        plugin_id=plugin_id,
        manifest=manifest,
        package_root=Path(package_path),
        plugins_dir=plugins_dir,
        settings=settings,
    )
    updated = dict(manifest)
    updated["packagePath"] = str(root)
    integrity.verify_package_directory(
        updated, root, required=integrity.requires_digest(updated),
    )
    return updated


def call_tool(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plugin_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    workspace: str | Path | None = None,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT p.plugin_id, p.version, p.manifest_json, p.status, p.signature,"
        " ps.signer AS signer, ps.public_key AS public_key, pt.enabled"
        " FROM plugins p JOIN plugin_tools pt"
        "  ON pt.tenant_id = p.tenant_id AND pt.plugin_id = p.plugin_id"
        " LEFT JOIN plugin_signatures ps"
        "  ON ps.plugin_id = p.plugin_id AND ps.version = p.version"
        " WHERE p.tenant_id = ? AND p.plugin_id = ? AND pt.tool_name = ?",
        (tenant_id, plugin_id, tool_name),
    ).fetchone()
    if row is None:
        raise AppError(
            "NOT_FOUND",
            details={"pluginId": plugin_id, "tool": tool_name},
        )
    try:
        manifest = json.loads(str(row["manifest_json"]) or "{}")
        if not isinstance(manifest, dict):
            manifest = {}
    except ValueError as exc:
        raise AppError(
            "PLUGIN_CALL_FAILED",
            details={"pluginId": plugin_id, "reason": "manifest"},
        ) from exc
    perms: permissions.PluginPermissions | None
    try:
        perms = permissions.parse_permissions(manifest)
    except AppError:
        perms = None
    signer = str(row["signer"] or "")
    stored = trust.split_stored_signature(row["signature"])
    trust_state = (
        "verified" if stored is not None and signer
        else ("untrusted" if row["signature"] else "unsigned")
    )
    isolation = resolve_isolation(
        plugin_id, manifest, signer=signer, raise_on_block=False,
    )
    try:
        revoked = revocations.find_revocation(
            conn, tenant_id, plugin_id, str(row["version"]),
        )
        if revoked is not None:
            raise AppError(
                "PLUGIN_REVOKED",
                details={
                    "pluginId": plugin_id,
                    "version": str(row["version"]),
                    "reason": str(revoked["reason"] or ""),
                },
            )
        signer = verify_row_signature(row, manifest)
        trust_state = "verified"
        dependencies.check_dependencies(
            conn, tenant_id=tenant_id, plugin_id=plugin_id, manifest=manifest,
        )
        if (
            str(row["status"]) not in ("ready", "enabled")
            or not int(row["enabled"])
        ):
            raise AppError(
                "TOOL_DISABLED",
                details={"pluginId": plugin_id, "tool": tool_name},
            )
        isolation = resolve_isolation(
            plugin_id, manifest, signer=signer, raise_on_block=True,
        )
        manifest = _materialize_manifest_package(
            conn, tenant_id=tenant_id, plugin_id=plugin_id, manifest=manifest,
        )
        extra_env: dict[str, str] = {}
        if perms is not None and (perms.env_all or perms.env_names):
            try:
                from polyopus.config import load_settings
                from polyopus.domains.app_settings import service as app_settings

                extra_env = app_settings.runtime_env(
                    conn, tenant_id, str(load_settings().secret_key),
                )
            except Exception:  # noqa: BLE001 - env injection is best-effort
                extra_env = {}
        server = server_of(
            plugin_id, manifest, extra_env=extra_env, signer=signer,
            workspace=workspace,
        )
        try:
            result = mcp.call(server, tool_name, arguments)
        except (mcp.McpError, OSError) as exc:
            error = AppError(
                "PLUGIN_CALL_FAILED",
                details={"pluginId": plugin_id, "tool": tool_name,
                         "reason": "call_failed",
                         "message": str(exc)[:300]},
            )
            _audit_call(
                conn, tenant_id=tenant_id, plugin_id=plugin_id,
                tool_name=tool_name, result="error", manifest=manifest,
                perms=perms, signer=signer, trust_state=trust_state,
                isolation=isolation, reason="call_failed",
                error_code=error.code,
            )
            raise error from exc
    except AppError as exc:
        details = exc.details if isinstance(exc.details, dict) else {}
        _audit_call(
            conn, tenant_id=tenant_id, plugin_id=plugin_id,
            tool_name=tool_name, result="denied", manifest=manifest,
            perms=perms, signer=signer, trust_state=trust_state,
            isolation=isolation,
            reason=str(details.get("reason") or exc.code),
            error_code=exc.code,
        )
        raise
    _audit_call(
        conn, tenant_id=tenant_id, plugin_id=plugin_id,
        tool_name=tool_name, result="ok", manifest=manifest,
        perms=perms, signer=signer, trust_state=trust_state,
        isolation=isolation,
    )
    return result


def bindings(
    conn: sqlite3.Connection, *, tenant_id: str,
) -> list[PluginToolBinding]:
    rows = conn.execute(
        "SELECT p.plugin_id, p.version, p.manifest_json, p.status, p.signature,"
        " ps.signer AS signer, ps.public_key AS public_key, pt.tool_name,"
        " pt.tool_key, pt.wire_name, pt.description, pt.input_schema_json,"
        " pt.enabled, t.spec_json AS tool_spec_json FROM plugins p"
        " JOIN plugin_tools pt"
        "  ON pt.tenant_id = p.tenant_id AND pt.plugin_id = p.plugin_id"
        " LEFT JOIN tools t ON t.tool_key = pt.tool_key"
        " LEFT JOIN plugin_signatures ps"
        "  ON ps.plugin_id = p.plugin_id AND ps.version = p.version"
        " WHERE p.tenant_id = ? AND p.status = 'ready' AND pt.enabled = 1"
        " ORDER BY p.plugin_id, pt.tool_name",
        (tenant_id,),
    ).fetchall()
    out: list[PluginToolBinding] = []
    for row in rows:
        plugin_id = str(row["plugin_id"])
        version = str(row["version"])
        if revocations.is_revoked(conn, tenant_id, plugin_id, version) is not None:
            continue
        try:
            manifest = json.loads(str(row["manifest_json"]) or "{}")
            if not isinstance(manifest, dict):
                manifest = {}
        except ValueError:
            manifest = {}
        signer = str(row["signer"] or "")
        try:
            verify_row_signature(row, manifest)
        except AppError:
            continue
        isolation = resolve_isolation(
            plugin_id, manifest, signer=signer, raise_on_block=False,
        )
        if isolation["blocked"]:
            continue
        try:
            tool_meta = json.loads(str(row["tool_spec_json"] or "{}"))
            if not isinstance(tool_meta, dict):
                tool_meta = {}
        except (TypeError, ValueError):
            tool_meta = {}
        out.append(PluginToolBinding(
            plugin_id=plugin_id,
            plugin_name=str(manifest.get("name") or plugin_id),
            tool_name=str(row["tool_name"]),
            tool_key=str(row["tool_key"]),
            wire_name=str(row["wire_name"]),
            description=str(row["description"] or ""),
            input_schema=json.loads(str(row["input_schema_json"]) or "{}"),
            cache_ttl_seconds=float(tool_meta.get("cacheTtlSeconds") or 0),
            rate_limit_per_minute=int(tool_meta.get("rateLimitPerMinute") or 0),
            cost_micros=int(tool_meta.get("costMicros") or 0),
        ))
    return out


__all__ = [
    "PluginToolBinding", "RUNTIME_API_MAJOR", "bindings", "call_tool",
    "configure_sandbox_mode", "discover_tools", "requested_sandbox_mode",
    "resolve_isolation", "runtime_of", "sandbox_backend_available",
    "server_of", "tool_key", "verify_row_signature", "wire_name",
]

"""D3 plugin runtime: a signed MCP server descriptor, executed out-of-process.

A plugin has no separate RPC: its manifest declares an MCP `runtime`, tools are
discovered at install time, and every call goes through the same JSON-RPC
client used by connectors. Approval/audit stay in the engine because plugin
tools are registered as risk=high + side-effects.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from polyopus.domains.connectors import mcp
from polyopus.platform.errors import AppError

RUNTIME_API_MAJOR = "2"
MAX_TIMEOUT_SECONDS = 120.0
MIN_TIMEOUT_SECONDS = 1.0


@dataclass(frozen=True)
class PluginToolBinding:
    plugin_id: str
    plugin_name: str
    tool_name: str
    tool_key: str
    wire_name: str
    description: str
    input_schema: dict[str, Any]


def tool_key(plugin_id: str, tool_name: str) -> str:
    return f"plugin.{plugin_id}.{tool_name}"


def wire_name(plugin_id: str, tool_name: str) -> str:
    return mcp.wire_name(tool_key(plugin_id, tool_name), "plugin", tool_name)


def runtime_of(manifest: dict[str, Any]) -> dict[str, Any] | None:
    runtime = manifest.get("runtime")
    return runtime if isinstance(runtime, dict) else None


def server_of(plugin_id: str, manifest: dict[str, Any]) -> mcp.McpServer:
    runtime = runtime_of(manifest)
    if runtime is None:
        raise AppError(
            "PLUGIN_RUNTIME_UNAVAILABLE",
            details={"pluginId": plugin_id, "reason": "runtime_missing"},
        )
    transport = str(runtime.get("transport") or "stdio")
    if transport not in ("stdio", "http"):
        raise AppError(
            "PLUGIN_RUNTIME_UNAVAILABLE",
            details={"pluginId": plugin_id, "reason": "transport"},
        )
    try:
        timeout = float(runtime.get("timeoutSeconds") or mcp.TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        timeout = mcp.TIMEOUT_SECONDS
    timeout = max(MIN_TIMEOUT_SECONDS, min(timeout, MAX_TIMEOUT_SECONDS))
    env = runtime.get("env")
    headers = runtime.get("headers")
    args = runtime.get("args")
    return mcp.McpServer(
        name=f"plugin:{plugin_id}",
        transport=transport,
        url=str(runtime.get("url") or ""),
        command=str(runtime.get("command") or ""),
        args=tuple(str(item) for item in args) if isinstance(args, list) else (),
        env={str(k): str(v) for k, v in env.items()}
        if isinstance(env, dict) else {},
        headers={str(k): str(v) for k, v in headers.items()}
        if isinstance(headers, dict) else {},
        cwd=str(runtime.get("cwd") or ""),
        timeout_seconds=timeout,
        isolate_env=True,
    )


def discover_tools(
    plugin_id: str, manifest: dict[str, Any],
) -> list[mcp.McpTool]:
    try:
        return mcp.discover(server_of(plugin_id, manifest))
    except (mcp.McpError, OSError) as exc:
        raise AppError(
            "PLUGIN_INSTALL_FAILED",
            details={"pluginId": plugin_id, "reason": "discovery_failed",
                     "message": str(exc)},
        ) from exc


def call_tool(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plugin_id: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT p.manifest_json, p.status, pt.enabled"
        " FROM plugins p JOIN plugin_tools pt"
        "  ON pt.tenant_id = p.tenant_id AND pt.plugin_id = p.plugin_id"
        " WHERE p.tenant_id = ? AND p.plugin_id = ? AND pt.tool_name = ?",
        (tenant_id, plugin_id, tool_name),
    ).fetchone()
    if row is None:
        raise AppError(
            "NOT_FOUND",
            details={"pluginId": plugin_id, "tool": tool_name},
        )
    if str(row["status"]) not in ("ready", "enabled") or not int(row["enabled"]):
        raise AppError(
            "TOOL_DISABLED",
            details={"pluginId": plugin_id, "tool": tool_name},
        )
    try:
        manifest = json.loads(str(row["manifest_json"]) or "{}")
    except ValueError as exc:
        raise AppError(
            "PLUGIN_CALL_FAILED",
            details={"pluginId": plugin_id, "reason": "manifest"},
        ) from exc
    server = server_of(plugin_id, manifest)
    try:
        return mcp.call(server, tool_name, arguments)
    except (mcp.McpError, OSError) as exc:
        raise AppError(
            "PLUGIN_CALL_FAILED",
            details={"pluginId": plugin_id, "tool": tool_name,
                     "message": str(exc)[:300]},
        ) from exc


def bindings(
    conn: sqlite3.Connection, *, tenant_id: str,
) -> list[PluginToolBinding]:
    rows = conn.execute(
        "SELECT p.plugin_id, p.manifest_json, p.status, pt.tool_name,"
        " pt.tool_key, pt.wire_name, pt.description, pt.input_schema_json,"
        " pt.enabled"
        " FROM plugins p JOIN plugin_tools pt"
        "  ON pt.tenant_id = p.tenant_id AND pt.plugin_id = p.plugin_id"
        " WHERE p.tenant_id = ? AND p.status = 'ready' AND pt.enabled = 1"
        " ORDER BY p.plugin_id, pt.tool_name",
        (tenant_id,),
    ).fetchall()
    out: list[PluginToolBinding] = []
    for row in rows:
        try:
            manifest = json.loads(str(row["manifest_json"]) or "{}")
        except ValueError:
            manifest = {}
        out.append(PluginToolBinding(
            plugin_id=str(row["plugin_id"]),
            plugin_name=str(manifest.get("name") or row["plugin_id"]),
            tool_name=str(row["tool_name"]),
            tool_key=str(row["tool_key"]),
            wire_name=str(row["wire_name"]),
            description=str(row["description"] or ""),
            input_schema=json.loads(str(row["input_schema_json"]) or "{}"),
        ))
    return out


__all__ = [
    "PluginToolBinding", "RUNTIME_API_MAJOR", "bindings", "call_tool",
    "discover_tools", "runtime_of", "server_of", "tool_key", "wire_name",
]

"""MCP tool discovery + tenant-scoped bindings for the engine."""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from polyopus.domains.connectors import mcp, webhook
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox


@dataclass(frozen=True)
class ConnectorToolBinding:
    tool_key: str
    wire_name: str
    instance_id: str
    instance_name: str
    server: str
    tool_name: str
    description: str
    input_schema: dict[str, Any]


def _instance(conn: sqlite3.Connection, tenant_id: str, instance_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM connector_instances WHERE tenant_id = ? AND instance_id = ?",
        (tenant_id, instance_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"instanceId": instance_id})
    return row  # type: ignore[no-any-return]


def _config(conn: sqlite3.Connection, tenant_id: str, instance_id: str,
            secret_key: str) -> tuple[sqlite3.Row, dict[str, Any]]:
    row = _instance(conn, tenant_id, instance_id)
    try:
        config = json.loads(secretbox.decrypt(str(row["config_enc"]), secret_key))
    except (ValueError, TypeError, json.JSONDecodeError):
        config = {}
    return row, config if isinstance(config, dict) else {}


def _tool_key(instance_id: str, server: str, tool: str) -> str:
    return f"mcp.{instance_id}.{server}.{tool}"


def _save_tool(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    instance_id: str,
    server: str,
    tool_name: str,
    description: str,
    input_schema: dict[str, Any],
    now: int,
) -> dict[str, Any]:
    key = _tool_key(instance_id, server, tool_name)
    wire = mcp.wire_name(key, server, tool_name)
    conn.execute(
        """
        INSERT INTO connector_tools
          (tenant_id, instance_id, server, tool_name, wire_name, tool_key,
           description, input_schema_json, enabled, discovered_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
        ON CONFLICT(tenant_id, instance_id, server, tool_name) DO UPDATE SET
          wire_name = excluded.wire_name,
          tool_key = excluded.tool_key,
          description = excluded.description,
          input_schema_json = excluded.input_schema_json,
          -- rediscovery must not silently re-enable a tool the user
          -- switched off; a removed-and-readded tool is a new row.
          enabled = connector_tools.enabled,
          updated_at = excluded.updated_at
        """,
        (
            tenant_id, instance_id, server, tool_name, wire, key,
            description,
            json.dumps(input_schema, ensure_ascii=False), now, now,
        ),
    )
    return {
        "toolKey": key, "wireName": wire, "server": server,
        "toolName": tool_name, "description": description,
        "inputSchema": input_schema,
    }


def discover_instance(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    instance_id: str,
    secret_key: str,
) -> dict[str, Any]:
    row, config = _config(conn, tenant_id, instance_id, secret_key)
    kind = str(row["kind"])
    now = int(time.time())
    tools: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    if kind == "mcp":
        servers = mcp.parse_servers(config)
        if not servers:
            raise AppError("VALIDATION_FAILED", details={"reason": "no_servers"})
        for server in servers:
            try:
                discovered = mcp.discover(server)
            except (mcp.McpError, OSError) as exc:
                errors.append({"server": server.name, "error": str(exc)})
                continue
            for tool in discovered:
                tools.append(_save_tool(
                    conn, tenant_id=tenant_id, instance_id=instance_id,
                    server=server.name, tool_name=tool.name,
                    description=tool.description,
                    input_schema=tool.input_schema, now=now,
                ))
    elif kind == "webhook":
        problems = webhook.validate_config(config)
        if problems:
            errors.append({
                "server": "webhook",
                "error": "missing/invalid config: " + ", ".join(problems),
            })
        else:
            for spec in webhook.TOOLS:
                tools.append(_save_tool(
                    conn, tenant_id=tenant_id, instance_id=instance_id,
                    server="webhook", tool_name=str(spec["name"]),
                    description=str(spec.get("description") or ""),
                    input_schema=dict(spec.get("input_schema") or {}),
                    now=now,
                ))
    else:
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "execution_not_supported", "kind": kind},
        )
    keys = {item["toolKey"] for item in tools}
    for stale in conn.execute(
        "SELECT tool_key FROM connector_tools WHERE tenant_id = ? "
        "AND instance_id = ?", (tenant_id, instance_id),
    ).fetchall():
        if str(stale[0]) not in keys:
            conn.execute(
                "DELETE FROM connector_tools WHERE tenant_id = ? AND tool_key = ?",
                (tenant_id, str(stale[0])),
            )
    conn.execute(
        "UPDATE connector_instances SET tools_count = ?, updated_at = ? "
        "WHERE tenant_id = ? AND instance_id = ?",
        (len(tools), now, tenant_id, instance_id),
    )
    conn.commit()
    return {"items": tools, "errors": errors}


def list_instance_tools(
    conn: sqlite3.Connection, *, tenant_id: str, instance_id: str
) -> list[dict[str, Any]]:
    _instance(conn, tenant_id, instance_id)
    return [
        {
            "toolKey": row["tool_key"],
            "wireName": row["wire_name"],
            "server": row["server"],
            "toolName": row["tool_name"],
            "description": row["description"],
            "inputSchema": json.loads(row["input_schema_json"] or "{}"),
            "enabled": bool(row["enabled"]),
        }
        for row in conn.execute(
            "SELECT * FROM connector_tools WHERE tenant_id = ? AND instance_id = ? "
            "ORDER BY server, tool_name", (tenant_id, instance_id),
        ).fetchall()
    ]


def bindings(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    selected_instance_ids: list[str] | None = None,
) -> list[ConnectorToolBinding]:
    """Tools from the session's connectors (or default-open instances).

    Selection in the composer wins; otherwise instances marked default-open;
    if none are default-open, all active instances are available so a newly
    configured MCP works without an extra toggle."""
    rows = conn.execute(
        "SELECT instance_id, default_open, status FROM connector_instances "
        "WHERE tenant_id = ?", (tenant_id,),
    ).fetchall()
    selected = set(selected_instance_ids or [])
    active = [row for row in rows if str(row["status"]) != "expired"]
    if selected:
        ids = {str(row["instance_id"]) for row in active
               if str(row["instance_id"]) in selected}
    else:
        ids = {str(row["instance_id"]) for row in active if row["default_open"]}
        if not ids:
            ids = {str(row["instance_id"]) for row in active}
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    out: list[ConnectorToolBinding] = []
    for row in conn.execute(
        "SELECT ct.*, ci.display_name AS instance_name "
        "FROM connector_tools ct "
        "JOIN connector_instances ci "
        "  ON ci.tenant_id = ct.tenant_id AND ci.instance_id = ct.instance_id "
        "WHERE ct.tenant_id = ? AND ct.enabled = 1 "
        f"AND ct.instance_id IN ({placeholders}) ORDER BY ct.id",
        (tenant_id, *ids),
    ).fetchall():
        out.append(ConnectorToolBinding(
            tool_key=str(row["tool_key"]),
            wire_name=str(row["wire_name"]),
            instance_id=str(row["instance_id"]),
            instance_name=str(row["instance_name"]),
            server=str(row["server"]),
            tool_name=str(row["tool_name"]),
            description=str(row["description"] or ""),
            input_schema=json.loads(row["input_schema_json"] or "{}"),
        ))
    return out


def set_tool_enabled(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    instance_id: str,
    tool_key: str,
    enabled: bool,
) -> dict[str, Any]:
    _instance(conn, tenant_id, instance_id)
    updated = conn.execute(
        "UPDATE connector_tools SET enabled = ?, updated_at = ? "
        "WHERE tenant_id = ? AND instance_id = ? AND tool_key = ?",
        (int(enabled), int(time.time()), tenant_id, instance_id, tool_key),
    )
    if updated.rowcount != 1:
        raise AppError("NOT_FOUND", details={"toolKey": tool_key})
    conn.commit()
    row = conn.execute(
        "SELECT * FROM connector_tools WHERE tenant_id = ? "
        "AND instance_id = ? AND tool_key = ?",
        (tenant_id, instance_id, tool_key),
    ).fetchone()
    assert row is not None
    return {
        "toolKey": str(row["tool_key"]),
        "wireName": str(row["wire_name"]),
        "server": str(row["server"]),
        "toolName": str(row["tool_name"]),
        "description": str(row["description"] or ""),
        "inputSchema": json.loads(row["input_schema_json"] or "{}"),
        "enabled": bool(row["enabled"]),
    }


def call_tool(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    instance_id: str,
    server: str,
    tool_name: str,
    arguments: dict[str, Any],
    secret_key: str,
) -> dict[str, Any]:
    tool = conn.execute(
        "SELECT enabled FROM connector_tools WHERE tenant_id = ? "
        "AND instance_id = ? AND server = ? AND tool_name = ?",
        (tenant_id, instance_id, server, tool_name),
    ).fetchone()
    if tool is None or not int(tool["enabled"]):
        raise AppError("TOOL_DISABLED", details={
            "server": server, "tool": tool_name,
        })
    row, config = _config(conn, tenant_id, instance_id, secret_key)
    kind = str(row["kind"])
    if kind == "webhook":
        return webhook.send(config, tool_name, arguments)
    if kind != "mcp":
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "execution_not_supported", "kind": kind},
        )
    servers = {item.name: item for item in mcp.parse_servers(config)}
    target = servers.get(server)
    if target is None:
        raise AppError("NOT_FOUND", details={
            "reason": "mcp_server_missing", "server": server,
        })
    return mcp.call(target, tool_name, arguments)

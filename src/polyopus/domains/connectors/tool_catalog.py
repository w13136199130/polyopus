"""MCP tool discovery + tenant-scoped bindings for the engine."""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from polyopus.domains.audit import service as audit
from polyopus.domains.connectors import adapters, mcp, openapi, tokens, webhook
from polyopus.platform.errors import AppError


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
    cache_ttl_seconds: float = 0.0
    rate_limit_per_minute: int = 0
    cost_micros: int = 0
    connector_kind: str = "mcp"
    source: str = "mcp"
    risk: str = "high"
    side_effects: bool = True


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
    _instance(conn, tenant_id, instance_id)
    config, _refreshed = tokens.ensure_fresh_config(
        conn, tenant_id=tenant_id, instance_id=instance_id,
        secret_key=secret_key,
    )
    return _instance(conn, tenant_id, instance_id), config


def _tool_key(
    instance_id: str, server: str, tool: str, *, kind: str = "mcp",
) -> str:
    if kind in ("mcp", "webhook"):
        return f"mcp.{instance_id}.{server}.{tool}"
    return f"{kind}.{instance_id}.{tool}"


def _wire_name(tool_key: str, server: str, tool: str, *, kind: str = "mcp") -> str:
    if kind == "mcp":
        return mcp.wire_name(tool_key, server, tool)
    import re

    base = re.sub(r"[^a-zA-Z0-9_-]", "_", f"{kind}_{server}_{tool}")[:48]
    digest = __import__("hashlib").sha256(tool_key.encode("utf-8")).hexdigest()[:8]
    return f"{base}_{digest}"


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
    kind: str = "mcp",
) -> dict[str, Any]:
    key = _tool_key(instance_id, server, tool_name, kind=kind)
    wire = _wire_name(key, server, tool_name, kind=kind)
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
    actor_id: str | None = None,
) -> dict[str, Any]:
    row = _instance(conn, tenant_id, instance_id)
    kind = str(row["kind"])
    adapter = adapters.get_adapter(kind)
    config = tokens.load_config(row, secret_key, conn=conn) if adapter is None else {}
    now = int(time.time())
    tools: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    if adapter is not None:
        try:
            config, _refreshed = tokens.ensure_fresh_config(
                conn, tenant_id=tenant_id, instance_id=instance_id,
                secret_key=secret_key,
            )
            discovery = adapter.discover(config)
        except AppError as exc:
            reason = str(exc.details.get("reason") or "")
            status = (
                "expired"
                if exc.code == "CONNECTOR_INVALID_CREDENTIALS"
                and reason == "token_expired" else "error"
            )
            message = exc.message or exc.code
            conn.execute(
                "UPDATE connector_instances SET status = ?, last_error = ?,"
                " last_discover_at = ?, updated_at = ?"
                " WHERE tenant_id = ? AND instance_id = ?",
                (status, message[:500], now, now, tenant_id, instance_id),
            )
            conn.commit()
            audit.record(
                conn, action="connector.discover", result="error",
                tenant_id=tenant_id, actor_id=actor_id,
                resource_type="connector", resource_id=instance_id,
                detail={"kind": kind, "errorCode": exc.code,
                        "error": message[:200]},
            )
            conn.commit()
            return {
                "items": [],
                "errors": [{
                    "server": kind, "code": exc.normalized_code(),
                    "error": message,
                }],
                "remoteChecked": True,
            }
        for tool_spec in discovery.tools:
            tools.append(_save_tool(
                conn, tenant_id=tenant_id, instance_id=instance_id,
                server=kind, tool_name=tool_spec.name,
                description=tool_spec.description,
                input_schema=tool_spec.input_schema, now=now, kind=kind,
            ))
        current_status = str(row["status"] or "")
        next_status = "disabled" if current_status == "disabled" else "active"
        account = discovery.account or str(row["auth_account"] or "")
        conn.execute(
            "UPDATE connector_instances SET status = ?, last_error = '',"
            " last_discover_at = ?, auth_account = ?, updated_at = ?"
            " WHERE tenant_id = ? AND instance_id = ?",
            (next_status, now, account[:200], now, tenant_id, instance_id),
        )
        audit.record(
            conn, action="connector.discover", result="ok",
            tenant_id=tenant_id, actor_id=actor_id,
            resource_type="connector", resource_id=instance_id,
            detail={"kind": kind, "tools": len(tools),
                    "latencyMs": discovery.latency_ms},
        )
        errors = []
    elif kind == "mcp":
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
                    kind=kind,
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
                    now=now, kind=kind,
                ))
    elif kind == "openapi":
        # OpenAPI tools are materialised by import_openapi(); rediscovery
        # simply returns the current connector tool list.
        return {
            "items": list_instance_tools(
                conn, tenant_id=tenant_id, instance_id=instance_id,
            ),
            "errors": [],
        }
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
    result: dict[str, Any] = {"items": tools, "errors": errors}
    if adapter is not None:
        result.update({
            "remoteChecked": True,
            "account": discovery.account,
            "latencyMs": discovery.latency_ms,
        })
    return result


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
    selected = (
        set(selected_instance_ids)
        if selected_instance_ids is not None else None
    )
    active = [row for row in rows if str(row["status"]) == "active"]
    if selected is not None:
        # An explicit empty selection disables connectors; it must not fall
        # back to default-open/all, which would inject unexpected tools.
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
        "SELECT ct.*, ci.display_name AS instance_name,"
        " ci.kind AS connector_kind, t.spec_json AS tool_spec_json "
        "FROM connector_tools ct "
        "JOIN connector_instances ci "
        "  ON ci.tenant_id = ct.tenant_id AND ci.instance_id = ct.instance_id "
        "LEFT JOIN tools t ON t.tool_key = ct.tool_key "
        "WHERE ct.tenant_id = ? AND ct.enabled = 1 "
        f"AND ct.instance_id IN ({placeholders}) ORDER BY ct.id",
        (tenant_id, *ids),
    ).fetchall():
        try:
            tool_meta = json.loads(str(row["tool_spec_json"] or "{}"))
            if not isinstance(tool_meta, dict):
                tool_meta = {}
        except (TypeError, ValueError):
            tool_meta = {}
        connector_kind = str(row["connector_kind"] or "mcp")
        is_openapi = connector_kind == "openapi"
        risk = (
            str(tool_meta.get("risk") or "high").lower()
            if is_openapi else "high"
        )
        side_effects = (
            bool(tool_meta.get("sideEffects", True))
            if is_openapi else True
        )
        out.append(ConnectorToolBinding(
            tool_key=str(row["tool_key"]),
            wire_name=str(row["wire_name"]),
            instance_id=str(row["instance_id"]),
            instance_name=str(row["instance_name"]),
            server=str(row["server"]),
            tool_name=str(row["tool_name"]),
            description=str(row["description"] or ""),
            input_schema=json.loads(row["input_schema_json"] or "{}"),
            cache_ttl_seconds=float(tool_meta.get("cacheTtlSeconds") or 0),
            rate_limit_per_minute=int(tool_meta.get("rateLimitPerMinute") or 0),
            cost_micros=int(tool_meta.get("costMicros") or 0),
            connector_kind=connector_kind,
            source="openapi" if is_openapi else "mcp",
            risk=risk,
            side_effects=side_effects,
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
    row = _instance(conn, tenant_id, instance_id)
    kind = str(row["kind"])
    status = str(row["status"] or "")
    if status != "active":
        raise AppError("TOOL_DISABLED", details={
            "reason": "connector_inactive", "status": status,
        })
    try:
        row, config = _config(conn, tenant_id, instance_id, secret_key)
    except AppError as exc:
        audit.record(
            conn, action="connector.tool_call", result="error",
            tenant_id=tenant_id, resource_type="connector",
            resource_id=instance_id,
            detail={"kind": kind, "tool": tool_name, "errorCode": exc.code},
        )
        conn.commit()
        raise
    adapter = adapters.get_adapter(kind)
    if adapter is not None:
        from polyopus.domains.connectors.adapters import http as connector_http

        connector_http.check_rate_limit(
            conn,
            f"tool:{instance_id}",
            adapter.rate_limit(config),
            tenant_id=tenant_id,
        )
        try:
            output = adapter.call_tool(config, tool_name, arguments)
        except AppError as exc:
            conn.execute(
                "UPDATE connector_instances SET last_error = ?, updated_at = ?"
                " WHERE tenant_id = ? AND instance_id = ?",
                (
                    (exc.message or exc.code)[:500], int(time.time()),
                    tenant_id, instance_id,
                ),
            )
            audit.record(
                conn, action="connector.tool_call", result="error",
                tenant_id=tenant_id, resource_type="connector",
                resource_id=instance_id,
                detail={
                    "kind": kind, "server": server, "tool": tool_name,
                    "errorCode": exc.code,
                    "providerStatus": exc.details.get("statusCode"),
                },
            )
            conn.commit()
            raise
        audit.record(
            conn, action="connector.tool_call", result="ok",
            tenant_id=tenant_id, resource_type="connector",
            resource_id=instance_id,
            detail={"kind": kind, "server": server, "tool": tool_name},
        )
        conn.commit()
        return output
    try:
        if kind == "webhook":
            output = webhook.send(config, tool_name, arguments)
        elif kind == "mcp":
            servers = {item.name: item for item in mcp.parse_servers(config)}
            target = servers.get(server)
            if target is None:
                raise AppError("NOT_FOUND", details={
                    "reason": "mcp_server_missing", "server": server,
                })
            output = mcp.call(target, tool_name, arguments)
        elif kind == "openapi":
            output = openapi.call_operation(config, tool_name, arguments)
        else:
            raise AppError(
                "VALIDATION_FAILED",
                details={"reason": "execution_not_supported", "kind": kind},
            )
    except AppError as exc:
        audit.record(
            conn, action="connector.tool_call", result="error",
            tenant_id=tenant_id, resource_type="connector",
            resource_id=instance_id,
            detail={"kind": kind, "server": server, "tool": tool_name,
                    "errorCode": exc.code},
        )
        conn.commit()
        raise
    audit.record(
        conn, action="connector.tool_call", result="ok",
        tenant_id=tenant_id, resource_type="connector",
        resource_id=instance_id,
        detail={"kind": kind, "server": server, "tool": tool_name},
    )
    conn.commit()
    return output

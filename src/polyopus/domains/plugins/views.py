"""Plugin API view projection."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from polyopus.domains.plugins import (
    dependencies,
    permissions,
    revocations,
    runtime,
    trust,
)
from polyopus.platform.errors import AppError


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


"""Plugin registry v1 (V1-15): signed manifests and hot tool toggles.

Only manifests signed by a local trusted signer are installed. `api_version`
major must match 1. Enabling/disabling flips the plugin's tools in the global
registry, which the engine reads on the next turn (no restart).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import sys
import time
from typing import Any

from polyopus.domains.plugins import runtime
from polyopus.platform.errors import AppError

TENANT = "default"
API_MAJOR = "1"
RUNTIME_API_MAJOR = runtime.RUNTIME_API_MAJOR
TRUSTED_SIGNERS = ("local",)

EXAMPLES: tuple[dict[str, Any], ...] = (
    {
        "id": "example.echo", "name": "Echo", "version": "1.0.0",
        "apiVersion": "1.0", "permissions": ["tools:read"],
        "tools": [{
            "key": "plugin.echo", "description": "回显输入文本",
            "risk": "low", "inputSchema": {"type": "object"},
        }],
    },
    {
        "id": "example.clock", "name": "Clock", "version": "1.0.0",
        "apiVersion": "1.0", "permissions": ["tools:read"],
        "tools": [{
            "key": "plugin.clock", "description": "返回当前时间",
            "risk": "low", "inputSchema": {"type": "object"},
        }],
    },
    {
        "id": "example.formatter", "name": "Formatter", "version": "1.0.0",
        "apiVersion": "1.0", "permissions": ["tools:read"],
        "tools": [{
            "key": "plugin.format", "description": "格式化文本",
            "risk": "low", "inputSchema": {"type": "object"},
        }],
    },
)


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
        "SELECT tool_key FROM plugin_tools WHERE tenant_id = ?"
        " AND plugin_id = ? ORDER BY tool_name",
        (row["tenant_id"], row["plugin_id"]),
    ).fetchall()
    discovered = [str(item[0]) for item in tool_rows]
    tools = discovered or [
        str(tool.get("key")) for tool in manifest.get("tools") or []
        if isinstance(tool, dict) and tool.get("key")
    ]
    return {
        "id": row["plugin_id"],
        "pluginId": row["plugin_id"],
        "name": manifest.get("name") or row["plugin_id"],
        "version": row["version"],
        "apiVersion": manifest.get("apiVersion"),
        "status": row["status"],
        "permissions": list(manifest.get("permissions") or []),
        "tools": tools,
        "toolCount": len(tools),
        "runtimeKind": runtime_kind,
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
        "SELECT * FROM plugins WHERE tenant_id = ? ORDER BY installed_at DESC",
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
    plugin_id = str(manifest["id"])
    version = str(manifest["version"])
    major = str(manifest["apiVersion"]).split(".")[0]
    existing = conn.execute(
        "SELECT * FROM plugins WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, plugin_id),
    ).fetchone()
    if existing is not None and str(existing["version"]) == version:
        raise AppError("PLUGIN_ALREADY_EXISTS", details={"pluginId": plugin_id})
    discovered = (
        runtime.discover_tools(plugin_id, manifest)
        if major == RUNTIME_API_MAJOR else None
    )
    now = _now()
    status = "ready" if discovered is not None else "enabled"
    runtime_kind = "mcp" if discovered is not None else "none"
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
        )
    else:
        _register_tools(
            conn, tenant_id, plugin_id, version, manifest, enabled=True,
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
            " discovered_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)"
            " ON CONFLICT(tenant_id, plugin_id, tool_name) DO UPDATE SET"
            " tool_key = excluded.tool_key, wire_name = excluded.wire_name,"
            " description = excluded.description,"
            " input_schema_json = excluded.input_schema_json,"
            " updated_at = excluded.updated_at",
            (
                tenant_id, plugin_id, tool.name, key, wire,
                tool.description, json.dumps(tool.input_schema, ensure_ascii=False),
                now, now,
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
            " ?, 1, ?, ?) ON CONFLICT(tool_key) DO UPDATE SET"
            " version = excluded.version, spec_json = excluded.spec_json,"
            " enabled_global = 1, updated_at = excluded.updated_at",
            (key, version, json.dumps(spec, ensure_ascii=False), now, now),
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
    conn.execute(
        "UPDATE plugins SET status = ? WHERE tenant_id = ? AND plugin_id = ?",
        (status, tenant_id, plugin_id),
    )
    for key in keys:
        conn.execute(
            "UPDATE tools SET enabled_global = ?, updated_at = ?"
            " WHERE tool_key = ?", (int(enabled), _now(), key),
        )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM plugins WHERE plugin_id = ?", (plugin_id,)
    ).fetchone()
    assert row is not None
    return _view(conn, row)


def uninstall_plugin(
    conn: sqlite3.Connection, *, tenant_id: str, plugin_id: str,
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


def install_examples(
    conn: sqlite3.Connection, *, tenant_id: str, secret_key: str,
) -> list[dict[str, Any]]:
    installed = []
    for manifest in EXAMPLES:
        try:
            installed.append(install_plugin(
                conn, tenant_id=tenant_id, manifest=dict(manifest),
                signature=sign_manifest(dict(manifest), secret_key),
                secret_key=secret_key,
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

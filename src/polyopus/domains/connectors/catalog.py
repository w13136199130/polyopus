"""Connector catalog data and lookup helpers (split from service.py, LV3-02)."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, cast

from polyopus.domains.audit import service as audit
from polyopus.domains.connectors import adapters
from polyopus.platform.errors import AppError


def _native_entry(
    kind: str, name: str, auth_kind: str, category: str,
) -> dict[str, Any]:
    adapter = adapters.get_adapter(kind)
    assert adapter is not None
    return {
        "catalogId": kind, "kind": kind, "name": name,
        "authKind": auth_kind, "category": category,
        "capability": adapter.capability,
        "executionSupported": True, "executionReason": None,
        "probeMode": adapter.probe_mode, "note": adapter.note,
    }


CATALOG: tuple[dict[str, Any], ...] = (
    _native_entry("github", "GitHub", "oauth", "dev"),
    _native_entry("feishu", "飞书", "oauth", "im"),
    {"catalogId": "webhook", "kind": "webhook", "name": "Webhook",
     "authKind": "token", "category": "automation",
     "capability": "builtin_tools", "executionSupported": True,
     "probeMode": "local_validation",
     "note": "可调用 webhook.send 真实投递 JSON 事件（HMAC 签名 + SSRF 防护）"},
    _native_entry("imap", "IMAP 邮箱", "imap", "mail"),
    {"catalogId": "mcp", "kind": "mcp", "name": "自定义 MCP",
     "authKind": "token", "category": "mcp",
     "capability": "mcp_tools", "executionSupported": True,
     "probeMode": "local_validation",
     "note": "可发现并调用 MCP 工具（HTTP/Stdio）"},
    {"catalogId": "openapi", "kind": "openapi", "name": "OpenAPI 导入",
     "authKind": "token", "category": "automation",
     "capability": "openapi_tools", "executionSupported": True,
     "probeMode": "local_validation",
     "note": "导入 OpenAPI 3.x / Swagger 2.0 文档为可调用工具（base URL 与鉴权可配，SSRF 防护）"},
)
_BY_KIND: dict[str, dict[str, Any]] = {
    str(item["kind"]): item for item in CATALOG
}


def _now() -> int:
    return int(time.time())


def _audit(
    conn: sqlite3.Connection,
    *,
    action: str,
    result: str,
    tenant_id: str,
    instance_id: str,
    actor_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    audit.record(
        conn,
        action=action,
        result=result,
        tenant_id=tenant_id,
        actor_id=actor_id,
        resource_type="connector",
        resource_id=instance_id,
        detail=detail or {},
    )


def ensure_catalog(conn: sqlite3.Connection) -> None:
    for item in CATALOG:
        conn.execute(
            "INSERT INTO connector_catalog (catalog_id, kind, name, auth_kind,"
            " config_json) VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(catalog_id) DO NOTHING",
            (item["catalogId"], item["kind"], item["name"], item["authKind"],
             json.dumps({"category": item["category"]}, ensure_ascii=False)),
        )
    conn.commit()


def _catalog_fields(meta: dict[str, Any]) -> dict[str, Any]:
    supported = bool(meta.get("executionSupported", False))
    return {
        "executionSupported": supported,
        "executionReady": supported,
        "toolExecutionSupported": supported,
        "credentialOnly": not supported,
        "executionReason": meta.get("executionReason"),
        "probeMode": meta.get("probeMode", "local_validation"),
    }


def list_catalog(
    conn: sqlite3.Connection, *, q: str | None = None,
    category: str | None = None,
) -> list[dict[str, Any]]:
    ensure_catalog(conn)
    rows = conn.execute("SELECT * FROM connector_catalog ORDER BY kind").fetchall()
    items = []
    for row in rows:
        config = json.loads(row["config_json"] or "{}")
        meta = _BY_KIND.get(str(row["kind"]), {})
        item = {
            "catalogId": row["catalog_id"],
            "kind": row["kind"],
            "name": row["name"],
            "authKind": row["auth_kind"],
            "category": config.get("category"),
            "capability": meta.get("capability", "credential_record"),
            **_catalog_fields(meta),
            "note": meta.get(
                "note", "仅保存凭证；尚未接入工具执行"
            ),
        }
        if category and item["category"] != category:
            continue
        if q and q.lower() not in f"{item['name']} {item['kind']}".lower():
            continue
        items.append(item)
    return items


def _catalog(conn: sqlite3.Connection, kind: str) -> sqlite3.Row:
    ensure_catalog(conn)
    row = conn.execute(
        "SELECT * FROM connector_catalog WHERE kind = ?", (kind,)
    ).fetchone()
    if row is None:
        raise AppError("VALIDATION_FAILED", details={"kind": kind})
    return cast(sqlite3.Row, row)



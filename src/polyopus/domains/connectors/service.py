"""Connectors: catalog, encrypted instances, remote probes and OAuth2 (D-07)."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from typing import Any, cast

from polyopus.domains.audit import service as audit
from polyopus.domains.connectors import adapters, tokens, webhook
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

TENANT = "default"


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


def _view(row: sqlite3.Row) -> dict[str, Any]:
    kind = str(row["kind"])
    meta = _BY_KIND.get(kind, {})
    adapter = adapters.get_adapter(kind)
    supported = bool(meta.get("executionSupported", False))
    status = str(row["status"])
    configured = bool(row["config_enc"])
    authorized_at = row["auth_authorized_at"]
    expires_at = row["auth_expires_at"]
    last_error = str(row["last_error"] or "")
    token_expired = bool(
        expires_at is not None and int(expires_at) <= _now()
    )
    if adapter is not None and adapter.auth_kind == "oauth":
        authorized = bool(authorized_at)
        if authorized and token_expired:
            oauth_status = "expired"
        elif authorized:
            oauth_status = "authorized"
        elif status == "error" and last_error:
            oauth_status = "error"
        else:
            oauth_status = "unauthorized"
    else:
        authorized = configured
        oauth_status = "not_applicable"
    execution_ready = bool(
        supported and status == "active" and not token_expired
    )
    execution_reason: str | None = None
    if not supported:
        execution_reason = meta.get("executionReason")
    elif status == "error":
        execution_reason = last_error or "probe_failed"
    elif token_expired:
        execution_reason = "token_expired"
    elif adapter is not None and adapter.auth_kind == "oauth" and not authorized_at:
        execution_reason = "authorization_required"
    elif status == "pending":
        execution_reason = "probe_required"
    elif status == "disabled":
        execution_reason = "disabled"
    elif status == "expired":
        execution_reason = "token_expired"
    return {
        "id": row["instance_id"],
        "instanceId": row["instance_id"],
        "kind": kind,
        "displayName": row["display_name"],
        "authKind": row["auth_kind"],
        "status": status,
        "ownerId": row["owner_id"],
        "shared": bool(row["shared"]),
        "defaultOpen": bool(row["default_open"]),
        "toolsCount": int(row["tools_count"]),
        "lastProbeAt": row["last_probe_at"],
        "configured": configured,
        "capability": meta.get("capability", "credential_record"),
        "executionSupported": supported,
        "executionReady": execution_ready,
        "toolExecutionSupported": supported,
        "credentialOnly": not supported,
        "executionReason": execution_reason,
        "probeMode": meta.get("probeMode", "local_validation"),
        "capabilityNote": meta.get(
            "note", "仅保存凭证；尚未接入工具执行"
        ),
        "authorized": bool(authorized),
        "oauthStatus": oauth_status,
        "tokenExpiresAt": expires_at,
        "tokenExpired": token_expired,
        "scopes": [
            item for item in str(row["auth_scopes"] or "").split() if item
        ],
        "providerAccount": row["auth_account"] or None,
        "lastError": last_error or None,
        "lastRefreshAt": row["last_refresh_at"],
        "lastDiscoverAt": row["last_discover_at"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def list_instances(
    conn: sqlite3.Connection, *, tenant_id: str, viewer_id: str | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM connector_instances WHERE tenant_id = ?"
    params: list[object] = [tenant_id]
    if viewer_id is not None:
        sql += (
            " AND (owner_id = ? OR shared = 1 OR EXISTS ("
            " SELECT 1 FROM resource_grants g"
            " WHERE g.tenant_id = connector_instances.tenant_id"
            "   AND g.resource_type = 'connector'"
            "   AND g.resource_key = connector_instances.instance_id"
            "   AND g.permission = 'view' AND g.effect = 'allow'"
            "   AND (g.expires_at IS NULL OR g.expires_at > ?)"
            "   AND ((g.principal_type = 'user' AND g.principal_id = ?)"
            "     OR (g.principal_type = 'group' AND EXISTS ("
            "       SELECT 1 FROM group_members gm"
            "        WHERE gm.group_id = g.principal_id"
            "          AND gm.user_id = ?)))))"
        )
        params.extend([
            viewer_id, int(time.time()), viewer_id, viewer_id,
        ])
    sql += " ORDER BY updated_at DESC LIMIT 500"
    rows = conn.execute(sql, params).fetchall()
    return [_view(row) for row in rows]


def ensure_access(
    conn: sqlite3.Connection, *, tenant_id: str, instance_id: str,
    user_id: str, write: bool = False,
) -> sqlite3.Row:
    """Owner or shared for reads; owner only for writes. 404 otherwise."""
    row = _instance(conn, tenant_id, instance_id)
    owner = str(row["owner_id"] or "")
    shared = bool(row["shared"])
    if write:
        allowed = owner == user_id
    else:
        allowed = owner == user_id or shared
        if not allowed:
            from polyopus.domains.identity import grants as grant_service

            allowed = grant_service.has_view(
                conn, tenant_id=tenant_id, resource_type="connector",
                resource_key=instance_id, user_id=user_id,
            )
    if not allowed:
        raise AppError("NOT_FOUND", details={"instanceId": instance_id})
    return row


def _instance(
    conn: sqlite3.Connection, tenant_id: str, instance_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM connector_instances WHERE tenant_id = ? AND instance_id = ?",
        (tenant_id, instance_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"instanceId": instance_id})
    return cast(sqlite3.Row, row)


def create_instance(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    owner_id: str,
    kind: str,
    display_name: str,
    config: dict[str, Any] | None,
    auth_kind: str | None = None,
    shared: bool = False,
    default_open: bool = False,
    secret_key: str,
) -> dict[str, Any]:
    catalog = _catalog(conn, kind)
    instance_id = "ci_" + secrets.token_hex(8)
    now = _now()
    encrypted = tokens.encrypt_config(config or {}, secret_key)
    adapter = adapters.get_adapter(kind)
    initial_status = "pending" if adapter is not None else "active"
    try:
        conn.execute(
            "INSERT INTO connector_instances (tenant_id, instance_id, kind,"
            " display_name, config_enc, auth_kind, status, owner_id, shared,"
            " default_open, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?,"
            " ?, ?, ?, ?, ?, ?)",
            (tenant_id, instance_id, kind, display_name.strip(), encrypted,
             auth_kind or str(catalog["auth_kind"]), initial_status, owner_id,
             int(shared), int(default_open), now, now),
        )
    except sqlite3.IntegrityError as exc:
        raise AppError("CONFLICT", details={"reason": "connector_name_taken"}) from exc
    conn.commit()
    if kind == "webhook":
        from polyopus.domains.connectors import tool_catalog

        tool_catalog.discover_instance(
            conn, tenant_id=tenant_id, instance_id=instance_id,
            secret_key=secret_key,
        )
    _audit(
        conn, action="connector.create", result="ok", tenant_id=tenant_id,
        instance_id=instance_id, actor_id=owner_id,
        detail={"kind": kind, "displayName": display_name.strip()},
    )
    conn.commit()
    return _view(_instance(conn, tenant_id, instance_id))


def update_instance(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    instance_id: str,
    display_name: str | None = None,
    config: dict[str, Any] | None = None,
    shared: bool | None = None,
    default_open: bool | None = None,
    status: str | None = None,
    secret_key: str,
    actor_id: str | None = None,
) -> dict[str, Any]:
    current = _instance(conn, tenant_id, instance_id)
    kind = str(current["kind"])
    adapter = adapters.get_adapter(kind)
    updates: list[str] = []
    params: list[object] = []
    need_probe = False
    if display_name is not None:
        if not display_name.strip():
            raise AppError("VALIDATION_FAILED", details={"field": "displayName"})
        updates.append("display_name = ?")
        params.append(display_name.strip())
    if config is not None:
        existing = tokens.load_config(current, secret_key, conn=conn)
        merged = tokens.merge_config(kind, existing, config)
        updates.append("config_enc = ?")
        params.append(tokens.encrypt_config(merged, secret_key))
        conn.execute(
            "DELETE FROM connector_tools WHERE tenant_id = ? AND instance_id = ?",
            (tenant_id, instance_id),
        )
        updates.extend([
            "tools_count = 0", "last_probe_at = NULL",
            "last_discover_at = NULL", "last_error = ''",
        ])
        if status is None:
            updates.append("status = ?")
            params.append("pending" if adapter is not None else "active")
    if shared is not None:
        updates.append("shared = ?")
        params.append(int(shared))
    if default_open is not None:
        updates.append("default_open = ?")
        params.append(int(default_open))
    if status is not None:
        if status not in (
            "active", "expired", "disabled", "error", "pending",
        ):
            raise AppError("VALIDATION_FAILED", details={"status": status})
        updates.append("status = ?")
        params.append(status)
        if status == "active" and adapter is not None:
            need_probe = True
    if updates:
        updates.extend(["updated_at = ?", "version = version + 1"])
        params.extend([_now(), tenant_id, instance_id])
        try:
            conn.execute(
                f"UPDATE connector_instances SET {', '.join(updates)}"
                " WHERE tenant_id = ? AND instance_id = ?", params,
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("CONFLICT", details={"reason": "connector_name_taken"}) from exc
        conn.commit()
    if kind == "webhook" and config is not None:
        from polyopus.domains.connectors import tool_catalog

        result = tool_catalog.discover_instance(
            conn, tenant_id=tenant_id, instance_id=instance_id,
            secret_key=secret_key,
        )
        if result.get("errors"):
            conn.execute(
                "UPDATE connector_instances SET status = 'error',"
                " last_error = ?, updated_at = ?"
                " WHERE tenant_id = ? AND instance_id = ?",
                (
                    "; ".join(
                        str(item.get("error") or "") for item in result["errors"]
                    )[:500],
                    _now(), tenant_id, instance_id,
                ),
            )
            conn.commit()
    if need_probe:
        probed = probe(
            conn, tenant_id=tenant_id, instance_id=instance_id,
            secret_key=secret_key, actor_id=actor_id,
        )
        if not probed.get("ok"):
            raise AppError(
                "CONNECTOR_EXECUTION_FAILED",
                message="连接器探测失败，不能启用",
                details={
                    "reason": "probe_failed",
                    "kind": kind,
                    "error": probed.get("error"),
                },
            )
    _audit(
        conn, action="connector.update", result="ok", tenant_id=tenant_id,
        instance_id=instance_id, actor_id=actor_id,
        detail={"kind": kind},
    )
    conn.commit()
    return _view(_instance(conn, tenant_id, instance_id))


def delete_instance(
    conn: sqlite3.Connection, *, tenant_id: str, instance_id: str,
) -> None:
    _instance(conn, tenant_id, instance_id)
    conn.execute(
        "DELETE FROM connector_bindings WHERE tenant_id = ?"
        " AND connector_instance_id = ?", (tenant_id, instance_id),
    )
    conn.execute(
        "DELETE FROM connector_tools WHERE tenant_id = ? AND instance_id = ?",
        (tenant_id, instance_id),
    )
    conn.execute(
        "DELETE FROM connector_instances WHERE tenant_id = ? AND instance_id = ?",
        (tenant_id, instance_id),
    )
    conn.commit()


def _required_fields(kind: str) -> tuple[str, ...]:
    return {
        "webhook": ("url",),
        "github": ("client_id", "client_secret"),
        "feishu": ("app_id", "app_secret"),
        "imap": ("host", "username", "password"),
    }.get(kind, ())


def _mcp_errors(config: dict[str, Any]) -> list[str]:
    """Validate the server map without exposing credentials."""
    servers = config.get("servers", config)
    if not isinstance(servers, dict) or not servers:
        return ["missing MCP server"]
    errors: list[str] = []
    for name, raw in servers.items():
        if name in ("auth", "headers"):
            continue
        if not isinstance(raw, dict):
            errors.append(f"{name}: server must be an object")
            continue
        transport = str(raw.get("type") or raw.get("transport") or "http")
        if transport == "http":
            if not str(raw.get("url") or "").strip():
                errors.append(f"{name}: url required")
        elif transport == "stdio":
            if not str(raw.get("command") or "").strip():
                errors.append(f"{name}: command required")
        else:
            errors.append(f"{name}: unsupported transport {transport}")
    return errors


def probe(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    instance_id: str,
    secret_key: str,
    timeout_seconds: float = 5.0,
    actor_id: str | None = None,
) -> dict[str, Any]:
    """Validate credentials; native adapters also discover tools remotely."""
    row = _instance(conn, tenant_id, instance_id)
    kind = str(row["kind"])
    config = tokens.load_config(row, secret_key, conn=conn)
    adapter = adapters.get_adapter(kind)
    now = _now()
    if adapter is not None:
        problems = adapter.validate_config(config)
        if problems:
            error_text = "missing/invalid config: " + ", ".join(problems)
            tokens.store_config(
                conn, tenant_id=tenant_id, instance_id=instance_id,
                config=config, secret_key=secret_key, status="error",
                error=error_text, last_probe_at=now,
            )
            _audit(
                conn, action="connector.probe", result="error",
                tenant_id=tenant_id, instance_id=instance_id, actor_id=actor_id,
                detail={"kind": kind, "mode": "remote_probe", "problems": problems},
            )
            conn.commit()
            result = _view(_instance(conn, tenant_id, instance_id))
            result["ok"] = False
            result["mode"] = "remote_probe"
            result["remoteChecked"] = False
            result["message"] = "本地配置不完整；未发起远端连接或认证"
            result["error"] = error_text
            return result
        from polyopus.domains.connectors import tool_catalog

        discovery = tool_catalog.discover_instance(
            conn, tenant_id=tenant_id, instance_id=instance_id,
            secret_key=secret_key, actor_id=actor_id,
        )
        conn.execute(
            "UPDATE connector_instances SET last_probe_at = ?, updated_at = ?"
            " WHERE tenant_id = ? AND instance_id = ?",
            (now, now, tenant_id, instance_id),
        )
        conn.commit()
        errors = discovery.get("errors") or []
        ok = not errors
        error_text = "; ".join(
            str(item.get("error") or "") for item in errors
        ) if errors else ""
        _audit(
            conn, action="connector.probe", result="ok" if ok else "error",
            tenant_id=tenant_id, instance_id=instance_id, actor_id=actor_id,
            detail={
                "kind": kind, "mode": "remote_probe",
                "tools": len(discovery.get("items") or []),
                "error": error_text[:200] if error_text else None,
            },
        )
        conn.commit()
        result = _view(_instance(conn, tenant_id, instance_id))
        result["ok"] = ok
        result["mode"] = "remote_probe"
        result["remoteChecked"] = True
        if ok:
            result["message"] = (
                f"远端连接与工具发现通过（{len(discovery.get('items') or [])} 个工具）"
            )
        else:
            result["message"] = "远端连接或工具发现失败"
            result["error"] = error_text
        assert timeout_seconds > 0
        return result

    if kind == "mcp":
        missing = _mcp_errors(config)
    elif kind == "webhook":
        missing = webhook.validate_config(config)
    else:
        missing = [key for key in _required_fields(kind)
                   if not config.get(key)]
    ok = not missing
    status = "active" if ok else "error"
    conn.execute(
        "UPDATE connector_instances SET status = ?, last_probe_at = ?,"
        " last_error = ?, updated_at = ?"
        " WHERE tenant_id = ? AND instance_id = ?",
        (
            status, now, "" if ok else "missing/invalid config: "
            + ", ".join(missing), now, tenant_id, instance_id,
        ),
    )
    conn.commit()
    _audit(
        conn, action="connector.probe", result="ok" if ok else "error",
        tenant_id=tenant_id, instance_id=instance_id, actor_id=actor_id,
        detail={"kind": kind, "mode": "local_validation"},
    )
    conn.commit()
    result = _view(_instance(conn, tenant_id, instance_id))
    result["ok"] = ok
    result["mode"] = "local_validation"
    result["remoteChecked"] = False
    if ok:
        credential_only = bool(result.get("credentialOnly"))
        result["message"] = (
            "本地配置校验通过；仅保存凭证，工具执行尚未接入；未发起远端连接或认证"
            if credential_only
            else "本地配置校验通过；未发起远端连接或认证"
        )
    else:
        result["message"] = "本地配置不完整；未发起远端连接或认证"
    if missing:
        result["error"] = f"missing config: {', '.join(missing)}"
    assert timeout_seconds > 0
    return result


def _oauth_instance(
    conn: sqlite3.Connection, *, tenant_id: str, kind: str,
    instance_id: str | None, owner_id: str | None,
) -> sqlite3.Row:
    if instance_id:
        row = _instance(conn, tenant_id, instance_id)
        if str(row["kind"]) != kind:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "instanceId", "reason": "kind_mismatch"},
            )
        if owner_id and str(row["owner_id"] or "") not in ("", owner_id):
            raise AppError("NOT_FOUND", details={"instanceId": instance_id})
        return row
    sql = (
        "SELECT * FROM connector_instances WHERE tenant_id = ? AND kind = ?"
        " AND config_enc IS NOT NULL"
    )
    params: list[object] = [tenant_id, kind]
    if owner_id:
        sql += " AND owner_id = ?"
        params.append(owner_id)
    sql += " ORDER BY updated_at DESC LIMIT 1"
    row = conn.execute(sql, params).fetchone()
    if row is None:
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "field": "instanceId", "reason": "instance_required",
                "kind": kind,
            },
        )
    return cast(sqlite3.Row, row)


def oauth_start(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    kind: str,
    secret_key: str,
    ttl_seconds: int = 600,
    instance_id: str | None = None,
    scopes: list[str] | None = None,
    redirect_uri: str | None = None,
    owner_id: str | None = None,
) -> dict[str, Any]:
    adapter = adapters.get_adapter(kind)
    if adapter is None or adapter.auth_kind != "oauth":
        raise AppError(
            "SERVICE_UNAVAILABLE",
            details={
                "reason": "oauth_not_supported",
                "kind": kind,
                "message": "该连接器不使用 OAuth2 授权。",
            },
        )
    _catalog(conn, kind)
    row = _oauth_instance(
        conn, tenant_id=tenant_id, kind=kind,
        instance_id=instance_id, owner_id=owner_id,
    )
    instance_id = str(row["instance_id"])
    config = tokens.load_config(row, secret_key, conn=conn)
    problems = adapter.validate_config(config)
    if problems:
        raise AppError(
            "CONNECTOR_INVALID_CREDENTIALS",
            message="OAuth 应用配置不完整",
            details={"kind": kind, "errors": problems},
        )
    scope_list = adapter.resolve_scopes(config, scopes)
    redirect = str(
        redirect_uri or config.get("redirect_uri")
        or config.get("redirectUri") or ""
    ).strip()
    if not redirect:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "redirectUri", "reason": "required"},
        )
    state_id = "os_" + secrets.token_hex(12)
    verifier = secrets.token_urlsafe(64)
    challenge = adapters.pkce_challenge(verifier)
    expires_at = _now() + max(60, ttl_seconds)
    authorize_url = adapter.build_authorize_url(
        config, state=state_id, redirect_uri=redirect,
        code_challenge=challenge, scopes=scope_list,
    )
    conn.execute(
        "INSERT INTO connector_oauth_states (tenant_id, state_id, connector_kind,"
        " instance_id, status, authorize_url, verifier_enc, user_code,"
        " expires_at, created_at, owner_id, redirect_uri, scopes)"
        " VALUES (?, ?, ?, ?, 'pending', ?, ?, '', ?, ?, ?, ?, ?)",
        (
            tenant_id, state_id, kind, instance_id, authorize_url,
            secretbox.encrypt(verifier, secret_key, purpose="connector"), expires_at, _now(),
            owner_id or str(row["owner_id"] or ""), redirect,
            " ".join(scope_list),
        ),
    )
    conn.commit()
    _audit(
        conn, action="connector.oauth_start", result="ok", tenant_id=tenant_id,
        instance_id=instance_id, actor_id=owner_id,
        detail={
            "kind": kind, "stateId": state_id, "scopes": scope_list,
            "redirectUri": redirect,
        },
    )
    conn.commit()
    return {
        "stateId": state_id,
        "kind": kind,
        "instanceId": instance_id,
        "status": "pending",
        "authorizeUrl": authorize_url,
        "expiresAt": expires_at,
        "redirectUri": redirect,
        "scopes": scope_list,
    }


def oauth_pending(
    conn: sqlite3.Connection, *, tenant_id: str, state_id: str,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM connector_oauth_states WHERE tenant_id = ? AND state_id = ?",
        (tenant_id, state_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"stateId": state_id})
    status = str(row["status"])
    if status == "pending" and int(row["expires_at"]) < _now():
        status = "expired"
        conn.execute(
            "UPDATE connector_oauth_states SET status = 'expired',"
            " finished_at = ? WHERE tenant_id = ? AND state_id = ?",
            (_now(), tenant_id, state_id),
        )
        conn.commit()
    return {
        "stateId": row["state_id"],
        "kind": row["connector_kind"],
        "instanceId": row["instance_id"],
        "status": status,
        "expiresAt": row["expires_at"],
        "redirectUri": row["redirect_uri"],
        "scopes": [
            item for item in str(row["scopes"] or "").split() if item
        ],
    }


def oauth_callback(
    conn: sqlite3.Connection, *, tenant_id: str, state_id: str,
    code: str = "",
    error: str | None = None,
    secret_key: str = "",
    actor_id: str | None = None,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM connector_oauth_states WHERE tenant_id = ? AND state_id = ?",
        (tenant_id, state_id),
    ).fetchone()
    if row is None:
        raise AppError(
            "CONNECTOR_OAUTH_STATE_INVALID",
            details={"reason": "not_found", "stateId": state_id},
        )
    now = _now()
    status = str(row["status"])
    owner = str(row["owner_id"] or "")
    if owner and actor_id and owner != actor_id:
        raise AppError(
            "CONNECTOR_OAUTH_STATE_INVALID",
            details={"reason": "owner_mismatch", "stateId": state_id},
        )
    if status == "pending" and int(row["expires_at"]) < now:
        conn.execute(
            "UPDATE connector_oauth_states SET status = 'expired',"
            " finished_at = ? WHERE tenant_id = ? AND state_id = ?",
            (now, tenant_id, state_id),
        )
        conn.commit()
        _audit(
            conn, action="connector.oauth_callback", result="error",
            tenant_id=tenant_id, instance_id=str(row["instance_id"] or ""),
            actor_id=actor_id, detail={"reason": "state_expired"},
        )
        conn.commit()
        raise AppError(
            "CONNECTOR_OAUTH_STATE_INVALID",
            details={"reason": "expired", "stateId": state_id},
        )
    if status != "pending":
        raise AppError(
            "CONNECTOR_OAUTH_STATE_INVALID",
            details={"reason": "already_used", "status": status},
        )
    instance_id = str(row["instance_id"] or "")
    if error:
        conn.execute(
            "UPDATE connector_oauth_states SET status = 'denied',"
            " finished_at = ? WHERE tenant_id = ? AND state_id = ?",
            (now, tenant_id, state_id),
        )
        conn.commit()
        _audit(
            conn, action="connector.oauth_callback", result="error",
            tenant_id=tenant_id, instance_id=instance_id, actor_id=actor_id,
            detail={"reason": "provider_denied", "providerError": error[:120]},
        )
        conn.commit()
        raise AppError(
            "CONNECTOR_OAUTH_DENIED",
            details={"reason": error[:120], "stateId": state_id},
        )
    if not code:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "code", "reason": "required"},
        )
    if not instance_id:
        raise AppError(
            "CONNECTOR_OAUTH_STATE_INVALID",
            details={"reason": "instance_missing", "stateId": state_id},
        )
    instance = _instance(conn, tenant_id, instance_id)
    kind = str(instance["kind"])
    if kind != str(row["connector_kind"]):
        raise AppError(
            "CONNECTOR_OAUTH_STATE_INVALID",
            details={"reason": "kind_mismatch", "stateId": state_id},
        )
    adapter = adapters.get_adapter(kind)
    if adapter is None or adapter.auth_kind != "oauth":
        raise AppError(
            "CONNECTOR_OAUTH_STATE_INVALID",
            details={"reason": "unsupported_kind", "kind": kind},
        )
    config = tokens.load_config(instance, secret_key, conn=conn)
    try:
        verifier = secretbox.decrypt(str(row["verifier_enc"] or ""), secret_key, purpose="connector")
    except ValueError as exc:
        raise AppError(
            "CONNECTOR_OAUTH_STATE_INVALID",
            details={"reason": "verifier_invalid", "stateId": state_id},
        ) from exc
    try:
        exchanged = adapter.exchange_code(
            config, code=code,
            redirect_uri=str(row["redirect_uri"] or ""),
            code_verifier=verifier,
        )
    except AppError as exc:
        conn.execute(
            "UPDATE connector_oauth_states SET status = 'error',"
            " finished_at = ? WHERE tenant_id = ? AND state_id = ?",
            (now, tenant_id, state_id),
        )
        conn.commit()
        _audit(
            conn, action="connector.oauth_callback", result="error",
            tenant_id=tenant_id, instance_id=instance_id, actor_id=actor_id,
            detail={"reason": "token_exchange_failed", "errorCode": exc.code},
        )
        conn.commit()
        raise
    new_config = tokens.apply_tokens(
        config, exchanged, requested_scope=str(row["scopes"] or ""),
    )
    current_status = str(instance["status"] or "")
    next_status = "disabled" if current_status == "disabled" else "pending"
    tokens.store_config(
        conn, tenant_id=tenant_id, instance_id=instance_id,
        config=new_config, secret_key=secret_key, status=next_status,
        error="", scopes=str(new_config.get("scope") or ""),
        authorized_at=new_config.get("authorized_at"),
        expires_at=new_config.get("expires_at"),
    )
    conn.execute(
        "UPDATE connector_oauth_states SET status = 'authorized',"
        " finished_at = ? WHERE tenant_id = ? AND state_id = ?",
        (now, tenant_id, state_id),
    )
    conn.commit()
    _audit(
        conn, action="connector.oauth_callback", result="ok",
        tenant_id=tenant_id, instance_id=instance_id, actor_id=actor_id,
        detail={
            "kind": kind, "stateId": state_id,
            "scope": new_config.get("scope") or "",
            "expiresAt": new_config.get("expires_at"),
        },
    )
    conn.commit()
    from polyopus.domains.connectors import tool_catalog

    discovery = tool_catalog.discover_instance(
        conn, tenant_id=tenant_id, instance_id=instance_id,
        secret_key=secret_key, actor_id=actor_id,
    )
    view = _view(_instance(conn, tenant_id, instance_id))
    errors = discovery.get("errors") or []
    return {
        "ok": not errors and view["status"] == "active",
        "stateId": state_id,
        "status": "authorized",
        "kind": kind,
        "instanceId": instance_id,
        "instanceStatus": view["status"],
        "toolsCount": view["toolsCount"],
        "instance": view,
        "tools": discovery.get("items") or [],
        "errors": errors,
    }


def oauth_refresh(
    conn: sqlite3.Connection, *, tenant_id: str, instance_id: str,
    secret_key: str, actor_id: str | None = None,
) -> dict[str, Any]:
    row = _instance(conn, tenant_id, instance_id)
    adapter = adapters.get_adapter(str(row["kind"]))
    if adapter is None or adapter.auth_kind != "oauth":
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "not_oauth", "kind": str(row["kind"])},
        )
    config, _refreshed = tokens.ensure_fresh_config(
        conn, tenant_id=tenant_id, instance_id=instance_id,
        secret_key=secret_key, force=True, actor_id=actor_id,
    )
    return {
        **_view(_instance(conn, tenant_id, instance_id)),
        "refreshed": True,
        "expiresAt": config.get("expires_at"),
    }


def oauth_revoke(
    conn: sqlite3.Connection, *, tenant_id: str, instance_id: str,
    secret_key: str, actor_id: str | None = None,
) -> dict[str, Any]:
    row = _instance(conn, tenant_id, instance_id)
    kind = str(row["kind"])
    adapter = adapters.get_adapter(kind)
    if adapter is None or adapter.auth_kind != "oauth":
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "not_oauth", "kind": kind},
        )
    config = tokens.load_config(row, secret_key, conn=conn)
    token = str(config.get("access_token") or "")
    try:
        remote = adapter.revoke_token(config, token) if token else {
            "revoked": False, "remote": False,
        }
    except AppError as exc:
        _audit(
            conn, action="connector.oauth_revoke", result="error",
            tenant_id=tenant_id, instance_id=instance_id, actor_id=actor_id,
            detail={"kind": kind, "reason": "remote_revoke_failed",
                    "errorCode": exc.code},
        )
        conn.commit()
        raise
    cleaned = tokens.clear_tokens(config)
    tokens.store_config(
        conn, tenant_id=tenant_id, instance_id=instance_id,
        config=cleaned, secret_key=secret_key, status="expired",
        error="oauth_revoked", account="", last_refresh_at=None,
        clear_auth=True,
    )
    conn.execute(
        "DELETE FROM connector_tools WHERE tenant_id = ? AND instance_id = ?",
        (tenant_id, instance_id),
    )
    conn.execute(
        "UPDATE connector_instances SET tools_count = 0, last_probe_at = NULL,"
        " last_discover_at = NULL, updated_at = ?"
        " WHERE tenant_id = ? AND instance_id = ?",
        (_now(), tenant_id, instance_id),
    )
    conn.commit()
    _audit(
        conn, action="connector.oauth_revoke", result="ok",
        tenant_id=tenant_id, instance_id=instance_id, actor_id=actor_id,
        detail={
            "kind": kind,
            "remoteRevoked": bool(remote.get("remote")),
        },
    )
    conn.commit()
    view = _view(_instance(conn, tenant_id, instance_id))
    return {
        **view,
        "revoked": bool(remote.get("revoked")),
        "remoteRevoked": bool(remote.get("remote")),
    }

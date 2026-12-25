"""Connectors: catalog, encrypted instances, remote probes and OAuth2 (D-07)."""

# ruff: noqa: F401 - compatibility facade re-exports catalog helpers

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from typing import Any, cast

from polyopus.domains.audit import service as audit
from polyopus.domains.connectors import adapters, oauth_generic, openapi, tokens, webhook
from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.security import egress, secretbox

from .catalog import (
    _BY_KIND,
    CATALOG,
    _audit,
    _catalog,
    _catalog_fields,
    _native_entry,
    _now,
    ensure_catalog,
)
from .catalog import (
    list_catalog as list_catalog,
)

TENANT = "default"


def _view(row: sqlite3.Row) -> dict[str, Any]:
    kind = str(row["kind"])
    meta = _BY_KIND.get(kind, {})
    adapter = adapters.get_adapter(kind)
    oauth_like = (
        (adapter is not None and adapter.auth_kind == "oauth")
        or str(row["auth_kind"] or "") == "oauth2"
    )
    supported = bool(meta.get("executionSupported", False))
    status = str(row["status"])
    configured = bool(row["config_enc"])
    authorized_at = row["auth_authorized_at"]
    expires_at = row["auth_expires_at"]
    last_error = str(row["last_error"] or "")
    token_expired = bool(
        expires_at is not None and int(expires_at) <= _now()
    )
    if oauth_like:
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
        and (not oauth_like or bool(authorized_at))
    )
    execution_reason: str | None = None
    if not supported:
        execution_reason = meta.get("executionReason")
    elif status == "error":
        execution_reason = last_error or "probe_failed"
    elif token_expired:
        execution_reason = "token_expired"
    elif oauth_like and not authorized_at:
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


def import_openapi(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    owner_id: str,
    url: str | None = None,
    spec: dict[str, Any] | None = None,
    auth: dict[str, Any] | None = None,
    name: str | None = None,
    base_url: str | None = None,
    allow_private_network: bool = False,
    shared: bool | None = None,
    default_open: bool | None = None,
    secret_key: str,
    actor_id: str | None = None,
) -> dict[str, Any]:
    """G-CAP-03: import an OpenAPI/Swagger document as callable tools.

    Creates (or refreshes by display name) one ``openapi`` connector instance,
    stores each operation in ``connector_tools`` and registers a global
    ``tools`` row with ``source='openapi'`` so experts can opt into it.
    Secrets live only inside the connector's encrypted config.
    """
    from polyopus.domains.connectors import tool_catalog
    from polyopus.domains.tools import service as tools_service

    warnings: list[str] = []
    auth_raw = auth if isinstance(auth, dict) else {}
    if auth is not None and not isinstance(auth, dict):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "auth", "reason": "object_required"},
        )
    requested_auth_type = str(
        auth_raw.get("type") or auth_raw.get("kind")
        or auth_raw.get("scheme") or ""
    ).strip().lower()
    try:
        normalized_auth = openapi.normalize_auth(auth or {})
    except AppError:
        if requested_auth_type not in ("oauth2", "oauth"):
            raise
        # OAuth2 endpoints may be supplied by the OpenAPI security scheme;
        # finish validation once the spec has been fetched.
        normalized_auth = {}
    allow_private = bool(
        allow_private_network
        or normalized_auth.get("allowPrivateNetwork")
        or auth_raw.get("allowPrivateNetwork")
        or auth_raw.get("allow_private_network")
    )
    url_text = str(url or "").strip()
    spec_url = url_text or None
    override_base = str(
        base_url or auth_raw.get("baseUrl") or auth_raw.get("base_url") or ""
    ).strip()
    if spec is not None and spec_url:
        warnings.append("同时提供 url 与 spec，已使用内联 spec")
    if spec is None:
        if not spec_url:
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": "url", "reason": "url_or_spec_required",
                },
            )
        spec_doc = openapi.fetch_spec(
            spec_url, auth=normalized_auth, allow_private=allow_private,
        )
    else:
        if not isinstance(spec, dict):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "spec", "reason": "object_required"},
            )
        try:
            inline_size = len(json.dumps(
                spec, ensure_ascii=False, default=str,
            ).encode("utf-8"))
        except (TypeError, ValueError):
            inline_size = 0
        if inline_size > openapi.MAX_SPEC_BYTES:
            raise AppError(
                "OPENAPI_IMPORT_FAILED",
                message=f"OpenAPI 文档超过 {openapi.MAX_SPEC_BYTES} 字节上限",
                details={"reason": "spec_too_large"},
            )
        spec_doc = spec
    oauth_defaults = openapi.oauth2_scheme_defaults(spec_doc)
    if oauth_defaults and requested_auth_type in ("oauth2", "oauth"):
        merged_auth = {**oauth_defaults, **auth_raw}
        if not auth_raw.get("scopes") and not auth_raw.get("scope"):
            merged_auth["scopes"] = oauth_defaults.get("scopes", [])
        normalized_auth = openapi.normalize_auth(merged_auth)
    elif not normalized_auth and auth is not None:
        normalized_auth = openapi.normalize_auth(auth_raw)
    if oauth_defaults and requested_auth_type not in ("oauth2", "oauth"):
        warnings.append(
            "OpenAPI 文档声明 OAuth2 安全方案；配置 auth.type=oauth2 与 "
            "clientId/clientSecret 后可通过 /connectors/oauth/start 交互授权"
        )
    plan = openapi.import_plan(
        spec_doc,
        spec_url=spec_url,
        base_url=override_base or None,
        warnings=warnings,
        auth=normalized_auth,
        allow_private=allow_private,
    )
    resolved_base = str(plan["baseUrl"] or "").strip().rstrip("/")
    if not resolved_base:
        raise AppError(
            "OPENAPI_SPEC_INVALID",
            message="OpenAPI 文档缺少 servers/baseUrl，且请求未提供 baseUrl",
            details={"reason": "base_url_required"},
        )
    try:
        egress.validate_url(
            resolved_base,
            field="baseUrl",
            resolve=False,
            require_https=None,
            allow_private=allow_private,
        )
    except AppError as exc:
        details = dict(exc.details)
        details.setdefault("field", "baseUrl")
        if override_base:
            raise AppError(
                "VALIDATION_FAILED", message=exc.message, details=details,
            ) from exc
        raise AppError(
            "OPENAPI_SPEC_INVALID",
            message="OpenAPI servers URL 无效",
            details={**details, "reason": details.get("reason") or "base_url_invalid"},
        ) from exc
    timeout_seconds = openapi.timeout_of({"auth": normalized_auth})
    spec_hash = openapi.spec_digest(spec_doc)
    operations_meta: dict[str, dict[str, Any]] = {}
    for item in plan["operations"]:
        operations_meta[item["tool_name"]] = {
            **item["operation"],
            "risk": item["risk"],
            "sideEffects": item["side_effects"],
            "description": item["description"],
        }
    config = {
        "baseUrl": resolved_base,
        "auth": normalized_auth,
        "allowPrivateNetwork": allow_private,
        "timeoutSeconds": timeout_seconds,
        "title": plan["title"],
        "specVersion": plan["version"],
        "specHash": spec_hash,
        "operations": operations_meta,
    }
    problems = openapi.validate_config(config)
    if problems:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "config", "errors": problems},
        )
    display_name = str(name or plan["title"] or "OpenAPI").strip()[:120]
    if not display_name:
        display_name = "OpenAPI"
    if normalized_auth.get("type") == "oauth2":
        auth_kind = "oauth2"
    elif (
        normalized_auth.get("type") not in (None, "none")
        or normalized_auth.get("headers")
    ):
        auth_kind = "token"
    else:
        auth_kind = "none"
    now = _now()
    existing = conn.execute(
        "SELECT * FROM connector_instances WHERE tenant_id = ?"
        " AND owner_id = ? AND display_name = ?",
        (tenant_id, owner_id, display_name),
    ).fetchone()
    preserve_tokens = False
    old_keys: list[str] = []
    if existing is not None:
        if str(existing["kind"]) != "openapi":
            raise AppError(
                "CONFLICT", details={"reason": "connector_name_taken"},
            )
        instance_id = str(existing["instance_id"])
        old_config = tokens.load_config(existing, secret_key, conn=conn)
        raw_old_auth = old_config.get("auth")
        old_auth: dict[str, Any] = (
            raw_old_auth if isinstance(raw_old_auth, dict) else {}
        )
        if (
            normalized_auth.get("type") == "oauth2"
            and str(old_auth.get("type") or "") == "oauth2"
            and old_auth.get("clientId") == normalized_auth.get("clientId")
            and old_auth.get("authorizeUrl") == normalized_auth.get("authorizeUrl")
            and old_auth.get("tokenUrl") == normalized_auth.get("tokenUrl")
            and old_config.get("access_token")
        ):
            preserve_tokens = True
            for field in tokens.TOKEN_FIELDS:
                if field in old_config:
                    config[field] = old_config[field]
        old_keys = [
            str(row["tool_key"]) for row in conn.execute(
                "SELECT tool_key FROM connector_tools"
                " WHERE tenant_id = ? AND instance_id = ?",
                (tenant_id, instance_id),
            ).fetchall()
        ]
    else:
        instance_id = openapi.new_instance_id()
    encrypted = tokens.encrypt_config(config, secret_key)
    new_keys = [
        tool_catalog._tool_key(
            instance_id, "openapi", item["tool_name"], kind="openapi",
        )
        for item in plan["operations"]
    ]
    version = f"openapi-{plan['version']}"
    try:
        with transaction(conn):
            if existing is None:
                conn.execute(
                    "INSERT INTO connector_instances (tenant_id, instance_id,"
                    " kind, display_name, config_enc, auth_kind, status,"
                    " owner_id, shared, default_open, tools_count, created_at,"
                    " updated_at) VALUES (?, ?, 'openapi', ?, ?, ?, 'active',"
                    " ?, ?, ?, ?, ?, ?)",
                    (
                        tenant_id, instance_id, display_name, encrypted,
                        auth_kind, owner_id, int(bool(shared)),
                        int(bool(default_open)), len(new_keys), now, now,
                    ),
                )
            else:
                updates = [
                    "config_enc = ?", "auth_kind = ?", "status = 'active'",
                    "tools_count = ?", "last_error = ''",
                    "last_discover_at = ?", "updated_at = ?",
                    "version = version + 1",
                ]
                params: list[object] = [
                    encrypted, auth_kind, len(new_keys), now, now,
                ]
                if shared is not None:
                    updates.append("shared = ?")
                    params.append(int(bool(shared)))
                if default_open is not None:
                    updates.append("default_open = ?")
                    params.append(int(bool(default_open)))
                if not preserve_tokens:
                    updates.extend([
                        "auth_authorized_at = NULL",
                        "auth_expires_at = NULL", "auth_scopes = ''",
                    ])
                params.extend([tenant_id, instance_id])
                conn.execute(
                    f"UPDATE connector_instances SET {', '.join(updates)}"
                    " WHERE tenant_id = ? AND instance_id = ?",
                    params,
                )
                conn.execute(
                    "DELETE FROM connector_tools WHERE tenant_id = ?"
                    " AND instance_id = ?", (tenant_id, instance_id),
                )
                stale = sorted(set(old_keys) - set(new_keys))
                for key in stale:
                    conn.execute(
                        "DELETE FROM tools WHERE tool_key = ? AND source = 'openapi'",
                        (key,),
                    )
                    conn.execute(
                        "DELETE FROM tool_settings WHERE tool_key = ?", (key,),
                    )
            for item, key in zip(plan["operations"], new_keys, strict=True):
                wire = tool_catalog._wire_name(
                    key, "openapi", item["tool_name"], kind="openapi",
                )
                conn.execute(
                    "INSERT INTO connector_tools (tenant_id, instance_id,"
                    " server, tool_name, wire_name, tool_key, description,"
                    " input_schema_json, enabled, discovered_at, updated_at)"
                    " VALUES (?, ?, 'openapi', ?, ?, ?, ?, ?, 1, ?, ?)",
                    (
                        tenant_id, instance_id, item["tool_name"], wire, key,
                        item["description"],
                        json.dumps(item["input_schema"], ensure_ascii=False),
                        now, now,
                    ),
                )
                spec_json = {
                    "name": item["tool_name"],
                    "description": item["description"],
                    "inputSchema": item["input_schema"],
                    "outputSchema": None,
                    "renderer": "default",
                    "risk": item["risk"],
                    "sideEffects": item["side_effects"],
                    "idempotent": item["idempotent"],
                    "scopes": [],
                    "cacheTtlSeconds": item["cache_ttl_seconds"],
                    "rateLimitPerMinute": item["rate_limit_per_minute"],
                    "costMicros": item["cost_micros"],
                    "connectorInstanceId": instance_id,
                    "openapi": {
                        "method": item["operation"]["method"],
                        "path": item["operation"]["path"],
                        "operationId": item["operation"]["operationId"],
                    },
                }
                conn.execute(
                    "INSERT INTO tools (tool_key, source, version, spec_json,"
                    " enabled_global, created_at, updated_at)"
                    " VALUES (?, 'openapi', ?, ?, 1, ?, ?)"
                    " ON CONFLICT(tool_key) DO UPDATE SET"
                    " source = 'openapi', version = excluded.version,"
                    " spec_json = excluded.spec_json,"
                    " updated_at = excluded.updated_at",
                    (
                        key, version,
                        json.dumps(spec_json, ensure_ascii=False), now, now,
                    ),
                )
            _audit(
                conn, action="connector.openapi_import", result="ok",
                tenant_id=tenant_id, instance_id=instance_id,
                actor_id=actor_id or owner_id,
                detail={
                    "kind": "openapi",
                    "displayName": display_name,
                    "tools": len(new_keys),
                    "warnings": len(warnings),
                    "specVersion": plan["version"],
                    "authType": normalized_auth.get("type", "none"),
                },
            )
    except sqlite3.IntegrityError as exc:
        raise AppError(
            "CONFLICT", details={"reason": "connector_name_taken"},
        ) from exc
    tool_views: list[dict[str, Any]] = []
    for key in new_keys:
        row = conn.execute(
            "SELECT * FROM tools WHERE tool_key = ?", (key,),
        ).fetchone()
        if row is not None:
            tool_views.append(tools_service._view(row))
    return {
        "instanceId": instance_id,
        "tools": tool_views,
        "warnings": warnings,
    }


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
        if kind == "openapi":
            updates.extend(["last_error = ''"])
            if status is None:
                updates.append("status = ?")
                params.append("active")
        else:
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
    row = _instance(conn, tenant_id, instance_id)
    keys = [
        str(item[0]) for item in conn.execute(
            "SELECT tool_key FROM connector_tools"
            " WHERE tenant_id = ? AND instance_id = ?",
            (tenant_id, instance_id),
        ).fetchall()
    ]
    with transaction(conn):
        conn.execute(
            "DELETE FROM connector_bindings WHERE tenant_id = ?"
            " AND connector_instance_id = ?", (tenant_id, instance_id),
        )
        conn.execute(
            "DELETE FROM connector_tools WHERE tenant_id = ? AND instance_id = ?",
            (tenant_id, instance_id),
        )
        if str(row["kind"]) == "openapi":
            for key in keys:
                conn.execute(
                    "DELETE FROM tools WHERE tool_key = ? AND source = 'openapi'",
                    (key,),
                )
                conn.execute(
                    "DELETE FROM tool_settings WHERE tool_key = ?", (key,),
                )
        conn.execute(
            "DELETE FROM connector_instances WHERE tenant_id = ? AND instance_id = ?",
            (tenant_id, instance_id),
        )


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
    elif kind == "openapi":
        missing = openapi.validate_config(config)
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
    if (
        (adapter is not None and adapter.auth_kind != "oauth")
        or (adapter is None and kind != "openapi")
    ):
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
    generic_oauth = (
        adapter is None
        and (
            str(row["auth_kind"] or "") == "oauth2"
            or oauth_generic.is_oauth2_config(config)
        )
    )
    if adapter is None and not generic_oauth:
        raise AppError(
            "SERVICE_UNAVAILABLE",
            details={
                "reason": "oauth_not_supported",
                "kind": kind,
                "message": "该连接器不使用 OAuth2 授权。",
            },
        )
    if adapter is not None:
        problems = adapter.validate_config(config)
    else:
        problems = oauth_generic.validate_config(config)
    if problems:
        raise AppError(
            "CONNECTOR_INVALID_CREDENTIALS",
            message="OAuth 应用配置不完整",
            details={"kind": kind, "errors": problems},
        )
    scope_list = (
        adapter.resolve_scopes(config, scopes)
        if adapter is not None else
        oauth_generic.resolve_scopes(config, scopes)
    )
    redirect = str(
        redirect_uri or config.get("redirect_uri")
        or config.get("redirectUri") or ""
    ).strip()
    if not redirect:
        raw_auth_cfg = config.get("auth")
        auth_cfg: dict[str, Any] = (
            raw_auth_cfg if isinstance(raw_auth_cfg, dict) else {}
        )
        redirect = str(
            auth_cfg.get("redirect_uri") or auth_cfg.get("redirectUri") or ""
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
    authorize_url = (
        adapter.build_authorize_url(
            config, state=state_id, redirect_uri=redirect,
            code_challenge=challenge, scopes=scope_list,
        )
        if adapter is not None else
        oauth_generic.build_authorize_url(
            config, state=state_id, redirect_uri=redirect,
            code_challenge=challenge, scopes=scope_list,
        )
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
    config = tokens.load_config(instance, secret_key, conn=conn)
    native_oauth = adapter is not None and adapter.auth_kind == "oauth"
    generic_oauth = (
        adapter is None
        and (
            str(instance["auth_kind"] or "") == "oauth2"
            or oauth_generic.is_oauth2_config(config)
        )
    )
    if not native_oauth and not generic_oauth:
        raise AppError(
            "CONNECTOR_OAUTH_STATE_INVALID",
            details={"reason": "unsupported_kind", "kind": kind},
        )
    try:
        verifier = secretbox.decrypt(str(row["verifier_enc"] or ""), secret_key, purpose="connector")
    except ValueError as exc:
        raise AppError(
            "CONNECTOR_OAUTH_STATE_INVALID",
            details={"reason": "verifier_invalid", "stateId": state_id},
        ) from exc
    try:
        exchanged = (
            adapter.exchange_code(
                config, code=code,
                redirect_uri=str(row["redirect_uri"] or ""),
                code_verifier=verifier,
            )
            if adapter is not None else
            oauth_generic.exchange_code(
                config, code=code,
                redirect_uri=str(row["redirect_uri"] or ""),
                code_verifier=verifier,
            )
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
    next_status = (
        "disabled" if current_status == "disabled"
        else ("pending" if adapter is not None else "active")
    )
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
    kind = str(row["kind"])
    adapter = adapters.get_adapter(kind)
    config = tokens.load_config(row, secret_key, conn=conn)
    generic_oauth = (
        adapter is None
        and (
            str(row["auth_kind"] or "") == "oauth2"
            or oauth_generic.is_oauth2_config(config)
        )
    )
    if not ((adapter is not None and adapter.auth_kind == "oauth") or generic_oauth):
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "not_oauth", "kind": kind},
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
    config = tokens.load_config(row, secret_key, conn=conn)
    native_oauth = adapter is not None and adapter.auth_kind == "oauth"
    generic_oauth = (
        adapter is None
        and (
            str(row["auth_kind"] or "") == "oauth2"
            or oauth_generic.is_oauth2_config(config)
        )
    )
    if not native_oauth and not generic_oauth:
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "not_oauth", "kind": kind},
        )
    token = str(config.get("access_token") or "")
    try:
        if token and adapter is not None:
            remote = adapter.revoke_token(config, token)
        elif token:
            remote = oauth_generic.revoke_token(config, token)
        else:
            remote = {"revoked": False, "remote": False}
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

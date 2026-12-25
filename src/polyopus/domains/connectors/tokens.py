"""Encrypted connector config + OAuth token lifecycle helpers (D-07)."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, cast

from polyopus.domains.audit import service as audit
from polyopus.domains.connectors import adapters, oauth_generic
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

TOKEN_FIELDS = (
    "access_token", "refresh_token", "token_type", "scope",
    "expires_at", "authorized_at",
)
_UNSET = object()


def load_config(
    row: sqlite3.Row,
    secret_key: str,
    *,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    raw = row["config_enc"]
    if not raw:
        return {}
    try:
        plain, migrated = secretbox.decrypt_migrate(
            str(raw), secret_key, purpose="connector",
        )
    except (ValueError, TypeError, json.JSONDecodeError):
        return {}
    if migrated is not None and conn is not None:
        keys = set(row.keys()) if hasattr(row, "keys") else set()
        if {"tenant_id", "instance_id"} <= keys:
            conn.execute(
                "UPDATE connector_instances SET config_enc = ?, updated_at = ?"
                " WHERE tenant_id = ? AND instance_id = ?",
                (
                    migrated, int(time.time()), str(row["tenant_id"]),
                    str(row["instance_id"]),
                ),
            )
            conn.commit()
    try:
        parsed = json.loads(plain)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def encrypt_config(config: dict[str, Any], secret_key: str) -> str:
    return secretbox.encrypt(
        json.dumps(config, ensure_ascii=False), secret_key,
        purpose="connector",
    )


def _identity(adapter: adapters.ConnectorAdapter, config: dict[str, Any]) -> str:
    return f"{adapter.client_id(config)}|{adapter.client_secret(config)}"


def merge_config(
    kind: str,
    existing: dict[str, Any],
    incoming: dict[str, Any],
) -> dict[str, Any]:
    """Merge a partial write-only config update without dropping OAuth state."""
    merged = {**existing, **incoming}
    adapter = adapters.get_adapter(kind)
    if adapter is None or adapter.auth_kind != "oauth":
        return merged
    if not any(key in incoming for key in TOKEN_FIELDS):
        old_identity = _identity(adapter, existing)
        new_identity = _identity(adapter, merged)
        if old_identity != new_identity:
            for key in TOKEN_FIELDS:
                merged.pop(key, None)
        else:
            for key in TOKEN_FIELDS:
                if key in existing:
                    merged[key] = existing[key]
    return merged


def token_expires_at(config: dict[str, Any]) -> int | None:
    raw = config.get("expires_at")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def apply_tokens(
    config: dict[str, Any],
    tokens: dict[str, Any],
    *,
    requested_scope: str = "",
) -> dict[str, Any]:
    now = int(time.time())
    updated = dict(config)
    updated["access_token"] = str(tokens.get("access_token") or "")
    refresh = str(tokens.get("refresh_token") or "").strip()
    if refresh:
        updated["refresh_token"] = refresh
    updated["token_type"] = str(tokens.get("token_type") or "Bearer")
    scope = str(tokens.get("scope") or "").strip() or requested_scope
    if not scope:
        scope = str(config.get("scope") or "").strip()
    if scope:
        updated["scope"] = scope
    expires = tokens.get("expires_at")
    updated["expires_at"] = int(expires) if expires is not None else None
    updated["authorized_at"] = now
    return updated


def clear_tokens(config: dict[str, Any]) -> dict[str, Any]:
    cleaned = dict(config)
    for key in TOKEN_FIELDS:
        cleaned.pop(key, None)
    return cleaned


def store_config(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    instance_id: str,
    config: dict[str, Any],
    secret_key: str,
    status: str | None = None,
    error: str | None = None,
    account: str | None = None,
    scopes: str | None = None,
    authorized_at: Any = _UNSET,
    expires_at: Any = _UNSET,
    last_refresh_at: Any = _UNSET,
    last_discover_at: Any = _UNSET,
    last_probe_at: Any = _UNSET,
    clear_auth: bool = False,
) -> None:
    now = int(time.time())
    updates = ["config_enc = ?", "updated_at = ?", "version = version + 1"]
    params: list[object] = [
        encrypt_config(config, secret_key), now,
    ]
    if status is not None:
        updates.append("status = ?")
        params.append(status)
    if error is not None:
        updates.append("last_error = ?")
        params.append(str(error)[:500])
    if account is not None:
        updates.append("auth_account = ?")
        params.append(str(account)[:200])
    if scopes is not None:
        updates.append("auth_scopes = ?")
        params.append(str(scopes)[:1000])
    if clear_auth:
        updates.extend([
            "auth_authorized_at = NULL", "auth_expires_at = NULL",
            "auth_scopes = ''",
        ])
    else:
        if authorized_at is not _UNSET:
            updates.append("auth_authorized_at = ?")
            params.append(
                int(authorized_at) if authorized_at is not None else None,
            )
        elif "authorized_at" in config:
            updates.append("auth_authorized_at = ?")
            raw = config.get("authorized_at")
            params.append(int(raw) if raw is not None else None)
        if expires_at is not _UNSET:
            updates.append("auth_expires_at = ?")
            params.append(int(expires_at) if expires_at is not None else None)
        elif "expires_at" in config:
            updates.append("auth_expires_at = ?")
            raw = config.get("expires_at")
            params.append(int(raw) if raw is not None else None)
    if last_refresh_at is not _UNSET:
        updates.append("last_refresh_at = ?")
        params.append(
            int(last_refresh_at) if last_refresh_at is not None else None,
        )
    if last_discover_at is not _UNSET:
        updates.append("last_discover_at = ?")
        params.append(
            int(last_discover_at) if last_discover_at is not None else None,
        )
    if last_probe_at is not _UNSET:
        updates.append("last_probe_at = ?")
        params.append(
            int(last_probe_at) if last_probe_at is not None else None,
        )
    params.extend([tenant_id, instance_id])
    conn.execute(
        f"UPDATE connector_instances SET {', '.join(updates)}"
        " WHERE tenant_id = ? AND instance_id = ?",
        params,
    )
    conn.commit()


def ensure_fresh_config(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    instance_id: str,
    secret_key: str,
    force: bool = False,
    actor_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Return a config with a valid OAuth access token, refreshing if needed."""
    row = conn.execute(
        "SELECT * FROM connector_instances WHERE tenant_id = ? AND instance_id = ?",
        (tenant_id, instance_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"instanceId": instance_id})
    row = cast(sqlite3.Row, row)
    kind = str(row["kind"])
    config = load_config(row, secret_key, conn=conn)
    adapter = adapters.get_adapter(kind)
    native_oauth = adapter is not None and adapter.auth_kind == "oauth"
    generic_oauth = (
        adapter is None
        and (
            str(row["auth_kind"] or "") == "oauth2"
            or oauth_generic.is_oauth2_config(config)
        )
    )
    if not native_oauth and not generic_oauth:
        return config, False
    if not config.get("access_token"):
        raise AppError(
            "CONNECTOR_INVALID_CREDENTIALS",
            message="连接器尚未完成 OAuth 授权",
            details={"reason": "authorization_required", "kind": kind},
        )
    expires_raw = row["auth_expires_at"]
    expires = (
        int(expires_raw) if expires_raw is not None
        else token_expires_at(config)
    )
    now = int(time.time())
    needs_refresh = force or (
        expires is not None and expires <= now + 60
    )
    if not needs_refresh:
        return config, False
    refresh_token = str(config.get("refresh_token") or "").strip()
    if not refresh_token:
        if expires is not None and expires <= now:
            store_config(
                conn, tenant_id=tenant_id, instance_id=instance_id,
                config=config, secret_key=secret_key, status="expired",
                error="token_expired",
            )
            audit.record(
                conn, action="connector.oauth_refresh", result="error",
                tenant_id=tenant_id, actor_id=actor_id,
                resource_type="connector", resource_id=instance_id,
                detail={"kind": kind, "reason": "token_expired", "auto": not force},
            )
            conn.commit()
            raise AppError(
                "CONNECTOR_INVALID_CREDENTIALS",
                message="访问令牌已过期且没有 refresh token，请重新授权",
                details={"reason": "token_expired", "kind": kind},
            )
        if force:
            raise AppError(
                "CONNECTOR_INVALID_CREDENTIALS",
                message="没有可用的 refresh token",
                details={"reason": "refresh_not_available", "kind": kind},
            )
        return config, False
    try:
        tokens = (
            adapter.refresh_access_token(config, refresh_token)
            if adapter is not None else
            oauth_generic.refresh_access_token(config, refresh_token)
        )
    except AppError as exc:
        status = (
            "expired"
            if exc.code == "CONNECTOR_INVALID_CREDENTIALS" else "error"
        )
        store_config(
            conn, tenant_id=tenant_id, instance_id=instance_id,
            config=config, secret_key=secret_key, status=status,
            error=exc.message or exc.code,
        )
        audit.record(
            conn, action="connector.oauth_refresh", result="error",
            tenant_id=tenant_id, actor_id=actor_id,
            resource_type="connector", resource_id=instance_id,
            detail={
                "kind": kind, "reason": "refresh_failed",
                "errorCode": exc.code, "auto": not force,
            },
        )
        conn.commit()
        raise
    new_config = apply_tokens(
        config, tokens, requested_scope=str(config.get("scope") or ""),
    )
    new_status = "disabled" if str(row["status"] or "") == "disabled" else "active"
    store_config(
        conn, tenant_id=tenant_id, instance_id=instance_id,
        config=new_config, secret_key=secret_key, status=new_status,
        error="", scopes=str(new_config.get("scope") or ""),
        last_refresh_at=now,
        expires_at=new_config.get("expires_at"),
        authorized_at=new_config.get("authorized_at"),
    )
    audit.record(
        conn, action="connector.oauth_refresh", result="ok",
        tenant_id=tenant_id, actor_id=actor_id,
        resource_type="connector", resource_id=instance_id,
        detail={
            "kind": kind, "auto": not force,
            "expiresAt": new_config.get("expires_at"),
            "scope": new_config.get("scope") or "",
        },
    )
    conn.commit()
    return new_config, True


__all__ = [
    "TOKEN_FIELDS",
    "apply_tokens",
    "clear_tokens",
    "encrypt_config",
    "ensure_fresh_config",
    "load_config",
    "merge_config",
    "store_config",
    "token_expires_at",
]

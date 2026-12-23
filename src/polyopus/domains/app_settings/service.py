"""Application settings and encrypted environment variables."""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

TENANT = "default"
_UNSUPPORTED = {
    "observability": (
        "langfuse_trace_export_not_integrated",
        "Langfuse Trace 导出尚未接入；该配置不会生效，已隐藏表单并拒绝保存。"
        "如需导出请通过 OTEL_EXPORTER_OTLP_ENDPOINT 配置 OTLP。",
    ),
    "captcha": (
        "captcha_not_integrated",
        "登录页验证码与厂商校验尚未接入；该配置不会生效，已隐藏表单并拒绝保存。",
    ),
    "passkeys": (
        "webauthn_not_integrated",
        "实例级 WebAuthn 注册/登录尚未接入；该配置不会生效，已隐藏表单并拒绝保存。",
    ),
}
MAX_ENV_VARS = 200
MAX_VALUE_BYTES = 16_384
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_CAPTCHA_PROVIDERS = (
    "default", "tencent", "turnstile", "hcaptcha", "recaptcha", "geetest",
)


def _now() -> int:
    return int(time.time())


def _stored(conn: sqlite3.Connection, tenant_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT config_json FROM app_settings WHERE tenant_id = ?",
        (tenant_id,),
    ).fetchone()
    if row is None:
        return {}
    try:
        raw = json.loads(str(row[0] or "{}"))
    except (TypeError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write(conn: sqlite3.Connection, tenant_id: str, config: dict[str, Any], by: str) -> None:
    conn.execute(
        "INSERT INTO app_settings (tenant_id, config_json, updated_at, updated_by)"
        " VALUES (?, ?, ?, ?)"
        " ON CONFLICT(tenant_id) DO UPDATE SET config_json = excluded.config_json,"
        " updated_at = excluded.updated_at, updated_by = excluded.updated_by",
        (tenant_id, json.dumps(config, ensure_ascii=False), _now(), by),
    )
    conn.commit()


# ---- environment variables -------------------------------------------------


def _clean_env_name(name: str) -> str:
    clean = (name or "").strip()
    if not _ENV_NAME.match(clean):
        raise AppError(
            "VALIDATION_FAILED", details={"field": "name", "reason": "invalid_env_name"},
        )
    return clean


def _mask_value(value: str) -> str:
    if len(value) <= 6:
        return "••••"
    return f"{value[:2]}••••{value[-2:]}"


def list_env_vars(
    conn: sqlite3.Connection, *, tenant_id: str, secret_key: str,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT name, value_enc, is_secret, created_at, updated_at"
        " FROM app_env_vars WHERE tenant_id = ? ORDER BY name COLLATE NOCASE LIMIT 500",
        (tenant_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        secret = bool(row["is_secret"])
        value = ""
        if not secret:
            try:
                value = secretbox.decrypt(str(row["value_enc"]), secret_key, purpose="settings")
            except Exception:  # noqa: BLE001 - rotated key shows as unreadable
                value = ""
        out.append({
            "name": str(row["name"]),
            "value": value,
            "secret": secret,
            "hasValue": bool(row["value_enc"]),
            "preview": _mask_value(value) if (secret and value) else (
                _mask_value(value) if secret else value
            ),
            "createdAt": int(row["created_at"]),
            "updatedAt": int(row["updated_at"]),
        })
    return out


def save_env_var(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    name: str,
    value: str,
    secret: bool,
    secret_key: str,
) -> dict[str, Any]:
    clean_name = _clean_env_name(name)
    if len(value.encode("utf-8")) > MAX_VALUE_BYTES:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "value", "reason": "too_large", "limit": MAX_VALUE_BYTES},
        )
    count = int(conn.execute(
        "SELECT COUNT(*) FROM app_env_vars WHERE tenant_id = ?", (tenant_id,),
    ).fetchone()[0])
    existing = conn.execute(
        "SELECT 1 FROM app_env_vars WHERE tenant_id = ? AND name = ?",
        (tenant_id, clean_name),
    ).fetchone()
    if existing is None and count >= MAX_ENV_VARS:
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "too_many_env_vars", "limit": MAX_ENV_VARS},
        )
    now = _now()
    conn.execute(
        "INSERT INTO app_env_vars (tenant_id, name, value_enc, is_secret,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(tenant_id, name) DO UPDATE SET"
        " value_enc = excluded.value_enc, is_secret = excluded.is_secret,"
        " updated_at = excluded.updated_at",
        (tenant_id, clean_name, secretbox.encrypt(value, secret_key, purpose="settings"),
         int(secret), now, now),
    )
    conn.commit()
    return next(
        item for item in list_env_vars(
            conn, tenant_id=tenant_id, secret_key=secret_key,
        )
        if item["name"] == clean_name
    )


def delete_env_var(conn: sqlite3.Connection, *, tenant_id: str, name: str) -> None:
    clean = (name or "").strip()
    cur = conn.execute(
        "DELETE FROM app_env_vars WHERE tenant_id = ? AND name = ?",
        (tenant_id, clean),
    )
    conn.commit()
    if cur.rowcount == 0:
        raise AppError("NOT_FOUND", details={"name": clean})


def reveal_env_var(
    conn: sqlite3.Connection, *, tenant_id: str, name: str, secret_key: str,
) -> str:
    row = conn.execute(
        "SELECT value_enc FROM app_env_vars WHERE tenant_id = ? AND name = ?",
        (tenant_id, name),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"name": name})
    try:
        plain, migrated = secretbox.decrypt_migrate(
            str(row[0]), secret_key, purpose="settings",
        )
    except Exception as exc:  # noqa: BLE001
        raise AppError("VALIDATION_FAILED", details={"reason": "decrypt_failed"}) from exc
    if migrated is not None:
        conn.execute(
            "UPDATE app_env_vars SET value_enc = ?, updated_at = ?"
            " WHERE tenant_id = ? AND name = ?",
            (migrated, _now(), tenant_id, name),
        )
        conn.commit()
    return plain


def runtime_env(conn: sqlite3.Connection, tenant_id: str, secret_key: str) -> dict[str, str]:
    """Decrypted global variables for plugin / MCP subprocess runtimes."""
    rows = conn.execute(
        "SELECT name, value_enc FROM app_env_vars WHERE tenant_id = ?",
        (tenant_id,),
    ).fetchall()
    env: dict[str, str] = {}
    for row in rows:
        try:
            plain, migrated = secretbox.decrypt_migrate(
                str(row["value_enc"]), secret_key, purpose="settings",
            )
        except Exception:  # noqa: BLE001 - one corrupted value must not break tools
            continue
        env[str(row["name"])] = plain
        if migrated is not None:
            conn.execute(
                "UPDATE app_env_vars SET value_enc = ?, updated_at = ?"
                " WHERE tenant_id = ? AND name = ?",
                (migrated, _now(), tenant_id, str(row["name"])),
            )
    if env:
        conn.commit()
    return env


# ---- observability / captcha / passkeys -----------------------------------


def snapshot(
    conn: sqlite3.Connection, *, tenant_id: str,
) -> dict[str, Any]:
    stored = _stored(conn, tenant_id)
    obs_raw = stored.get("observability")
    obs_raw = obs_raw if isinstance(obs_raw, dict) else {}
    captcha_raw = stored.get("captcha")
    captcha_raw = captcha_raw if isinstance(captcha_raw, dict) else {}
    passkey_raw = stored.get("passkeys")
    passkey_raw = passkey_raw if isinstance(passkey_raw, dict) else {}
    origins = passkey_raw.get("origins")
    if not isinstance(origins, list):
        origins = []
    provider = str(captcha_raw.get("provider") or "default")
    if provider not in _CAPTCHA_PROVIDERS:
        provider = "default"
    return {
        "observability": {
            "enabled": bool(obs_raw.get("enabled", False)),
            "baseUrl": str(obs_raw.get("baseUrl") or ""),
            "publicKey": str(obs_raw.get("publicKey") or ""),
            "hasSecretKey": bool(obs_raw.get("secretKeyEnc")),
            "supported": False,
            "effective": False,
            "traceExport": False,
            "connectionTestAvailable": True,
            "reason": "langfuse_trace_export_not_integrated",
            "note": _UNSUPPORTED["observability"][1],
        },
        "captcha": {
            "provider": provider,
            "supported": False,
            "effective": False,
            "reason": "captcha_not_integrated",
            "note": _UNSUPPORTED["captcha"][1],
        },
        "passkeys": {
            "loginEnabled": bool(passkey_raw.get("loginEnabled", False)),
            "rpId": str(passkey_raw.get("rpId") or ""),
            "rpName": str(passkey_raw.get("rpName") or "PolyOpus"),
            "origins": [str(item) for item in origins if str(item).strip()],
            "supported": False,
            "effective": False,
            "reason": "webauthn_not_integrated",
            "note": _UNSUPPORTED["passkeys"][1],
        },
        "update": {
            "supported": False,
            "mode": "not_integrated",
            "reason": "update_not_integrated",
            "note": (
                "在线检查更新与一键升级尚未接入；请通过更新代码或重新安装后重启升级。"
            ),
        },
        "https": {
            "supported": False,
            "localCheckSupported": True,
            "reason": "acme_not_integrated",
            "note": (
                "内置 ACME 申请/安装与自动续期尚未接入；仅保留本地配置检查，"
                "请由 Nginx / Caddy 等反向代理终结 TLS。"
            ),
        },
    }


def _raise_unsupported(field: str) -> None:
    reason, note = _UNSUPPORTED[field]
    raise AppError(
        "VALIDATION_FAILED",
        details={
            "field": field,
            "supported": False,
            "reason": reason,
            "note": note,
        },
    )


def _clean_base_url(value: str) -> str:
    clean = (value or "").strip().rstrip("/")
    if not clean:
        return ""
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "baseUrl", "reason": "http_or_https_required"},
        )
    from polyopus.platform.security import egress

    return egress.validate_url(clean, field="baseUrl", resolve=False)


def save_observability(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    enabled: bool,
    base_url: str,
    public_key: str,
    secret_key_value: str | None,
    clear_secret: bool,
    secret_key: str,
    by: str,
) -> dict[str, Any]:
    _raise_unsupported("observability")
    current = _stored(conn, tenant_id)
    previous = current.get("observability")
    previous = previous if isinstance(previous, dict) else {}
    clean_url = _clean_base_url(base_url)
    clean_public = (public_key or "").strip()
    encrypted = "" if clear_secret else str(previous.get("secretKeyEnc") or "")
    candidate_secret = (secret_key_value or "").strip()
    if candidate_secret:
        encrypted = secretbox.encrypt(candidate_secret, secret_key, purpose="settings")
    if enabled:
        if not clean_url or not clean_public or not encrypted:
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "reason": "langfuse_fields_required",
                    "fields": [
                        name for name, bad in (
                            ("baseUrl", not clean_url),
                            ("publicKey", not clean_public),
                            ("secretKey", not encrypted),
                        ) if bad
                    ],
                },
            )
    current["observability"] = {
        "enabled": bool(enabled),
        "baseUrl": clean_url,
        "publicKey": clean_public,
        "secretKeyEnc": encrypted,
    }
    _write(conn, tenant_id, current, by)
    return snapshot(conn, tenant_id=tenant_id)


def reveal_observability_key(
    conn: sqlite3.Connection, *, tenant_id: str, secret_key: str,
) -> str:
    raw = _stored(conn, tenant_id).get("observability")
    token = str((raw or {}).get("secretKeyEnc") or "") if isinstance(raw, dict) else ""
    if not token:
        return ""
    try:
        return secretbox.decrypt(token, secret_key, purpose="settings")
    except Exception as exc:  # noqa: BLE001
        raise AppError("VALIDATION_FAILED", details={"reason": "decrypt_failed"}) from exc


def test_observability(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    base_url: str,
    public_key: str,
    secret_key_value: str | None,
    secret_key: str,
) -> dict[str, Any]:
    clean_url = _clean_base_url(base_url)
    if not clean_url:
        return {"ok": False, "message": "请填写 Langfuse 地址", "latencyMs": 0}
    stored = _stored(conn, tenant_id).get("observability")
    stored = stored if isinstance(stored, dict) else {}
    token = stored.get("secretKeyEnc")
    secret = (secret_key_value or "").strip()
    if not secret and token:
        try:
            secret = secretbox.decrypt(str(token), secret_key, purpose="settings")
        except Exception:  # noqa: BLE001
            secret = ""
    public = (public_key or "").strip() or "pk-lf"
    if not secret:
        return {"ok": False, "message": "请填写 Secret Key", "latencyMs": 0}
    url = f"{clean_url}/api/public/health"
    headers = {"Accept": "application/json"}
    credentials = base64.b64encode(f"{public}:{secret}".encode()).decode("ascii")
    headers["Authorization"] = f"Basic {credentials}"
    started = time.monotonic()
    try:
        from polyopus.platform.security import egress

        response = egress.pinned_http_request(
            "GET", url, headers=headers, timeout=6, field="baseUrl",
            max_bytes=1,
        )
        status = response.status
        latency = int((time.monotonic() - started) * 1000)
        if 200 <= status < 300:
            return {"ok": True, "message": f"连接成功（HTTP {status}）",
                    "latencyMs": latency}
        message = "认证失败" if status in (401, 403) else f"Langfuse 返回 HTTP {status}"
        return {"ok": False, "message": message, "latencyMs": latency}
    except Exception as exc:  # noqa: BLE001 - connection failures are data
        latency = int((time.monotonic() - started) * 1000)
        return {"ok": False, "message": str(exc)[:200], "latencyMs": latency}


def save_captcha(
    conn: sqlite3.Connection, *, tenant_id: str, provider: str, by: str,
) -> dict[str, Any]:
    _raise_unsupported("captcha")
    clean = (provider or "default").strip()
    if clean not in _CAPTCHA_PROVIDERS:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "provider", "allowed": list(_CAPTCHA_PROVIDERS)},
        )
    current = _stored(conn, tenant_id)
    current["captcha"] = {"provider": clean}
    _write(conn, tenant_id, current, by)
    return snapshot(conn, tenant_id=tenant_id)


def save_passkeys(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    login_enabled: bool,
    rp_id: str,
    rp_name: str,
    origins: list[str],
    by: str,
) -> dict[str, Any]:
    _raise_unsupported("passkeys")
    clean_origins: list[str] = []
    for item in origins:
        clean = str(item).strip().rstrip("/")
        if not clean:
            continue
        parsed = urllib.parse.urlparse(clean)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "origins", "reason": "http_or_https_required"},
            )
        if clean not in clean_origins:
            clean_origins.append(clean)
    clean_rp = (rp_id or "").strip()
    clean_name = (rp_name or "").strip() or "PolyOpus"
    if login_enabled and (not clean_rp or not clean_origins):
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "passkey_fields_required",
                     "fields": [
                         name for name, bad in (
                             ("rpId", not clean_rp),
                             ("origins", not clean_origins),
                         ) if bad
                     ]},
        )
    current = _stored(conn, tenant_id)
    current["passkeys"] = {
        "loginEnabled": bool(login_enabled),
        "rpId": clean_rp,
        "rpName": clean_name,
        "origins": clean_origins,
    }
    _write(conn, tenant_id, current, by)
    return snapshot(conn, tenant_id=tenant_id)

"""Provider/model configuration for the admin console.

Credentials use the same secretbox envelope as connectors and are never
returned. The registry resolves env-first; this service only manages the
database-backed providers that apply when no env provider is configured.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import time
from typing import Any, cast
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

TENANT = "default"
KIND = "openai_compat"

_BOOL_CAPS = (
    "supports_tools",
    "supports_vision",
    "supports_audio",
    "supports_json",
    "supports_reasoning",
    "allow_disable_reasoning",
)
_INT_CAPS = {
    "max_input_tokens": (256, 10_000_000),
    "max_output_tokens": (1, 1_000_000),
    "max_images": (1, 64),
    "max_image_bytes": (64 * 1024, 64 * 1024 * 1024),
}
_EFFORTS = {"auto", "off", "low", "medium", "mid", "high", "max"}
_REASONING_LEVELS = ("low", "medium", "high", "max")
_PROTOCOLS = {
    "auto", "mark_only", "openai", "anthropic_adaptive", "anthropic_token",
    "deepseek", "tokenhub", "dashscope", "openrouter", "glm", "kimi",
}
_STRENGTH_TYPES = {"effort", "token"}
_CACHE_STYLES = {"none", "openai", "anthropic"}


def _now() -> int:
    return int(time.time())


def default_model_caps(name: str) -> dict[str, Any]:
    """Default caps for a newly added OpenAI-compatible model.

    Tool calling is on by default (existing deployments historically received
    tool definitions); an admin can explicitly turn it off for models that do
    not support function calling.  Other capabilities remain unguessed.
    """
    _ = name
    return {"supports_tools": True}


def _clean_caps(
    raw: dict[str, object], base: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base or {})
    fields: dict[str, str] = {}
    for key in _BOOL_CAPS:
        if key not in raw:
            continue
        value = raw[key]
        if not isinstance(value, bool):
            fields[key] = "must be boolean"
        else:
            merged[key] = value
    for key, (low, high) in _INT_CAPS.items():
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(value, bool) or not isinstance(value, int):
            fields[key] = "must be integer"
        elif value == 0:
            merged.pop(key, None)
        elif value < low or value > high:
            fields[key] = f"must be between {low} and {high}"
        else:
            merged[key] = value
    if "reasoning_effort" in raw:
        effort = raw["reasoning_effort"]
        if isinstance(effort, str):
            effort = effort.strip().lower()
            if effort == "mid":
                effort = "medium"
        if not isinstance(effort, str) or effort not in _EFFORTS:
            fields["reasoning_effort"] = "must be auto|off|low|mid|high|max"
        else:
            merged["reasoning_effort"] = effort
    if "reasoning_levels" in raw:
        levels = raw["reasoning_levels"]
        if not isinstance(levels, list) or not all(
            isinstance(item, str) for item in levels
        ):
            fields["reasoning_levels"] = "must be an array of levels"
        else:
            clean_levels: list[str] = []
            for item in levels:
                value = item.strip().lower()
                if value == "mid":
                    value = "medium"
                if value not in _REASONING_LEVELS:
                    fields["reasoning_levels"] = "must be low|medium|high|max"
                    break
                if value not in clean_levels:
                    clean_levels.append(value)
            if "reasoning_levels" not in fields:
                merged["reasoning_levels"] = clean_levels
    if "reasoning_protocol" in raw:
        protocol = raw["reasoning_protocol"]
        if not isinstance(protocol, str) or protocol.strip().lower() not in _PROTOCOLS:
            fields["reasoning_protocol"] = "unsupported reasoning protocol"
        else:
            merged["reasoning_protocol"] = protocol.strip().lower()
    if "reasoning_strength_type" in raw:
        strength_type = raw["reasoning_strength_type"]
        if (
            not isinstance(strength_type, str)
            or strength_type.strip().lower() not in _STRENGTH_TYPES
        ):
            fields["reasoning_strength_type"] = "must be effort|token"
        else:
            merged["reasoning_strength_type"] = strength_type.strip().lower()
    if "cache_style" in raw:
        style = raw["cache_style"]
        if not isinstance(style, str) or style not in _CACHE_STYLES:
            fields["cache_style"] = "must be none|openai|anthropic"
        else:
            merged["cache_style"] = style
    if fields:
        raise AppError("VALIDATION_FAILED", details={"fields": fields})
    return merged


def _model_view(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    caps_raw = row["caps_json"] if "caps_json" in row.keys() else "{}"
    try:
        caps = json.loads(str(caps_raw or "{}"))
    except json.JSONDecodeError:
        caps = {}
    return {
        "modelId": row["model_id"],
        "providerId": row["provider_id"],
        "name": row["name"],
        "displayName": (
            str(row["display_name"]) if "display_name" in row.keys()
            and row["display_name"] else None
        ),
        "enabled": bool(row["enabled"]),
        "isDefault": bool(row["is_default"]) if "is_default" in row.keys() else False,
        "caps": caps if isinstance(caps, dict) else {},
    }


def _models(conn: sqlite3.Connection, provider_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT model_id, provider_id, name, enabled, is_default, display_name, caps_json"
        " FROM models "
        "WHERE provider_id = ? ORDER BY id", (provider_id,),
    ).fetchall()
    return [_model_view(row) for row in rows]


def _fallback_chain(row: sqlite3.Row) -> list[str]:
    raw = row["fallback_chain_json"] if "fallback_chain_json" in row.keys() else ""
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item).strip() for item in parsed if str(item).strip()]


def _view(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    from polyopus.kernel.models.health import health_snapshot

    provider_id = str(row["provider_id"])
    health = health_snapshot().get(provider_id) or {
        "providerId": provider_id,
        "state": "healthy",
    }
    return {
        "providerId": provider_id,
        "name": row["name"],
        "kind": row["kind"],
        "baseUrl": row["base_url"] or "",
        "status": row["status"],
        "enabled": bool(row["enabled"]),
        "configured": bool(row["api_key_enc"]),
        "note": row["note"] or "",
        "defaultModel": row["default_model"] or None,
        "fallbackChain": _fallback_chain(row),
        "rateLimitPerMinute": int(
            row["rate_limit_per_minute"]
            if "rate_limit_per_minute" in row.keys() else 0
        ),
        "maxConcurrency": int(
            row["max_concurrency"] if "max_concurrency" in row.keys() else 0
        ),
        "models": _models(conn, provider_id),
        "health": health,
        "updatedAt": row["updated_at"],
    }


def _row(conn: sqlite3.Connection, provider_id: str, tenant_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM providers WHERE tenant_id = ? AND provider_id = ?",
        (tenant_id, provider_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"providerId": provider_id})
    return cast(sqlite3.Row, row)


def list_providers(
    conn: sqlite3.Connection, tenant_id: str = TENANT
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM providers WHERE tenant_id = ? ORDER BY id LIMIT 500",
        (tenant_id,),
    ).fetchall()
    return [_view(conn, row) for row in rows]


def _validate(name: str, base_url: str) -> tuple[str, str]:
    clean = name.strip()
    if not clean:
        raise AppError("VALIDATION_FAILED", details={"fields": {"name": "required"}})
    url = base_url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise AppError(
            "VALIDATION_FAILED",
            details={"fields": {"baseUrl": "must start with http(s)://"}},
        )
    return clean, url


def _clean_model_names(names: list[str]) -> list[str]:
    clean: list[str] = []
    for name in names:
        value = str(name).strip()
        if value and value not in clean:
            clean.append(value)
    return clean


def _clean_default_model(
    default_model: str | None, names: list[str],
) -> str | None:
    target = (default_model or "").strip() or None
    if target is not None and target not in names:
        raise AppError(
            "VALIDATION_FAILED",
            details={"fields": {"defaultModel": "must be one of the models"}},
        )
    return target


def _clean_fallback_chain(value: list[str] | None) -> list[str]:
    clean: list[str] = []
    for item in value or []:
        token = str(item).strip()
        if token and token not in clean:
            clean.append(token[:200])
    return clean


def _replace_models(
    conn: sqlite3.Connection,
    provider_id: str,
    names: list[str],
    *,
    disabled_names: set[str] | None = None,
) -> None:
    clean = _clean_model_names(names)
    disabled = disabled_names or set()
    existing_rows = conn.execute(
        "SELECT model_id, name, caps_json FROM models WHERE provider_id = ?",
        (provider_id,),
    ).fetchall()
    existing = {str(row["name"]): row for row in existing_rows}
    for name, row in existing.items():
        if name not in clean:
            conn.execute("DELETE FROM models WHERE model_id = ?", (row["model_id"],))
    for name in clean:
        if name in existing:
            continue
        caps = default_model_caps(name)
        conn.execute(
            "INSERT INTO models (model_id, provider_id, name, caps_json, enabled)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                "md_" + secrets.token_hex(8),
                provider_id,
                name,
                json.dumps(caps, ensure_ascii=False),
                0 if name in disabled else 1,
            ),
        )
    conn.execute(
        "UPDATE providers SET models_json = ? WHERE provider_id = ?",
        (json.dumps({"models": clean}, ensure_ascii=False), provider_id),
    )


def create_provider(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    name: str,
    base_url: str,
    api_key: str,
    models: list[str],
    secret_key: str,
    note: str = "",
    default_model: str | None = None,
    disabled_models: list[str] | None = None,
    fallback_chain: list[str] | None = None,
    rate_limit_per_minute: int = 0,
    max_concurrency: int = 0,
) -> dict[str, Any]:
    clean, url = _validate(name, base_url)
    clean_models = _clean_model_names(models)
    default = _clean_default_model(default_model, clean_models)
    provider_id = "pv_" + secrets.token_hex(8)
    now = _now()
    encrypted = secretbox.encrypt(api_key, secret_key, purpose="provider") if api_key else None
    chain = _clean_fallback_chain(fallback_chain)
    rate_limit_per_minute = max(0, int(rate_limit_per_minute))
    max_concurrency = max(0, int(max_concurrency))
    try:
        conn.execute(
            "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url,"
            " api_key_enc, status, enabled, note, default_model, models_json,"
            " fallback_chain_json, rate_limit_per_minute, max_concurrency,"
            " created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'unconfigured', 1, ?, ?, '{}', ?, ?, ?, ?, ?)",
            (
                tenant_id, provider_id, clean, KIND, url, encrypted,
                note.strip(), default, json.dumps(chain, ensure_ascii=False),
                rate_limit_per_minute, max_concurrency, now, now,
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise AppError("CONFLICT", details={"reason": "provider_name_taken"}) from exc
    _replace_models(
        conn, provider_id, clean_models,
        disabled_names=set(disabled_models or []),
    )
    conn.commit()
    return _view(conn, _row(conn, provider_id, tenant_id))


def update_provider(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    provider_id: str,
    name: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    models: list[str] | None = None,
    disabled_models: list[str] | None = None,
    status: str | None = None,
    enabled: bool | None = None,
    note: str | None = None,
    default_model: str | None = None,
    update_default_model: bool = False,
    clear_api_key: bool = False,
    fallback_chain: list[str] | None = None,
    rate_limit_per_minute: int | None = None,
    max_concurrency: int | None = None,
    secret_key: str,
) -> dict[str, Any]:
    row = _row(conn, provider_id, tenant_id)
    clean, url = _validate(
        name if name is not None else str(row["name"]),
        base_url if base_url is not None else str(row["base_url"] or ""),
    )
    existing_names = [str(item["name"]) for item in _models(conn, provider_id)]
    final_names = _clean_model_names(models) if models is not None else existing_names
    existing_default = str(row["default_model"] or "") or None
    if update_default_model:
        final_default = _clean_default_model(default_model, final_names)
    elif models is not None and existing_default not in final_names:
        final_default = None
    else:
        final_default = existing_default
    updates = ["name = ?", "base_url = ?", "updated_at = ?", "version = version + 1"]
    params: list[object] = [clean, url, _now()]
    if clear_api_key:
        updates.extend(["api_key_enc = NULL", "status = 'unconfigured'"])
    elif api_key:  # empty means "keep the stored key"
        updates.append("api_key_enc = ?")
        params.append(secretbox.encrypt(api_key, secret_key, purpose="provider"))
    if status is not None and not clear_api_key:
        if status not in ("unconfigured", "authorized", "error"):
            raise AppError("VALIDATION_FAILED", details={"status": status})
        updates.append("status = ?")
        params.append(status)
    if enabled is not None:
        if not isinstance(enabled, bool):
            raise AppError("VALIDATION_FAILED", details={"fields": {"enabled": "must be boolean"}})
        updates.append("enabled = ?")
        params.append(1 if enabled else 0)
    if note is not None:
        updates.append("note = ?")
        params.append(note.strip())
    if update_default_model or final_default != existing_default:
        updates.append("default_model = ?")
        params.append(final_default)
    if fallback_chain is not None:
        updates.append("fallback_chain_json = ?")
        params.append(json.dumps(
            _clean_fallback_chain(fallback_chain), ensure_ascii=False,
        ))
    if rate_limit_per_minute is not None:
        updates.append("rate_limit_per_minute = ?")
        params.append(max(0, int(rate_limit_per_minute)))
    if max_concurrency is not None:
        updates.append("max_concurrency = ?")
        params.append(max(0, int(max_concurrency)))
    params.extend([tenant_id, provider_id])
    try:
        conn.execute(
            f"UPDATE providers SET {', '.join(updates)} "
            "WHERE tenant_id = ? AND provider_id = ?", params,
        )
    except sqlite3.IntegrityError as exc:
        raise AppError("CONFLICT", details={"reason": "provider_name_taken"}) from exc
    if models is not None:
        _replace_models(
            conn, provider_id, final_names,
            disabled_names=set(disabled_models or []),
        )
    conn.commit()
    return _view(conn, _row(conn, provider_id, tenant_id))


def delete_provider(
    conn: sqlite3.Connection, *, tenant_id: str, provider_id: str
) -> None:
    _row(conn, provider_id, tenant_id)
    conn.execute("DELETE FROM models WHERE provider_id = ?", (provider_id,))
    conn.execute(
        "DELETE FROM providers WHERE tenant_id = ? AND provider_id = ?",
        (tenant_id, provider_id),
    )
    conn.commit()


def update_model(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    provider_id: str,
    model_id: str,
    enabled: bool | None = None,
    is_default: bool | None = None,
    display_name: str | None = None,
    update_display_name: bool = False,
    caps: dict[str, object] | None = None,
    updated_by: str | None = None,
) -> dict[str, Any]:
    _row(conn, provider_id, tenant_id)
    row = conn.execute(
        "SELECT * FROM models WHERE provider_id = ? AND model_id = ?",
        (provider_id, model_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"modelId": model_id})
    updates: list[str] = []
    params: list[object] = []
    if enabled is not None:
        if not isinstance(enabled, bool):
            raise AppError("VALIDATION_FAILED", details={"fields": {"enabled": "must be boolean"}})
        updates.append("enabled = ?")
        params.append(1 if enabled else 0)
    if is_default is not None and not isinstance(is_default, bool):
        raise AppError(
            "VALIDATION_FAILED",
            details={"fields": {"isDefault": "must be boolean"}},
        )
    effective_enabled = bool(row["enabled"]) if enabled is None else enabled
    if is_default is True and not effective_enabled:
        raise AppError(
            "VALIDATION_FAILED",
            details={"fields": {"isDefault": "default model must be active"}},
        )
    if is_default is False:
        updates.append("is_default = 0")
    if update_display_name:
        clean_display = (display_name or "").strip() or None
        updates.append("display_name = ?")
        params.append(clean_display)
    if caps is not None:
        base = json.loads(str(row["caps_json"] or "{}"))
        merged = _clean_caps(caps, base if isinstance(base, dict) else {})
        updates.append("caps_json = ?")
        params.append(json.dumps(merged, ensure_ascii=False))
    if updates:
        updates.append("updated_by = ?")
        params.append(updated_by or "admin")
        params.extend([provider_id, model_id])
        conn.execute(
            f"UPDATE models SET {', '.join(updates)} "
            "WHERE provider_id = ? AND model_id = ?", params,
        )
    if is_default is True:
        conn.execute(
            "UPDATE models SET is_default = 0 WHERE provider_id IN ("
            " SELECT provider_id FROM providers WHERE tenant_id = ?"
            ")",
            (tenant_id,),
        )
        conn.execute(
            "UPDATE models SET is_default = 1, updated_by = ?"
            " WHERE provider_id = ? AND model_id = ?",
            (updated_by or "admin", provider_id, model_id),
        )
    conn.execute(
        "UPDATE providers SET updated_at = ?, version = version + 1 WHERE provider_id = ?",
        (_now(), provider_id),
    )
    conn.commit()
    updated = conn.execute(
        "SELECT * FROM models WHERE model_id = ?", (model_id,),
    ).fetchone()
    assert updated is not None
    return _model_view(updated)


def set_models_enabled(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    provider_id: str,
    enabled: bool,
) -> dict[str, Any]:
    """Activate/deactivate every model under one provider in one action."""
    _row(conn, provider_id, tenant_id)
    if not isinstance(enabled, bool):
        raise AppError(
            "VALIDATION_FAILED",
            details={"fields": {"enabled": "must be boolean"}},
        )
    conn.execute(
        "UPDATE models SET enabled = ?, updated_by = COALESCE(updated_by, 'admin')"
        " WHERE provider_id = ?",
        (1 if enabled else 0, provider_id),
    )
    conn.execute(
        "UPDATE providers SET updated_at = ?, version = version + 1"
        " WHERE tenant_id = ? AND provider_id = ?",
        (_now(), tenant_id, provider_id),
    )
    conn.commit()
    return {
        "providerId": provider_id,
        "enabled": enabled,
        "items": _models(conn, provider_id),
    }


def reveal_api_key(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    provider_id: str,
    secret_key: str | None = None,
) -> dict[str, Any]:
    row = _row(conn, provider_id, tenant_id)
    raw = str(row["api_key_enc"] or "")
    if not raw:
        return {"providerId": provider_id, "apiKey": ""}
    key = secret_key
    if not key:
        from polyopus.config import load_settings

        key = load_settings().secret_key
    try:
        plain, migrated = secretbox.decrypt_migrate(
            raw, key, purpose="provider",
        )
    except (ValueError, TypeError):
        return {"providerId": provider_id, "apiKey": raw}
    if migrated is not None:
        conn.execute(
            "UPDATE providers SET api_key_enc = ?, updated_at = ?"
            " WHERE tenant_id = ? AND provider_id = ?",
            (migrated, _now(), tenant_id, provider_id),
        )
        conn.commit()
    return {"providerId": provider_id, "apiKey": plain}


def _api_key(row: sqlite3.Row, secret_key: str | None = None) -> str:
    raw = str(row["api_key_enc"] or "")
    if not raw:
        return ""
    try:
        key = secret_key
        if not key:
            from polyopus.config import load_settings

            key = load_settings().secret_key
        return secretbox.decrypt(raw, key, purpose="provider")
    except (ValueError, TypeError):
        return raw  # legacy plaintext row


def _ping(base_url: str, key: str, model: str) -> tuple[bool, str]:
    if not base_url or not key:
        return False, "base_url / api_key 未配置"
    if not model:
        return False, "没有可用模型"
    from polyopus.kernel.models.gateway import ChatMessage, ModelRequest
    from polyopus.kernel.models.openai_compat import (
        OpenAICompatProvider,
        ProviderConfig,
    )
    from polyopus.platform.observability.metrics import MODEL_METRICS

    provider = OpenAICompatProvider(
        ProviderConfig(base_url=base_url, api_key=key), hooks=MODEL_METRICS,
    )

    async def ping() -> None:
        async for _delta in provider.stream(
            ModelRequest(
                model=model,
                messages=(ChatMessage(role="user", content="ping"),),
                max_output_tokens=1,
                temperature=0,
            )
        ):
            return

    try:
        asyncio.run(ping())
    except Exception as exc:  # noqa: BLE001 - probe reports, never crashes
        return False, str(exc)[:300]
    return True, f"{model} reachable"


def probe_provider(
    conn: sqlite3.Connection, *, tenant_id: str, provider_id: str,
) -> dict[str, Any]:
    """One minimal streamed request; persists authorized/error."""
    row = _row(conn, provider_id, tenant_id)
    models = _models(conn, provider_id)
    model = str(row["default_model"] or "") or next(
        (str(item["name"]) for item in models if item["enabled"]), "",
    )
    ok, detail = _ping(str(row["base_url"] or ""), _api_key(row), model)
    conn.execute(
        "UPDATE providers SET status = ?, updated_at = ? WHERE provider_id = ?",
        ("authorized" if ok else "error", _now(), provider_id),
    )
    conn.commit()
    result = _view(conn, _row(conn, provider_id, tenant_id))
    result.update({
        "ok": ok,
        "detail": detail or ("reachable" if ok else "unreachable"),
    })
    return result


def probe_model(
    conn: sqlite3.Connection, *, tenant_id: str, provider_id: str, model_id: str,
) -> dict[str, Any]:
    """Liveness check for one model; used by the model pool test action."""
    if provider_id == "env":
        from polyopus.config import load_settings

        settings = load_settings()
        model = settings.model_name or "default"
        ok, detail = _ping(
            str(settings.model_base_url or ""),
            str(settings.model_api_key or ""),
            model,
        )
        return {
            "providerId": "env",
            "modelId": model_id,
            "name": model,
            "enabled": True,
            "caps": {},
            "ok": ok,
            "detail": detail,
        }
    row = _row(conn, provider_id, tenant_id)
    model_row = conn.execute(
        "SELECT * FROM models WHERE provider_id = ? AND model_id = ?",
        (provider_id, model_id),
    ).fetchone()
    if model_row is None:
        raise AppError("NOT_FOUND", details={"modelId": model_id})
    model = str(model_row["name"])
    ok, detail = _ping(str(row["base_url"] or ""), _api_key(row), model)
    result = _model_view(model_row)
    result.update({"ok": ok, "detail": detail})
    return result


def _resolve_credentials(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    provider_id: str | None,
    base_url: str | None,
    api_key: str | None,
) -> tuple[str, str, sqlite3.Row | None, list[dict[str, Any]]]:
    row: sqlite3.Row | None = None
    url = (base_url or "").strip().rstrip("/")
    key = (api_key or "").strip()
    if provider_id:
        row = _row(conn, provider_id, tenant_id)
        if not url:
            url = str(row["base_url"] or "").rstrip("/")
        if not key:
            key = _api_key(row)
    if not url.startswith(("http://", "https://")):
        raise AppError(
            "VALIDATION_FAILED",
            details={"fields": {"baseUrl": "must start with http(s)://"}},
        )
    return url, key, row, []


def probe_config(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    provider_id: str | None,
    base_url: str | None,
    api_key: str | None,
    model: str | None,
) -> dict[str, Any]:
    """Test unsaved drawer credentials without changing saved status."""
    url, key, row, _ = _resolve_credentials(
        conn, tenant_id=tenant_id, provider_id=provider_id,
        base_url=base_url, api_key=api_key,
    )
    target = (model or "").strip()
    if not target and row is not None:
        target = str(row["default_model"] or "")
        if not target:
            models = _models(conn, str(row["provider_id"]))
            target = next(
                (str(item["name"]) for item in models if item["enabled"]), "",
            )
    ok, detail = _ping(url, key, target)
    return {
        "ok": ok,
        "detail": detail,
        "model": target or None,
    }


def fetch_models_from_url(
    base_url: str, api_key: str,
) -> dict[str, Any]:
    """Call an OpenAI-compatible provider's GET /models endpoint."""
    url = base_url.strip().rstrip("/")
    key = api_key.strip()
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "items": [], "detail": "base_url 需以 http(s):// 开头"}
    if not key:
        return {"ok": False, "items": [], "detail": "api_key 未配置"}
    request = Request(
        url + "/models",
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=15) as response:
            raw_body = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        return {
            "ok": False,
            "items": [],
            "detail": f"HTTP {exc.code}: {detail}",
        }
    except (URLError, OSError) as exc:
        return {"ok": False, "items": [], "detail": str(exc)[:300]}
    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError:
        return {"ok": False, "items": [], "detail": "返回内容不是合法 JSON"}
    raw_items: object = []
    if isinstance(payload, dict):
        raw_items = payload.get("data") or payload.get("models") or []
    elif isinstance(payload, list):
        raw_items = payload
    items: list[str] = []
    if isinstance(raw_items, list):
        for item in raw_items:
            value: object = None
            if isinstance(item, str):
                value = item
            elif isinstance(item, dict):
                value = item.get("id") or item.get("name")
            if isinstance(value, str) and value.strip() and value.strip() not in items:
                items.append(value.strip())
    return {
        "ok": True,
        "items": items,
        "detail": f"发现 {len(items)} 个模型",
    }


def fetch_models_config(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    provider_id: str | None,
    base_url: str | None,
    api_key: str | None,
) -> dict[str, Any]:
    """Call the provider's OpenAI-compatible GET /models endpoint."""
    url, key, _row_value, _ = _resolve_credentials(
        conn, tenant_id=tenant_id, provider_id=provider_id,
        base_url=base_url, api_key=api_key,
    )
    return fetch_models_from_url(url, key)


def sync_preset_models(
    conn: sqlite3.Connection, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    """Startup preset merge (LV2-05), preserving user-modified rows."""
    from polyopus.domains.models import presets

    return presets.sync_preset_models(conn, tenant_id=tenant_id)


def model_price_view(row: sqlite3.Row) -> dict[str, Any]:
    """Wire shape shared by GET/PUT /admin/model-prices."""
    return {
        "id": f"mp_{int(row['id'])}",
        "model": str(row["model"]),
        "currency": str(row["currency"]),
        "inputPerMtok": float(row["input_per_mtok"]),
        "outputPerMtok": float(row["output_per_mtok"]),
        "cachedPerMtok": float(row["cached_per_mtok"] or 0.0),
        "version": int(row["version"]),
        "effectiveFrom": int(row["effective_from"]),
    }


__all__ = [
    "create_provider",
    "fetch_models_config",
    "fetch_models_from_url",
    "probe_config",
    "default_model_caps",
    "delete_provider",
    "list_providers",
    "probe_model",
    "probe_provider",
    "reveal_api_key",
    "sync_preset_models",
    "model_price_view",
    "set_models_enabled",
    "update_model",
    "update_provider",
]

"""Model family services: embedding / generation / voice / decision / search.

Preset metadata lives in code; user-provided configuration is persisted per
tenant in `model_services`, with family-level switches in
`model_family_settings`. Secrets are encrypted and never returned.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from typing import Any, cast

from polyopus.domains.audit import service as audit
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

FAMILIES = (
    "embedding", "generation", "voice_stt", "voice_tts", "decision", "search",
)

CATALOG: dict[str, tuple[dict[str, Any], ...]] = {
    "embedding": (
        {
            "key": "onnx", "name": "ONNX (Local)", "kind": "local",
            "description": "本地 ONNX 向量模型，不依赖外部密钥。",
            "requiresKey": False, "builtin": True,
            "baseUrl": "", "models": ["bge-m3"],
        },
        {
            "key": "siliconflow", "name": "SiliconFlow", "kind": "openai_compat",
            "description": "OpenAI 兼容向量接口。", "requiresKey": True,
            "baseUrl": "https://api.siliconflow.cn/v1",
            "models": ["BAAI/bge-m3"],
        },
        {
            "key": "dashscope", "name": "DashScope", "kind": "openai_compat",
            "description": "通义千问向量模型服务。", "requiresKey": True,
            "baseUrl": "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "models": ["text-embedding-v4"],
        },
    ),
    "generation": (
        {
            "key": "volcengine_ark", "name": "Volcengine Ark", "kind": "ark",
            "description": "火山方舟图片 / 视频生成。", "requiresKey": True,
            "baseUrl": "https://ark.cn-beijing.volces.com/api/v3",
            "capabilities": ["image", "video"],
            "models": [
                "doubao-seedream-5-0-lite-260128",
                "doubao-seedance-2-0-mini-260515",
            ],
        },
        {
            "key": "alibaba_model_studio", "name": "Alibaba Cloud Model Studio",
            "kind": "dashscope", "description": "阿里云百炼图片 / 视频生成。",
            "requiresKey": True, "baseUrl": "https://dashscope.aliyuncs.com",
            "capabilities": ["image", "video"],
            "models": ["wan2.7-image-pro", "wan3.0-video-prime"],
        },
        {
            "key": "minimax", "name": "MiniMax", "kind": "minimax",
            "description": "MiniMax 图片 / 视频生成。", "requiresKey": True,
            "baseUrl": "https://api.minimax.cn",
            "capabilities": ["image", "video"],
            "models": ["image-01", "MiniMax-H3"],
        },
    ),
    "voice_stt": (
        {
            "key": "browser", "name": "Browser Native", "kind": "browser",
            "description": "使用浏览器 Web Speech API，无需配置。",
            "requiresKey": False, "builtin": True, "capabilities": ["stt"],
        },
        {
            "key": "tencent_cloud", "name": "Tencent Cloud", "kind": "tencent",
            "description": "腾讯云语音识别。", "requiresKey": True,
            "baseUrl": "https://asr.tencentcloudapi.com", "capabilities": ["stt"],
        },
        {
            "key": "openai", "name": "OpenAI", "kind": "openai_compat",
            "description": "Whisper STT 语音识别。", "requiresKey": True,
            "baseUrl": "https://api.openai.com/v1", "capabilities": ["stt"],
        },
        {
            "key": "xiaomi_mimo", "name": "Xiaomi MiMo STT",
            "kind": "openai_compat", "description": "Xiaomi MiMo 语音识别。",
            "requiresKey": True, "baseUrl": "https://api.xiaomimimo.com/v1",
            "capabilities": ["stt"],
        },
    ),
    "voice_tts": (
        {
            "key": "browser", "name": "Browser Native", "kind": "browser",
            "description": "使用浏览器 Web Speech API，无需配置。",
            "requiresKey": False, "builtin": True, "capabilities": ["tts"],
        },
        {
            "key": "edge", "name": "Edge TTS", "kind": "edge",
            "description": "Microsoft Edge 神经语音。", "requiresKey": False,
            "builtin": True, "capabilities": ["tts"],
        },
        {
            "key": "tencent_cloud", "name": "Tencent Cloud", "kind": "tencent",
            "description": "腾讯云语音合成。", "requiresKey": True,
            "baseUrl": "https://tts.tencentcloudapi.com", "capabilities": ["tts"],
        },
        {
            "key": "openai", "name": "OpenAI", "kind": "openai_compat",
            "description": "OpenAI TTS 语音合成。", "requiresKey": True,
            "baseUrl": "https://api.openai.com/v1", "capabilities": ["tts"],
        },
        {
            "key": "xiaomi_mimo", "name": "Xiaomi MiMo TTS",
            "kind": "openai_compat", "description": "Xiaomi MiMo 语音合成。",
            "requiresKey": True, "baseUrl": "https://api.xiaomimimo.com/v1",
            "capabilities": ["tts"],
        },
    ),
    "decision": (
        {
            "key": "jev", "name": "Jev", "kind": "http",
            "description": "不写正文，只给每一项 0 到 1 的适用概率。",
            "requiresKey": True,
        },
        {
            "key": "microsoft", "name": "Microsoft Decision", "kind": "http",
            "description": "基于 Qwen 微调，只返回概率，不写正文。",
            "requiresKey": True,
        },
        {
            "key": "laya", "name": "Laya", "kind": "local",
            "description": "开源模型，适合本地部署。", "requiresKey": False,
            "builtin": True,
        },
        {
            "key": "custom", "name": "自定义", "kind": "openai_compat",
            "description": "同一决策接口上的其他模型或服务。",
            "requiresKey": False,
        },
    ),
    "search": (
        {
            "key": "tavily", "name": "Tavily", "kind": "tavily",
            "description": "AI 驱动的网络搜索，提供智能摘要问答。",
            "requiresKey": True, "baseUrl": "https://api.tavily.com",
        },
        {
            "key": "brave", "name": "Brave Search", "kind": "brave",
            "description": "注重隐私的独立搜索引擎。",
            "requiresKey": True, "baseUrl": "https://api.search.brave.com",
        },
        {
            "key": "deepseek", "name": "DeepSeek Search", "kind": "openai_compat",
            "description": "DeepSeek 原生搜索，返回排序结果、摘要和来源链接。",
            "requiresKey": True, "baseUrl": "https://api.deepseek.com/v1",
        },
        {
            "key": "google", "name": "Google Search", "kind": "google",
            "description": "基于 Google 自定义搜索引擎的网络搜索。",
            "requiresKey": True, "baseUrl": "https://www.googleapis.com/customsearch/v1",
        },
        {
            "key": "moonshot", "name": "Kimi (Moonshot)", "kind": "openai_compat",
            "description": "Moonshot (Kimi) AI 内置联网搜索能力。",
            "requiresKey": True, "baseUrl": "https://api.moonshot.cn/v1",
        },
        {
            "key": "yuanbao", "name": "元宝搜索", "kind": "tencent",
            "description": "腾讯元宝搜索，覆盖公开网页与腾讯内容生态。",
            "requiresKey": True, "baseUrl": "https://yuanbao.tencent.com",
        },
    ),
}

DEFAULT_SETTINGS_CONFIG: dict[str, dict[str, Any]] = {
    "embedding": {},
    "generation": {
        "defaultImageServiceId": None,
        "defaultVideoServiceId": None,
    },
    "voice_stt": {},
    "voice_tts": {},
    "decision": {
        "filterSkills": True,
        "filterTools": False,
        "filterMembers": True,
    },
    "search": {},
}


def _now() -> int:
    return int(time.time())


def _check_family(family: str) -> str:
    value = family.strip()
    if value not in FAMILIES:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "family", "reason": "unsupported"},
        )
    return value


def _preset_id(family: str, key: str) -> str:
    return f"ms_{family}_{key}"


def _preset_index() -> dict[str, tuple[str, dict[str, Any]]]:
    index: dict[str, tuple[str, dict[str, Any]]] = {}
    for family, entries in CATALOG.items():
        for entry in entries:
            index[_preset_id(family, str(entry["key"]))] = (family, entry)
    return index


def _row(
    conn: sqlite3.Connection, tenant_id: str, service_id: str,
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM model_services WHERE tenant_id = ? AND service_id = ?",
        (tenant_id, service_id),
    ).fetchone()


def _settings_row(
    conn: sqlite3.Connection, tenant_id: str, family: str,
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM model_family_settings"
        " WHERE tenant_id = ? AND family = ?",
        (tenant_id, family),
    ).fetchone()


def _settings_view(
    conn: sqlite3.Connection, tenant_id: str, family: str,
) -> dict[str, Any]:
    row = _settings_row(conn, tenant_id, family)
    config = dict(DEFAULT_SETTINGS_CONFIG.get(family, {}))
    if row is not None:
        try:
            stored = json.loads(str(row["config_json"] or "{}"))
            if isinstance(stored, dict):
                config.update(stored)
        except ValueError:
            pass
    return {
        "family": family,
        "enabled": bool(row["enabled"]) if row is not None else (
            family in ("voice_stt", "voice_tts")
        ),
        "defaultServiceId": (
            str(row["default_service_id"] or "")
            if row is not None and row["default_service_id"] else None
        ),
        "config": config,
    }


def _config_json(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None:
        return {}
    try:
        value = json.loads(str(row["config_json"] or "{}"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _normalize_models(value: Any) -> list[str]:
    if isinstance(value, list):
        raw = value
    elif isinstance(value, str):
        raw = value.replace("，", ",").splitlines()
    else:
        raw = []
    out: list[str] = []
    for item in raw:
        if isinstance(item, list):
            continue
        text = str(item).strip()
        if text and text not in out:
            out.append(text)
    return out


def _service_view(
    conn: sqlite3.Connection,
    tenant_id: str,
    family: str,
    service_id: str,
    provider_key: str,
    meta: dict[str, Any],
    row: sqlite3.Row | None,
    settings: dict[str, Any],
) -> dict[str, Any]:
    config = _config_json(row)
    builtin = bool(meta.get("builtin"))
    requires_key = bool(meta.get("requiresKey"))
    has_key = bool(row is not None and str(row["api_key_enc"] or ""))
    configured = builtin or (
        row is not None and (has_key or not requires_key)
    )
    if builtin:
        status = "available"
    elif configured:
        status = "configured"
    else:
        status = "unconfigured"
    models = _normalize_models(config.get("models")) or _normalize_models(
        meta.get("models")
    )
    return {
        "serviceId": service_id,
        "family": family,
        "providerKey": provider_key,
        "name": str(row["name"] if row is not None else meta.get("name", provider_key)),
        "kind": str(row["kind"] if row is not None else meta.get("kind", "custom")),
        "description": str(meta.get("description") or ""),
        "baseUrl": str(
            (row["base_url"] if row is not None and row["base_url"] else None)
            or meta.get("baseUrl") or ""
        ),
        "configured": configured,
        "hasKey": has_key,
        "status": status,
        "enabled": bool(row["enabled"]) if row is not None else builtin,
        "builtin": builtin,
        "requiresKey": requires_key,
        "isCustom": bool(meta.get("isCustom")),
        "capabilities": list(meta.get("capabilities") or []),
        "models": models,
        "note": str(config.get("note") or ""),
        "config": {
            key: value for key, value in config.items()
            if key not in ("note", "models")
        },
        "isDefault": settings.get("defaultServiceId") == service_id,
        "updatedAt": int(row["updated_at"]) if row is not None else None,
    }


def list_services(
    conn: sqlite3.Connection, tenant_id: str, family: str,
) -> dict[str, Any]:
    fam = _check_family(family)
    settings = _settings_view(conn, tenant_id, fam)
    rows = conn.execute(
        "SELECT * FROM model_services WHERE tenant_id = ? AND family = ?"
        " ORDER BY id",
        (tenant_id, fam),
    ).fetchall()
    by_provider = {str(row["provider_key"]): row for row in rows}
    preset_ids = {
        _preset_id(fam, str(entry["key"]))
        for entry in CATALOG[fam]
    }
    items: list[dict[str, Any]] = []
    for entry in CATALOG[fam]:
        key = str(entry["key"])
        service_id = _preset_id(fam, key)
        items.append(_service_view(
            conn, tenant_id, fam, service_id, key, entry,
            by_provider.get(key), settings,
        ))
    for row in rows:
        if str(row["service_id"]) in preset_ids:
            continue
        service_id = str(row["service_id"])
        meta = {
            "name": str(row["name"]),
            "kind": str(row["kind"]),
            "requiresKey": False,
            "isCustom": True,
            "description": "自定义模型服务。",
            "models": [],
            "baseUrl": "",
        }
        items.append(_service_view(
            conn, tenant_id, fam, service_id, str(row["provider_key"]),
            meta, row, settings,
        ))
    return {"family": fam, "items": items, "settings": settings}


def _validate_base_url(value: str) -> str:
    url = value.strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "baseUrl", "reason": "must_start_with_http"},
        )
    return url


def _write_service(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    family: str,
    service_id: str,
    provider_key: str,
    name: str,
    kind: str,
    base_url: str,
    api_key: str,
    config: dict[str, Any],
    enabled: bool,
    secret_key: str,
    is_new: bool,
) -> None:
    now = _now()
    existing = _row(conn, tenant_id, service_id)
    encrypted = None
    if api_key:
        encrypted = secretbox.encrypt(api_key, secret_key)
    if existing is None:
        conn.execute(
            "INSERT INTO model_services"
            " (tenant_id, service_id, family, provider_key, name, kind,"
            "  base_url, api_key_enc, status, enabled, config_json,"
            "  created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'unconfigured', ?, ?, ?, ?)",
            (
                tenant_id, service_id, family, provider_key, name, kind,
                base_url or None, encrypted, 1 if enabled else 0,
                json.dumps(config, ensure_ascii=False), now, now,
            ),
        )
    else:
        conn.execute(
            "UPDATE model_services SET name = ?, kind = ?, base_url = ?,"
            " api_key_enc = COALESCE(?, api_key_enc), enabled = ?,"
            " config_json = ?, updated_at = ?"
            " WHERE tenant_id = ? AND service_id = ?",
            (
                name, kind, base_url or None, encrypted,
                1 if enabled else 0,
                json.dumps(config, ensure_ascii=False), now,
                tenant_id, service_id,
            ),
        )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id,
        action="model_service.create" if is_new else "model_service.update",
        result="ok", actor_id="admin", resource_type="model_service",
        resource_id=service_id,
        detail={"family": family, "providerKey": provider_key},
    )


def create_service(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    family: str,
    name: str,
    kind: str,
    base_url: str,
    api_key: str,
    config: dict[str, Any],
    secret_key: str,
) -> dict[str, Any]:
    fam = _check_family(family)
    clean = name.strip()
    if not clean:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "name", "reason": "required"},
        )
    url = _validate_base_url(base_url)
    service_id = "ms_" + secrets.token_hex(8)
    merged = dict(config)
    merged["models"] = _normalize_models(merged.get("models"))
    _write_service(
        conn, tenant_id=tenant_id, family=fam, service_id=service_id,
        provider_key=service_id, name=clean, kind=kind.strip() or "custom",
        base_url=url, api_key=api_key.strip(), config=merged, enabled=True,
        secret_key=secret_key, is_new=True,
    )
    return {
        "family": fam,
        "item": _service_view(
            conn, tenant_id, fam, service_id, service_id,
            {
                "name": clean, "kind": kind.strip() or "custom",
                "requiresKey": False, "isCustom": True,
                "description": "自定义模型服务。",
            },
            _row(conn, tenant_id, service_id),
            _settings_view(conn, tenant_id, fam),
        ),
    }


def _resolve_service(
    conn: sqlite3.Connection, tenant_id: str, service_id: str,
) -> tuple[str, str, dict[str, Any], sqlite3.Row | None]:
    prefetched = _preset_index().get(service_id)
    row = _row(conn, tenant_id, service_id)
    if prefetched is not None:
        family, meta = prefetched
        return family, str(meta["key"]), meta, row
    if row is not None:
        meta = {
            "name": str(row["name"]),
            "kind": str(row["kind"]),
            "requiresKey": False,
            "isCustom": True,
            "description": "自定义模型服务。",
        }
        return str(row["family"]), str(row["provider_key"]), meta, row
    raise AppError("NOT_FOUND", details={"serviceId": service_id})


def update_service(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    service_id: str,
    name: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    config: dict[str, Any] | None = None,
    enabled: bool | None = None,
    secret_key: str,
) -> dict[str, Any]:
    family, provider_key, meta, row = _resolve_service(
        conn, tenant_id, service_id,
    )
    existing_config = _config_json(row)
    merged_config = dict(existing_config)
    if config is not None:
        merged_config.update(config)
    if "models" in merged_config:
        merged_config["models"] = _normalize_models(merged_config.get("models"))
    clean_name = (
        name.strip() if name is not None and name.strip()
        else str(row["name"] if row is not None else meta.get("name", ""))
    )
    kind = str(row["kind"] if row is not None else meta.get("kind", "custom"))
    raw_url = (
        base_url if base_url is not None
        else (
            str(row["base_url"] or "") if row is not None
            else str(meta.get("baseUrl") or "")
        )
    )
    clean_url = _validate_base_url(raw_url)
    clean_key = api_key.strip() if api_key is not None else ""
    _write_service(
        conn, tenant_id=tenant_id, family=family, service_id=service_id,
        provider_key=provider_key, name=clean_name, kind=kind,
        base_url=clean_url, api_key=clean_key, config=merged_config,
        enabled=True if enabled is None else enabled,
        secret_key=secret_key, is_new=row is None,
    )
    return {
        "family": family,
        "item": _service_view(
            conn, tenant_id, family, service_id, provider_key, meta,
            _row(conn, tenant_id, service_id),
            _settings_view(conn, tenant_id, family),
        ),
    }


def delete_service(
    conn: sqlite3.Connection, *, tenant_id: str, service_id: str,
) -> None:
    family, _, _, row = _resolve_service(conn, tenant_id, service_id)
    if row is None:
        raise AppError("NOT_FOUND", details={"serviceId": service_id})
    conn.execute(
        "DELETE FROM model_services WHERE tenant_id = ? AND service_id = ?",
        (tenant_id, service_id),
    )
    conn.execute(
        "UPDATE model_family_settings SET default_service_id = NULL,"
        " updated_at = ? WHERE tenant_id = ? AND family = ?"
        " AND default_service_id = ?",
        (_now(), tenant_id, family, service_id),
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="model_service.delete",
        result="ok", actor_id="admin", resource_type="model_service",
        resource_id=service_id, detail={"family": family},
    )


def save_settings(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    family: str,
    enabled: bool | None = None,
    default_service_id: str | None = None,
    update_default: bool = False,
    config: dict[str, Any] | None = None,
    actor_id: str = "admin",
) -> dict[str, Any]:
    fam = _check_family(family)
    current = _settings_view(conn, tenant_id, fam)
    next_enabled = current["enabled"] if enabled is None else bool(enabled)
    next_default = current["defaultServiceId"]
    if update_default:
        next_default = (default_service_id or "").strip() or None
    next_config = dict(current["config"])
    if config is not None:
        next_config.update(config)
    now = _now()
    conn.execute(
        "INSERT INTO model_family_settings"
        " (tenant_id, family, enabled, default_service_id, config_json, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(tenant_id, family) DO UPDATE SET"
        " enabled = excluded.enabled,"
        " default_service_id = excluded.default_service_id,"
        " config_json = excluded.config_json,"
        " updated_at = excluded.updated_at",
        (
            tenant_id, fam, 1 if next_enabled else 0, next_default,
            json.dumps(next_config, ensure_ascii=False), now,
        ),
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="model_family.settings",
        result="ok", actor_id=actor_id, resource_type="model_family",
        resource_id=fam,
        detail={"enabled": next_enabled, "defaultServiceId": next_default},
    )
    return _settings_view(conn, tenant_id, fam)


__all__ = [
    "CATALOG",
    "FAMILIES",
    "create_service",
    "delete_service",
    "list_services",
    "save_settings",
    "update_service",
]

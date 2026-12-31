"""Preset provider/model catalog + startup sync (LV2-05 / MD-3).

The admin UI ships a static catalog of preset providers/models. The backend
keeps the same catalog here so startup can merge missing preset models into
existing provider rows without overwriting anything the user modified
(``models.updated_by`` non-null). Invalid default models are repaired to the
next enabled model.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import Any

PRESET_PROVIDERS: tuple[dict[str, Any], ...] = (
    {
        "key": "deepseek", "name": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "models": ["deepseek-chat", "deepseek-reasoner"],
    },
    {
        "key": "qwen", "name": "通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": ["qwen-max", "qwen-plus", "qwen-turbo"],
    },
    {
        "key": "glm", "name": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": ["glm-4-plus", "glm-4-flash"],
    },
    {
        "key": "doubao", "name": "豆包 / 火山方舟",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "models": ["doubao-pro-32k", "doubao-lite-32k"],
    },
    {
        "key": "kimi", "name": "Kimi (Moonshot)",
        "base_url": "https://api.moonshot.cn/v1",
        "models": ["kimi-k2", "moonshot-v1-8k"],
    },
    {
        "key": "siliconflow", "name": "SiliconFlow",
        "base_url": "https://api.siliconflow.cn/v1",
        "models": ["deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct"],
    },
    {
        "key": "minimax", "name": "MiniMax",
        "base_url": "https://api.minimax.cn/v1",
        "models": ["MiniMax-Text-01", "abab6.5s-chat"],
    },
    {
        "key": "hunyuan", "name": "腾讯云",
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "models": ["hunyuan-turbos-latest", "hunyuan-large"],
    },
    {
        "key": "spark", "name": "讯飞星火",
        "base_url": "https://spark-api-open.xf-yun.com/v1",
        "models": ["4.0Ultra", "generalv3.5"],
    },
    {
        "key": "modelscope", "name": "ModelScope",
        "base_url": "https://api-inference.modelscope.cn/v1",
        "models": ["Qwen/Qwen2.5-72B-Instruct"],
    },
    {
        "key": "mimo", "name": "小米 MiMo",
        "base_url": "https://api.xiaomimimo.com/v1",
        "models": ["mimo-v2-flash"],
    },
    {
        "key": "openai", "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "models": ["gpt-4o", "gpt-4o-mini"],
    },
)


def _norm_url(value: object) -> str:
    return str(value or "").strip().rstrip("/").lower()


def _preset_of(provider: sqlite3.Row) -> dict[str, Any] | None:
    name = str(provider["name"] or "").strip().lower()
    url = _norm_url(provider["base_url"])
    for preset in PRESET_PROVIDERS:
        if name == preset["name"].lower() or name == preset["key"].lower():
            return preset
        if url and url == _norm_url(preset["base_url"]):
            return preset
    return None


def _deterministic_model_id(provider_id: str, name: str) -> str:
    digest = hashlib.sha256(
        f"{provider_id}:{name}".encode(),
    ).hexdigest()[:16]
    return f"md_preset_{digest}"


def repair_default_models(conn: sqlite3.Connection, *, tenant_id: str) -> int:
    """Replace invalid provider defaults and missing/disabled model defaults."""
    repaired = 0
    providers = conn.execute(
        "SELECT provider_id, default_model FROM providers WHERE tenant_id = ?",
        (tenant_id,),
    ).fetchall()
    rows = conn.execute(
        """
        SELECT m.provider_id, m.model_id, m.name, m.enabled, m.is_default,
               p.enabled AS provider_enabled, p.status AS provider_status
        FROM models m JOIN providers p ON p.provider_id = m.provider_id
        WHERE p.tenant_id = ?
        ORDER BY m.is_default DESC, m.id
        """,
        (tenant_id,),
    ).fetchall()
    enabled_by_provider: dict[str, list[str]] = {}
    for row in rows:
        if (
            bool(row["enabled"])
            and bool(row["provider_enabled"])
            and str(row["provider_status"]) != "error"
        ):
            enabled_by_provider.setdefault(str(row["provider_id"]), []).append(
                str(row["name"]),
            )
    provider_defaults: dict[str, str] = {}
    for provider in providers:
        provider_id = str(provider["provider_id"])
        enabled = enabled_by_provider.get(provider_id, [])
        current = str(provider["default_model"] or "").strip() or None
        if current is not None and current not in enabled:
            replacement = enabled[0] if enabled else None
            conn.execute(
                "UPDATE providers SET default_model = ?, updated_at = ?"
                " WHERE tenant_id = ? AND provider_id = ?",
                (replacement, int(time.time()), tenant_id, provider_id),
            )
            current = replacement
            repaired += 1
        provider_defaults[provider_id] = current or ""
    enabled_model_ids = {
        str(row["model_id"]) for row in rows
        if bool(row["enabled"]) and bool(row["provider_enabled"])
        and str(row["provider_status"]) != "error"
    }
    default_rows = conn.execute(
        """
        SELECT m.model_id, m.enabled, m.provider_id, m.name
        FROM models m JOIN providers p ON p.provider_id = m.provider_id
        WHERE p.tenant_id = ? AND m.is_default = 1
        """,
        (tenant_id,),
    ).fetchall()
    valid_defaults = [
        row for row in default_rows
        if bool(row["enabled"]) and str(row["model_id"]) in enabled_model_ids
    ]
    for row in default_rows:
        if not bool(row["enabled"]):
            conn.execute(
                "UPDATE models SET is_default = 0 WHERE model_id = ?",
                (str(row["model_id"]),),
            )
            repaired += 1
    if not valid_defaults and rows:
        candidates = [row for row in rows if bool(row["enabled"])]
        if candidates:
            choice = next(
                (
                    row for row in candidates
                    if str(row["name"]) == provider_defaults.get(
                        str(row["provider_id"]), "",
                    )
                ),
                candidates[0],
            )
            conn.execute(
                "UPDATE models SET is_default = 1 WHERE model_id = ?",
                (str(choice["model_id"]),),
            )
            repaired += 1
    if repaired:
        conn.commit()
    return repaired


def sync_preset_models(
    conn: sqlite3.Connection, *, tenant_id: str = "default",
) -> dict[str, Any]:
    """Merge missing preset models for matching providers.

    User-modified rows (``updated_by`` non-null) are never overwritten and
    custom models are never removed.
    """
    inserted = 0
    skipped_modified = 0
    providers = conn.execute(
        "SELECT * FROM providers WHERE tenant_id = ? ORDER BY id",
        (tenant_id,),
    ).fetchall()
    for provider in providers:
        preset = _preset_of(provider)
        if preset is None:
            continue
        provider_id = str(provider["provider_id"])
        existing = {
            str(row["name"]): row for row in conn.execute(
                "SELECT * FROM models WHERE provider_id = ?", (provider_id,),
            ).fetchall()
        }
        for name in preset["models"]:
            row = existing.get(name)
            if row is None:
                conn.execute(
                    "INSERT OR IGNORE INTO models"
                    " (model_id, provider_id, name, caps_json, enabled,"
                    "  updated_by, preset_key)"
                    " VALUES (?, ?, ?, '{\"supports_tools\": true}', 1, NULL, ?)",
                    (
                        _deterministic_model_id(provider_id, name),
                        provider_id, name, str(preset["key"]),
                    ),
                )
                inserted += 1
                continue
            updated_by = row["updated_by"] if "updated_by" in row.keys() else None
            if updated_by:
                skipped_modified += 1
                continue
            if "preset_key" in row.keys() and not row["preset_key"]:
                conn.execute(
                    "UPDATE models SET preset_key = ? WHERE model_id = ?",
                    (str(preset["key"]), str(row["model_id"])),
                )
        names = [
            str(row["name"]) for row in conn.execute(
                "SELECT name FROM models WHERE provider_id = ? ORDER BY id",
                (provider_id,),
            ).fetchall()
        ]
        conn.execute(
            "UPDATE providers SET models_json = ? WHERE provider_id = ?",
            (json.dumps({"models": names}, ensure_ascii=False), provider_id),
        )
    if inserted:
        conn.commit()
    repaired = repair_default_models(conn, tenant_id=tenant_id)
    return {
        "inserted": inserted,
        "skippedModified": skipped_modified,
        "repairedDefaults": repaired,
    }


__all__ = [
    "PRESET_PROVIDERS",
    "repair_default_models",
    "sync_preset_models",
]

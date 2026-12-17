"""Optional model-based memory extraction.

The rule extractor stays the default and the fallback. When a user selects a
configured extractor model, raw turn text is sent once with a strict JSON
schema; invalid output or provider errors fall back to the rule extractor.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from polyopus.domains.agents.models import Registry
from polyopus.domains.memory.service import (
    Candidate,
    screen_ephemeral,
    screen_sensitive,
)
from polyopus.kernel.models.gateway import (
    ChatMessage,
    FinishDelta,
    ModelRequest,
    TextDelta,
)

KINDS = {"fact", "preference", "episode", "profile", "skill"}
MAX_ITEMS = 20
MAX_TEXT = 2_000
MAX_INPUT = 8_000

SYSTEM_PROMPT = """你是记忆提取器。只输出一个 JSON 对象，不要 Markdown 代码块或解释。
格式：{"items":[{"kind":"fact|preference|episode|profile|skill","text":"独立、可复用的中文陈述","confidence":0.0}]}
规则：
- 只提取用户明确表达、值得长期记住的内容：稳定偏好、事实、重要经历、画像、技能。
- 忽略寒暄、一次性任务、临时天气、密码/密钥/邮箱/身份证等敏感信息。
- text 必须脱离当前对话也能读懂；不要加入助手推测。
- 没有可提取内容时输出 {"items":[]}；最多 20 条。"""


def _prompt(raw_items: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for item in raw_items:
        if item.get("role") != "user":
            continue
        text = str(item.get("text") or "").strip()
        if text:
            lines.append(text)
    joined = "\n\n".join(lines)
    return joined[:MAX_INPUT]


def _parse(text: str) -> list[dict[str, Any]] | None:
    value = text.strip()
    if value.startswith("```"):
        value = re.sub(r"^```[a-zA-Z]*\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    start = value.find("{")
    end = value.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(value[start:end + 1])
    except ValueError:
        return None
    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return None
    return [item for item in items if isinstance(item, dict)]


async def extract_with_model(
    conn: sqlite3.Connection,
    raw_items: list[dict[str, Any]],
    *,
    model_hint: str,
    tenant_id: str = "default",
) -> list[Candidate] | None:
    """Return candidates, or None when the model is unavailable/invalid."""
    hint = model_hint.strip()
    if not hint:
        return None
    prompt = _prompt(raw_items)
    if not prompt:
        return []
    resolved = Registry(conn, tenant_id=tenant_id).resolve(hint)
    if resolved.fake:
        return None
    messages = (
        ChatMessage(role="system", content=SYSTEM_PROMPT),
        ChatMessage(role="user", content=prompt),
    )
    text = ""
    try:
        async for delta in resolved.gateway.stream(ModelRequest(
            model=resolved.model,
            messages=messages,
            temperature=0.1,
            max_output_tokens=1200,
            response_format="json_object",
            tenant_id=tenant_id,
            metadata={"purpose": "memory_extract"},
        )):
            if isinstance(delta, TextDelta):
                text += delta.text
            elif isinstance(delta, FinishDelta) and delta.reason == "error":
                return None
    except Exception:  # noqa: BLE001 - extraction must never break a turn
        return None
    rows = _parse(text)
    if rows is None:
        return None

    out: list[Candidate] = []
    seen: set[str] = set()
    for row in rows[:MAX_ITEMS]:
        kind = str(row.get("kind") or "").strip().lower()
        text_value = str(row.get("text") or "").strip()
        if kind not in KINDS or not text_value or len(text_value) > MAX_TEXT:
            continue
        if screen_sensitive(text_value) or screen_ephemeral(text_value):
            continue
        key = re.sub(r"[\s，。,.!！？?：:；;、]+", "", text_value).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            confidence = float(row.get("confidence", 0.8))
        except (TypeError, ValueError):
            confidence = 0.8
        out.append(Candidate(
            kind=kind,
            text=text_value,
            confidence=max(0.0, min(confidence, 0.99)),
            source="model_inferred",
            evidence={"rule": "model_extractor", "model": resolved.model},
        ))
    return out

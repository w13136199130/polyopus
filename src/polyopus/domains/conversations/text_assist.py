"""Composer text assistance (G-CHAT-02).

Rewrites a draft message through the configured model gateway before it is
sent. FakeModel is refused so dev/test never pretend to polish text; an
unconfigured tenant gets ``MODEL_NOT_CONFIGURED`` just like skill polishing.
"""

from __future__ import annotations

import sqlite3

from polyopus.domains.agents.models import Registry
from polyopus.kernel.models.gateway import (
    ChatMessage,
    ModelRequest,
    ModelUnavailableError,
    TextDelta,
)
from polyopus.platform.errors import AppError

TEXT_ASSIST_ACTIONS: tuple[str, ...] = (
    "polish", "shorten", "expand", "formal", "casual",
)
MAX_TEXT_CHARS = 20_000

_INSTRUCTIONS: dict[str, str] = {
    "polish": "润色这段输入，让它更清晰、自然、简洁",
    "shorten": "精简这段输入，保留关键信息和原意",
    "expand": "在不改变原意的前提下，把这段输入补充得更完整",
    "formal": "把这段输入改写成更正式、克制的表达",
    "casual": "把这段输入改写成更口语、自然的表达",
}


def build_prompt(action: str, text: str, locale: str | None = None) -> tuple[str, str]:
    """System + user prompts for one assist action."""
    language = "英文" if (locale or "").lower().startswith("en") else "中文"
    system = (
        "你是对话输入编辑助手。只返回处理后的文本，不要解释、不要加引号、"
        f"不要使用 Markdown 代码块。保持原意和事实，使用{language}。"
    )
    instruction = _INSTRUCTIONS.get(action, _INSTRUCTIONS["polish"])
    return system, f"{instruction}：\n\n{text}"


async def assist(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    text: str,
    action: str = "polish",
    locale: str | None = None,
) -> dict[str, object]:
    if action not in TEXT_ASSIST_ACTIONS:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "action", "allowed": list(TEXT_ASSIST_ACTIONS)},
        )
    cleaned = text.strip()
    if not cleaned:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "text", "reason": "empty"},
        )
    if len(cleaned) > MAX_TEXT_CHARS:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "text", "maxLength": MAX_TEXT_CHARS},
        )
    registry = Registry(conn, tenant_id=tenant_id)
    resolved = registry.resolve()
    if resolved.fake:
        raise AppError(
            "MODEL_NOT_CONFIGURED",
            details={"reason": "configure a model provider first"},
        )
    system, prompt = build_prompt(action, cleaned, locale)
    request = ModelRequest(
        model=resolved.model,
        messages=(
            ChatMessage(role="system", content=system),
            ChatMessage(role="user", content=prompt),
        ),
        temperature=0.3,
        max_output_tokens=min(max(256, len(cleaned) * 2), 1200),
        tenant_id=tenant_id,
    )
    chunks: list[str] = []
    try:
        async for delta in resolved.gateway.stream(request):
            if isinstance(delta, TextDelta):
                chunks.append(delta.text)
    except ModelUnavailableError as exc:
        raise AppError(
            "MODEL_NOT_AVAILABLE", details={"reason": exc.code},
        ) from exc
    result = "".join(chunks).strip()
    if not result:
        raise AppError("MODEL_NOT_AVAILABLE", details={"reason": "empty_output"})
    return {"text": result, "action": action}


__all__ = [
    "MAX_TEXT_CHARS", "TEXT_ASSIST_ACTIONS", "assist", "build_prompt",
]

"""Slash command registry for the chat composer (G-CHAT-01).

The backend is the single source for what a slash command is called, what it
does and how it is described; the composer renders the menu and builds the
``/help`` summary from this list instead of hard-coding copy in the UI.
"""

from __future__ import annotations

from typing import Any

from polyopus.platform.i18n import FALLBACK, normalize_locale

_COMMANDS: tuple[dict[str, Any], ...] = (
    {
        "name": "new",
        "action": "new_thread",
        "locale": {
            "zh-CN": {
                "title": "新建会话",
                "description": "新建一个会话",
            },
            "en": {
                "title": "New conversation",
                "description": "Start a new conversation",
            },
        },
    },
    {
        "name": "plan",
        "action": "set_mode",
        "mode": "plan",
        "locale": {
            "zh-CN": {
                "title": "计划模式",
                "description": "先给出执行计划，再动手",
            },
            "en": {
                "title": "Plan mode",
                "description": "Draft a plan before acting",
            },
        },
    },
    {
        "name": "ask",
        "action": "set_mode",
        "mode": "ask",
        "locale": {
            "zh-CN": {
                "title": "提问模式",
                "description": "先澄清问题，不执行工具",
            },
            "en": {
                "title": "Ask mode",
                "description": "Ask clarifying questions without running tools",
            },
        },
    },
    {
        "name": "act",
        "action": "set_mode",
        "mode": "act",
        "locale": {
            "zh-CN": {
                "title": "执行模式",
                "description": "直接执行；写操作仍按策略审批",
            },
            "en": {
                "title": "Act mode",
                "description": "Act directly; writes still follow approval policy",
            },
        },
    },
    {
        "name": "compact",
        "action": "compact",
        "locale": {
            "zh-CN": {
                "title": "压缩上下文",
                "description": "压缩较早的上下文并保留关键引用",
            },
            "en": {
                "title": "Compact context",
                "description": "Compact older context while keeping key references",
            },
        },
    },
    {
        "name": "export",
        "action": "export",
        "locale": {
            "zh-CN": {
                "title": "导出对话",
                "description": "导出当前对话为 Markdown",
            },
            "en": {
                "title": "Export conversation",
                "description": "Download the current conversation as Markdown",
            },
        },
    },
    {
        "name": "help",
        "action": "help",
        "locale": {
            "zh-CN": {
                "title": "帮助",
                "description": "查看可用命令",
            },
            "en": {
                "title": "Help",
                "description": "Show available slash commands",
            },
        },
    },
)

SLASH_COMMAND_NAMES: tuple[str, ...] = tuple(
    str(command["name"]) for command in _COMMANDS
)


def slash_command_list(locale: str | None = None) -> dict[str, Any]:
    """Return the contract ``SlashCommandList`` for one normalized locale."""
    loc = normalize_locale(locale)
    label_key = "zh-CN" if loc == "zh-CN" else FALLBACK
    items: list[dict[str, Any]] = []
    for command in _COMMANDS:
        copy = command["locale"].get(label_key) or command["locale"][FALLBACK]
        item: dict[str, Any] = {
            "name": command["name"],
            "usage": f"/{command['name']}",
            "title": copy["title"],
            "description": copy["description"],
            "action": command["action"],
        }
        if "mode" in command:
            item["mode"] = command["mode"]
        items.append(item)
    return {"locale": loc, "items": items}


__all__ = ["SLASH_COMMAND_NAMES", "slash_command_list"]

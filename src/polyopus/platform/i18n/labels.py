"""Server-side localized tool labels (N-05).

The label catalog is the single backend source for ``GET /tool-labels`` and
mirrors the frontend ``TOOL_META`` keys so both trees stay aligned. Locales
are normalized with the same ``en`` / ``zh-CN`` fallback as error catalogs.
"""

from __future__ import annotations

from typing import Any

from polyopus.platform.i18n import FALLBACK, normalize_locale

# key -> (zh-CN, en, icon, order)
_TOOL_LABELS: dict[str, tuple[str, str, str]] = {
    "fs.list": ("列出目录", "List folder", "📂"),
    "fs.read": ("读取文件", "Read file", "📄"),
    "fs.write": ("写入文件", "Write file", "✏️"),
    "fs.edit": ("编辑文件", "Edit file", "📝"),
    "fs.delete": ("删除文件", "Delete file", "🗑️"),
    "fs.glob": ("查找文件", "Find files", "🔍"),
    "fs.grep": ("搜索内容", "Search content", "🔎"),
    "shell.exec": ("执行命令", "Run command", "💻"),
    "git.push": ("推送代码", "Push code", "🚀"),
    "http.post": ("发送请求", "Send request", "🌐"),
    "web.search": ("联网搜索", "Web search", "🌐"),
    "web.fetch": ("读取网页", "Read webpage", "🌐"),
    "memory.search": ("检索记忆", "Search memory", "🧠"),
    "memory.get": ("读取记忆", "Read memory", "📖"),
    "memory.save": ("保存记忆", "Save memory", "💾"),
    "knowledge.search": ("检索知识库", "Search knowledge", "📚"),
    "cron.list": ("列出定时任务", "List cron jobs", "🕘"),
    "cron.get": ("查看定时任务", "View cron job", "👁️"),
    "cron.create": ("创建定时任务", "Create cron job", "➕"),
    "cron.update": ("更新定时任务", "Update cron job", "✏️"),
    "cron.delete": ("删除定时任务", "Delete cron job", "🗑️"),
    "cron.run_now": ("立即执行定时任务", "Run cron job now", "▶️"),
    "agent.list": ("列出专家", "List experts", "🧑‍💻"),
    "skill.read": ("读取技能", "Read skill", "✦"),
    "artifact.read": ("读取产物", "Read artifact", "📦"),
    "time.now": ("当前时间", "Current time", "🕒"),
    "demo.sleep": ("演示等待", "Demo sleep", "⏱️"),
    "demo_sleep": ("演示等待", "Demo sleep", "⏱️"),
    "subagent": ("子智能体任务", "Subagent task", "👥"),
    "subagent.delegate": ("子智能体任务", "Subagent task", "👥"),
}

TOOL_LABEL_KEYS: tuple[str, ...] = tuple(_TOOL_LABELS)


def tool_label_map(locale: str | None = None) -> dict[str, Any]:
    """Return the contract ``LabelMap`` for one normalized locale."""
    loc = normalize_locale(locale)
    entries: list[dict[str, str]] = []
    for key in TOOL_LABEL_KEYS:
        zh, en, icon = _TOOL_LABELS[key]
        label = zh if loc == "zh-CN" else (en or FALLBACK)
        entry = {"key": key, "label": label}
        if icon:
            entry["icon"] = icon
        entries.append(entry)
    return {"locale": loc, "entries": entries}


def tool_labels(locale: str | None = None) -> dict[str, str]:
    return {
        str(entry["key"]): str(entry["label"])
        for entry in tool_label_map(locale)["entries"]
    }


__all__ = ["TOOL_LABEL_KEYS", "tool_label_map", "tool_labels"]

"""web.search: route a search query through the configured search provider."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from polyopus.kernel.models.gateway import ToolSpec
from polyopus.kernel.tools.fs_read import ToolError, ToolResult

WEB_SEARCH_SPEC = ToolSpec(
    name="web.search",
    description=(
        "使用管理员配置的第三方搜索服务联网搜索；未配置时返回降级提示，"
        "不会伪造搜索结果。"
    ),
    parameters_json_schema={
        "type": "object",
        "required": ["query"],
        "properties": {
            "query": {"type": "string", "description": "搜索关键词或问题"},
            "max_results": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20,
                "description": "返回结果数量，默认 5",
            },
        },
    },
)


def execute_web_search(
    _root: Path,
    arguments_json: str,
    *,
    conn: sqlite3.Connection | None = None,
    tenant_id: str = "default",
) -> ToolResult:
    try:
        args: dict[str, Any] = json.loads(arguments_json or "{}")
    except json.JSONDecodeError as exc:
        raise ToolError("TOOL_ARGS_INVALID", str(exc)) from exc
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("TOOL_ARGS_INVALID", "query is required")
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "web.search needs a database connection")
    from polyopus.domains.models import runtime
    from polyopus.platform.errors import AppError

    try:
        max_results = int(args.get("max_results") or 5)
    except (TypeError, ValueError):
        max_results = 5
    try:
        output = runtime.web_search(
            conn, tenant_id, query, max_results=max_results,
        )
    except AppError as exc:
        raise ToolError(exc.normalized_code(), str(exc)) from exc
    return ToolResult(ok=True, output=output)

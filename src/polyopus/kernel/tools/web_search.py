"""web.search spec + argument parsing (pure kernel; domain supplies the runner)."""

from __future__ import annotations

import json
from typing import Any

from polyopus.kernel.models.gateway import ToolSpec
from polyopus.kernel.tools.fs_read import ToolError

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
    cache_ttl_seconds=300.0,
    rate_limit_per_minute=60,
    cost_micros=2000,
)


def parse_web_search_arguments(arguments_json: str) -> tuple[str, int]:
    """Validate tool arguments; the domain layer performs the actual search."""
    try:
        args: dict[str, Any] = json.loads(arguments_json or "{}")
    except json.JSONDecodeError as exc:
        raise ToolError("TOOL_ARGS_INVALID", str(exc)) from exc
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("TOOL_ARGS_INVALID", "query is required")
    try:
        max_results = int(args.get("max_results") or 5)
    except (TypeError, ValueError):
        max_results = 5
    return query, max_results

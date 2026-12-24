"""web.fetch spec (pure kernel; domain supplies the safe egress runner)."""

from __future__ import annotations

from polyopus.kernel.models.gateway import ToolSpec

WEB_FETCH_SPEC = ToolSpec(
    name="web.fetch",
    description=(
        "读取一个公开网页的标题和正文（仅 HTTPS，受出站安全策略保护，"
        "拒绝本地/私网地址；返回截断后的纯文本）。"
    ),
    execution="async",
    timeout_seconds=30.0,
    cache_ttl_seconds=120.0,
    rate_limit_per_minute=120,
    cost_micros=500,
    parameters_json_schema={
        "type": "object",
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "description": "要读取的 HTTPS 网页地址"},
            "max_chars": {
                "type": "integer",
                "minimum": 200,
                "maximum": 12000,
                "description": "返回正文的最大字符数，默认 4000",
            },
        },
    },
)

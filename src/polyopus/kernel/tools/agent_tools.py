"""Agent catalog tool spec (domain-backed)."""

from __future__ import annotations

from polyopus.kernel.models.gateway import ToolSpec

AGENT_LIST_SPEC = ToolSpec(
    name="agent.list",
    description="列出当前租户可用的专家（名称、ID、描述、模型与状态），便于路由或建议。",
    parameters_json_schema={
        "type": "object",
        "properties": {
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 100,
                "description": "最多返回数量，默认 50",
            },
        },
    },
    cache_ttl_seconds=15.0,
    rate_limit_per_minute=60,
)

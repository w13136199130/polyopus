"""Knowledge base search tool spec (domain-backed)."""

from __future__ import annotations

from polyopus.kernel.models.gateway import ToolSpec

KNOWLEDGE_SEARCH_SPEC = ToolSpec(
    name="knowledge.search",
    description=(
        "在当前用户可访问的知识库中检索依据，返回命中片段与来源；"
        "未指定 kb_id 时搜索所有可访问知识库。"
    ),
    parameters_json_schema={
        "type": "object",
        "required": ["query"],
        "properties": {
            "query": {"type": "string", "description": "要检索的问题或关键词"},
            "kb_id": {"type": "string", "description": "可选：限定某个知识库 ID"},
            "top_k": {
                "type": "integer",
                "minimum": 1,
                "maximum": 10,
                "description": "最多返回条数，默认 5",
            },
        },
    },
    cache_ttl_seconds=30.0,
    rate_limit_per_minute=120,
)

"""Memory tool specs (search/get/save) — domain-backed implementations."""

from __future__ import annotations

from polyopus.kernel.models.gateway import ToolSpec

MEMORY_KINDS = ("fact", "preference", "episode", "profile", "skill")

MEMORY_SEARCH_SPEC = ToolSpec(
    name="memory.search",
    description="检索当前用户的长期记忆（事实、偏好、画像等），返回匹配片段与分数。",
    parameters_json_schema={
        "type": "object",
        "required": ["query"],
        "properties": {
            "query": {"type": "string", "description": "检索关键词或问题"},
            "kind": {
                "type": "string",
                "enum": list(MEMORY_KINDS),
                "description": "可选记忆类型过滤",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20,
                "description": "返回条数，默认 5",
            },
        },
    },
    cache_ttl_seconds=10.0,
    rate_limit_per_minute=120,
)

MEMORY_GET_SPEC = ToolSpec(
    name="memory.get",
    description="按 ID 读取一条长期记忆的完整内容。",
    parameters_json_schema={
        "type": "object",
        "required": ["atom_id"],
        "properties": {
            "atom_id": {"type": "string", "description": "记忆原子 ID（ma_...）"},
        },
    },
    cache_ttl_seconds=10.0,
    rate_limit_per_minute=120,
)

MEMORY_SAVE_SPEC = ToolSpec(
    name="memory.save",
    description=(
        "保存一条用户明确要求记住的长期记忆。写操作需要用户审批；"
        "不要保存密码、密钥或一次性临时信息。"
    ),
    parameters_json_schema={
        "type": "object",
        "required": ["text"],
        "properties": {
            "text": {
                "type": "string",
                "maxLength": 2000,
                "description": "要记住的内容，简洁明确",
            },
            "kind": {
                "type": "string",
                "enum": list(MEMORY_KINDS),
                "description": "记忆类型，默认 fact",
            },
        },
    },
    rate_limit_per_minute=120,
)

"""skill.read spec: progressive skill-disclosure on-demand body reader."""

from __future__ import annotations

from polyopus.kernel.models.gateway import ToolSpec

SKILL_READ_TOOL = "skill.read"

SKILL_READ_SPEC = ToolSpec(
    name=SKILL_READ_TOOL,
    description=(
        "按 slug 读取当前专家已装配且未禁用的技能正文（SKILL.md）。"
        "system prompt 的 Skills 段只包含索引；仅在需要执行某项技能时调用，"
        "单次最多 32KB，返回 content_hash。"
    ),
    parameters_json_schema={
        "type": "object",
        "required": ["slug"],
        "properties": {
            "slug": {
                "type": "string",
                "description": "技能 slug（见 system prompt 的 Skills 索引）",
            },
        },
    },
    rate_limit_per_minute=120,
)

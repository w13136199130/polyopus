"""Structured plan submission tool (P1-02)."""

from __future__ import annotations

from polyopus.kernel.models.gateway import ToolSpec

PLAN_SUBMIT_SPEC = ToolSpec(
    name="plan.submit",
    description=(
        "在 Plan 模式提交结构化执行计划。每个任务包含任务描述、依赖、负责人、"
        "验收标准、预算与预期产物；系统会持久化为 plan_id + revision，"
        "只有用户明确确认后才会执行，提交本身不修改工作区。"
    ),
    parameters_json_schema={
        "type": "object",
        "required": ["tasks"],
        "properties": {
            "title": {"type": "string", "maxLength": 200},
            "summary": {"type": "string", "maxLength": 4000},
            "budget": {"type": "object"},
            "tasks": {
                "type": "array",
                "minItems": 1,
                "maxItems": 50,
                "items": {
                    "type": "object",
                    "required": ["task"],
                    "properties": {
                        "id": {"type": "string", "maxLength": 64},
                        "task": {"type": "string", "maxLength": 4000},
                        "dependsOn": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "assignee": {"type": "string", "maxLength": 128},
                        "acceptance": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "budget": {"type": "object"},
                        "expectedArtifacts": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                        "priority": {"type": "integer"},
                    },
                },
            },
        },
    },
    rate_limit_per_minute=30,
)

PLAN_SUBMIT_TOOL = PLAN_SUBMIT_SPEC.name

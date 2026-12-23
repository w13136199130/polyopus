"""async.result: query the outcome of an async tool call from the same thread."""

from __future__ import annotations

from polyopus.kernel.models.gateway import ToolSpec

ASYNC_RESULT_SPEC = ToolSpec(
    name="async.result",
    description=(
        "查询本会话异步工具调用的状态/结果（使用异步工具返回的 tool_call_id；"
        "仍在运行时可稍后再次查询）。"
    ),
    parameters_json_schema={
        "type": "object",
        "properties": {
            "tool_call_id": {
                "type": "string",
                "description": "异步工具返回的 tool_call_id",
            },
        },
        "required": ["tool_call_id"],
    },
)

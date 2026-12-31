"""P1-10: built-in flood-impact report capability pack declaration."""

from __future__ import annotations

from polyopus.domains.capabilities import packs as capability_packs
from polyopus.kernel.models.gateway import ToolSpec
from polyopus.kernel.tools import ToolPolicySpec, register_tool_pack

PACK_ID = "flood_report"

REPORT_EXTRACT_SPEC = ToolSpec(
    name="report.extract",
    description=(
        "提交或查询洪评报告（防洪评价/洪水影响评价报告）的结构化提取任务。"
        "根据用户意图决定是否调用：用户要求提取、解析、整理或输出洪评报告内容时调用；"
        "只是上传保存、询问文件信息或明确不提取时不要调用。"
        "可以传 reportId 或聊天附件 attachmentId；已有排队中/运行中或已完成任务时会复用，"
        "仅在用户明确要求重新提取时传 force=true。"
        "返回 reportId、runId、status、progress 和 Markdown/DOCX/JSON 下载地址。"
    ),
    parameters_json_schema={
        "type": "object",
        "properties": {
            "reportId": {"type": "string", "description": "报告 ID（rp_...）"},
            "attachmentId": {"type": "string", "description": "聊天附件 ID（af_...）"},
            "templateId": {"type": "string", "description": "提取模板，默认 flood_impact_v1"},
            "force": {"type": "boolean", "description": "是否在已有完成结果时强制重新提取"},
        },
    },
)

REPORT_RESULT_SPEC = ToolSpec(
    name="report.result",
    description=(
        "查询洪评报告提取任务的状态、进度和结果摘要，并返回 Markdown/DOCX/JSON 下载地址。"
        "提取任务仍在执行时不要编造字段值；告知用户进度，稍后再查询。"
        "任务完成后可基于结果摘要与下载地址向用户输出结果。"
        "可传 runId、reportId 或 attachmentId。"
    ),
    parameters_json_schema={
        "type": "object",
        "properties": {
            "runId": {"type": "string", "description": "提取任务 ID（rx_...）"},
            "reportId": {"type": "string", "description": "报告 ID（rp_...）"},
            "attachmentId": {"type": "string", "description": "聊天附件 ID（af_...）"},
        },
    },
    cache_ttl_seconds=5.0,
    rate_limit_per_minute=120,
)

CAPABILITY_PACK = capability_packs.CapabilityPack(
    id=PACK_ID,
    title="洪评报告",
    description="洪水影响评价报告的上传触发、结构化抽取、后台作业与人工复核。",
    triggers=("attachment.report", "tool.report.extract"),
    tools=("report.extract", "report.result"),
    jobs=("report.extract",),
    permissions=("knowledge:read", "knowledge:write"),
    ui=("report.review",),
)

_REGISTERED = False


def register() -> None:
    """Idempotently register the report pack and its kernel tool metadata."""
    global _REGISTERED
    if _REGISTERED:
        return
    capability_packs.register(CAPABILITY_PACK)
    register_tool_pack(
        specs=(REPORT_EXTRACT_SPEC, REPORT_RESULT_SPEC),
        wire_names={
            "report_extract": REPORT_EXTRACT_SPEC.name,
            "report_result": REPORT_RESULT_SPEC.name,
        },
        policies={
            REPORT_EXTRACT_SPEC.name: ToolPolicySpec(
                REPORT_EXTRACT_SPEC.name, "high", True,
            ),
            REPORT_RESULT_SPEC.name: ToolPolicySpec(
                REPORT_RESULT_SPEC.name, "low", False,
            ),
        },
        non_workspace=(REPORT_EXTRACT_SPEC.name, REPORT_RESULT_SPEC.name),
        plan_readonly=(REPORT_RESULT_SPEC.name,),
    )
    _REGISTERED = True


__all__ = [
    "CAPABILITY_PACK",
    "PACK_ID",
    "REPORT_EXTRACT_SPEC",
    "REPORT_RESULT_SPEC",
    "register",
]

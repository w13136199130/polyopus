"""Scheduled job (cron) tool specs — domain-backed, writes require approval."""

from __future__ import annotations

from polyopus.kernel.models.gateway import ToolSpec

CRON_JOB_ID = {
    "type": "string",
    "description": "定时任务 ID（cj_...）",
}

CRON_LIST_SPEC = ToolSpec(
    name="cron.list",
    description="列出当前用户可见的定时任务（schedule 使用 cron:/interval:/once: 前缀）。",
    parameters_json_schema={"type": "object", "properties": {}},
    cache_ttl_seconds=2.0,
    rate_limit_per_minute=120,
)

CRON_GET_SPEC = ToolSpec(
    name="cron.get",
    description="查看某个定时任务的配置与下次执行时间。",
    parameters_json_schema={
        "type": "object",
        "required": ["cron_job_id"],
        "properties": {"cron_job_id": CRON_JOB_ID},
    },
    cache_ttl_seconds=2.0,
    rate_limit_per_minute=120,
)

CRON_CREATE_SPEC = ToolSpec(
    name="cron.create",
    description=(
        "创建一个定时任务。schedule 形如 cron:0 9 * * 1-5、interval:3600、"
        "once:<epoch>；创建写操作需要用户审批。"
    ),
    parameters_json_schema={
        "type": "object",
        "required": ["name", "schedule"],
        "properties": {
            "name": {"type": "string", "maxLength": 100},
            "schedule": {"type": "string", "maxLength": 100},
            "timezone": {"type": "string", "maxLength": 64, "description": "IANA 时区，默认 UTC"},
            "text": {"type": "string", "maxLength": 500, "description": "到点要执行的任务内容"},
        },
    },
    rate_limit_per_minute=60
)

CRON_UPDATE_SPEC = ToolSpec(
    name="cron.update",
    description="修改定时任务的名称、计划、时区、任务内容或启用状态；需要用户审批。",
    parameters_json_schema={
        "type": "object",
        "required": ["cron_job_id"],
        "properties": {
            "cron_job_id": CRON_JOB_ID,
            "name": {"type": "string", "maxLength": 100},
            "schedule": {"type": "string", "maxLength": 100},
            "timezone": {"type": "string", "maxLength": 64},
            "text": {"type": "string", "maxLength": 500},
            "enabled": {"type": "boolean"},
        },
    },
    rate_limit_per_minute=60
)

CRON_DELETE_SPEC = ToolSpec(
    name="cron.delete",
    description="删除一个定时任务及其调度源；需要用户审批。",
    parameters_json_schema={
        "type": "object",
        "required": ["cron_job_id"],
        "properties": {"cron_job_id": CRON_JOB_ID},
    },
    rate_limit_per_minute=60
)

CRON_RUN_NOW_SPEC = ToolSpec(
    name="cron.run_now",
    description="立即执行一次指定定时任务；需要用户审批。",
    parameters_json_schema={
        "type": "object",
        "required": ["cron_job_id"],
        "properties": {"cron_job_id": CRON_JOB_ID},
    },
    rate_limit_per_minute=60
)

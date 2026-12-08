"""time.now: current time in UTC or a requested IANA timezone."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from polyopus.kernel.models.gateway import ToolSpec
from polyopus.kernel.tools.fs_read import ToolError, ToolResult

TIME_NOW_SPEC = ToolSpec(
    name="time.now",
    description="返回当前时间，可指定 IANA 时区（例如 Asia/Shanghai）；默认本地时区。",
    parameters_json_schema={
        "type": "object",
        "properties": {
            "timezone": {"type": "string", "description": "IANA 时区名，可选"},
        },
    },
)


def time_now(timezone: str = "") -> ToolResult:
    if timezone.strip():
        try:
            zone = ZoneInfo(timezone.strip())
        except ZoneInfoNotFoundError as exc:
            raise ToolError("TOOL_ARGS_INVALID", f"unknown timezone: {timezone}") from exc
        current = datetime.now(zone)
    else:
        current = datetime.now().astimezone()
    return ToolResult(ok=True, output={
        "iso": current.isoformat(),
        "timezone": str(current.tzinfo or "local"),
        "epoch": int(current.timestamp()),
    })


def execute_time_now(_root: Path, arguments_json: str) -> ToolResult:
    try:
        args: dict[str, Any] = json.loads(arguments_json or "{}")
    except json.JSONDecodeError as exc:
        raise ToolError("TOOL_ARGS_INVALID", str(exc)) from exc
    return time_now(str(args.get("timezone", "")))

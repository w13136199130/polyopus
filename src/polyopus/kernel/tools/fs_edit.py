"""fs.edit: exact text replacement inside a workspace file (high risk)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from polyopus.kernel.models.gateway import ToolSpec
from polyopus.kernel.tools.fs_paths import resolve_workspace_path
from polyopus.kernel.tools.fs_read import ToolError, ToolResult

FS_EDIT_SPEC = ToolSpec(
    name="fs.edit",
    description="在工作区文本文件中精确替换一段文本（高危：需要审批）。默认只替换唯一命中；replace_all=true 时替换全部。",
    parameters_json_schema={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区根的文件路径"},
            "old_text": {"type": "string", "description": "要替换的原文本"},
            "new_text": {"type": "string", "description": "替换后的文本"},
            "replace_all": {"type": "boolean", "description": "是否替换全部命中，默认 false"},
        },
        "required": ["path", "old_text", "new_text"],
    },
    rate_limit_per_minute=120,
)

MAX_EDIT_BYTES = 1_000_000


def fs_edit(
    root: Path, rel_path: str, old_text: str, new_text: str,
    replace_all: bool = False,
) -> ToolResult:
    if not old_text:
        raise ToolError("TOOL_ARGS_INVALID", "old_text is required")
    target = resolve_workspace_path(root, rel_path, expect="file")
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise ToolError("TOOL_FAILED", f"cannot read file: {exc}") from exc
    if len(data) > MAX_EDIT_BYTES:
        raise ToolError("TOOL_OUTPUT_TOO_LARGE", f"file is {len(data)} bytes")
    text = data.decode("utf-8", errors="replace")
    count = text.count(old_text)
    if count == 0:
        raise ToolError("TOOL_NOT_FOUND", "old_text was not found in the file")
    if count > 1 and not replace_all:
        raise ToolError(
            "TOOL_ARGS_INVALID",
            f"old_text matched {count} times; set replace_all=true or use a longer match",
        )
    updated = text.replace(old_text, new_text, -1 if replace_all else 1)
    encoded = updated.encode("utf-8")
    if len(encoded) > MAX_EDIT_BYTES:
        raise ToolError("TOOL_OUTPUT_TOO_LARGE", f"result is {len(encoded)} bytes")
    try:
        target.write_text(updated, encoding="utf-8")
    except OSError as exc:
        raise ToolError("TOOL_FAILED", f"cannot write file: {exc}") from exc
    return ToolResult(ok=True, output={
        "path": rel_path,
        "replacements": count if replace_all else 1,
        "bytes": len(encoded),
    })


def execute_fs_edit(root: Path, arguments_json: str) -> ToolResult:
    try:
        args: dict[str, Any] = json.loads(arguments_json or "{}")
    except json.JSONDecodeError as exc:
        raise ToolError("TOOL_ARGS_INVALID", str(exc)) from exc
    rel_path = str(args.get("path", "")).strip()
    old_text = args.get("old_text", "")
    new_text = args.get("new_text", "")
    if not rel_path:
        raise ToolError("TOOL_ARGS_INVALID", "path is required")
    if not isinstance(old_text, str) or not isinstance(new_text, str):
        raise ToolError("TOOL_ARGS_INVALID", "old_text/new_text must be strings")
    return fs_edit(
        root, rel_path, old_text, new_text,
        bool(args.get("replace_all", False)),
    )

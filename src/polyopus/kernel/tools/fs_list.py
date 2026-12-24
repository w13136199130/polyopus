"""fs.list: list the workspace directory tree (read-only)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from polyopus.kernel.models.gateway import ToolSpec
from polyopus.kernel.tools.fs_paths import (
    MAX_LIST_ENTRIES,
    relative_display,
    resolve_workspace_path,
)
from polyopus.kernel.tools.fs_read import ToolError, ToolResult

FS_LIST_SPEC = ToolSpec(
    name="fs.list",
    description="列出工作区目录中的文件和子目录（只读）。路径相对工作区根目录。",
    parameters_json_schema={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区根的目录路径，默认根目录"},
        },
    },
    cache_ttl_seconds=5.0,
    rate_limit_per_minute=600,
)


def fs_list(root: Path, rel_path: str = "") -> ToolResult:
    target = resolve_workspace_path(root, rel_path, expect="dir")
    items: list[dict[str, Any]] = []
    try:
        children = sorted(
            target.iterdir(),
            key=lambda item: (item.is_file(), item.name.lower()),
        )
    except OSError as exc:
        raise ToolError("TOOL_FAILED", f"cannot list directory: {exc}") from exc
    visible = [child for child in children if not child.name.startswith(".")]
    for child in visible:
        if len(items) >= MAX_LIST_ENTRIES:
            break
        try:
            is_dir = child.is_dir()
            items.append({
                "name": child.name,
                "path": relative_display(Path(root), child),
                "type": "dir" if is_dir else "file",
                "size": 0 if is_dir else child.stat().st_size,
            })
        except OSError:
            continue
    return ToolResult(ok=True, output={
        "path": relative_display(Path(root), target),
        "items": items,
        "truncated": len(visible) > len(items),
    })


def execute_fs_list(root: Path, arguments_json: str) -> ToolResult:
    try:
        args: dict[str, Any] = json.loads(arguments_json or "{}")
    except json.JSONDecodeError as exc:
        raise ToolError("TOOL_ARGS_INVALID", str(exc)) from exc
    return fs_list(root, str(args.get("path", "")))

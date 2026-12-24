"""fs.glob: find workspace files by glob pattern (read-only)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from polyopus.kernel.models.gateway import ToolSpec
from polyopus.kernel.tools.fs_paths import relative_display
from polyopus.kernel.tools.fs_read import ToolError, ToolResult

FS_GLOB_SPEC = ToolSpec(
    name="fs.glob",
    description="按 glob 模式查找工作区文件，例如 outputs/**/*.md（只读）。",
    parameters_json_schema={
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "相对工作区根的 glob 模式"},
        },
        "required": ["pattern"],
    },
    cache_ttl_seconds=5.0,
    rate_limit_per_minute=300,
)

MAX_MATCHES = 200


def fs_glob(root: Path, pattern: str) -> ToolResult:
    clean = (pattern or "").replace("\\", "/").strip().lstrip("/")
    if not clean or ".." in clean.split("/"):
        raise ToolError("TOOL_ARGS_INVALID", "pattern must stay inside the workspace")
    root_resolved = root.resolve()
    matches: list[dict[str, object]] = []
    try:
        candidates = sorted(root.glob(clean), key=lambda item: item.as_posix())
    except (OSError, ValueError) as exc:
        raise ToolError("TOOL_ARGS_INVALID", f"invalid pattern: {exc}") from exc
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved != root_resolved and root_resolved not in resolved.parents:
            continue
        if any(part.startswith(".") for part in path.relative_to(root_resolved).parts):
            continue
        try:
            matches.append({
                "path": relative_display(root_resolved, path),
                "type": "dir" if path.is_dir() else "file",
            })
        except OSError:
            continue
        if len(matches) >= MAX_MATCHES:
            break
    return ToolResult(ok=True, output={
        "pattern": clean,
        "items": matches,
        "truncated": len(matches) >= MAX_MATCHES,
    })


def execute_fs_glob(root: Path, arguments_json: str) -> ToolResult:
    try:
        args: dict[str, Any] = json.loads(arguments_json or "{}")
    except json.JSONDecodeError as exc:
        raise ToolError("TOOL_ARGS_INVALID", str(exc)) from exc
    pattern = str(args.get("pattern", "")).strip()
    if not pattern:
        raise ToolError("TOOL_ARGS_INVALID", "pattern is required")
    return fs_glob(root, pattern)

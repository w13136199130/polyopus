"""fs.grep: search text inside workspace files (read-only)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from polyopus.kernel.models.gateway import ToolSpec
from polyopus.kernel.tools.fs_paths import relative_display, resolve_workspace_path
from polyopus.kernel.tools.fs_read import ToolError, ToolResult

FS_GREP_SPEC = ToolSpec(
    name="fs.grep",
    description="在指定的工作区目录或文件内按正则搜索文本，返回文件、行号和命中行（只读）。",
    parameters_json_schema={
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "正则表达式"},
            "path": {"type": "string", "description": "相对工作区根的目录或文件，默认根目录"},
            "max_results": {"type": "integer", "description": "最多返回多少条，默认 50"},
        },
        "required": ["pattern"],
    },
    execution="async",
    timeout_seconds=60.0,
    cache_ttl_seconds=5.0,
    rate_limit_per_minute=120,
)

MAX_FILES = 500
MAX_FILE_BYTES = 1_000_000
MAX_RESULTS = 100


def _iter_files(target: Path, root: Path) -> list[Path]:
    if target.is_file():
        return [target]
    files: list[Path] = []
    try:
        for path in target.rglob("*"):
            if len(files) >= MAX_FILES:
                break
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if any(part.startswith(".") for part in rel.parts):
                continue
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            files.append(path)
    except OSError as exc:
        raise ToolError("TOOL_FAILED", f"cannot search directory: {exc}") from exc
    return files


def fs_grep(
    root: Path, pattern: str, rel_path: str = "", max_results: int = 50,
) -> ToolResult:
    try:
        expression = re.compile(pattern)
    except re.error as exc:
        raise ToolError("TOOL_ARGS_INVALID", f"invalid regex: {exc}") from exc
    target = resolve_workspace_path(root, rel_path)
    root_resolved = root.resolve()
    limit = max(1, min(int(max_results), MAX_RESULTS))
    matches: list[dict[str, object]] = []
    for path in _iter_files(target, root_resolved):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in data or len(data) > MAX_FILE_BYTES:
            continue
        text = data.decode("utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            if not expression.search(line):
                continue
            matches.append({
                "path": relative_display(root_resolved, path),
                "line": number,
                "text": line[:500],
            })
            if len(matches) >= limit:
                return ToolResult(ok=True, output={
                    "pattern": pattern,
                    "items": matches,
                    "truncated": True,
                })
    return ToolResult(ok=True, output={
        "pattern": pattern,
        "items": matches,
        "truncated": False,
    })


def execute_fs_grep(root: Path, arguments_json: str) -> ToolResult:
    try:
        args: dict[str, Any] = json.loads(arguments_json or "{}")
    except json.JSONDecodeError as exc:
        raise ToolError("TOOL_ARGS_INVALID", str(exc)) from exc
    pattern = str(args.get("pattern", "")).strip()
    if not pattern:
        raise ToolError("TOOL_ARGS_INVALID", "pattern is required")
    try:
        max_results = int(args.get("max_results", 50))
    except (TypeError, ValueError) as exc:
        raise ToolError("TOOL_ARGS_INVALID", "max_results must be an integer") from exc
    return fs_grep(
        root, pattern, str(args.get("path", "")), max_results,
    )

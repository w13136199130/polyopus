"""Shared workspace path checks for the local file tools."""

from __future__ import annotations

from pathlib import Path

from polyopus.kernel.tools.fs_read import ToolError, ensure_not_system_path

MAX_LIST_ENTRIES = 500


def resolve_workspace_path(
    root: Path, rel_path: str, *, expect: str = "any",
) -> Path:
    """Resolve a relative path inside the workspace; reject traversal/symlinks."""
    clean = (rel_path or "").replace("\\", "/").strip()
    if clean in ("", "."):
        target = root.resolve()
    else:
        if clean.startswith("/") or (len(clean) > 1 and clean[1] == ":"):
            raise ToolError("TOOL_PATH_DENIED", f"absolute path: {rel_path}")
        ensure_not_system_path(clean)
        target = (root / clean).resolve()
        root_resolved = root.resolve()
        if target != root_resolved and root_resolved not in target.parents:
            raise ToolError("TOOL_PATH_DENIED", f"path escapes workspace: {rel_path}")
    if expect == "file" and not target.is_file():
        raise ToolError("TOOL_NOT_FOUND", f"not a file in workspace: {rel_path}")
    if expect == "dir" and not target.is_dir():
        raise ToolError("TOOL_NOT_FOUND", f"not a directory in workspace: {rel_path}")
    return target


def relative_display(root: Path, path: Path) -> str:
    try:
        value = path.relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.name
    return value or "."

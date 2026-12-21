"""Retrieve offloaded tool output from an artifact (LV2-03)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from polyopus.kernel.models.gateway import ToolSpec
from polyopus.kernel.tools.fs_read import ToolError, ToolResult

ARTIFACT_READ_SPEC = ToolSpec(
    name="artifact.read",
    description=(
        "分页读取已卸载的大工具输出 artifact（按 artifactId，可指定 offset/limit）。"
    ),
    parameters_json_schema={
        "type": "object",
        "properties": {
            "artifactId": {
                "type": "string",
                "description": "artifact id，例如 ar_xxx",
            },
            "offset": {
                "type": "integer", "minimum": 0, "default": 0,
                "description": "起始字符偏移",
            },
            "limit": {
                "type": "integer", "minimum": 1, "maximum": 16000,
                "default": 4000, "description": "本次最多返回字符数",
            },
        },
        "required": ["artifactId"],
    },
)


def artifact_read(
    root: Path,
    *,
    conn: Any,
    tenant_id: str,
    artifact_id: str,
    offset: int = 0,
    limit: int = 4000,
) -> ToolResult:
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "artifact.read needs a database connection")
    clean_id = (artifact_id or "").strip()
    if not clean_id:
        raise ToolError("TOOL_ARGS_INVALID", "artifactId is required")
    row = conn.execute(
        "SELECT ref, mime, size FROM artifacts"
        " WHERE artifact_id = ? AND tenant_id = ?",
        (clean_id, tenant_id),
    ).fetchone()
    if row is None:
        raise ToolError("TOOL_NOT_FOUND", f"artifact not found: {clean_id}")
    ref = str(row["ref"] or "")
    base = root.resolve()
    target = (base / ref).resolve()
    if not ref or not target.is_relative_to(base) or not target.is_file():
        raise ToolError("TOOL_NOT_FOUND", f"artifact file unavailable: {ref}")
    text = target.read_text(encoding="utf-8", errors="replace")
    start = max(0, int(offset))
    size = max(1, min(int(limit), 16_000))
    chunk = text[start : start + size]
    next_offset = start + len(chunk)
    if next_offset >= len(text):
        next_offset_value: int | None = None
    else:
        next_offset_value = next_offset
    return ToolResult(ok=True, output={
        "artifactId": clean_id,
        "ref": ref,
        "mime": str(row["mime"] or "text/plain"),
        "offset": start,
        "limit": size,
        "totalChars": len(text),
        "nextOffset": next_offset_value,
        "truncated": next_offset_value is not None,
        "content": chunk,
    })


def execute_artifact_read(
    root: Path,
    arguments_json: str,
    *,
    conn: Any = None,
    tenant_id: str = "default",
) -> ToolResult:
    try:
        args: dict[str, Any] = json.loads(arguments_json or "{}")
    except json.JSONDecodeError as exc:
        raise ToolError("TOOL_ARGS_INVALID", str(exc)) from exc
    artifact_id = str(args.get("artifactId") or args.get("artifact_id") or "")
    raw_offset = args.get("offset", 0)
    raw_limit = args.get("limit", 4000)
    try:
        offset = int(raw_offset)
        limit = int(raw_limit)
    except (TypeError, ValueError) as exc:
        raise ToolError("TOOL_ARGS_INVALID", "offset/limit must be integers") from exc
    return artifact_read(
        root, conn=conn, tenant_id=tenant_id, artifact_id=artifact_id,
        offset=offset, limit=limit,
    )


__all__ = ["ARTIFACT_READ_SPEC", "artifact_read", "execute_artifact_read"]

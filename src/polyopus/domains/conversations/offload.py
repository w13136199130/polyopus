"""Large tool-output offload to artifacts/workspace (LV2-03 / MEM-003)."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from polyopus.domains.conversations import token_budget

OFFLOAD_TOKEN_THRESHOLD = 2_000
OFFLOAD_CHAR_THRESHOLD = 20_000
HARD_TOKEN_THRESHOLD = 20_000
PREVIEW_CHARS = 800
MAX_STORED_BYTES = 2_000_000
OFFLOAD_DIR = "tool_outputs"
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe(value: str, fallback: str = "thread") -> str:
    cleaned = _SAFE.sub("_", value).strip("._-")
    return cleaned or fallback


def should_offload(output_json: str) -> tuple[bool, int]:
    tokens = token_budget.estimate_text_tokens(output_json)
    return (
        tokens > OFFLOAD_TOKEN_THRESHOLD
        or len(output_json) > OFFLOAD_CHAR_THRESHOLD,
        tokens,
    )


def cleared_output_summary(
    *, tool_key: str, output_json: str, reason: str,
) -> str:
    """Model-visible replacement when offload is needed but cannot be stored.

    CT-3: a failed offload must still bound the context instead of handing the
    full large output to the next model call; the original stays in the tool
    event/step record for the UI and audit trail.
    """
    tokens = token_budget.estimate_text_tokens(output_json)
    summary: dict[str, Any] = {
        "offloaded": False,
        "cleared": True,
        "tool": tool_key,
        "reason": reason,
        "message": (
            f"工具输出较大（约 {tokens} tokens），但卸载不可用（{reason}）；"
            "已按上下文保护策略省略完整输出，仅保留预览。"
        ),
        "preview": output_json[:PREVIEW_CHARS],
        "originalTokens": tokens,
        "originalChars": len(output_json),
    }
    return json.dumps(summary, ensure_ascii=False)


def maybe_offload_tool_output(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    tool_key: str,
    workspace: Path,
    output_json: str,
    calibration: float = 1.0,
) -> tuple[str, dict[str, Any] | None]:
    """Return (model_visible_json, artifact_metadata or None)."""
    offload, tokens = should_offload(output_json)
    if not offload:
        return output_json, None
    artifact_id = "ar_" + secrets.token_hex(8)
    rel = (
        Path(OFFLOAD_DIR)
        / _safe(thread_id)
        / f"{artifact_id}.txt"
    )
    root = workspace.resolve()
    target = (root / rel).resolve()
    if not target.is_relative_to(root):
        return cleared_output_summary(
            tool_key=tool_key, output_json=output_json, reason="unsafe_path",
        ), None
    stored_text = output_json
    hard_truncated = False
    if tokens > HARD_TOKEN_THRESHOLD or len(output_json.encode("utf-8")) > MAX_STORED_BYTES:
        raw = output_json.encode("utf-8")
        if len(raw) > MAX_STORED_BYTES:
            stored_text = raw[:MAX_STORED_BYTES].decode("utf-8", errors="ignore")
            stored_text += "\n\n[output truncated at storage limit]"
            hard_truncated = True
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        data = stored_text.encode("utf-8")
        target.write_bytes(data)
        sha = hashlib.sha256(data).hexdigest()
        now = int(time.time())
        conn.execute(
            "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, turn_id,"
            " run_id, kind, ref, mime, size, sha256, created_at)"
            " VALUES (?, ?, ?, ?, ?, 'file', ?, 'text/plain', ?, ?, ?)",
            (
                artifact_id, tenant_id, thread_id, turn_id, run_id,
                rel.as_posix(), len(data), sha, now,
            ),
        )
        conn.commit()
    except (OSError, sqlite3.Error):
        # Offload is best effort; never fail a successful tool call for it,
        # but never pass the full oversized output to the model either.
        return cleared_output_summary(
            tool_key=tool_key, output_json=output_json,
            reason="storage_unavailable",
        ), None
    preview = output_json[:PREVIEW_CHARS]
    summary: dict[str, Any] = {
        "offloaded": True,
        "tool": tool_key,
        "message": (
            f"工具输出较大（约 {tokens} tokens），已卸载到 artifact {artifact_id}"
            f"（{rel.as_posix()}），消息仅保留摘要。完整内容请调用 "
            f"artifact.read(artifactId=\"{artifact_id}\") 分页读取。"
        ),
        "preview": preview,
        "originalTokens": tokens,
        "originalChars": len(output_json),
        "storedTruncated": hard_truncated,
        "artifact": {
            "artifactId": artifact_id,
            "kind": "file",
            "ref": rel.as_posix(),
            "path": rel.as_posix(),
            "mime": "text/plain",
            "size": len(data),
            "sha256": sha,
        },
    }
    metadata = {
        "artifactId": artifact_id,
        "kind": "file",
        "ref": rel.as_posix(),
        "mime": "text/plain",
        "size": len(data),
        "sha256": sha,
    }
    return json.dumps(summary, ensure_ascii=False), metadata


__all__ = [
    "HARD_TOKEN_THRESHOLD",
    "MAX_STORED_BYTES",
    "OFFLOAD_CHAR_THRESHOLD",
    "OFFLOAD_DIR",
    "OFFLOAD_TOKEN_THRESHOLD",
    "cleared_output_summary",
    "maybe_offload_tool_output",
    "should_offload",
]

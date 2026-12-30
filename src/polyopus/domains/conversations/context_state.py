"""Context compaction snapshot persistence (LV2-03).

Snapshots live in the docs/31 ``context_snapshots`` table; the replayable
summary payload (summary text, compacted cutoff seq, retained message ids)
is stored as JSON under ``<data_dir>/context_snapshots/<thread>/<id>.json``.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from polyopus.platform.db.tx import transaction

SNAPSHOT_DIR = "context_snapshots"
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def _data_root(data_dir: Path | str | None) -> Path:
    if data_dir is not None:
        return Path(data_dir).expanduser().resolve()
    from polyopus.config import load_settings

    return Path(load_settings().data_dir).expanduser().resolve()


def _safe_segment(value: str, fallback: str = "thread") -> str:
    cleaned = _SAFE.sub("_", value).strip("._-")
    return cleaned or fallback


def _read_payload(data_dir: Path, payload_ref: str) -> dict[str, Any] | None:
    path = (data_dir / payload_ref).resolve()
    root = data_dir.resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def latest_snapshot(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    data_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM context_snapshots"
        " WHERE tenant_id = ? AND thread_id = ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (tenant_id, thread_id),
    ).fetchone()
    if row is None:
        return None
    root = _data_root(data_dir)
    payload = _read_payload(root, str(row["payload_ref"])) or {}
    return {
        "snapshotId": str(row["snapshot_id"]),
        "throughSeq": int(payload.get("throughSeq") or 0),
        "summary": str(payload.get("summary") or ""),
        "recentMessageIds": list(payload.get("recentMessageIds") or []),
        "strategy": str(row["strategy"]),
        "beforeTokens": int(row["before_tokens"]),
        "afterTokens": int(row["after_tokens"]),
        "createdAt": int(row["created_at"]),
        "payloadRef": str(row["payload_ref"]),
        "degraded": bool(payload.get("degraded")),
        "degradedReason": str(payload.get("degradedReason") or ""),
        "summarySource": str(payload.get("summarySource") or ""),
        "probesPassed": bool(payload.get("probesPassed", True)),
        "coveredSeqFrom": int(payload.get("coveredSeqFrom") or 0),
        "coveredSeqTo": int(payload.get("coveredSeqTo") or 0),
        "sourceHash": str(payload.get("sourceHash") or ""),
        "summaryHash": str(payload.get("summaryHash") or ""),
        "previousSnapshotId": str(payload.get("previousSnapshotId") or ""),
    }


def save_snapshot(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    before_tokens: int,
    after_tokens: int,
    strategy: str,
    through_seq: int,
    summary: str,
    recent_message_ids: list[str],
    data_dir: Path | str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    root = _data_root(data_dir)
    snapshot_id = "cs_" + secrets.token_hex(8)
    rel = (
        Path(SNAPSHOT_DIR)
        / _safe_segment(thread_id, "thread")
        / f"{snapshot_id}.json"
    )
    payload: dict[str, Any] = {
        "snapshotId": snapshot_id,
        "tenantId": tenant_id,
        "threadId": thread_id,
        "turnId": turn_id,
        "throughSeq": max(0, int(through_seq)),
        "summary": summary,
        "recentMessageIds": list(recent_message_ids),
        "beforeTokens": int(before_tokens),
        "afterTokens": int(after_tokens),
        "strategy": strategy,
    }
    if extra:
        payload.update(extra)
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    created_at = int(time.time())
    with transaction(conn):
        conn.execute(
            "INSERT INTO context_snapshots"
            " (snapshot_id, tenant_id, thread_id, turn_id, before_tokens,"
            "  after_tokens, strategy, payload_ref, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                snapshot_id, tenant_id, thread_id, turn_id,
                max(0, int(before_tokens)), max(0, int(after_tokens)),
                strategy, rel.as_posix(), created_at,
            ),
        )
    return {
        "snapshotId": snapshot_id,
        "throughSeq": max(0, int(through_seq)),
        "summary": summary,
        "recentMessageIds": list(recent_message_ids),
        "strategy": strategy,
        "beforeTokens": max(0, int(before_tokens)),
        "afterTokens": max(0, int(after_tokens)),
        "createdAt": created_at,
        "payloadRef": rel.as_posix(),
    }


__all__ = ["SNAPSHOT_DIR", "latest_snapshot", "save_snapshot"]

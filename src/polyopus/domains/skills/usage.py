"""Skill usage records (D-06).

Successful ``skill.read`` calls are stored per thread/turn so the UI can show
"why this skill was used" in skill details and "skills used in this turn" on
assistant messages. Records are idempotent per (tenant, thread, turn, skill).
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any, cast

REASON_SKILL_READ = "skill.read"
REASON_LEGACY_PROMPT = "legacy_prompt"


def _now() -> int:
    return int(time.time())


def _view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "usageId": int(row["id"]),
        "skillId": str(row["skill_id"]),
        "skillName": str(row["skill_name"] or row["skill_id"]),
        "skillVersion": str(row["skill_version"] or ""),
        "contentHash": str(row["content_hash"] or ""),
        "threadId": str(row["thread_id"] or ""),
        "turnId": str(row["turn_id"] or ""),
        "runId": str(row["run_id"] or ""),
        "agentId": str(row["agent_id"] or ""),
        "reason": str(row["reason"] or REASON_SKILL_READ),
        "createdAt": int(row["created_at"]),
    }


def _agent_id(
    conn: sqlite3.Connection, tenant_id: str, thread_id: str,
) -> str:
    if not thread_id:
        return ""
    row = conn.execute(
        "SELECT COALESCE(agent_id, '') AS agent_id FROM threads"
        " WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    return str(row["agent_id"] or "") if row is not None else ""


def record(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    skill_id: str,
    skill_name: str = "",
    skill_version: str = "",
    content_hash: str = "",
    thread_id: str = "",
    turn_id: str = "",
    run_id: str = "",
    agent_id: str = "",
    reason: str = REASON_SKILL_READ,
) -> dict[str, Any] | None:
    """Record one successful skill use; repeated reads in a turn update it."""
    if not skill_id or not turn_id:
        return None
    clean_reason = (reason or REASON_SKILL_READ).strip()[:60]
    clean_agent = agent_id or _agent_id(conn, tenant_id, thread_id)
    now = _now()
    try:
        existing = conn.execute(
            "SELECT * FROM skill_usage WHERE tenant_id = ? AND thread_id = ?"
            " AND turn_id = ? AND skill_id = ?",
            (tenant_id, thread_id, turn_id, skill_id),
        ).fetchone()
        if existing is not None:
            conn.execute(
                "UPDATE skill_usage SET skill_name = ?, skill_version = ?,"
                " content_hash = ?,"
                " run_id = ?, agent_id = ?, reason = ?, created_at = ?"
                " WHERE id = ?",
                (
                    skill_name[:200], skill_version[:64], content_hash[:128],
                    run_id[:64],
                    clean_agent[:128], clean_reason, now, int(existing["id"]),
                ),
            )
            row_id = int(existing["id"])
        else:
            cursor = conn.execute(
                "INSERT INTO skill_usage"
                " (tenant_id, skill_id, skill_name, skill_version, content_hash,"
                "  thread_id, turn_id, run_id, agent_id, reason, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    tenant_id, skill_id, skill_name[:200], skill_version[:64],
                    content_hash[:128],
                    thread_id[:64], turn_id[:64], run_id[:64],
                    clean_agent[:128], clean_reason, now,
                ),
            )
            row_id = int(cursor.lastrowid or 0)
        conn.commit()
        row = conn.execute(
            "SELECT * FROM skill_usage WHERE id = ?", (row_id,),
        ).fetchone()
        return _view(cast(sqlite3.Row, row)) if row is not None else None
    except sqlite3.Error:
        return None


def list_for_skill(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    skill_id: str,
    limit: int = 20,
) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM skill_usage WHERE tenant_id = ? AND skill_id = ?"
        " ORDER BY created_at DESC, id DESC LIMIT ?",
        (tenant_id, skill_id, max(1, min(limit, 100))),
    ).fetchall()
    total_row = conn.execute(
        "SELECT COUNT(*) AS total, MAX(created_at) AS last_used_at"
        " FROM skill_usage WHERE tenant_id = ? AND skill_id = ?",
        (tenant_id, skill_id),
    ).fetchone()
    total = int(total_row["total"] or 0) if total_row is not None else 0
    last_used_at = (
        int(total_row["last_used_at"])
        if total_row is not None and total_row["last_used_at"] is not None
        else None
    )
    return {
        "skillId": skill_id,
        "total": total,
        "lastUsedAt": last_used_at,
        "items": [_view(row) for row in rows],
    }


def for_thread(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
) -> dict[str, list[dict[str, Any]]]:
    """Return ``{turn_id: [usage, ...]}`` for message chips."""
    rows = conn.execute(
        "SELECT * FROM skill_usage WHERE tenant_id = ? AND thread_id = ?"
        " ORDER BY created_at, id",
        (tenant_id, thread_id),
    ).fetchall()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        view = _view(row)
        turn_id = str(view["turnId"])
        if turn_id:
            grouped.setdefault(turn_id, []).append(view)
    return grouped


__all__ = [
    "REASON_LEGACY_PROMPT",
    "REASON_SKILL_READ",
    "for_thread",
    "list_for_skill",
    "record",
]

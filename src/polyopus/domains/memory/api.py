"""Memory HTTP helpers: list/create/update/delete/search/export and pause state.

The rule-based capture/promote pipeline lives in `service.py`; this module adds
the read/write surface used by the personalization page without changing the
existing tables (pause state rides on users.preferences_json).
"""

from __future__ import annotations

import base64
import json
import secrets
import sqlite3
import time
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from polyopus.platform.errors import AppError


def _now() -> int:
    return int(time.time())


_ATOM_COLUMNS = (
    "atom_id, tenant_id, agent_id, owner_id, scope, kind, text, confidence,"
    " status, valid_from, valid_to, supersedes, source, evidence_json,"
    " payload_json, embedding, created_at, updated_at"
)


def _iso(ts: int | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(int(ts), tz=UTC).isoformat()


def _row_to_atom(row: sqlite3.Row) -> dict[str, Any]:
    try:
        evidence = json.loads(str(row["evidence_json"] or "{}"))
    except (TypeError, ValueError):
        evidence = {}
    return {
        "id": str(row["atom_id"]),
        "kind": str(row["kind"]),
        "text": str(row["text"]),
        "confidence": float(row["confidence"]),
        "status": str(row["status"]),
        "source": str(row["source"]),
        "ownerId": row["owner_id"],
        "scope": str(row["scope"] or "user"),
        "validFrom": _iso(row["valid_from"]),
        "validTo": _iso(row["valid_to"]),
        "supersedes": row["supersedes"],
        "evidence": evidence if isinstance(evidence, dict) else {},
        "createdAt": _iso(row["created_at"]),
        "updatedAt": _iso(row["updated_at"]),
    }


def _decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        return max(0, int(base64.urlsafe_b64decode(cursor.encode()).decode()))
    except (ValueError, TypeError, UnicodeDecodeError):
        return 0


def _encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(str(offset).encode()).decode()


def list_atoms(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    kind: str | None = None,
    status: str | None = None,
    source: str | None = None,
    agent_id: str | None = None,
    owner_id: str | None = None,
    cursor: str | None = None,
    limit: int = 30,
) -> tuple[list[dict[str, Any]], str | None]:
    offset = _decode_cursor(cursor)
    where = ["tenant_id = ?", "status != 'candidate'"]
    params: list[Any] = [tenant_id]
    if kind:
        where.append("kind = ?")
        params.append(kind)
    if status:
        where.append("status = ?")
        params.append(status)
    if source:
        where.append("source = ?")
        params.append(source)
    if agent_id:
        where.append("(agent_id = ? OR agent_id = '*')")
        params.append(agent_id)
    if owner_id:
        where.append("owner_id = ?")
        params.append(owner_id)
    rows = conn.execute(
        f"SELECT {_ATOM_COLUMNS} FROM memory_atoms WHERE " + " AND ".join(where)
        + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        (*params, limit + 1, offset),
    ).fetchall()
    page = rows[:limit]
    next_cursor = _encode_cursor(offset + limit) if len(rows) > limit else None
    return [_row_to_atom(row) for row in page], next_cursor


def get_atom(
    conn: sqlite3.Connection, tenant_id: str, atom_id: str,
    *, owner_id: str | None = None, owner_ids: Sequence[str] | None = None,
) -> dict[str, Any] | None:
    sql = f"SELECT {_ATOM_COLUMNS} FROM memory_atoms WHERE tenant_id = ? AND atom_id = ?"
    params: list[object] = [tenant_id, atom_id]
    if owner_ids is not None:
        owners = tuple(dict.fromkeys(
            str(item) for item in owner_ids if str(item)
        ))
        if not owners:
            return None
        placeholders = ",".join("?" for _ in owners)
        sql += f" AND owner_id IN ({placeholders})"
        params.extend(owners)
    elif owner_id:
        sql += " AND owner_id = ?"
        params.append(owner_id)
    row = conn.execute(sql, tuple(params)).fetchone()
    return _row_to_atom(row) if row else None


def create_atom(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    kind: str,
    text: str,
    confidence: float = 1.0,
    evidence: dict[str, Any] | None = None,
    agent_id: str = "*",
    owner_id: str = "",
    scope: str = "user",
    by: str = "system",
) -> dict[str, Any]:
    atom_id = "ma_" + secrets.token_hex(8)
    now = _now()
    conn.execute(
        """
        INSERT INTO memory_atoms
          (atom_id, tenant_id, agent_id, owner_id, scope, kind, text,
           confidence, status, valid_from, source, evidence_json,
           created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, 'explicit_user', ?, ?, ?)
        """,
        (atom_id, tenant_id, agent_id, owner_id, scope, kind, text,
         confidence, now,
         json.dumps({**(evidence or {}), "explicit": True, "by": by}, ensure_ascii=False),
         now, now),
    )
    conn.execute(
        """
        INSERT INTO memory_events
          (event_id, tenant_id, atom_id, kind, payload_json, created_at)
        VALUES (?, ?, ?, 'promoted', ?, ?)
        """,
        ("me_" + secrets.token_hex(8), tenant_id, atom_id,
         json.dumps({"text": text, "by": by}, ensure_ascii=False), now),
    )
    conn.commit()
    return get_atom(conn, tenant_id, atom_id) or {}


def update_atom(
    conn: sqlite3.Connection,
    tenant_id: str,
    atom_id: str,
    *,
    text: str | None = None,
    status: str | None = None,
    reason: str | None = None,
    owner_id: str | None = None,
    by: str = "system",
) -> dict[str, Any] | None:
    sql = f"SELECT {_ATOM_COLUMNS} FROM memory_atoms WHERE tenant_id = ? AND atom_id = ?"
    params0: list[object] = [tenant_id, atom_id]
    if owner_id:
        sql += " AND owner_id = ?"
        params0.append(owner_id)
    row = conn.execute(sql, tuple(params0)).fetchone()
    if row is None:
        return None
    now = _now()
    sets: list[str] = ["updated_at = ?"]
    params: list[Any] = [now]
    if text is not None:
        sets.append("text = ?")
        params.append(text)
    if status is not None:
        sets.append("status = ?")
        params.append(status)
        if status == "retired":
            sets.append("valid_to = ?")
            params.append(now)
    where = "tenant_id = ? AND atom_id = ?"
    tail: list[object] = [tenant_id, atom_id]
    if owner_id:
        where += " AND owner_id = ?"
        tail.append(owner_id)
    conn.execute(
        f"UPDATE memory_atoms SET {', '.join(sets)} WHERE {where}",
        (*params, *tail),
    )
    conn.execute(
        """
        INSERT INTO memory_events
          (event_id, tenant_id, atom_id, kind, payload_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        ("me_" + secrets.token_hex(8), tenant_id, atom_id,
         "deleted" if status == "retired" else "promoted",
         json.dumps({"reason": reason, "by": by, "status": status}, ensure_ascii=False),
         now),
    )
    conn.commit()
    return get_atom(conn, tenant_id, atom_id, owner_id=owner_id)


def delete_atom(
    conn: sqlite3.Connection, tenant_id: str, atom_id: str, *,
    owner_id: str | None = None, by: str = "system",
) -> bool:
    sql = "SELECT atom_id FROM memory_atoms WHERE tenant_id = ? AND atom_id = ?"
    params0: list[object] = [tenant_id, atom_id]
    if owner_id:
        sql += " AND owner_id = ?"
        params0.append(owner_id)
    row = conn.execute(sql, tuple(params0)).fetchone()
    if row is None:
        return False
    now = _now()
    where = "tenant_id = ? AND atom_id = ?"
    tail: list[object] = [now, now, tenant_id, atom_id]
    if owner_id:
        where += " AND owner_id = ?"
        tail.append(owner_id)
    conn.execute(
        "UPDATE memory_atoms SET status = 'retired', valid_to = ?, updated_at = ? "
        f"WHERE {where}",
        tuple(tail),
    )
    conn.execute(
        """
        INSERT INTO memory_events
          (event_id, tenant_id, atom_id, kind, payload_json, created_at)
        VALUES (?, ?, ?, 'deleted', ?, ?)
        """,
        ("me_" + secrets.token_hex(8), tenant_id, atom_id,
         json.dumps({"by": by}, ensure_ascii=False), now),
    )
    conn.commit()
    return True


def search_atoms_with_meta(
    conn: sqlite3.Connection, tenant_id: str, query: str, *,
    agent_id: str | None = None, owner_id: str | None = None,
    owner_ids: Sequence[str] | None = None, limit: int = 20,
    rerank: bool | None = None, settings: Any = None,
) -> dict[str, Any]:
    """Hybrid/keyword recall search plus optional rerank metadata."""
    from polyopus.domains.knowledge import rerank as rerank_module
    from polyopus.domains.memory import service as memory_service

    if not query.strip():
        return {
            "items": [],
            "rerank": {
                "enabled": rerank_module.is_configured(settings),
                "applied": False,
                "reason": "empty_query",
                "fallback": "original",
            },
        }
    retrieval = memory_service.retrieval_capabilities(
        conn, tenant_id=tenant_id,
    )
    where = ["tenant_id = ?", "status IN ('active', 'pending_review')"]
    params: list[Any] = [tenant_id]
    if retrieval.get("mode") != "hybrid":
        # Preserve the exact-substring lexical baseline when embeddings are
        # unavailable; semantic recall takes over in hybrid mode.
        where.append("text LIKE ?")
        params.append(f"%{query.strip()}%")
    if agent_id:
        where.append("(agent_id = ? OR agent_id = '*')")
        params.append(agent_id)
    if owner_ids is not None:
        owners = tuple(dict.fromkeys(
            str(item) for item in owner_ids if str(item)
        ))
        if not owners:
            where.append("1 = 0")
        else:
            placeholders = ",".join("?" for _ in owners)
            where.append(f"owner_id IN ({placeholders})")
            params.extend(owners)
    elif owner_id:
        where.append("owner_id = ?")
        params.append(owner_id)
    rows = conn.execute(
        f"SELECT {_ATOM_COLUMNS} FROM memory_atoms WHERE " + " AND ".join(where)
        + " ORDER BY updated_at DESC, id DESC LIMIT ?",
        (*params, memory_service.MEMORY_CANDIDATE_LIMIT),
    ).fetchall()
    ranked = memory_service.hybrid_rank(
        conn, tenant_id, query, list(rows),
    )
    limit_n = max(1, min(limit, 50))
    use_rerank = (
        rerank_module.is_configured(settings) if rerank is None
        else bool(rerank)
    )
    if use_rerank and ranked:
        ranked, rerank_info = memory_service.rerank_ranked(
            conn, tenant_id, query, ranked, top_k=limit_n,
            settings=settings,
        )
    else:
        rerank_info = {
            "enabled": bool(use_rerank),
            "applied": False,
            "reason": (
                "no_candidates" if use_rerank else "rerank_not_configured"
            ),
            "fallback": "original",
        }
    out: list[dict[str, Any]] = []
    for item in ranked[:limit_n]:
        atom = _row_to_atom(item["row"])
        entry: dict[str, Any] = {
            "atom": atom,
            "score": round(float(item["score"]), 4),
            "retrievalMode": item["retrievalMode"],
            "explanation": item["explanation"],
            "source": atom["source"],
            "evidence": atom["evidence"],
        }
        if item.get("reranked"):
            entry["reranked"] = True
        out.append(entry)
    return {"items": out, "rerank": rerank_info}


def search_atoms(
    conn: sqlite3.Connection, tenant_id: str, query: str, *,
    agent_id: str | None = None, owner_id: str | None = None,
    owner_ids: Sequence[str] | None = None, limit: int = 20,
) -> list[dict[str, Any]]:
    """Hybrid/keyword recall search with real, explainable scores (D-05)."""
    result = search_atoms_with_meta(
        conn, tenant_id, query, agent_id=agent_id, owner_id=owner_id,
        owner_ids=owner_ids,
        limit=limit, rerank=False,
    )
    return cast(list[dict[str, Any]], result["items"])


def export_atoms(
    conn: sqlite3.Connection, tenant_id: str, *,
    owner_id: str | None = None,
) -> list[dict[str, Any]]:
    sql = (
        f"SELECT {_ATOM_COLUMNS} FROM memory_atoms WHERE tenant_id = ? "
        "AND status != 'candidate'"
    )
    params: list[object] = [tenant_id]
    if owner_id:
        sql += " AND owner_id = ?"
        params.append(owner_id)
    rows = conn.execute(sql + " ORDER BY created_at", tuple(params)).fetchall()
    return [_row_to_atom(row) for row in rows]


def summary(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    agent_id: str | None = None,
    owner_id: str | None = None,
    days: int = 7,
) -> dict[str, Any]:
    """Dashboard counts, 7-day growth and recent updates for one scope."""
    where = ["tenant_id = ?", "status != 'candidate'"]
    params: list[Any] = [tenant_id]
    if agent_id:
        where.append("(agent_id = ? OR agent_id = '*')")
        params.append(agent_id)
    if owner_id:
        where.append("owner_id = ?")
        params.append(owner_id)
    clause = " AND ".join(where)
    rows = conn.execute(
        "SELECT status, kind, created_at FROM memory_atoms WHERE " + clause,
        tuple(params),
    ).fetchall()
    statuses = Counter(str(row["status"]) for row in rows)
    kinds = Counter(str(row["kind"]) for row in rows)
    active_kinds = Counter(
        str(row["kind"]) for row in rows if str(row["status"]) == "active"
    )

    today = datetime.now(UTC).date()
    window = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    buckets = {day.isoformat(): 0 for day in window}
    for row in rows:
        created = datetime.fromtimestamp(
            int(row["created_at"]), tz=UTC,
        ).date().isoformat()
        if created in buckets:
            buckets[created] += 1

    recent_rows = conn.execute(
        f"SELECT {_ATOM_COLUMNS} FROM memory_atoms WHERE " + clause
        + " ORDER BY updated_at DESC, id DESC LIMIT 6",
        tuple(params),
    ).fetchall()

    return {
        "total": len(rows),
        "active": statuses.get("active", 0),
        "pending": statuses.get("pending_review", 0),
        "retired": statuses.get("retired", 0),
        "byKind": dict(kinds),
        "activeByKind": dict(active_kinds),
        "growth": [
            {"date": day, "count": buckets[day]} for day in buckets
        ],
        "newLast7Days": sum(
            count for day, count in buckets.items()
        ),
        "recent": [_row_to_atom(row) for row in recent_rows],
    }


def list_events(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    agent_id: str | None = None,
    owner_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    where = ["e.tenant_id = ?"]
    params: list[Any] = [tenant_id]
    if agent_id:
        where.append("(a.agent_id = ? OR a.agent_id = '*')")
        params.append(agent_id)
    if owner_id:
        where.append("a.owner_id = ?")
        params.append(owner_id)
    params.extend([max(1, min(limit, 200)), max(0, offset)])
    rows = conn.execute(
        "SELECT e.event_id, e.atom_id, e.kind, e.payload_json, e.created_at,"
        " a.text, a.kind AS atom_kind, a.agent_id"
        " FROM memory_events e"
        " JOIN memory_atoms a ON a.tenant_id = e.tenant_id"
        "  AND a.atom_id = e.atom_id"
        " WHERE " + " AND ".join(where)
        + " ORDER BY e.created_at DESC, e.id DESC LIMIT ? OFFSET ?",
        tuple(params),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except (TypeError, ValueError):
            payload = {}
        out.append({
            "eventId": str(row["event_id"]),
            "atomId": str(row["atom_id"]),
            "kind": str(row["kind"]),
            "atomKind": str(row["atom_kind"]),
            "text": str(row["text"] or ""),
            "agentId": row["agent_id"],
            "payload": payload if isinstance(payload, dict) else {},
            "createdAt": _iso(row["created_at"]),
        })
    return out


EMOTION_MOODS = {"happy", "calm", "tired", "anxious", "excited", "sad"}


def _emotion_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "entryId": str(row["id"]),
        "mood": str(row["mood"]),
        "note": str(row["note"]),
        "agentId": row["agent_id"],
        "createdAt": _iso(row["created_at"]),
    }


def list_emotions(
    conn: sqlite3.Connection,
    tenant_id: str,
    user_id: str,
    *,
    agent_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    where = ["tenant_id = ?", "user_id = ?"]
    params: list[Any] = [tenant_id, user_id]
    if agent_id:
        where.append("(agent_id = ? OR agent_id IS NULL)")
        params.append(agent_id)
    params.extend([max(1, min(limit, 200)), max(0, offset)])
    rows = conn.execute(
        "SELECT id, mood, note, agent_id, created_at FROM emotion_diaries WHERE "
        + " AND ".join(where)
        + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
        tuple(params),
    ).fetchall()
    return [_emotion_view(row) for row in rows]


def create_emotion(
    conn: sqlite3.Connection,
    tenant_id: str,
    user_id: str,
    *,
    mood: str,
    note: str,
    agent_id: str | None = None,
) -> dict[str, Any]:
    if mood not in EMOTION_MOODS:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "mood", "reason": "unsupported_mood"},
        )
    text = note.strip()
    if not text or len(text) > 2000:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "note", "reason": "note_required"},
        )
    now = _now()
    cursor = conn.execute(
        "INSERT INTO emotion_diaries"
        " (tenant_id, user_id, agent_id, mood, note, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (tenant_id, user_id, agent_id, mood, text, now),
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM emotion_diaries WHERE id = ?", (cursor.lastrowid,),
    ).fetchone()
    assert row is not None
    return _emotion_view(row)


def delete_emotion(
    conn: sqlite3.Connection,
    tenant_id: str,
    user_id: str,
    entry_id: str,
) -> bool:
    try:
        numeric = int(entry_id)
    except (TypeError, ValueError):
        return False
    cursor = conn.execute(
        "DELETE FROM emotion_diaries"
        " WHERE id = ? AND tenant_id = ? AND user_id = ?",
        (numeric, tenant_id, user_id),
    )
    conn.commit()
    return cursor.rowcount > 0


CAPTURE_MODES = {"turn_end", "idle", "interval"}
SETTINGS_DEFAULTS = {
    "enabled": True,
    "captureMode": "turn_end",
    "idleMinutes": 5,
    "intervalMinutes": 360,
    "extractorModel": "",
    "lastRunAt": None,
}


def _settings_view(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None:
        return dict(SETTINGS_DEFAULTS)
    return {
        "enabled": bool(row["enabled"]),
        "captureMode": str(row["capture_mode"]),
        "idleMinutes": int(row["idle_minutes"]),
        "intervalMinutes": int(row["interval_minutes"]),
        "extractorModel": str(row["extractor_model"] or ""),
        "lastRunAt": _iso(row["last_run_at"]),
    }


def get_settings(
    conn: sqlite3.Connection,
    tenant_id: str,
    user_id: str,
    agent_id: str = "",
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM memory_settings WHERE tenant_id = ? AND user_id = ?"
        " AND agent_id = ?",
        (tenant_id, user_id, agent_id),
    ).fetchone()
    if row is None and agent_id:
        row = conn.execute(
            "SELECT * FROM memory_settings WHERE tenant_id = ? AND user_id = ?"
            " AND agent_id = ''",
            (tenant_id, user_id),
        ).fetchone()
    return _settings_view(row)


def set_settings(
    conn: sqlite3.Connection,
    tenant_id: str,
    user_id: str,
    *,
    enabled: bool,
    capture_mode: str,
    idle_minutes: int,
    interval_minutes: int,
    extractor_model: str = "",
    agent_id: str = "",
) -> dict[str, Any]:
    if capture_mode not in CAPTURE_MODES:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "captureMode", "reason": "unsupported_mode"},
        )
    idle = max(0, min(int(idle_minutes), 24 * 60))
    interval = max(1, min(int(interval_minutes), 7 * 24 * 60))
    model = extractor_model.strip()
    now = _now()
    conn.execute(
        """
        INSERT INTO memory_settings
          (tenant_id, user_id, agent_id, enabled, capture_mode, idle_minutes,
           interval_minutes, extractor_model, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(tenant_id, user_id, agent_id) DO UPDATE SET
          enabled = excluded.enabled,
          capture_mode = excluded.capture_mode,
          idle_minutes = excluded.idle_minutes,
          interval_minutes = excluded.interval_minutes,
          extractor_model = excluded.extractor_model,
          updated_at = excluded.updated_at
        """,
        (tenant_id, user_id, agent_id, int(enabled), capture_mode,
         idle, interval, model, now),
    )
    conn.commit()
    return get_settings(conn, tenant_id, user_id, agent_id)


def reset_settings(
    conn: sqlite3.Connection,
    tenant_id: str,
    user_id: str,
    agent_id: str = "",
) -> dict[str, Any]:
    conn.execute(
        "DELETE FROM memory_settings WHERE tenant_id = ? AND user_id = ?"
        " AND agent_id = ?",
        (tenant_id, user_id, agent_id),
    )
    conn.commit()
    return get_settings(conn, tenant_id, user_id, agent_id)


def settings_for_thread(
    conn: sqlite3.Connection, tenant_id: str, thread_id: str,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT owner_id, COALESCE(agent_id, '') AS agent_id"
        " FROM threads WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    if row is None:
        return {
            "userId": "",
            "agentId": "",
            **dict(SETTINGS_DEFAULTS),
        }
    user_id = str(row["owner_id"])
    agent_id = str(row["agent_id"])
    if not user_id or user_id == "system":
        return {
            "userId": user_id,
            "agentId": agent_id,
            "enabled": False,
            "captureMode": "turn_end",
            "idleMinutes": 5,
            "intervalMinutes": 360,
            "extractorModel": "",
            "lastRunAt": None,
        }
    return {
        "userId": user_id,
        "agentId": agent_id,
        **get_settings(conn, tenant_id, user_id, agent_id),
    }


def resolve_conflict(
    conn: sqlite3.Connection,
    tenant_id: str,
    atom_id: str,
    *,
    keep: str,
    owner_id: str | None = None,
    by: str = "system",
) -> dict[str, Any] | None:
    """Resolve a pending conflict flagged by ``supersedes``.

    ``keep="new"`` promotes the new atom and retires the old one; ``keep="old"``
    retires the new atom and restores the old one.
    """
    if keep not in {"new", "old"}:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "keep", "reason": "keep_new_or_old"},
        )
    sql = f"SELECT {_ATOM_COLUMNS} FROM memory_atoms WHERE tenant_id = ? AND atom_id = ?"
    params: list[object] = [tenant_id, atom_id]
    if owner_id:
        sql += " AND owner_id = ?"
        params.append(owner_id)
    row = conn.execute(sql, tuple(params)).fetchone()
    if row is None:
        return None
    old_id = str(row["supersedes"] or "")
    if not old_id:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "atomId", "reason": "not_a_conflict"},
        )
    now = _now()
    if keep == "new":
        conn.execute(
            "UPDATE memory_atoms SET status = 'active', valid_to = NULL"
            " WHERE tenant_id = ? AND atom_id = ?",
            (tenant_id, atom_id),
        )
        conn.execute(
            "UPDATE memory_atoms SET status = 'retired', valid_to = ?"
            " WHERE tenant_id = ? AND atom_id = ?",
            (now, tenant_id, old_id),
        )
        event_kind = "promoted"
    else:
        conn.execute(
            "UPDATE memory_atoms SET status = 'retired', valid_to = ?"
            " WHERE tenant_id = ? AND atom_id = ?",
            (now, tenant_id, atom_id),
        )
        conn.execute(
            "UPDATE memory_atoms SET status = 'active', valid_to = NULL"
            " WHERE tenant_id = ? AND atom_id = ?",
            (tenant_id, old_id),
        )
        event_kind = "deleted"
    conn.execute(
        """
        INSERT INTO memory_events
          (event_id, tenant_id, atom_id, kind, payload_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            "me_" + secrets.token_hex(8), tenant_id, atom_id, event_kind,
            json.dumps(
                {"reason": "conflict_resolved", "keep": keep, "by": by,
                 "supersedes": old_id},
                ensure_ascii=False,
            ),
            now,
        ),
    )
    conn.commit()
    return get_atom(conn, tenant_id, atom_id)


def pause_state(conn: sqlite3.Connection, user_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT preferences_json FROM users WHERE user_id = ?", (user_id,)
    ).fetchone()
    prefs: dict[str, Any] = {}
    if row is not None:
        try:
            prefs = json.loads(str(row["preferences_json"] or "{}"))
        except (TypeError, ValueError):
            prefs = {}
    until = prefs.get("memoryPausedUntil")
    paused = bool(prefs.get("memoryPaused"))
    if paused and until:
        try:
            if datetime.fromisoformat(str(until).replace("Z", "+00:00")) <= datetime.now(UTC):
                paused = False
        except ValueError:
            pass
    return {"paused": paused, "until": until, "updatedAt": _iso(_now())}


def set_pause(
    conn: sqlite3.Connection, user_id: str, *, paused: bool, until: str | None = None
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT preferences_json FROM users WHERE user_id = ?", (user_id,)
    ).fetchone()
    if row is None:
        raise AppError("USER_NOT_FOUND")
    try:
        prefs = json.loads(str(row["preferences_json"] or "{}"))
    except (TypeError, ValueError):
        prefs = {}
    prefs["memoryPaused"] = bool(paused)
    if until:
        prefs["memoryPausedUntil"] = until
    else:
        prefs.pop("memoryPausedUntil", None)
    conn.execute(
        "UPDATE users SET preferences_json = ?, updated_at = ? WHERE user_id = ?",
        (json.dumps(prefs, ensure_ascii=False), _now(), user_id),
    )
    conn.commit()
    return {"paused": bool(paused), "until": until if paused else None,
            "updatedAt": _iso(_now())}


def writes_paused(conn: sqlite3.Connection, tenant_id: str, thread_id: str) -> bool:
    """True when the thread owner paused memory writes for their account."""
    row = conn.execute(
        "SELECT u.preferences_json FROM threads t "
        "JOIN users u ON u.user_id = t.owner_id AND u.tenant_id = t.tenant_id "
        "WHERE t.tenant_id = ? AND t.thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    if row is None:
        return False
    try:
        prefs = json.loads(str(row["preferences_json"] or "{}"))
    except (TypeError, ValueError):
        return False
    if not prefs.get("memoryPaused"):
        return False
    until = prefs.get("memoryPausedUntil")
    if not until:
        return True
    try:
        return datetime.fromisoformat(str(until).replace("Z", "+00:00")) > datetime.now(UTC)
    except ValueError:
        return True

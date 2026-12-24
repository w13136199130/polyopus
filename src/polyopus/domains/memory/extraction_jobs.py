"""Memory extraction failure/DLQ jobs (D-05).

Model extraction failures are persisted here (in addition to audit rows) so
they are observable and idempotently retryable. A job fingerprint is derived
from the extractor model + raw event ids (or raw content), so repeated
failures for the same raw window update one job instead of duplicating it.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from typing import Any, cast

from polyopus.platform.observability import metrics

STATUSES = ("failed", "running", "done")
DEFAULT_LEASE_SECONDS = 300
MAX_CHECKPOINT_BYTES = 32 * 1024


def _now() -> int:
    return int(time.time())


def _view(row: sqlite3.Row) -> dict[str, Any]:
    try:
        event_ids = json.loads(str(row["raw_event_ids_json"] or "[]"))
    except (TypeError, ValueError):
        event_ids = []
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    try:
        checkpoint = (
            json.loads(str(row["checkpoint_json"] or "{}"))
            if "checkpoint_json" in keys else {}
        )
    except (TypeError, ValueError):
        checkpoint = {}
    return {
        "id": int(row["id"]),
        "jobId": str(row["job_id"]),
        "ownerId": str(row["owner_id"] or ""),
        "threadId": str(row["thread_id"] or ""),
        "model": str(row["model"] or ""),
        "status": str(row["status"]),
        "attempts": int(row["attempts"] or 0),
        "errorCode": row["error_code"],
        "error": row["error_detail"],
        "rawEventIds": event_ids if isinstance(event_ids, list) else [],
        "leaseUntil": int(row["lease_until"] or 0) if "lease_until" in keys else 0,
        "leaseOwner": str(row["lease_owner"] or "") if "lease_owner" in keys else "",
        "checkpoint": checkpoint if isinstance(checkpoint, dict) else {},
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
    }


def event_ids(raw_items: list[dict[str, Any]]) -> list[str]:
    return sorted({
        str(item.get("_event_id") or item.get("event_id") or "")
        for item in raw_items
        if isinstance(item, dict)
        and (item.get("_event_id") or item.get("event_id"))
    })


def fingerprint(raw_items: list[dict[str, Any]], *, model: str) -> str:
    ids = event_ids(raw_items)
    if ids:
        material = "events:" + ",".join(ids)
    else:
        material = "raw:" + json.dumps(
            [
                {
                    "thread": item.get("thread_id"),
                    "turn": item.get("turn_id"),
                    "role": item.get("role"),
                    "text": item.get("text"),
                }
                for item in raw_items if isinstance(item, dict)
            ],
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
    return hashlib.sha256(
        f"{model}:{material}".encode()
    ).hexdigest()[:32]


def _owner_id(
    conn: sqlite3.Connection,
    tenant_id: str,
    raw_items: list[dict[str, Any]],
    thread_id: str,
) -> str:
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        owner = str(item.get("owner_id") or "").strip()
        if owner and owner != "system":
            return owner
    if thread_id:
        row = conn.execute(
            "SELECT owner_id FROM threads WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        ).fetchone()
        if row is not None:
            owner = str(row["owner_id"] or "")
            if owner and owner != "system":
                return owner
    return ""


def _thread_id(raw_items: list[dict[str, Any]]) -> str:
    for item in raw_items:
        if isinstance(item, dict) and item.get("thread_id"):
            return str(item["thread_id"])
    return ""


def get_job(
    conn: sqlite3.Connection, tenant_id: str, job_id: str,
) -> dict[str, Any] | None:
    row = _row(conn, tenant_id, job_id)
    return _view(row) if row is not None else None


def _row(
    conn: sqlite3.Connection, tenant_id: str, job_id: str,
) -> sqlite3.Row | None:
    row = conn.execute(
        "SELECT * FROM memory_extraction_jobs"
        " WHERE tenant_id = ? AND job_id = ?",
        (tenant_id, job_id),
    ).fetchone()
    return cast(sqlite3.Row, row) if row is not None else None


def job_payload(
    conn: sqlite3.Connection, tenant_id: str, job_id: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    row = _row(conn, tenant_id, job_id)
    if row is None:
        raise KeyError(job_id)
    try:
        payload = json.loads(str(row["raw_items_json"] or "[]"))
    except (TypeError, ValueError):
        payload = []
    items = [item for item in payload if isinstance(item, dict)] \
        if isinstance(payload, list) else []
    return _view(row), items


def list_jobs(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    owner_id: str | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    where = ["tenant_id = ?"]
    params: list[object] = [tenant_id]
    if owner_id:
        where.append("owner_id = ?")
        params.append(owner_id)
    if status:
        where.append("status = ?")
        params.append(status)
    rows = conn.execute(
        "SELECT * FROM memory_extraction_jobs WHERE " + " AND ".join(where)
        + " ORDER BY updated_at DESC, id DESC LIMIT ?",
        (*params, max(1, min(limit, 200))),
    ).fetchall()
    return [_view(row) for row in rows]


def stats(
    conn: sqlite3.Connection, tenant_id: str, *, owner_id: str | None = None,
) -> dict[str, int]:
    counts = {status: 0 for status in STATUSES}
    where = "tenant_id = ?"
    params: list[object] = [tenant_id]
    if owner_id:
        where += " AND owner_id = ?"
        params.append(owner_id)
    for row in conn.execute(
        "SELECT status, COUNT(*) AS count FROM memory_extraction_jobs"
        f" WHERE {where} GROUP BY status",
        tuple(params),
    ).fetchall():
        key = str(row["status"])
        if key in counts:
            counts[key] = int(row["count"])
    counts["total"] = sum(counts.values())
    return counts


def record_failure(
    conn: sqlite3.Connection | None,
    tenant_id: str,
    raw_items: list[dict[str, Any]],
    *,
    model: str,
    error_code: str,
    error_detail: str,
) -> dict[str, Any] | None:
    if conn is None:
        return None
    try:
        fp = fingerprint(raw_items, model=model)
        thread_id = _thread_id(raw_items)
        owner = _owner_id(conn, tenant_id, raw_items, thread_id)
        ids = event_ids(raw_items)
        raw_json = json.dumps(raw_items, ensure_ascii=False)[:200_000]
        now = _now()
        existing = conn.execute(
            "SELECT * FROM memory_extraction_jobs"
            " WHERE tenant_id = ? AND fingerprint = ?",
            (tenant_id, fp),
        ).fetchone()
        if existing is not None:
            conn.execute(
                "UPDATE memory_extraction_jobs SET status = 'failed',"
                " attempts = attempts + 1, error_code = ?, error_detail = ?,"
                " lease_until = 0, lease_owner = '',"
                " owner_id = CASE WHEN owner_id = '' THEN ? ELSE owner_id END,"
                " thread_id = ?, raw_event_ids_json = ?, raw_items_json = ?,"
                " updated_at = ? WHERE id = ?",
                (
                    error_code[:80], error_detail[:500], owner, thread_id,
                    json.dumps(ids, ensure_ascii=False), raw_json, now,
                    int(existing["id"]),
                ),
            )
            conn.commit()
            metrics.memory_extraction_failure(error_code)
            row = conn.execute(
                "SELECT * FROM memory_extraction_jobs WHERE id = ?",
                (int(existing["id"]),),
            ).fetchone()
            return _view(row) if row is not None else None
        job_id = "mx_" + secrets.token_hex(8)
        conn.execute(
            "INSERT INTO memory_extraction_jobs"
            " (tenant_id, job_id, owner_id, thread_id, fingerprint,"
            "  raw_event_ids_json, raw_items_json, model, status, attempts,"
            "  error_code, error_detail, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'failed', 1, ?, ?, ?, ?)",
            (
                tenant_id, job_id, owner, thread_id, fp,
                json.dumps(ids, ensure_ascii=False), raw_json, model,
                error_code[:80], error_detail[:500], now, now,
            ),
        )
        conn.commit()
        metrics.memory_extraction_failure(error_code)
        row = _row(conn, tenant_id, job_id)
        return _view(row) if row is not None else None
    except sqlite3.Error:
        return None


def record_success(
    conn: sqlite3.Connection | None,
    tenant_id: str,
    raw_items: list[dict[str, Any]],
    *,
    model: str,
) -> dict[str, Any] | None:
    if conn is None:
        return None
    try:
        fp = fingerprint(raw_items, model=model)
        row = conn.execute(
            "SELECT * FROM memory_extraction_jobs"
            " WHERE tenant_id = ? AND fingerprint = ?",
            (tenant_id, fp),
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE memory_extraction_jobs SET status = 'done',"
            " error_code = NULL, error_detail = NULL, lease_until = 0,"
            " lease_owner = '', updated_at = ? WHERE id = ?",
            (_now(), int(row["id"])),
        )
        conn.commit()
        return _view(row)
    except sqlite3.Error:
        return None


def lease_active(job: dict[str, Any], *, now: int | None = None) -> bool:
    """True when a running job holds an unexpired lease."""
    if str(job.get("status")) != "running":
        return False
    ts = _now() if now is None else int(now)
    return int(job.get("leaseUntil") or 0) > ts


def mark_running(
    conn: sqlite3.Connection,
    tenant_id: str,
    job_id: str,
    *,
    owner: str = "",
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    now: int | None = None,
) -> dict[str, Any] | None:
    """Atomically claim a failed job or an expired running lease."""
    ts = _now() if now is None else int(now)
    lease_until = ts + max(1, int(lease_seconds))
    cursor = conn.execute(
        "UPDATE memory_extraction_jobs SET status = 'running',"
        " lease_owner = ?, lease_until = ?, updated_at = ?"
        " WHERE tenant_id = ? AND job_id = ?"
        " AND (status = 'failed' OR (status = 'running' AND lease_until <= ?))",
        (owner[:128], lease_until, ts, tenant_id, job_id, ts),
    )
    conn.commit()
    current = get_job(conn, tenant_id, job_id)
    if cursor.rowcount == 0:
        return current
    return current


def renew_lease(
    conn: sqlite3.Connection,
    tenant_id: str,
    job_id: str,
    *,
    owner: str,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    now: int | None = None,
) -> dict[str, Any] | None:
    """Extend a live lease only while the caller still owns it."""
    ts = _now() if now is None else int(now)
    lease_until = ts + max(1, int(lease_seconds))
    cursor = conn.execute(
        "UPDATE memory_extraction_jobs SET lease_until = ?, updated_at = ?"
        " WHERE tenant_id = ? AND job_id = ? AND status = 'running'"
        " AND lease_owner = ? AND lease_until > ?",
        (lease_until, ts, tenant_id, job_id, owner[:128], ts),
    )
    conn.commit()
    return get_job(conn, tenant_id, job_id) if cursor.rowcount else None


def set_checkpoint(
    conn: sqlite3.Connection,
    tenant_id: str,
    job_id: str,
    checkpoint: dict[str, Any],
    *,
    owner: str,
    now: int | None = None,
) -> bool:
    """Persist bounded progress for a running, lease-owned extraction job."""
    try:
        encoded = json.dumps(checkpoint, ensure_ascii=False)
    except (TypeError, ValueError):
        return False
    if len(encoded.encode("utf-8")) > MAX_CHECKPOINT_BYTES:
        return False
    ts = _now() if now is None else int(now)
    cursor = conn.execute(
        "UPDATE memory_extraction_jobs SET checkpoint_json = ?, updated_at = ?"
        " WHERE tenant_id = ? AND job_id = ? AND status = 'running'"
        " AND lease_owner = ? AND lease_until > ?",
        (encoded, ts, tenant_id, job_id, owner[:128], ts),
    )
    conn.commit()
    return cursor.rowcount == 1


def reclaim_expired(
    conn: sqlite3.Connection,
    tenant_id: str | None = None,
    *,
    now: int | None = None,
) -> int:
    """Fail running jobs whose lease elapsed so they can be retried."""
    ts = _now() if now is None else int(now)
    where = "status = 'running' AND lease_until <= ?"
    params: list[object] = [ts]
    if tenant_id is not None:
        where += " AND tenant_id = ?"
        params.append(tenant_id)
    cursor = conn.execute(
        "UPDATE memory_extraction_jobs SET status = 'failed',"
        " error_code = 'lease_expired',"
        " error_detail = 'extraction lease expired',"
        " lease_until = 0, lease_owner = '', updated_at = ? "
        f"WHERE {where}",
        (ts, *params),
    )
    conn.commit()
    return int(cursor.rowcount or 0)


def mark_done(
    conn: sqlite3.Connection, tenant_id: str, job_id: str,
) -> dict[str, Any] | None:
    conn.execute(
        "UPDATE memory_extraction_jobs SET status = 'done',"
        " error_code = NULL, error_detail = NULL, lease_until = 0,"
        " lease_owner = '', updated_at = ?"
        " WHERE tenant_id = ? AND job_id = ?",
        (_now(), tenant_id, job_id),
    )
    conn.commit()
    return get_job(conn, tenant_id, job_id)


def mark_failed(
    conn: sqlite3.Connection,
    tenant_id: str,
    job_id: str,
    *,
    error_code: str,
    error_detail: str,
) -> dict[str, Any] | None:
    conn.execute(
        "UPDATE memory_extraction_jobs SET status = 'failed',"
        " attempts = attempts + 1, error_code = ?, error_detail = ?,"
        " lease_until = 0, lease_owner = '', updated_at = ?"
        " WHERE tenant_id = ? AND job_id = ?",
        (error_code[:80], error_detail[:500], _now(), tenant_id, job_id),
    )
    conn.commit()
    metrics.memory_extraction_failure(error_code)
    return get_job(conn, tenant_id, job_id)


__all__ = [
    "DEFAULT_LEASE_SECONDS",
    "MAX_CHECKPOINT_BYTES",
    "STATUSES",
    "event_ids",
    "fingerprint",
    "get_job",
    "job_payload",
    "lease_active",
    "list_jobs",
    "mark_done",
    "mark_failed",
    "mark_running",
    "reclaim_expired",
    "record_failure",
    "record_success",
    "renew_lease",
    "set_checkpoint",
    "stats",
]

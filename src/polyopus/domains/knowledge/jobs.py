"""Legacy knowledge_embedding_jobs mirror (D-04 / O-10b).

The unified ``jobs`` table (queue ``knowledge.embed``) is the single execution
authority; this table is kept as an API compatibility mirror updated by the
JobRuntime handler. Legacy claim/poll helpers were removed.
"""

from __future__ import annotations

import secrets
import sqlite3
import time
from typing import Any

from polyopus.platform.errors import AppError

STATUSES = ("pending", "running", "done", "dead")
KINDS = ("embed", "rebuild")


def _now() -> int:
    return int(time.time())


def _view(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    get = row.__getitem__
    return {
        "id": int(get("id")),
        "jobId": str(get("job_id")),
        "kbId": str(get("kb_id")),
        "docId": str(get("doc_id") or ""),
        "kind": str(get("kind")),
        "status": str(get("status")),
        "attempts": int(get("attempts") or 0),
        "maxAttempts": int(get("max_attempts") or 3),
        "errorCode": get("error_code"),
        "error": get("error_detail"),
        "lockedAt": get("locked_at"),
        "createdAt": int(get("created_at")),
        "updatedAt": int(get("updated_at")),
    }


def _row(
    conn: sqlite3.Connection,
    tenant_id: str,
    job_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM knowledge_embedding_jobs"
        " WHERE tenant_id = ? AND job_id = ?",
        (tenant_id, job_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"jobId": job_id})
    return row  # type: ignore[no-any-return]


def get_job(
    conn: sqlite3.Connection, tenant_id: str, job_id: str,
) -> dict[str, Any]:
    return _view(_row(conn, tenant_id, job_id))


def list_jobs(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    kb_id: str,
    limit: int = 100,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM knowledge_embedding_jobs"
        " WHERE tenant_id = ? AND kb_id = ?"
        " ORDER BY id DESC LIMIT ?",
        (tenant_id, kb_id, max(1, min(limit, 200))),
    ).fetchall()
    return [_view(row) for row in rows]


def queue_stats(
    conn: sqlite3.Connection, tenant_id: str, *, kb_id: str,
) -> dict[str, int]:
    counts = {status: 0 for status in STATUSES}
    rows = conn.execute(
        "SELECT status, COUNT(*) AS count FROM knowledge_embedding_jobs"
        " WHERE tenant_id = ? AND kb_id = ? GROUP BY status",
        (tenant_id, kb_id),
    ).fetchall()
    for row in rows:
        if str(row["status"]) in counts:
            counts[str(row["status"])] = int(row["count"])
    counts["total"] = sum(counts.values())
    return counts


def enqueue(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    kb_id: str,
    doc_id: str = "",
    kind: str = "embed",
    max_attempts: int = 3,
) -> str:
    if kind not in KINDS:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "kind", "allowed": list(KINDS)},
        )
    doc = (doc_id or "").strip()
    existing = conn.execute(
        "SELECT * FROM knowledge_embedding_jobs"
        " WHERE tenant_id = ? AND kb_id = ? AND doc_id = ? AND kind = ?",
        (tenant_id, kb_id, doc, kind),
    ).fetchone()
    now = _now()
    if existing is not None:
        if str(existing["status"]) == "running":
            return str(existing["job_id"])
        conn.execute(
            "UPDATE knowledge_embedding_jobs SET status = 'pending',"
            " attempts = 0, error_code = NULL, error_detail = NULL,"
            " locked_at = NULL, max_attempts = ?, updated_at = ?,"
            " created_at = ? WHERE id = ?",
            (max(1, min(max_attempts, 10)), now, now, int(existing["id"])),
        )
        conn.commit()
        return str(existing["job_id"])
    job_id = "kj_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO knowledge_embedding_jobs"
        " (tenant_id, job_id, kb_id, doc_id, kind, status, attempts,"
        "  max_attempts, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?)",
        (
            tenant_id, job_id, kb_id, doc, kind,
            max(1, min(max_attempts, 10)), now, now,
        ),
    )
    conn.commit()
    return job_id


def mark_done(
    conn: sqlite3.Connection, job: dict[str, Any],
) -> dict[str, Any]:
    tenant = _tenant_of_job(conn, job["jobId"])
    conn.execute(
        "UPDATE knowledge_embedding_jobs SET status = 'done',"
        " error_code = NULL, error_detail = NULL, locked_at = NULL,"
        " updated_at = ? WHERE job_id = ? AND tenant_id = ?",
        (_now(), job["jobId"], tenant),
    )
    conn.commit()
    return get_job(conn, tenant, job["jobId"])


def _tenant_of_job(conn: sqlite3.Connection, job_id: str) -> str:
    row = conn.execute(
        "SELECT tenant_id FROM knowledge_embedding_jobs WHERE job_id = ?",
        (job_id,),
    ).fetchone()
    return str(row["tenant_id"]) if row is not None else ""


def mark_failed(
    conn: sqlite3.Connection,
    job: dict[str, Any],
    *,
    error_code: str,
    error_detail: str,
) -> dict[str, Any]:
    attempts = int(job.get("attempts", 0))
    max_attempts = int(job.get("maxAttempts", 3))
    next_status = "dead" if attempts >= max_attempts else "pending"
    conn.execute(
        "UPDATE knowledge_embedding_jobs SET status = ?, error_code = ?,"
        " error_detail = ?, locked_at = NULL, updated_at = ?"
        " WHERE job_id = ?",
        (next_status, error_code[:80], error_detail[:500], _now(), job["jobId"]),
    )
    conn.commit()
    tenant = _tenant_of_job(conn, job["jobId"])
    return get_job(conn, tenant, job["jobId"])


def resume_running(
    conn: sqlite3.Connection, *, tenant_id: str | None = None,
) -> int:
    """Requeue jobs left running by a crash (startup recovery)."""
    if tenant_id:
        cursor = conn.execute(
            "UPDATE knowledge_embedding_jobs SET status = 'pending',"
            " locked_at = NULL, updated_at = ?"
            " WHERE status = 'running' AND tenant_id = ?",
            (_now(), tenant_id),
        )
    else:
        cursor = conn.execute(
            "UPDATE knowledge_embedding_jobs SET status = 'pending',"
            " locked_at = NULL, updated_at = ? WHERE status = 'running'",
            (_now(),),
        )
    conn.commit()
    return int(cursor.rowcount or 0)


def retry_job(
    conn: sqlite3.Connection, tenant_id: str, job_id: str,
) -> dict[str, Any]:
    row = _row(conn, tenant_id, job_id)
    if str(row["status"]) == "running":
        raise AppError("KB_REINDEX_IN_PROGRESS", details={"jobId": job_id})
    conn.execute(
        "UPDATE knowledge_embedding_jobs SET status = 'pending', attempts = 0,"
        " error_code = NULL, error_detail = NULL, locked_at = NULL,"
        " updated_at = ? WHERE tenant_id = ? AND job_id = ?",
        (_now(), tenant_id, job_id),
    )
    conn.commit()
    return get_job(conn, tenant_id, job_id)


__all__ = [
    "KINDS",
    "STATUSES",
    "enqueue",
    "get_job",
    "list_jobs",
    "mark_done",
    "mark_failed",
    "queue_stats",
    "resume_running",
    "retry_job",
]

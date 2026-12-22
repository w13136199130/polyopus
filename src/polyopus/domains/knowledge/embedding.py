"""Knowledge embedding metadata, vector index sync and durable reindex jobs (LV3-02 split)."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from polyopus.domains.knowledge import jobs, vector_index
from polyopus.domains.knowledge.chunking import _reindex_lexical
from polyopus.platform.errors import AppError


def _parse_vector(raw: object) -> list[float] | None:
    if not raw:
        return None
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError):
        return None
    if not isinstance(value, list) or not value:
        return None
    try:
        return [float(item) for item in value]
    except (TypeError, ValueError):
        return None


def _sync_vector_index(
    conn: sqlite3.Connection, kb_id: str, tenant_id: str,
) -> int:
    """Rebuild the derived sqlite-vec table from stored chunk vectors."""
    if not vector_index.available(conn):
        return 0
    kb_row = conn.execute(
        "SELECT embedding_dim FROM knowledge_bases"
        " WHERE tenant_id = ? AND kb_id = ? AND deleted_at IS NULL",
        (tenant_id, kb_id),
    ).fetchone()
    if kb_row is None:
        return 0
    rows = conn.execute(
        "SELECT c.id, c.embedding_json FROM knowledge_chunks c"
        " JOIN knowledge_docs d ON d.doc_id = c.doc_id"
        "   AND d.deleted_at IS NULL AND d.status = 'ready'"
        " WHERE c.tenant_id = ? AND c.kb_id = ?"
        "   AND c.embedding_json IS NOT NULL AND c.embedding_json != ''",
        (tenant_id, kb_id),
    ).fetchall()
    parsed: list[tuple[int, list[float]]] = []
    for row in rows:
        vector = _parse_vector(row["embedding_json"])
        if vector is not None:
            parsed.append((int(row["id"]), vector))
    dimension = int(kb_row["embedding_dim"]) if kb_row["embedding_dim"] else None
    if dimension is None:
        if not parsed:
            vector_index.drop_index(conn, kb_id)
            return 0
        dimension = len(parsed[0][1])
        conn.execute(
            "UPDATE knowledge_bases SET embedding_dim = ? WHERE tenant_id = ?"
            " AND kb_id = ?",
            (dimension, tenant_id, kb_id),
        )
        conn.commit()
    for chunk_rowid, vector in parsed:
        if len(vector) != dimension:
            raise AppError(
                "KB_PREREQUISITES_FAILED",
                details={
                    "reason": "embedding_dimension_mismatch",
                    "expected": dimension,
                    "actual": len(vector),
                    "chunkRowId": chunk_rowid,
                },
            )
    return vector_index.rebuild(
        conn, kb_id, dimension=dimension, vectors=parsed,
    )


def _reindex_kb(conn: sqlite3.Connection, kb_id: str) -> None:
    _reindex_lexical(conn, kb_id)
    kb_row = conn.execute(
        "SELECT tenant_id FROM knowledge_bases WHERE kb_id = ?", (kb_id,),
    ).fetchone()
    if kb_row is not None:
        _sync_vector_index(conn, kb_id, str(kb_row["tenant_id"]))


def _embedding_version(service: Any) -> str:
    from polyopus.domains.models import runtime

    strategy = runtime.embedding_strategy(service)
    return f"{strategy}:{service.service_id}:{service.model}"


def _apply_embedding_metadata(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    kb_id: str,
    service: Any,
    dimension: int,
    allow_dimension_change: bool,
) -> None:
    row = conn.execute(
        "SELECT embedding_model, embedding_dim, embedding_version"
        " FROM knowledge_bases WHERE tenant_id = ? AND kb_id = ?"
        " AND deleted_at IS NULL",
        (tenant_id, kb_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"kbId": kb_id})
    expected_dim = row["embedding_dim"]
    expected_model = str(row["embedding_model"] or "")
    version = _embedding_version(service)
    if expected_dim is not None and int(expected_dim) != dimension:
        if not allow_dimension_change:
            raise AppError(
                "KB_PREREQUISITES_FAILED",
                details={
                    "reason": "embedding_dimension_mismatch",
                    "expected": int(expected_dim),
                    "actual": dimension,
                },
            )
    if (
        expected_model
        and service.model
        and expected_model != service.model
        and not allow_dimension_change
    ):
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={
                "reason": "embedding_model_mismatch",
                "expected": expected_model,
                "actual": service.model,
            },
        )
    if (
        expected_dim is None
        or int(expected_dim) != dimension
        or expected_model != service.model
        or str(row["embedding_version"] or "") != version
    ):
        conn.execute(
            "UPDATE knowledge_bases SET embedding_model = ?,"
            " embedding_dim = ?, embedding_version = ?, updated_at = ?"
            " WHERE tenant_id = ? AND kb_id = ?",
            (service.model, dimension, version, int(time.time()),
             tenant_id, kb_id),
        )


def _embed_and_store_rows(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    kb_id: str,
    rows: list[sqlite3.Row],
    allow_dimension_change: bool = False,
) -> int:
    if not rows:
        return 0
    from polyopus.domains.models import runtime

    result = runtime.embed_texts(
        conn, tenant_id, [str(row["content"]) for row in rows],
    )
    if result is None:
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={"reason": "embedding_not_configured"},
        )
    vectors, service = result
    if not vectors:
        return 0
    dimensions = {len(vector) for vector in vectors}
    if len(dimensions) != 1 or 0 in dimensions:
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={
                "reason": "embedding_dimension_mismatch",
                "dimensions": sorted(dimensions),
            },
        )
    dimension = next(iter(dimensions))
    _apply_embedding_metadata(
        conn, tenant_id=tenant_id, kb_id=kb_id, service=service,
        dimension=dimension, allow_dimension_change=allow_dimension_change,
    )
    for row, vector in zip(rows, vectors, strict=True):
        conn.execute(
            "UPDATE knowledge_chunks SET embedding_json = ? WHERE id = ?",
            (json.dumps(vector), int(row["id"])),
        )
    conn.execute(
        "UPDATE knowledge_bases SET updated_at = ? WHERE tenant_id = ? AND kb_id = ?",
        (int(time.time()), tenant_id, kb_id),
    )
    conn.commit()
    return len(rows)


def _process_embedding_job(
    conn: sqlite3.Connection, job: dict[str, Any],
) -> None:
    kb_id = str(job["kbId"])
    row = conn.execute(
        "SELECT tenant_id FROM knowledge_bases"
        " WHERE kb_id = ? AND deleted_at IS NULL",
        (kb_id,),
    ).fetchone()
    if row is None:
        return
    tenant_id = str(row["tenant_id"])
    if str(job.get("kind")) == "rebuild":
        rows = conn.execute(
            "SELECT c.id, c.content FROM knowledge_chunks c"
            " JOIN knowledge_docs d ON d.doc_id = c.doc_id"
            "   AND d.deleted_at IS NULL AND d.status = 'ready'"
            " WHERE c.tenant_id = ? AND c.kb_id = ? ORDER BY c.id",
            (tenant_id, kb_id),
        ).fetchall()
        _embed_and_store_rows(
            conn, tenant_id=tenant_id, kb_id=kb_id, rows=list(rows),
            allow_dimension_change=True,
        )
    else:
        doc_id = str(job.get("docId") or "")
        doc = conn.execute(
            "SELECT 1 FROM knowledge_docs WHERE tenant_id = ? AND doc_id = ?"
            " AND deleted_at IS NULL AND status = 'ready'",
            (tenant_id, doc_id),
        ).fetchone()
        if doc is None:
            return
        rows = conn.execute(
            "SELECT id, content FROM knowledge_chunks"
            " WHERE tenant_id = ? AND kb_id = ? AND doc_id = ? ORDER BY id",
            (tenant_id, kb_id, doc_id),
        ).fetchall()
        _embed_and_store_rows(
            conn, tenant_id=tenant_id, kb_id=kb_id, rows=list(rows),
            allow_dimension_change=False,
        )
    _sync_vector_index(conn, kb_id, tenant_id)


def process_pending_jobs(
    conn: sqlite3.Connection, *,
    tenant_id: str | None = None,
    max_attempts_total: int = 100,
) -> dict[str, int]:
    return jobs.process_pending(
        conn, tenant_id=tenant_id, max_attempts_total=max_attempts_total,
        handler=_process_embedding_job,
    )


def _schedule_embedding_job(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    kb_id: str,
    doc_id: str = "",
    kind: str = "embed",
) -> str | None:
    if _embedding_service(conn, tenant_id) is None:
        return None
    job_id = jobs.enqueue(
        conn, tenant_id=tenant_id, kb_id=kb_id, doc_id=doc_id, kind=kind,
    )
    process_pending_jobs(conn, tenant_id=tenant_id)
    return job_id


def list_embedding_jobs(
    conn: sqlite3.Connection, tenant_id: str, kb_id: str,
) -> dict[str, Any]:
    return {
        "items": jobs.list_jobs(conn, tenant_id, kb_id=kb_id),
        "stats": jobs.queue_stats(conn, tenant_id, kb_id=kb_id),
    }


def retry_embedding_job(
    conn: sqlite3.Connection,
    tenant_id: str,
    kb_id: str,
    job_id: str,
) -> dict[str, Any]:
    job = jobs.get_job(conn, tenant_id, job_id)
    if str(job["kbId"]) != kb_id:
        raise AppError("NOT_FOUND", details={"jobId": job_id})
    jobs.retry_job(conn, tenant_id, job_id)
    if _embedding_service(conn, tenant_id) is not None:
        process_pending_jobs(conn, tenant_id=tenant_id)
    return jobs.get_job(conn, tenant_id, job_id)


def resume_pending_jobs(conn: sqlite3.Connection) -> int:
    """Startup rule (docs/03 §7): stuck docs/jobs are re-queued, never stuck."""
    cursor = conn.execute(
        "UPDATE knowledge_docs SET status = 'ready', error_code = NULL "
        "WHERE status = 'processing' AND deleted_at IS NULL"
    )
    resumed_jobs = jobs.resume_running(conn)
    conn.commit()
    return int(cursor.rowcount or 0) + resumed_jobs


# ---- lifecycle ----------------------------------------------------------------




def _embedding_service(
    conn: sqlite3.Connection, tenant_id: str,
) -> Any | None:
    from polyopus.domains.models import runtime

    return runtime.embedding_feature_state(conn, tenant_id)["service"]


def _embedding_available(conn: sqlite3.Connection, tenant_id: str) -> bool:
    return _embedding_service(conn, tenant_id) is not None



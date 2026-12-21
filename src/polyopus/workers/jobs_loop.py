"""Built-in job handlers and unified jobs worker loop (LV2-01).

Domain adapters live in ``workers`` (not ``platform``) so the platform layer
keeps its import boundary. Existing domain queue tables remain the API
compatibility source of truth; this module provides handlers that execute
those workloads through the unified runtime and adopts queued rows.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from polyopus.platform.errors import AppError
from polyopus.platform.jobs import JobContext, JobHandler, JobRuntime
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.jobs")

POLL_SECONDS = 0.5


def _data_jobs_handler(
    ctx: JobContext, payload: dict[str, Any],
) -> dict[str, Any]:
    from polyopus.config import load_settings
    from polyopus.domains.data_jobs import service as data_jobs

    job_id = str(payload.get("jobId") or payload.get("job_id") or "")
    if not job_id:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "payload.jobId", "reason": "required"},
        )
    settings = load_settings()
    data_dir = Path(str(payload.get("dataDir") or settings.data_dir))
    workspace_dir = Path(
        str(payload.get("workspaceDir") or settings.workspace_dir)
    )
    ctx.heartbeat()
    data_jobs.run_job(
        ctx.conn, job_id, data_dir, workspace_dir=workspace_dir,
    )
    return {"jobId": job_id}


def _knowledge_embed_handler(
    ctx: JobContext, payload: dict[str, Any],
) -> dict[str, Any]:
    import time

    from polyopus.domains.knowledge import jobs as knowledge_jobs
    from polyopus.domains.knowledge import service as knowledge_service
    from polyopus.platform.db.tx import transaction

    job_id = str(payload.get("jobId") or payload.get("job_id") or "")
    tenant_id = str(
        payload.get("tenantId") or ctx.job.tenant_id or "default"
    )
    if not job_id:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "payload.jobId", "reason": "required"},
        )
    with transaction(ctx.conn):
        row = ctx.conn.execute(
            "SELECT id, status FROM knowledge_embedding_jobs"
            " WHERE tenant_id = ? AND job_id = ?",
            (tenant_id, job_id),
        ).fetchone()
        if row is None:
            raise AppError("NOT_FOUND", details={"jobId": job_id})
        status = str(row["status"])
        if status == "done":
            return {"jobId": job_id, "status": "done", "skipped": True}
        if status == "running":
            raise AppError(
                "CONFLICT", details={
                    "jobId": job_id,
                    "reason": "job_already_running",
                },
            )
        now = int(time.time())
        ctx.conn.execute(
            "UPDATE knowledge_embedding_jobs SET status = 'running',"
            " attempts = attempts + 1, locked_at = ?, updated_at = ?"
            " WHERE id = ? AND status != 'done'",
            (now, now, int(row["id"])),
        )
    job = knowledge_jobs.get_job(ctx.conn, tenant_id, job_id)
    ctx.heartbeat()
    try:
        knowledge_service._process_embedding_job(ctx.conn, job)
    except Exception as exc:  # noqa: BLE001 - sync domain queue failure state
        code = (
            exc.normalized_code() if isinstance(exc, AppError)
            else "EMBEDDING_FAILED"
        )
        reason = ""
        if isinstance(exc, AppError) and isinstance(exc.details, dict):
            reason = str(exc.details.get("reason") or "")
        knowledge_jobs.mark_failed(
            ctx.conn, job,
            error_code=code,
            error_detail=f"{reason}: {exc}" if reason else str(exc),
        )
        raise
    updated = knowledge_jobs.mark_done(ctx.conn, job)
    return {"jobId": job_id, "status": str(updated["status"])}


def _memory_extract_handler(
    ctx: JobContext, payload: dict[str, Any],
) -> dict[str, Any]:
    from polyopus.workers import memory_loop

    ctx.heartbeat()
    now_value = payload.get("now")
    now = int(now_value) if isinstance(now_value, (int, float)) else None
    handled = memory_loop.memory_once(ctx.conn, now=now)
    return {"handled": handled}


def _outbox_reply_handler(
    ctx: JobContext, payload: dict[str, Any],
) -> dict[str, Any]:
    from polyopus.workers import outbox_loop

    del payload
    ctx.heartbeat()
    stats = outbox_loop.dispatch_once(ctx.conn)
    return {"stats": stats}


def register_builtin_handlers(runtime: JobRuntime) -> JobRuntime:
    """Register the first-wave migrated queues on a job runtime."""
    runtime.register(JobHandler(
        "data_jobs", _data_jobs_handler, max_attempts=1,
        lease_seconds=300, max_concurrency=2,
    ))
    runtime.register(JobHandler(
        "knowledge.embed", _knowledge_embed_handler, max_attempts=5,
        lease_seconds=180, max_concurrency=1,
    ))
    runtime.register(JobHandler(
        "memory.extract", _memory_extract_handler, max_attempts=3,
        lease_seconds=300, max_concurrency=1,
    ))
    runtime.register(JobHandler(
        "outbox.reply", _outbox_reply_handler, max_attempts=3,
        lease_seconds=60, max_concurrency=1,
    ))
    return runtime


def adopt_legacy_jobs(
    runtime: JobRuntime, *, limit: int = 50,
) -> int:
    """Mirror queued legacy rows into the unified queue (idempotent)."""
    enqueued = 0
    rows = runtime.conn.execute(
        "SELECT tenant_id, job_id FROM data_jobs"
        " WHERE status = 'queued' ORDER BY id LIMIT ?",
        (max(1, min(int(limit), 200)),),
    ).fetchall()
    for row in rows:
        job_id = str(row["job_id"])
        runtime.enqueue(
            "data_jobs",
            {"jobId": job_id, "tenantId": str(row["tenant_id"])},
            tenant_id=str(row["tenant_id"]),
            kind="data_jobs",
            idempotency_key=f"data_jobs:{job_id}",
        )
        enqueued += 1
    pending_knowledge = runtime.conn.execute(
        "SELECT tenant_id, job_id, kb_id, doc_id, kind"
        " FROM knowledge_embedding_jobs WHERE status = 'pending'"
        " ORDER BY id LIMIT ?",
        (max(1, min(int(limit), 200)),),
    ).fetchall()
    for row in pending_knowledge:
        job_id = str(row["job_id"])
        runtime.enqueue(
            "knowledge.embed",
            {
                "jobId": job_id,
                "tenantId": str(row["tenant_id"]),
                "kbId": str(row["kb_id"]),
                "docId": str(row["doc_id"] or ""),
                "kind": str(row["kind"] or "embed"),
            },
            tenant_id=str(row["tenant_id"]),
            kind=str(row["kind"] or "embed"),
            idempotency_key=f"knowledge:{job_id}",
        )
        enqueued += 1
    return enqueued


def process_once(
    conn: sqlite3.Connection,
    *,
    runtime: JobRuntime | None = None,
    owner: str | None = None,
    max_jobs: int = 5,
    adopt: bool = True,
) -> dict[str, int]:
    """Adopt legacy queued rows and drain one batch through the runtime."""
    rt = runtime or register_builtin_handlers(JobRuntime(conn, owner=owner))
    adopted = adopt_legacy_jobs(rt) if adopt else 0
    stats = rt.run_pending(owner=owner, max_jobs=max_jobs)
    stats["adopted"] = adopted
    return stats


def run_jobs_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
    max_batches: int | None = None,
    owner: str | None = None,
) -> int:
    from polyopus.platform.db.migrator import connect

    batches = 0
    conn: sqlite3.Connection | None = None
    runtime: JobRuntime | None = None
    try:
        while not stop.is_set() and (
            max_batches is None or batches < max_batches
        ):
            try:
                if conn is None:
                    conn = connect(db_path_factory())
                    runtime = register_builtin_handlers(
                        JobRuntime(conn, owner=owner)
                    )
                assert runtime is not None
                stats = process_once(conn, runtime=runtime, owner=owner)
                if stats.get("processed", 0):
                    batches += 1
                    stop.wait(0)
                    continue
            except Exception as exc:  # noqa: BLE001 - loop must survive
                tlog.log(logger, 40, "jobs_loop_error", error=str(exc))
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                conn = None
                runtime = None
            stop.wait(poll_seconds)
    finally:
        if conn is not None:
            conn.close()
    return batches


def start_embedded(
    db_path_factory: Callable[[], Path], *, owner: str | None = None,
) -> threading.Event:
    stop = threading.Event()
    thread = threading.Thread(
        target=run_jobs_loop,
        args=(db_path_factory,),
        kwargs={"stop": stop, "owner": owner},
        name="jobs-worker",
        daemon=True,
    )
    thread.start()
    return stop


__all__ = [
    "adopt_legacy_jobs",
    "process_once",
    "register_builtin_handlers",
    "run_jobs_loop",
    "start_embedded",
]

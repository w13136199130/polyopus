"""Built-in job handlers and unified jobs worker loop (LV2-01).

Domain adapters live in ``workers`` (not ``platform``) so the platform layer
keeps its import boundary. Existing domain queue tables remain the API
compatibility source of truth; this module provides handlers that execute
those workloads through the unified runtime and adopts queued rows.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from polyopus.platform.errors import AppError
from polyopus.platform.jobs import JobContext, JobHandler, JobRuntime
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.jobs")

POLL_SECONDS = 0.5
CORE_QUEUES = (
    "data_jobs", "knowledge.embed", "report.extract", "tool.call",
    "storage.migrate", "migration.coordinator",
)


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
    """Thin worker adapter: the domain owns the single JobRuntime handler."""
    from polyopus.domains.knowledge import service as knowledge_service

    return knowledge_service.handle_embedding_job(ctx, payload)


def _storage_migrate_handler(
    ctx: JobContext, payload: dict[str, Any],
) -> dict[str, Any]:
    """Run a local<->S3 file migration with throttled progress snapshots."""
    from polyopus.config import load_settings
    from polyopus.domains.storage import migrate as storage_migrate

    settings = load_settings()
    tenant_id = str(payload.get("tenantId") or ctx.job.tenant_id or "default")
    direction = str(payload.get("direction") or "")
    raw_categories = payload.get("categories")
    categories = (
        tuple(str(item) for item in raw_categories)
        if isinstance(raw_categories, list) else None
    )
    chosen = storage_migrate.normalize_categories(categories)
    delete = bool(payload.get("delete"))
    dry_run = bool(payload.get("dryRun"))
    last_emit = 0.0
    last_progress: dict[str, Any] = {
        "category": chosen[0],
        "index": 0,
        "total": 0,
        "key": "",
        "action": "scan",
        "bytesDone": 0,
        "bytesTotal": 0,
        "percent": 0,
    }

    def on_progress(category: str, item: Any) -> None:
        nonlocal last_emit, last_progress
        if item.index == 1 or item.index % 25 == 0 or item.index == item.total:
            ctx.check_cancelled()
            ctx.heartbeat()
        now = time.monotonic()
        if (
            item.index == 1
            or item.index == item.total
            or now - last_emit >= 0.4
        ):
            pos = chosen.index(category) if category in chosen else 0
            denom = item.total if item.total > 0 else 1
            percent = round(
                (pos + min(item.index, item.total) / denom)
                * 100 / len(chosen),
                1,
            )
            last_progress = {
                "category": category,
                "index": item.index,
                "total": item.total,
                "key": item.key,
                "action": item.action,
                "bytesDone": item.bytes_done,
                "bytesTotal": item.bytes_total,
                "percent": percent,
            }
            ctx.update_result({
                "phase": "running",
                "progress": last_progress,
            })
            last_emit = now

    ctx.update_result({
        "phase": "running",
        "progress": last_progress,
    })
    result = storage_migrate.migrate_files(
        ctx.conn,
        tenant_id=tenant_id,
        settings=settings,
        direction=direction,
        categories=chosen,
        delete=delete,
        dry_run=dry_run,
        progress=on_progress,
    )
    summary = storage_migrate.result_view(result)
    if not summary["ok"]:
        ctx.update_result({
            "phase": "failed",
            "summary": summary,
            "progress": {**last_progress, "action": "failed"},
        })
        raise AppError(
            "STORAGE_IO_FAILED",
            details={"reason": "migration_failed_or_unverified"},
        )
    return {
        "phase": "done",
        "summary": summary,
        "progress": {
            **last_progress,
            "key": "",
            "action": "done",
            "percent": 100.0,
        },
    }


def _migration_coordinator_handler(
    ctx: JobContext, payload: dict[str, Any],
) -> dict[str, Any]:
    from polyopus.config import load_settings
    from polyopus.domains.storage import coordinator, rollback

    run_id = str(payload.get("runId") or payload.get("run_id") or "")
    if not run_id:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "payload.runId", "reason": "required"},
        )
    settings = load_settings()
    mode = str(payload.get("mode") or "")
    if not mode:
        row = ctx.conn.execute(
            "SELECT kind FROM migration_runs WHERE run_id = ?", (run_id,),
        ).fetchone()
        if row is not None and str(row["kind"]) == "pg_to_sqlite":
            mode = "rollback"
    ctx.update_result({
        "phase": "running", "runId": run_id, "mode": mode or "forward",
    })
    if mode == "rollback":
        result = rollback.run_rollback_migration(
            ctx.conn, run_id, settings, check_cancelled=ctx.check_cancelled,
        )
    else:
        result = coordinator.run_forward_migration(
            ctx.conn, run_id, settings, check_cancelled=ctx.check_cancelled,
        )
    ctx.update_result({
        "phase": "done", "runId": run_id, "status": result["status"],
        "mode": mode or "forward",
    })
    return {"runId": run_id, "status": result["status"]}


def _report_extract_handler(
    ctx: JobContext, payload: dict[str, Any],
) -> dict[str, Any]:
    from polyopus.domains.reports import service as report_service

    return report_service.run_extraction_job(ctx, payload)


def register_builtin_handlers(runtime: JobRuntime) -> JobRuntime:
    """Register migrated queues on a job runtime (no duplicate wrappers)."""
    from polyopus.workers import async_tools, loop_jobs

    async_tools.register_tool_handler(runtime)
    runtime.register(JobHandler(
        "data_jobs", _data_jobs_handler, max_attempts=1,
        lease_seconds=300, max_concurrency=2,
    ))
    runtime.register(JobHandler(
        "knowledge.embed", _knowledge_embed_handler, max_attempts=3,
        lease_seconds=180, backoff_base=0, backoff_max=0, max_concurrency=1,
    ))
    runtime.register(JobHandler(
        "report.extract", _report_extract_handler, max_attempts=1,
        lease_seconds=600, max_concurrency=2,
    ))
    runtime.register(JobHandler(
        "storage.migrate", _storage_migrate_handler, max_attempts=1,
        lease_seconds=300, max_concurrency=1,
    ))
    runtime.register(JobHandler(
        "migration.coordinator", _migration_coordinator_handler,
        max_attempts=1, lease_seconds=300, max_concurrency=1,
    ))
    loop_jobs.register_periodic_handlers(runtime)
    return runtime


def builtin_queue_names() -> tuple[str, ...]:
    from polyopus.workers import loop_jobs

    return (*CORE_QUEUES, *loop_jobs.registered_queues())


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
    queues: tuple[str, ...] | None = None,
) -> dict[str, int]:
    """Adopt legacy queued rows and drain one batch through the runtime."""
    rt = runtime or register_builtin_handlers(JobRuntime(conn, owner=owner))
    adopted = adopt_legacy_jobs(rt) if adopt else 0
    if queues is None:
        stats = rt.run_pending(owner=owner, max_jobs=max_jobs)
    else:
        stats = {
            "done": 0, "retried": 0, "dead": 0, "cancelled": 0,
            "lease_lost": 0, "processed": 0,
        }
        for queue in queues:
            remaining = max(1, int(max_jobs)) - int(stats["processed"])
            if remaining <= 0:
                break
            part = rt.run_pending(
                queue=queue, owner=owner, max_jobs=remaining,
            )
            for key in stats:
                stats[key] += int(part.get(key, 0))
    stats["adopted"] = adopted
    return stats


def run_jobs_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
    max_batches: int | None = None,
    owner: str | None = None,
    queues: tuple[str, ...] | None = None,
    on_tick: Callable[[sqlite3.Connection], None] | None = None,
) -> int:
    from polyopus.domains.storage import barrier as migration_barrier
    from polyopus.platform.db.connection import connect_runtime

    batches = 0
    conn: sqlite3.Connection | None = None
    runtime: JobRuntime | None = None
    try:
        while not stop.is_set() and (
            max_batches is None or batches < max_batches
        ):
            try:
                if conn is None:
                    conn = connect_runtime(db_path_factory())
                    runtime = register_builtin_handlers(
                        JobRuntime(conn, owner=owner)
                    )
                assert runtime is not None
                if migration_barrier.any_active_barrier(conn) is not None:
                    stop.wait(poll_seconds)
                    continue
                stats = process_once(
                    conn, runtime=runtime, owner=owner, queues=queues,
                )
                if on_tick is not None:
                    on_tick(conn)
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
    "CORE_QUEUES",
    "adopt_legacy_jobs",
    "builtin_queue_names",
    "process_once",
    "register_builtin_handlers",
    "run_jobs_loop",
    "start_embedded",
]

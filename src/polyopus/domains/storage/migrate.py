"""Category-aware local <-> S3 migration helpers for shared file storage."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from polyopus.config import Settings
from polyopus.domains.audit import service as audit
from polyopus.domains.storage import objects
from polyopus.domains.storage import service as storage_service
from polyopus.platform.errors import AppError
from polyopus.platform.jobs import Job, JobRuntime
from polyopus.platform.storage import LocalBlobStorage, S3BlobStorage
from polyopus.platform.storage_sync import (
    SyncProgress,
    SyncResult,
    VerifyResult,
    sync_files,
    verify_sync,
)

CATEGORIES = ("attachments", "exports", "plugins", "workspace")
QUEUE = "storage.migrate"
DIRECTIONS = ("local_to_s3", "s3_to_local")


def normalize_direction(direction: str) -> str:
    value = (direction or "").strip().replace("-", "_")
    if value not in DIRECTIONS:
        raise AppError("VALIDATION_FAILED", details={"field": "direction"})
    return value


def normalize_categories(categories: list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    chosen = tuple(categories or CATEGORIES)
    if not chosen:
        raise AppError("VALIDATION_FAILED", details={"field": "categories"})
    for category in chosen:
        if category not in CATEGORIES:
            raise AppError(
                "VALIDATION_FAILED", details={"field": "category"},
            )
    return tuple(dict.fromkeys(chosen))


def result_view(result: dict[str, Any]) -> dict[str, Any]:
    """JSON-friendly migration summary shared by CLI and job results."""
    categories: dict[str, Any] = {}
    for name, info in result["categories"].items():
        sync: SyncResult = info["sync"]
        verify: VerifyResult | None = info["verify"]
        categories[name] = {
            "target": info["target"],
            "copied": sync.copied,
            "skipped": sync.skipped,
            "deleted": sync.deleted,
            "failed": sync.failed,
            "bytesCopied": sync.bytes_copied,
            "tombstones": sync.tombstones,
            "verified": info["verified"],
            "sourceFiles": verify.source_files if verify is not None else None,
            "targetFiles": verify.target_files if verify is not None else None,
            "missing": list(verify.missing) if verify is not None else [],
            "extra": list(verify.extra) if verify is not None else [],
            "changed": list(verify.changed) if verify is not None else [],
        }
    return {
        "direction": result["direction"],
        "delete": result["delete"],
        "dryRun": result["dryRun"],
        "ok": result["ok"],
        "categories": categories,
    }


@dataclass
class CategoryMigration:
    category: str
    sync: SyncResult
    verify: VerifyResult


def _local_root(
    category: str, *, data_dir: Path, workspace_dir: Path,
) -> Path:
    if category == "attachments":
        return data_dir / "attachments"
    if category == "exports":
        return data_dir / "exports"
    if category == "plugins":
        return data_dir / "plugins"
    if category == "workspace":
        return workspace_dir
    raise AppError("VALIDATION_FAILED", details={"field": "category"})


def _s3_prefix(category: str, base_prefix: str) -> str:
    clean = base_prefix.strip("/")
    if category == "workspace":
        return clean
    return f"{clean}/{category}" if clean else category


def _cache_root(
    category: str, *,
    data_dir: Path,
    workspace_dir: Path,
    backend_id: str,
) -> Path:
    # Keep migration reads out of the live local roots: S3BlobStorage.get()
    # write-through-caches, and caching into the reverse-sync target would
    # silently populate it during manifest construction.
    del workspace_dir
    return data_dir / "storage-cache" / backend_id / category


def _s3_target(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    settings: Settings,
    category: str,
    client: Any | None = None,
) -> tuple[S3BlobStorage, dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM storage_backends WHERE tenant_id = ? AND is_default = 1",
        (tenant_id,),
    ).fetchone()
    if row is None or str(row["kind"]) != "s3":
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"reason": "default_not_s3", "tenantId": tenant_id},
        )
    if str(row["status"]) != "active":
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"reason": str(row["status"]), "tenantId": tenant_id},
        )
    config = storage_service.config_of(row)
    bucket = str(config.get("bucket") or "").strip()
    if not bucket:
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"reason": "bucket", "backendId": str(row["backend_id"])},
        )
    s3_client = client or objects.build_client(
        config,
        storage_service.secret_of(row, str(settings.secret_key)),
    )
    data_dir = Path(settings.data_dir).expanduser().resolve()
    workspace_dir = Path(settings.workspace_dir).expanduser().resolve()
    backend_id = str(row["backend_id"])
    return S3BlobStorage(
        client=s3_client,
        bucket=bucket,
        prefix=_s3_prefix(category, str(config.get("prefix") or "")),
        cache_root=_cache_root(
            category, data_dir=data_dir, workspace_dir=workspace_dir,
            backend_id=backend_id,
        ),
        backend_id=backend_id,
    ), {
        "backendId": backend_id,
        "bucket": bucket,
        "prefix": _s3_prefix(category, str(config.get("prefix") or "")),
    }


def migrate_files(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    settings: Settings,
    direction: str,
    categories: tuple[str, ...] | None = None,
    delete: bool = False,
    dry_run: bool = False,
    client: Any | None = None,
    progress: Callable[[str, SyncProgress], None] | None = None,
) -> dict[str, Any]:
    """Sync known file categories local->S3 or S3->local and verify each."""
    direction = normalize_direction(direction)
    chosen = normalize_categories(categories)
    data_dir = Path(settings.data_dir).expanduser().resolve()
    workspace_dir = Path(settings.workspace_dir).expanduser().resolve()
    out: dict[str, Any] = {
        "direction": direction,
        "delete": delete,
        "dryRun": dry_run,
        "ok": True,
        "categories": {},
    }
    for category in chosen:
        local = LocalBlobStorage(
            _local_root(category, data_dir=data_dir, workspace_dir=workspace_dir),
        )
        s3, target_info = _s3_target(
            conn, tenant_id=tenant_id, settings=settings,
            category=category, client=client,
        )
        source, target = (
            (local, s3) if direction == "local_to_s3" else (s3, local)
        )
        callback = (
            (lambda item, cat=category: progress(cat, item))
            if progress is not None else None
        )
        key_prefix = "tenants" if category == "workspace" else ""
        sync_result = sync_files(
            source, target, prefix=key_prefix, delete=delete, dry_run=dry_run,
            progress=callback,
        )
        verify_result = (
            verify_sync(source, target, prefix=key_prefix) if not dry_run else None
        )
        verified = True if dry_run else bool(verify_result and verify_result.ok)
        if not sync_result.ok or not verified:
            out["ok"] = False
        out["categories"][category] = {
            "target": target_info,
            "sync": sync_result,
            "verify": verify_result,
            "verified": verified,
        }
    return out


def _require_default_s3(
    conn: sqlite3.Connection, *, tenant_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM storage_backends WHERE tenant_id = ? AND is_default = 1",
        (tenant_id,),
    ).fetchone()
    if row is None or str(row["kind"]) != "s3":
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"reason": "default_not_s3", "tenantId": tenant_id},
        )
    if str(row["status"]) != "active":
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"reason": str(row["status"]), "tenantId": tenant_id},
        )
    return cast(sqlite3.Row, row)


def _job_view(job: Job) -> dict[str, Any]:
    payload = job.payload if isinstance(job.payload, dict) else {}
    raw = job.result if isinstance(job.result, dict) else {}
    progress = raw.get("progress")
    if not isinstance(progress, dict):
        progress = None
    summary = raw.get("summary")
    if not isinstance(summary, dict):
        summary = raw if "ok" in raw else None
    phase = str(raw.get("phase") or "")
    return {
        "jobId": job.job_id,
        "queue": job.queue,
        "status": job.status,
        "phase": phase,
        "direction": str(payload.get("direction") or ""),
        "categories": list(payload.get("categories") or CATEGORIES),
        "delete": bool(payload.get("delete")),
        "dryRun": bool(payload.get("dryRun")),
        "progress": progress,
        "summary": summary,
        "error": job.error_text or None,
        "errorCode": job.error_code or None,
        "attempts": job.attempts,
        "createdAt": job.created_at,
        "updatedAt": job.updated_at,
        "finishedAt": job.finished_at,
    }


def start_migration_job(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str | None,
    settings: Settings,
    direction: str,
    categories: list[str] | tuple[str, ...] | None = None,
    delete: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Queue a local<->S3 file migration through the durable job runtime."""
    del settings  # target paths are resolved by the worker from its settings
    clean_direction = normalize_direction(direction)
    chosen = normalize_categories(categories)
    _require_default_s3(conn, tenant_id=tenant_id)
    runtime = JobRuntime(conn)
    active = conn.execute(
        "SELECT job_id FROM jobs WHERE tenant_id = ? AND queue = ?"
        " AND status IN ('pending', 'running') ORDER BY id LIMIT 1",
        (tenant_id, QUEUE),
    ).fetchone()
    if active is not None:
        raise AppError(
            "CONFLICT",
            details={
                "reason": "migration_in_progress",
                "jobId": str(active["job_id"]),
            },
        )
    job = runtime.enqueue(
        QUEUE,
        {
            "tenantId": tenant_id,
            "userId": user_id or "",
            "direction": clean_direction,
            "categories": list(chosen),
            "delete": bool(delete),
            "dryRun": bool(dry_run),
        },
        tenant_id=tenant_id,
        kind="storage_migrate",
        max_attempts=1,
    )
    audit.record(
        conn,
        tenant_id=tenant_id,
        actor_id=user_id,
        action="storage.migrate.queued",
        result="ok",
        resource_type="storage_migration",
        resource_id=job.job_id,
        detail={
            "jobId": job.job_id,
            "direction": clean_direction,
            "categories": list(chosen),
            "delete": bool(delete),
            "dryRun": bool(dry_run),
        },
    )
    conn.commit()
    return _job_view(job)


def list_migration_jobs(
    conn: sqlite3.Connection, *, tenant_id: str, limit: int = 20,
) -> list[dict[str, Any]]:
    cap = max(1, min(int(limit), 100))
    runtime = JobRuntime(conn)
    jobs = runtime.list_jobs(queue=QUEUE, tenant_id=tenant_id, limit=200)
    jobs.sort(key=lambda job: job.id, reverse=True)
    return [_job_view(job) for job in jobs[:cap]]


def get_migration_job(
    conn: sqlite3.Connection, *, tenant_id: str, job_id: str,
) -> dict[str, Any]:
    job = JobRuntime(conn).get_job(job_id)
    if job is None or job.tenant_id != tenant_id or job.queue != QUEUE:
        raise AppError("NOT_FOUND", details={"jobId": job_id})
    return _job_view(job)


def cancel_migration_job(
    conn: sqlite3.Connection, *, tenant_id: str, job_id: str,
) -> dict[str, Any]:
    runtime = JobRuntime(conn)
    current = runtime.get_job(job_id)
    if current is None or current.tenant_id != tenant_id or current.queue != QUEUE:
        raise AppError("NOT_FOUND", details={"jobId": job_id})
    if current.status in ("pending", "running"):
        runtime.cancel(job_id, tenant_id=tenant_id, reason="cancelled by admin")
        updated = runtime.get_job(job_id)
        if updated is not None:
            current = updated
    return _job_view(current)


__all__ = [
    "CATEGORIES",
    "DIRECTIONS",
    "QUEUE",
    "CategoryMigration",
    "cancel_migration_job",
    "get_migration_job",
    "list_migration_jobs",
    "migrate_files",
    "normalize_categories",
    "normalize_direction",
    "result_view",
    "start_migration_job",
]

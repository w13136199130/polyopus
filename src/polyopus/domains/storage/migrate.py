"""Category-aware local <-> S3 migration helpers for shared file storage."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polyopus.config import Settings
from polyopus.domains.audit import service as audit
from polyopus.domains.storage import layout, objects, outbox
from polyopus.domains.storage import service as storage_service
from polyopus.domains.storage import trash as storage_trash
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

CATEGORIES = layout.CATEGORIES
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
            "trashIds": list(sync.trash_ids),
            "verified": info["verified"],
            "sourceFiles": verify.source_files if verify is not None else None,
            "targetFiles": verify.target_files if verify is not None else None,
            "missing": list(verify.missing) if verify is not None else [],
            "extra": list(verify.extra) if verify is not None else [],
            "changed": list(verify.changed) if verify is not None else [],
            "errors": [
                {"key": item.key, "error": item.error}
                for item in sync.items
                if item.error
            ][:10],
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
    return layout.local_root(
        category, data_dir=data_dir, workspace_dir=workspace_dir,
    )


def _s3_prefix(category: str, base_prefix: str) -> str:
    return layout.s3_prefix(category, base_prefix)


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
    return layout.cache_root(category, data_dir=data_dir, backend_id=backend_id)


def _active_s3_backend(
    conn: sqlite3.Connection, *, tenant_id: str,
) -> Any | None:
    """Prefer the default S3 backend, else the newest active S3 backend."""
    return conn.execute(
        "SELECT * FROM storage_backends WHERE tenant_id = ?"
        " AND kind = 's3' AND status = 'active'"
        " ORDER BY CASE WHEN is_default = 1 THEN 0 ELSE 1 END,"
        " updated_at DESC, id DESC LIMIT 1",
        (tenant_id,),
    ).fetchone()


def current_storage_kind(
    conn: sqlite3.Connection, *, tenant_id: str,
) -> str:
    row = conn.execute(
        "SELECT kind, status FROM storage_backends"
        " WHERE tenant_id = ? AND is_default = 1",
        (tenant_id,),
    ).fetchone()
    if (
        row is not None
        and str(row["kind"]) == "s3"
        and str(row["status"]) == "active"
    ):
        return "s3"
    return "local"


def validate_migration_direction(
    conn: sqlite3.Connection, *, tenant_id: str, direction: str,
) -> str:
    clean = normalize_direction(direction)
    current = current_storage_kind(conn, tenant_id=tenant_id)
    if current == "s3" and clean == "local_to_s3":
        raise AppError(
            "CONFLICT",
            message=(
                "当前默认存储已是对象存储，无法再次执行「本地 → 对象存储」；"
                "请使用「对象存储 → 本地」。"
            ),
            details={
                "reason": "direction_unavailable",
                "direction": clean,
                "currentStorage": current,
            },
        )
    if current == "local" and clean == "s3_to_local":
        raise AppError(
            "CONFLICT",
            message=(
                "当前默认存储为本地目录，无法执行「对象存储 → 本地」；"
                "请先配置并切换到对象存储，或使用「本地 → 对象存储」。"
            ),
            details={
                "reason": "direction_unavailable",
                "direction": clean,
                "currentStorage": current,
            },
        )
    if _active_s3_backend(conn, tenant_id=tenant_id) is None:
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"reason": "default_not_s3", "tenantId": tenant_id},
        )
    return clean


def _s3_target(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    settings: Settings,
    category: str,
    client: Any | None = None,
) -> tuple[S3BlobStorage, dict[str, Any]]:
    row = _active_s3_backend(conn, tenant_id=tenant_id)
    if row is None:
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"reason": "default_not_s3", "tenantId": tenant_id},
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


def category_stores(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    settings: Settings,
    category: str,
    client: Any | None = None,
) -> tuple[LocalBlobStorage, S3BlobStorage, dict[str, Any]]:
    """Return ``(local_store, s3_store, target_info)`` for one category."""
    data_dir = Path(settings.data_dir).expanduser().resolve()
    workspace_dir = Path(settings.workspace_dir).expanduser().resolve()
    local = LocalBlobStorage(
        layout.local_root(
            category, data_dir=data_dir, workspace_dir=workspace_dir,
        ),
    )
    s3, target_info = _s3_target(
        conn, tenant_id=tenant_id, settings=settings,
        category=category, client=client,
    )
    return local, s3, target_info


def target_store_for_direction(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    settings: Settings,
    category: str,
    direction: str | None,
    client: Any | None = None,
) -> Any:
    """Resolve the store that will be authoritative for a category."""
    local, s3, _ = category_stores(
        conn, tenant_id=tenant_id, settings=settings,
        category=category, client=client,
    )
    if direction == "local_to_s3":
        return s3
    if direction == "s3_to_local":
        return local
    row = conn.execute(
        "SELECT kind, status FROM storage_backends"
        " WHERE tenant_id = ? AND is_default = 1",
        (tenant_id,),
    ).fetchone()
    if (
        row is not None
        and str(row["kind"]) == "s3"
        and str(row["status"]) == "active"
    ):
        return s3
    return local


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
    out: dict[str, Any] = {
        "direction": direction,
        "delete": delete,
        "dryRun": dry_run,
        "ok": True,
        "categories": {},
    }
    for category in chosen:
        local, s3, target_info = category_stores(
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

        def on_delete(
            key: str, *, _target: Any = target, _category: str = category,
        ) -> str | None:
            moved = storage_trash.move_key_to_trash(
                conn,
                tenant_id=tenant_id,
                category=_category,
                key=key,
                target=_target,
                settings=settings,
                reason="migration_delete",
            )
            return str(moved["trashId"]) if moved is not None else None

        sync_result = sync_files(
            source, target, prefix=key_prefix, delete=delete, dry_run=dry_run,
            progress=callback, on_delete=on_delete if delete else None,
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


def drain_outbox(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    settings: Settings,
    direction: str,
    categories: tuple[str, ...] | list[str] | None = None,
    dry_run: bool = False,
    client: Any | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
    processed_by: str = "",
    limit: int = 1000,
) -> dict[str, Any]:
    """Apply pending file-outbox events to the target store.

    Runs while the final barrier is open. Successful events are marked
    processed; failures stay pending and make the result non-ok.
    """
    clean_direction = normalize_direction(direction)
    chosen = normalize_categories(categories)
    stores: dict[str, tuple[Any, Any]] = {}
    for category in chosen:
        local, s3, _info = category_stores(
            conn, tenant_id=tenant_id, settings=settings,
            category=category, client=client,
        )
        stores[category] = (
            (local, s3) if clean_direction == "local_to_s3" else (s3, local)
        )
    summary: dict[str, Any] = {
        "direction": clean_direction,
        "dryRun": dry_run,
        "ok": True,
        "total": 0,
        "applied": 0,
        "deleted": 0,
        "trashed": 0,
        "failed": 0,
        "bytes": 0,
        "errors": [],
        "trashIds": [],
        "remaining": 0,
    }
    after_id = 0
    while True:
        batch = outbox.list_pending(
            conn, tenant_id=tenant_id, categories=chosen,
            after_id=after_id, limit=max(1, int(limit)),
        )
        if not batch:
            break
        after_id = max(int(item["id"]) for item in batch)
        applied_ids: list[int] = []
        for event in batch:
            summary["total"] += 1
            category = str(event["category"])
            key = str(event["key"])
            action = str(event["action"])
            source, target = stores[category]
            try:
                if action == "upsert":
                    data = source.get(key)
                    if not dry_run:
                        target.put(key, data)
                    summary["applied"] += 1
                    summary["bytes"] += len(data)
                elif action == "delete":
                    if not dry_run and target.exists(key):
                        moved = storage_trash.move_key_to_trash(
                            conn,
                            tenant_id=tenant_id,
                            category=category,
                            key=key,
                            target=target,
                            settings=settings,
                            reason="outbox_delete",
                        )
                        if moved is not None:
                            summary["trashed"] += 1
                            summary["trashIds"].append(str(moved["trashId"]))
                    summary["deleted"] += 1
                    summary["applied"] += 1
                else:
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={"field": "action", "value": action},
                    )
                if not dry_run:
                    applied_ids.append(int(event["id"]))
                if progress is not None:
                    progress({
                        "id": event["id"],
                        "category": category,
                        "key": key,
                        "action": action,
                        "status": "applied",
                    })
            except Exception as exc:  # noqa: BLE001 - per-event failure
                summary["failed"] += 1
                if len(summary["errors"]) < 100:
                    summary["errors"].append({
                        "id": event["id"],
                        "category": category,
                        "key": key,
                        "action": action,
                        "error": str(exc)[:300],
                    })
                if progress is not None:
                    progress({
                        "id": event["id"],
                        "category": category,
                        "key": key,
                        "action": action,
                        "status": "failed",
                        "error": str(exc)[:200],
                    })
        if applied_ids and not dry_run:
            outbox.mark_processed(conn, applied_ids, by=processed_by)
        if len(batch) < max(1, int(limit)):
            break
    summary["ok"] = int(summary["failed"]) == 0
    summary["remaining"] = outbox.pending_count(
        conn, tenant_id=tenant_id, categories=chosen,
    )
    return summary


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
    clean_direction = validate_migration_direction(
        conn, tenant_id=tenant_id, direction=direction,
    )
    chosen = normalize_categories(categories)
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
    "category_stores",
    "drain_outbox",
    "get_migration_job",
    "list_migration_jobs",
    "migrate_files",
    "normalize_categories",
    "normalize_direction",
    "result_view",
    "start_migration_job",
    "target_store_for_direction",
]

"""Unified forward migration coordinator (SQLite+local files -> PG+S3).

Runs as a durable ``migration.coordinator`` job and persists a run plus ordered
steps in ``migration_runs`` / ``migration_steps`` so the admin UI can show one
progress timeline covering database sync, file initial sync, final barrier,
outbox catch-up, verification and atomic config cutover.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from polyopus.config import Settings, resolved_config_path
from polyopus.domains.audit import service as audit
from polyopus.domains.storage import barrier, migrate, references
from polyopus.platform.db import dual_run, migrator
from polyopus.platform.db.connection import open_connection
from polyopus.platform.db.dialect import (
    POSTGRESQL,
    dialect_of_connection,
    dialect_of_dsn,
)
from polyopus.platform.errors import AppError
from polyopus.platform.jobs import JobCancelled, JobRuntime, db_now
from polyopus.platform.security import secretbox
from polyopus.platform.storage_sync import verify_sync

QUEUE = "migration.coordinator"
MIGRATIONS_DIR = Path(__file__).resolve().parents[4] / "migrations"
STATUSES = ("queued", "running", "done", "failed", "cancelled")
STEP_DEFS: tuple[tuple[str, str], ...] = (
    ("preflight", "迁移前检查"),
    ("db_schema", "目标库结构"),
    ("db_initial_sync", "数据库初始同步"),
    ("file_initial_sync", "文件初始同步"),
    ("barrier_open", "开启最终写屏障"),
    ("db_final_sync", "数据库最终增量"),
    ("outbox_drain", "文件变更追平"),
    ("file_verify", "文件与引用校验"),
    ("cutover", "原子切换配置"),
    ("barrier_release", "解除写屏障"),
)
MAX_LIST_DETAIL = 50


def _now() -> int:
    return int(time.time())


def _error_message(exc: Exception) -> str:
    if isinstance(exc, AppError):
        if exc.message:
            return f"{exc.code}: {exc.message}"
        reason = exc.details.get("reason") if exc.details else None
        if reason:
            return f"{exc.code}: {reason}"
    return str(exc)


def _commit(conn: Any) -> None:
    try:
        conn.commit()
    except Exception:  # noqa: BLE001 - connection may be autocommit
        pass


def _mask_target(target: str) -> str:
    text = str(target or "")
    if "://" not in text:
        return text
    scheme, rest = text.split("://", 1)
    if "@" not in rest:
        return f"{scheme}://{rest}"
    credentials, host = rest.rsplit("@", 1)
    user = credentials.split(":", 1)[0]
    return f"{scheme}://{user}:***@{host}"


def _clean_tables(value: Any) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise AppError("VALIDATION_FAILED", details={"field": "tables"})
    cleaned = [item.strip() for item in value if item.strip()]
    return cleaned or None


def _view_step(row: Any) -> dict[str, Any]:
    try:
        detail = json.loads(str(row["detail_json"] or "{}"))
    except (TypeError, ValueError):
        detail = {}
    if not isinstance(detail, dict):
        detail = {}
    return {
        "stepKey": str(row["step_key"]),
        "seq": int(row["seq"]),
        "title": str(row["title"] or ""),
        "status": str(row["status"]),
        "progress": float(row["progress"] or 0.0),
        "message": str(row["message"] or ""),
        "detail": detail,
        "startedAt": row["started_at"],
        "finishedAt": row["finished_at"],
        "updatedAt": int(row["updated_at"]),
    }


def _public_options(row: Any) -> dict[str, Any]:
    try:
        raw = json.loads(str(row["options_json"] or "{}"))
    except (TypeError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    kind = str(raw.get("kind") or "sqlite_to_pg")
    if kind == "pg_to_sqlite":
        return {
            "kind": kind,
            "sourceSqlitePath": str(raw.get("targetSqlitePath") or ""),
            "targetSqlitePath": str(raw.get("targetSqlitePath") or ""),
            "sourceDatabaseUrlMasked": str(
                raw.get("sourceDatabaseUrlMasked") or "",
            ),
            "targetDatabaseUrlMasked": str(
                raw.get("targetSqlitePath") or "",
            ),
            "fileDirection": str(raw.get("fileDirection") or "s3_to_local"),
            "categories": list(raw.get("categories") or migrate.CATEGORIES),
            "delete": bool(raw.get("delete", True)),
            "applySwitch": bool(raw.get("applySwitch", True)),
            "configPath": str(raw.get("configPath") or ""),
            "tables": raw.get("tables"),
            "drainTimeoutSeconds": float(
                raw.get("drainTimeoutSeconds") or 15.0
            ),
        }
    return {
        "kind": kind,
        "sourceSqlitePath": str(raw.get("sourceSqlitePath") or ""),
        "targetDatabaseUrlMasked": str(
            raw.get("targetDatabaseUrlMasked") or "",
        ),
        "fileDirection": str(raw.get("fileDirection") or "local_to_s3"),
        "categories": list(raw.get("categories") or migrate.CATEGORIES),
        "delete": bool(raw.get("delete")),
        "applySwitch": bool(raw.get("applySwitch")),
        "configPath": str(raw.get("configPath") or ""),
        "tables": raw.get("tables"),
        "drainTimeoutSeconds": float(raw.get("drainTimeoutSeconds") or 15.0),
    }


def _options_for_run(row: Any, settings: Settings) -> dict[str, Any]:
    try:
        raw = json.loads(str(row["options_json"] or "{}"))
    except (TypeError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    kind = str(raw.get("kind") or "sqlite_to_pg")
    if kind == "pg_to_sqlite":
        source_pg = str(raw.get("sourceDatabaseUrl") or "")
        if not source_pg and raw.get("sourceDatabaseUrlEnc"):
            try:
                source_pg = secretbox.decrypt(
                    str(raw["sourceDatabaseUrlEnc"]),
                    settings.secret_key,
                    purpose="migration",
                )
            except Exception as exc:  # noqa: BLE001
                raise AppError(
                    "INTERNAL_ERROR",
                    details={"reason": "source_url_decrypt_failed"},
                ) from exc
        target_sqlite = str(
            raw.get("targetSqlitePath")
            or raw.get("sourceSqlitePath")
            or settings.resolved_db_path()
        )
        return {
            "kind": kind,
            "sourceDatabaseUrl": source_pg,
            "sourceDatabaseUrlMasked": str(
                raw.get("sourceDatabaseUrlMasked") or _mask_target(source_pg),
            ),
            "targetSqlitePath": target_sqlite,
            "sourceSqlitePath": target_sqlite,
            "targetDatabaseUrl": target_sqlite,
            "targetDatabaseUrlMasked": target_sqlite,
            "fileDirection": "s3_to_local",
            "categories": list(raw.get("categories") or migrate.CATEGORIES),
            "delete": bool(raw.get("delete", True)),
            "applySwitch": bool(raw.get("applySwitch", True)),
            "configPath": str(
                raw.get("configPath") or resolved_config_path(settings),
            ),
            "tables": raw.get("tables"),
            "drainTimeoutSeconds": float(
                raw.get("drainTimeoutSeconds") or 15.0
            ),
        }
    target = str(raw.get("targetDatabaseUrl") or "")
    if not target and raw.get("targetDatabaseUrlEnc"):
        try:
            target = secretbox.decrypt(
                str(raw["targetDatabaseUrlEnc"]),
                settings.secret_key,
                purpose="migration",
            )
        except Exception as exc:  # noqa: BLE001
            raise AppError(
                "INTERNAL_ERROR",
                details={"reason": "target_url_decrypt_failed"},
            ) from exc
    return {
        "kind": kind,
        "sourceSqlitePath": str(
            raw.get("sourceSqlitePath") or settings.resolved_db_path(),
        ),
        "targetDatabaseUrl": target,
        "targetDatabaseUrlMasked": str(
            raw.get("targetDatabaseUrlMasked") or _mask_target(target),
        ),
        "fileDirection": str(raw.get("fileDirection") or "local_to_s3"),
        "categories": list(raw.get("categories") or migrate.CATEGORIES),
        "delete": bool(raw.get("delete")),
        "applySwitch": bool(raw.get("applySwitch")),
        "configPath": str(
            raw.get("configPath") or resolved_config_path(settings),
        ),
        "tables": raw.get("tables"),
        "drainTimeoutSeconds": float(raw.get("drainTimeoutSeconds") or 15.0),
    }


def _run_view(conn: sqlite3.Connection, row: Any) -> dict[str, Any]:
    try:
        summary = json.loads(str(row["summary_json"] or "{}"))
    except (TypeError, ValueError):
        summary = {}
    if not isinstance(summary, dict):
        summary = {}
    steps = conn.execute(
        "SELECT * FROM migration_steps WHERE run_id = ? ORDER BY seq",
        (str(row["run_id"]),),
    ).fetchall()
    return {
        "runId": str(row["run_id"]),
        "jobId": str(row["job_id"] or ""),
        "tenantId": str(row["tenant_id"]),
        "kind": str(row["kind"] or "sqlite_to_pg"),
        "status": str(row["status"]),
        "currentStep": str(row["current_step"] or ""),
        "options": _public_options(row),
        "summary": summary,
        "error": str(row["error"] or "") or None,
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
        "startedAt": row["started_at"],
        "finishedAt": row["finished_at"],
        "steps": [_view_step(step) for step in steps],
    }


def _finalize_target_runtime_state(
    *,
    target_url: str,
    source_path: str | Path,
    run_id: str,
    job_id: str,
) -> None:
    """Mirror the final migration/barrier/job state into the target DB.

    The final delta runs while the barrier is open and the coordinator job is
    still active, so the target's copied runtime rows describe an in-flight
    migration. Close them out before a PostgreSQL-backed instance starts.
    """
    source = open_connection(source_path, readonly=True)
    target = open_connection(target_url)
    try:
        source.execute("BEGIN")
        dual_run.sync_to_target(
            source,
            target,
            tables=[
                "migration_runs",
                "migration_steps",
                "migration_barriers",
                "migration_commit_markers",
            ],
        )
        target.execute("DELETE FROM worker_leases")
        if job_id:
            now = _now()
            target.execute(
                "UPDATE jobs SET status = 'done', lease_owner = NULL,"
                " lease_until = NULL, error_code = '', error_text = '',"
                " finished_at = COALESCE(finished_at, ?), updated_at = ?"
                " WHERE job_id = ?",
                (now, now, job_id),
            )
    finally:
        source.close()
        target.close()


def _run_row(
    conn: sqlite3.Connection, *, tenant_id: str, run_id: str,
) -> Any:
    row = conn.execute(
        "SELECT * FROM migration_runs WHERE tenant_id = ? AND run_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    return row


def _write_commit_marker(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    tenant_id: str,
    switch_id: str,
    epoch: int,
    schema_version: int,
    source_snapshot: str,
    target_masked: str,
    state: str = "committed",
) -> dict[str, Any]:
    now = _now()
    conn.execute(
        "INSERT INTO migration_commit_markers"
        " (run_id, tenant_id, switch_id, epoch, schema_version,"
        "  source_snapshot, target, state, committed_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(run_id) DO UPDATE SET"
        " tenant_id = excluded.tenant_id, switch_id = excluded.switch_id,"
        " epoch = excluded.epoch, schema_version = excluded.schema_version,"
        " source_snapshot = excluded.source_snapshot,"
        " target = excluded.target, state = excluded.state,"
        " committed_at = excluded.committed_at",
        (
            run_id, tenant_id, switch_id, int(epoch), int(schema_version),
            source_snapshot[:300], str(target_masked or "")[:300],
            str(state or "committed")[:40], now,
        ),
    )
    _commit(conn)
    return {
        "runId": run_id,
        "tenantId": tenant_id,
        "switchId": switch_id,
        "epoch": int(epoch),
        "schemaVersion": int(schema_version),
        "sourceSnapshot": source_snapshot,
        "target": target_masked,
        "state": str(state or "committed"),
        "committedAt": now,
    }


def _delete_commit_marker(conn: sqlite3.Connection, *, run_id: str) -> None:
    try:
        conn.execute(
            "DELETE FROM migration_commit_markers WHERE run_id = ?", (run_id,),
        )
        _commit(conn)
    except Exception:  # noqa: BLE001 - cleanup is best effort
        pass


def _commit_marker(
    conn: sqlite3.Connection, *, run_id: str,
) -> dict[str, Any] | None:
    try:
        row = conn.execute(
            "SELECT * FROM migration_commit_markers WHERE run_id = ?",
            (run_id,),
        ).fetchone()
    except Exception:  # noqa: BLE001 - old schema
        return None
    if row is None:
        return None
    return {
        "runId": str(row["run_id"]),
        "tenantId": str(row["tenant_id"]),
        "switchId": str(row["switch_id"]),
        "epoch": int(row["epoch"] or 1),
        "schemaVersion": int(row["schema_version"] or 0),
        "sourceSnapshot": str(row["source_snapshot"] or ""),
        "target": str(row["target"] or ""),
        "state": str(row["state"] or "committed"),
        "committedAt": int(row["committed_at"]),
    }


def create_forward_run(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str | None,
    settings: Settings,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate options, persist a queued run + steps, and enqueue the job."""
    runtime_target = settings.resolved_database_target()
    if str(getattr(runtime_target, "dialect", "sqlite")) == "postgresql":
        raise AppError(
            "CONFLICT",
            message=(
                "当前已运行 PostgreSQL，无法再次从 SQLite 执行完整热迁移；"
                "如需重新迁移，请先回滚到 SQLite。"
            ),
            details={"reason": "already_postgresql"},
        )
    raw = dict(options or {})
    target = str(
        raw.get("targetDatabaseUrl") or raw.get("databaseUrl") or "",
    ).strip()
    if not target:
        candidate = str(settings.database_url or "").strip()
        if not candidate:
            try:
                from polyopus.config import current_app_config

                config = current_app_config(settings)
                database = (
                    config.get("database") if isinstance(config, dict) else {}
                )
                candidate = str(
                    (database or {}).get("url") or ""
                ).strip() if isinstance(database, dict) else ""
            except Exception:  # noqa: BLE001
                candidate = ""
        if candidate and dialect_of_dsn(candidate) == POSTGRESQL:
            target = candidate
    if not target:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "targetDatabaseUrl", "reason": "required"},
        )
    file_direction = migrate.normalize_direction(
        str(raw.get("fileDirection") or "local_to_s3"),
    )
    categories = list(migrate.normalize_categories(raw.get("categories")))
    tables = _clean_tables(raw.get("tables"))
    source_path = str(
        raw.get("sourceSqlitePath") or settings.resolved_db_path(),
    )
    config_path = str(
        raw.get("configPath") or resolved_config_path(settings),
    )
    try:
        drain_timeout = max(
            0.1, float(raw.get("drainTimeoutSeconds") or 15.0),
        )
    except (TypeError, ValueError) as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "drainTimeoutSeconds"},
        ) from exc
    normalized = {
        "sourceSqlitePath": source_path,
        "targetDatabaseUrlEnc": secretbox.encrypt(
            target, settings.secret_key, purpose="migration",
        ),
        "targetDatabaseUrlMasked": _mask_target(target),
        "fileDirection": file_direction,
        "categories": categories,
        "delete": bool(raw.get("delete", False)),
        "applySwitch": bool(raw.get("applySwitch", False)),
        "configPath": config_path,
        "tables": tables,
        "drainTimeoutSeconds": drain_timeout,
    }
    active = conn.execute(
        "SELECT run_id FROM migration_runs WHERE tenant_id = ?"
        " AND status IN ('queued', 'running') ORDER BY id DESC LIMIT 1",
        (tenant_id,),
    ).fetchone()
    if active is not None:
        raise AppError(
            "CONFLICT",
            details={
                "reason": "migration_in_progress",
                "runId": str(active["run_id"]),
            },
        )
    run_id = "mr_" + secrets.token_hex(8)
    now = _now()
    conn.execute(
        "INSERT INTO migration_runs"
        " (run_id, tenant_id, job_id, kind, status, current_step,"
        "  options_json, summary_json, created_at, updated_at)"
        " VALUES (?, ?, '', 'sqlite_to_pg', 'queued', '', ?, '{}', ?, ?)",
        (
            run_id, tenant_id,
            json.dumps(normalized, ensure_ascii=False, separators=(",", ":")),
            now, now,
        ),
    )
    for seq, (step_key, title) in enumerate(STEP_DEFS, start=1):
        conn.execute(
            "INSERT INTO migration_steps"
            " (run_id, step_key, seq, title, status, progress, message,"
            "  detail_json, updated_at)"
            " VALUES (?, ?, ?, ?, 'pending', 0, '', '{}', ?)",
            (run_id, step_key, seq, title, now),
        )
    job = JobRuntime(conn).enqueue(
        QUEUE,
        {"runId": run_id, "tenantId": tenant_id},
        tenant_id=tenant_id,
        kind="forward_migration",
        max_attempts=1,
    )
    conn.execute(
        "UPDATE migration_runs SET job_id = ?, updated_at = ? WHERE run_id = ?",
        (job.job_id, now, run_id),
    )
    audit.record(
        conn,
        tenant_id=tenant_id,
        actor_id=user_id,
        action="migration.run.queued",
        result="ok",
        resource_type="migration_run",
        resource_id=run_id,
        detail={
            "runId": run_id,
            "jobId": job.job_id,
            "target": normalized["targetDatabaseUrlMasked"],
            "fileDirection": file_direction,
            "categories": categories,
            "applySwitch": normalized["applySwitch"],
        },
    )
    _commit(conn)
    row = _run_row(conn, tenant_id=tenant_id, run_id=run_id)
    return _run_view(conn, row)


def get_forward_run(
    conn: sqlite3.Connection, *, tenant_id: str, run_id: str,
) -> dict[str, Any]:
    row = _run_row(conn, tenant_id=tenant_id, run_id=run_id)
    return _run_view(conn, row)


def list_forward_runs(
    conn: sqlite3.Connection, *, tenant_id: str, limit: int = 20,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM migration_runs WHERE tenant_id = ?"
        " ORDER BY id DESC LIMIT ?",
        (tenant_id, max(1, min(int(limit), 100))),
    ).fetchall()
    return [_run_view(conn, row) for row in rows]


def cancel_forward_run(
    conn: sqlite3.Connection, *, tenant_id: str, run_id: str,
) -> dict[str, Any]:
    row = _run_row(conn, tenant_id=tenant_id, run_id=run_id)
    if str(row["status"]) in ("done", "failed", "cancelled"):
        return _run_view(conn, row)
    job_id = str(row["job_id"] or "")
    if job_id:
        JobRuntime(conn).cancel(
            job_id, tenant_id=tenant_id, reason="cancelled by admin",
        )
    barrier.release_barrier(conn, run_id=run_id)
    now = _now()
    conn.execute(
        "UPDATE migration_runs SET status = 'cancelled', error = ?,"
        " finished_at = ?, updated_at = ? WHERE run_id = ?"
        " AND status IN ('queued', 'running')",
        ("cancelled by admin", now, now, run_id),
    )
    conn.execute(
        "UPDATE migration_steps SET status = 'cancelled',"
        " finished_at = COALESCE(finished_at, ?), updated_at = ?"
        " WHERE run_id = ? AND status IN ('pending', 'running')",
        (now, now, run_id),
    )
    _commit(conn)
    updated = _run_row(conn, tenant_id=tenant_id, run_id=run_id)
    return _run_view(conn, updated)


def recover_migration_state(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    config_path: Path | str | None = None,
) -> dict[str, Any]:
    """Startup recovery for interrupted runs, stale barriers and commit markers.

    Must run before workers start claiming new work. A barrier whose worker
    lease is still live (for example another healthy instance owns the run) is
    left untouched. A stale barrier with a commit marker repairs config.json to
    the committed target; one without a marker fails the run and releases the
    barrier so the source database remains authoritative.
    """
    report: dict[str, Any] = {
        "released": [],
        "failedRuns": [],
        "recoveredRuns": [],
        "repairedConfigs": [],
        "skipped": [],
        "errors": [],
    }
    try:
        barriers = conn.execute(
            "SELECT * FROM migration_barriers"
            " WHERE status IN ('pausing', 'open') ORDER BY id"
        ).fetchall()
    except Exception:  # noqa: BLE001 - old schema
        return report
    if not barriers:
        return report
    try:
        now = db_now(conn)
    except Exception:  # noqa: BLE001
        now = _now()
    for barrier_row in barriers:
        run_id = str(barrier_row["run_id"])
        tenant_id = str(barrier_row["tenant_id"])
        run_row = conn.execute(
            "SELECT * FROM migration_runs WHERE run_id = ?", (run_id,),
        ).fetchone()
        active = False
        job_id = str(run_row["job_id"] or "") if run_row is not None else ""
        if job_id:
            job_row = conn.execute(
                "SELECT status, lease_until FROM jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if (
                job_row is not None
                and str(job_row["status"]) == "running"
                and (
                    job_row["lease_until"] is None
                    or int(job_row["lease_until"]) >= now
                )
            ):
                active = True
        if active:
            report["skipped"].append(run_id)
            continue
        marker = _commit_marker(conn, run_id=run_id)
        if marker is not None and run_row is not None:
            try:
                options = _options_for_run(run_row, settings)
                path = Path(
                    config_path
                    or options.get("configPath")
                    or resolved_config_path(settings)
                )
                dual_run.switch_config_to_target(
                    path,
                    target=options["targetDatabaseUrl"],
                    source_sqlite_path=options["sourceSqlitePath"],
                    secret_key=str(settings.secret_key),
                )
                report["repairedConfigs"].append({
                    "runId": run_id,
                    "configPath": str(path),
                    "switchId": marker["switchId"],
                })
                _update_run(
                    conn, run_id, status="done", current_step="",
                    error="", finished=True,
                )
                report["recoveredRuns"].append(run_id)
            except Exception as exc:  # noqa: BLE001 - report and release barrier
                report["errors"].append({
                    "runId": run_id, "error": str(exc)[:300],
                })
        else:
            if run_row is not None:
                _update_run(
                    conn, run_id, status="failed", current_step="",
                    error="interrupted before commit; released barrier on startup",
                    finished=True,
                )
                conn.execute(
                    "UPDATE migration_steps SET status = 'failed',"
                    " message = 'interrupted by restart',"
                    " finished_at = COALESCE(finished_at, ?), updated_at = ?"
                    " WHERE run_id = ? AND status = 'running'",
                    (now, now, run_id),
                )
                conn.execute(
                    "UPDATE migration_steps SET status = 'cancelled',"
                    " message = 'interrupted by restart',"
                    " finished_at = COALESCE(finished_at, ?), updated_at = ?"
                    " WHERE run_id = ? AND status = 'pending'",
                    (now, now, run_id),
                )
                _commit(conn)
                report["failedRuns"].append(run_id)
        barrier.release_barrier(conn, run_id=run_id)
        report["released"].append(run_id)
        if job_id:
            conn.execute(
                "UPDATE jobs SET status = 'dead', lease_owner = NULL,"
                " lease_until = NULL, error_code = 'interrupted',"
                " error_text = 'migration interrupted by restart',"
                " finished_at = ?, updated_at = ?"
                " WHERE job_id = ? AND status = 'running'",
                (now, now, job_id),
            )
            _commit(conn)
        if tenant_id:
            audit.record(
                conn,
                tenant_id=tenant_id,
                actor_id="system",
                action="migration.recovered",
                result="ok" if marker is not None else "error",
                resource_type="migration_run",
                resource_id=run_id,
                detail=dict(report),
            )
            _commit(conn)
    return report


def _update_step(
    conn: sqlite3.Connection,
    run_id: str,
    step_key: str,
    *,
    status: str | None = None,
    progress: float | None = None,
    message: str | None = None,
    detail: dict[str, Any] | None = None,
    started: bool = False,
    finished: bool = False,
) -> None:
    now = _now()
    fields: list[str] = ["updated_at = ?"]
    params: list[Any] = [now]
    if status is not None:
        fields.append("status = ?")
        params.append(status)
    if progress is not None:
        fields.append("progress = ?")
        params.append(max(0.0, min(1.0, float(progress))))
    if message is not None:
        fields.append("message = ?")
        params.append(str(message)[:500])
    if detail is not None:
        fields.append("detail_json = ?")
        params.append(json.dumps(detail, ensure_ascii=False, default=str))
    if started:
        fields.append("started_at = COALESCE(started_at, ?)")
        params.append(now)
    if finished:
        fields.append("finished_at = ?")
        params.append(now)
    params.extend([run_id, step_key])
    conn.execute(
        "UPDATE migration_steps SET " + ", ".join(fields)
        + " WHERE run_id = ? AND step_key = ?",
        tuple(params),
    )
    _commit(conn)


def _update_run(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    status: str | None = None,
    current_step: str | None = None,
    summary: dict[str, Any] | None = None,
    error: str | None = None,
    started: bool = False,
    finished: bool = False,
) -> None:
    now = _now()
    fields: list[str] = ["updated_at = ?"]
    params: list[Any] = [now]
    if status is not None:
        fields.append("status = ?")
        params.append(status)
    if current_step is not None:
        fields.append("current_step = ?")
        params.append(current_step)
    if summary is not None:
        fields.append("summary_json = ?")
        params.append(json.dumps(summary, ensure_ascii=False, default=str))
    if error is not None:
        fields.append("error = ?")
        params.append(error[:2000])
    if started:
        fields.append("started_at = COALESCE(started_at, ?)")
        params.append(now)
    if finished:
        fields.append("finished_at = ?")
        params.append(now)
    params.append(run_id)
    conn.execute(
        "UPDATE migration_runs SET " + ", ".join(fields)
        + " WHERE run_id = ?",
        tuple(params),
    )
    _commit(conn)


def _compact_verify(verify: Any) -> dict[str, Any]:
    return {
        "ok": bool(verify.ok),
        "sourceFiles": int(verify.source_files),
        "targetFiles": int(verify.target_files),
        "missing": list(verify.missing[:MAX_LIST_DETAIL]),
        "extra": list(verify.extra[:MAX_LIST_DETAIL]),
        "changed": list(verify.changed[:MAX_LIST_DETAIL]),
        "missingCount": len(verify.missing),
        "extraCount": len(verify.extra),
        "changedCount": len(verify.changed),
    }


def run_forward_migration(
    conn: sqlite3.Connection,
    run_id: str,
    settings: Settings,
    *,
    check_cancelled: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Execute one queued/running forward migration run to completion."""
    row = conn.execute(
        "SELECT * FROM migration_runs WHERE run_id = ?", (run_id,),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    tenant_id = str(row["tenant_id"])
    if str(row["status"]) in ("done", "cancelled"):
        return _run_view(conn, row)
    options = _options_for_run(row, settings)
    target_url = options["targetDatabaseUrl"]
    source_path = Path(options["sourceSqlitePath"]).expanduser().resolve()
    file_direction = migrate.normalize_direction(options["fileDirection"])
    categories = migrate.normalize_categories(options["categories"])
    tables = _clean_tables(options.get("tables"))
    delete = bool(options["delete"])
    apply_switch = bool(options["applySwitch"])
    config_path = Path(options["configPath"])
    drain_timeout = float(options.get("drainTimeoutSeconds") or 15.0)
    summary: dict[str, Any] = {}
    barrier_opened = False
    commit_marker_written = False

    def cancelled() -> None:
        if check_cancelled is not None:
            check_cancelled()

    def step_start(key: str, message: str = "") -> None:
        cancelled()
        _update_run(conn, run_id, current_step=key)
        _update_step(
            conn, run_id, key, status="running", progress=0.02,
            message=message, started=True,
        )

    def step_done(
        key: str, *, progress: float = 1.0, message: str = "",
        detail: dict[str, Any] | None = None, status: str = "done",
    ) -> None:
        _update_step(
            conn, run_id, key, status=status, progress=progress,
            message=message, detail=detail if detail is not None else {},
            finished=True,
        )

    def run_step(
        key: str, fn: Callable[[], dict[str, Any]], message: str = "",
    ) -> dict[str, Any]:
        step_start(key, message)
        try:
            detail = fn()
        except JobCancelled:
            step_done(key, status="cancelled", message="cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - persist failure step
            error_detail: dict[str, Any] = {"error": str(exc)[:500]}
            if isinstance(exc, AppError) and exc.details:
                error_detail["errorDetails"] = dict(exc.details)
            step_done(
                key, progress=0.0, status="failed",
                message=str(exc)[:500],
                detail=error_detail,
            )
            raise
        step_done(key, detail=detail)
        return detail

    _update_run(conn, run_id, status="running", started=True, error="", current_step="preflight")
    try:
        # 1. preflight
        def do_preflight() -> dict[str, Any]:
            runtime_target = settings.resolved_database_target()
            if str(getattr(runtime_target, "dialect", "sqlite")) == "postgresql":
                raise AppError(
                    "CONFLICT",
                    message=(
                        "当前已运行 PostgreSQL，无法再次从 SQLite 执行完整热迁移；"
                        "如需重新迁移，请先回滚到 SQLite。"
                    ),
                    details={"reason": "already_postgresql"},
                )
            if not source_path.is_file():
                raise AppError(
                    "NOT_FOUND", details={"reason": "source_db_missing"},
                )
            verify = dual_run.verify_sqlite_rollback(
                source_path, migrations_dir=MIGRATIONS_DIR,
            )
            if not verify["ready"]:
                raise AppError(
                    "CONFLICT",
                    details={"reason": "source_not_ready", "verify": verify},
                )
            if "://" not in target_url:
                if Path(target_url).expanduser().resolve() == source_path:
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={
                            "field": "targetDatabaseUrl",
                            "reason": "same_database",
                        },
                    )
            target_conn = open_connection(target_url)
            try:
                target_conn.execute("SELECT 1").fetchone()
            finally:
                target_conn.close()
            # Default S3 storage must exist/resolve for the file categories.
            migrate.category_stores(
                conn, tenant_id=tenant_id, settings=settings,
                category=categories[0],
            )
            return {
                "sourceSqlitePath": str(source_path),
                "sourceVersion": verify["appliedVersion"],
                "target": options["targetDatabaseUrlMasked"],
                "fileDirection": file_direction,
                "categories": list(categories),
                "applySwitch": apply_switch,
            }

        preflight = run_step("preflight", do_preflight, "检查源库与目标库")
        summary["preflight"] = preflight

        # 2. target schema
        def do_db_schema() -> dict[str, Any]:
            target_conn = open_connection(target_url)
            try:
                dialect = dialect_of_connection(target_conn)
                migrations = migrator.discover(
                    MIGRATIONS_DIR, dialect=dialect,
                )
                applied = migrator.apply(target_conn, migrations)
                return {
                    "dialect": dialect,
                    "applied": [item.path.name for item in applied],
                    "total": len(migrations),
                }
            finally:
                target_conn.close()

        schema_detail = run_step("db_schema", do_db_schema, "对齐目标库结构")
        summary["dbSchema"] = {
            "dialect": schema_detail["dialect"],
            "applied": len(schema_detail["applied"]),
            "total": schema_detail["total"],
        }

        # 3. initial DB sync
        def do_db_initial() -> dict[str, Any]:
            source = open_connection(source_path, readonly=True)
            target = open_connection(target_url)
            try:
                # Hold one SQLite read snapshot across sync + verification so
                # background worker heartbeats cannot split the baseline.
                source.execute("BEGIN")
                selected = tables or dual_run.list_tables(source)
                total_tables = max(1, len(selected))
                processed = 0
                last_emit = 0.0

                def on_table(table: str, stats: dict[str, Any]) -> None:
                    nonlocal processed, last_emit
                    processed += 1
                    cancelled()
                    now = time.monotonic()
                    if now - last_emit >= 0.3 or processed == total_tables:
                        last_emit = now
                        _update_step(
                            conn, run_id, "db_initial_sync",
                            status="running",
                            progress=min(
                                0.99, processed / total_tables,
                            ),
                            message=f"{table} (+{stats.get('inserted', 0)}"
                                    f" ~{stats.get('updated', 0)})",
                        )
                        cancelled()
                report = dual_run.sync_to_target(
                    source, target, tables=tables,
                    replace=True, progress=on_table,
                )
                return {
                    "totalRows": report["totalRows"],
                    "tableCount": len(report["tables"]),
                    "tables": report["tables"],
                }
            finally:
                source.close()
                target.close()

        initial = run_step(
            "db_initial_sync", do_db_initial, "复制数据库基线数据",
        )
        summary["dbInitialRows"] = initial["totalRows"]

        # 4. initial file sync
        def do_file_initial() -> dict[str, Any]:
            chosen = list(categories)
            total = max(1, len(chosen))
            last_emit = 0.0

            def on_file(category: str, item: Any) -> None:
                nonlocal last_emit
                cancelled()
                now = time.monotonic()
                if (
                    item.index == 1 or item.index == item.total
                    or now - last_emit >= 0.4
                ):
                    last_emit = now
                    pos = chosen.index(category) if category in chosen else 0
                    denom = item.total if item.total else 1
                    _update_step(
                        conn, run_id, "file_initial_sync",
                        status="running",
                        progress=min(
                            0.99,
                            (pos + min(item.index, item.total) / denom) / total,
                        ),
                        message=f"{category} {item.index}/{item.total}",
                    )
                    cancelled()

            result = migrate.migrate_files(
                conn,
                tenant_id=tenant_id,
                settings=settings,
                direction=file_direction,
                categories=categories,
                delete=delete,
                dry_run=False,
                progress=on_file,
            )
            view = migrate.result_view(result)
            if not view["ok"]:
                raise AppError(
                    "STORAGE_IO_FAILED",
                    details={"reason": "file_initial_sync_failed"},
                )
            return view

        file_initial = run_step(
            "file_initial_sync", do_file_initial, "复制文件基线数据",
        )
        summary["fileInitial"] = {
            name: {
                "copied": info["copied"],
                "skipped": info["skipped"],
                "verified": info["verified"],
            }
            for name, info in file_initial["categories"].items()
        }

        # 5. pause new work, drain active workers, then fully open the barrier
        def do_barrier_open() -> dict[str, Any]:
            nonlocal barrier_opened
            barrier.start_barrier(
                conn, run_id=run_id, tenant_id=tenant_id,
                reason="final migration catch-up",
            )
            barrier_opened = True
            _update_step(
                conn, run_id, "barrier_open", status="running",
                progress=0.2, message="draining active workers",
            )
            drain = barrier.wait_for_drain(
                conn,
                timeout_seconds=drain_timeout,
                check_cancelled=cancelled,
            )
            if not drain["drained"]:
                raise AppError(
                    "CONFLICT",
                    details={
                        "reason": "workers_not_drained",
                        "active": drain["active"],
                        "timeoutSeconds": drain["timeoutSeconds"],
                    },
                )
            opened = barrier.activate_barrier(conn, run_id=run_id)
            return {"barrier": opened, "drain": drain}

        barrier_detail = run_step(
            "barrier_open", do_barrier_open, "暂停写入并等待 worker 排空",
        )
        summary["barrier"] = barrier_detail.get("drain")

        # 6. final DB delta while barrier is open
        def do_db_final() -> dict[str, Any]:
            source = open_connection(source_path, readonly=True)
            target = open_connection(target_url)
            try:
                # Freeze one read snapshot for both the final delta and the
                # drift comparison; coordinator step updates change the live
                # SQLite rows while this step is running.
                source.execute("BEGIN")
                selected = tables or dual_run.list_tables(source)
                total_tables = max(1, len(selected))
                processed = 0
                last_emit = 0.0

                def on_table(table: str, stats: dict[str, Any]) -> None:
                    nonlocal processed, last_emit
                    processed += 1
                    cancelled()
                    now = time.monotonic()
                    if now - last_emit >= 0.3 or processed == total_tables:
                        last_emit = now
                        _update_step(
                            conn, run_id, "db_final_sync", status="running",
                            progress=min(0.8, 0.8 * processed / total_tables),
                            message=f"{table} (+{stats.get('inserted', 0)}"
                                    f" ~{stats.get('updated', 0)})",
                        )
                report = dual_run.sync_to_target(
                    source, target, tables=tables, progress=on_table,
                )
                _update_step(
                    conn, run_id, "db_final_sync", status="running",
                    progress=0.85, message="compare",
                )
                compare = dual_run.compare_databases(
                    source, target, tables=tables,
                )
            finally:
                source.close()
                target.close()
            if not compare["ok"]:
                drift = [
                    table for table in compare["tables"] if not table["ok"]
                ]
                raise AppError(
                    "CONFLICT",
                    details={
                        "reason": "db_drift",
                        "tables": drift[:MAX_LIST_DETAIL],
                    },
                )
            return {
                "totalRows": report["totalRows"],
                "tablesCompared": len(compare["tables"]),
                "ok": True,
            }

        db_final = run_step("db_final_sync", do_db_final, "追平数据库尾差")
        summary["dbFinalRows"] = db_final["totalRows"]

        # 7. drain file outbox
        def do_outbox_drain() -> dict[str, Any]:
            last_emit = 0.0

            def on_event(event: dict[str, Any]) -> None:
                nonlocal last_emit
                cancelled()
                now = time.monotonic()
                if now - last_emit >= 0.4 or event.get("status") == "failed":
                    last_emit = now
                    _update_step(
                        conn, run_id, "outbox_drain", status="running",
                        progress=0.5,
                        message=f"{event.get('category')}:{event.get('key')}",
                    )
            drained = migrate.drain_outbox(
                conn,
                tenant_id=tenant_id,
                settings=settings,
                direction=file_direction,
                categories=categories,
                dry_run=False,
                progress=on_event,
                processed_by=run_id,
            )
            if not drained["ok"]:
                raise AppError(
                    "STORAGE_IO_FAILED",
                    details={
                        "reason": "outbox_drain_failed",
                        "failed": drained["failed"],
                        "errors": drained["errors"][:10],
                    },
                )
            return drained

        outbox_result = run_step(
            "outbox_drain", do_outbox_drain, "追平迁移期间文件变更",
        )
        summary["outbox"] = {
            "total": outbox_result["total"],
            "applied": outbox_result["applied"],
            "deleted": outbox_result["deleted"],
            "trashed": outbox_result["trashed"],
        }

        # 8. final file + DB reference verification
        def do_file_verify() -> dict[str, Any]:
            file_results: dict[str, Any] = {}
            total = max(1, len(categories))
            for index, category in enumerate(categories):
                cancelled()
                local, s3, _info = migrate.category_stores(
                    conn, tenant_id=tenant_id, settings=settings,
                    category=category,
                )
                source_store, target_store = (
                    (local, s3) if file_direction == "local_to_s3"
                    else (s3, local)
                )
                prefix = "tenants" if category == "workspace" else ""
                report = _compact_verify(
                    verify_sync(source_store, target_store, prefix=prefix),
                )
                file_results[category] = report
                _update_step(
                    conn, run_id, "file_verify", status="running",
                    progress=min(0.5, 0.5 * (index + 1) / total),
                    message=f"verify {category}",
                )
                cancelled()
            refs = references.validate_file_references(
                conn, tenant_id=tenant_id, settings=settings,
                direction=file_direction,
            )
            detail = {"files": file_results, "references": refs}
            failed_files = [
                {
                    "category": category,
                    "missing": item["missingCount"],
                    "extra": item["extraCount"],
                    "changed": item["changedCount"],
                }
                for category, item in file_results.items()
                if not item["ok"]
            ]
            if failed_files or not refs["ok"]:
                raise AppError(
                    "STORAGE_IO_FAILED",
                    details={
                        "reason": "file_verify_failed",
                        "files": failed_files,
                        "referencesMissing": refs["missingCount"],
                    },
                )
            return detail

        verify_detail = run_step(
            "file_verify", do_file_verify, "校验文件与数据库引用",
        )
        summary["references"] = {
            "checked": verify_detail["references"]["checked"],
            "ok": verify_detail["references"]["ok"],
        }

        # 9. commit marker + atomic config cutover
        if apply_switch:
            def do_cutover() -> dict[str, Any]:
                nonlocal commit_marker_written
                cancelled()
                switch_id = "sw_" + secrets.token_hex(12)
                epoch_row = conn.execute(
                    "SELECT COALESCE(MAX(epoch), 0) + 1 AS next_epoch"
                    " FROM migration_commit_markers WHERE tenant_id = ?",
                    (tenant_id,),
                ).fetchone()
                epoch = int(epoch_row[0] or 1) if epoch_row is not None else 1
                schema_version = max(
                    (item.version for item in migrator.discover(
                        MIGRATIONS_DIR,
                    )),
                    default=0,
                )
                source_snapshot = (
                    f"sqlite-v{preflight.get('sourceVersion', 0)}:"
                    f"{source_path.name}"
                )
                marker = _write_commit_marker(
                    conn,
                    run_id=run_id,
                    tenant_id=tenant_id,
                    switch_id=switch_id,
                    epoch=epoch,
                    schema_version=schema_version,
                    source_snapshot=source_snapshot,
                    target_masked=options["targetDatabaseUrlMasked"],
                )
                target_conn = open_connection(target_url)
                try:
                    _write_commit_marker(
                        target_conn,
                        run_id=run_id,
                        tenant_id=tenant_id,
                        switch_id=switch_id,
                        epoch=epoch,
                        schema_version=schema_version,
                        source_snapshot=source_snapshot,
                        target_masked=options["targetDatabaseUrlMasked"],
                    )
                except Exception:
                    _delete_commit_marker(conn, run_id=run_id)
                    raise
                finally:
                    target_conn.close()
                commit_marker_written = True
                raw = dual_run.switch_config_to_target(
                    config_path, target=target_url,
                    source_sqlite_path=source_path,
                    secret_key=str(settings.secret_key),
                )
                return {
                    "applied": True,
                    "configPath": str(config_path),
                    "driver": str(raw["database"]["driver"]),
                    "target": options["targetDatabaseUrlMasked"],
                    "switchId": marker["switchId"],
                    "epoch": marker["epoch"],
                    "schemaVersion": marker["schemaVersion"],
                    "sourceSnapshot": marker["sourceSnapshot"],
                    "committedAt": marker["committedAt"],
                }

            cutover = run_step("cutover", do_cutover, "原子切换运行配置")
            summary["cutover"] = cutover
            summary["commitMarker"] = {
                "switchId": cutover["switchId"],
                "epoch": cutover["epoch"],
                "schemaVersion": cutover["schemaVersion"],
                "committedAt": cutover["committedAt"],
            }
        else:
            step_start("cutover", "applySwitch=false")
            step_done(
                "cutover", status="skipped", progress=1.0,
                message="applySwitch=false",
                detail={"applied": False, "reason": "applySwitch_disabled"},
            )
            summary["cutover"] = {"applied": False}

        # 10. release barrier
        def do_release() -> dict[str, Any]:
            nonlocal barrier_opened
            released = barrier.release_barrier(conn, run_id=run_id)
            barrier_opened = False
            return {"released": bool(released)}

        run_step("barrier_release", do_release, "恢复文件写入")
        _update_run(conn, run_id, status="done", summary=summary, current_step="")
        job_id = str(row["job_id"] or "")
        _finalize_target_runtime_state(
            target_url=target_url,
            source_path=source_path,
            run_id=run_id,
            job_id=job_id,
        )
    except JobCancelled:
        if barrier_opened and not commit_marker_written:
            barrier.release_barrier(conn, run_id=run_id)
        _update_run(
            conn, run_id, status="cancelled", error="cancelled",
            finished=True, current_step="",
        )
        raise
    except Exception as exc:  # noqa: BLE001 - record failure + release barrier
        if barrier_opened and not commit_marker_written:
            try:
                barrier.release_barrier(conn, run_id=run_id)
                _update_step(
                    conn, run_id, "barrier_release", status="done",
                    progress=1.0, message="released after abort",
                    detail={"released": True, "afterAbort": True},
                    finished=True,
                )
            except Exception:  # noqa: BLE001
                pass
        error_text = _error_message(exc)
        if commit_marker_written:
            error_text = (
                "commit marker written but cutover did not complete; "
                "restart to recover config: " + error_text
            )
        _update_run(
            conn, run_id, status="failed", error=error_text,
            finished=True, current_step="",
        )
        raise
    final_row = _run_row(conn, tenant_id=tenant_id, run_id=run_id)
    return _run_view(conn, final_row)


__all__ = [
    "QUEUE",
    "STEP_DEFS",
    "cancel_forward_run",
    "create_forward_run",
    "get_forward_run",
    "list_forward_runs",
    "recover_migration_state",
    "run_forward_migration",
]

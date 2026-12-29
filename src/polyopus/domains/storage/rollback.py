"""R2 rollback coordinator: PostgreSQL + S3 -> SQLite + local directories.

Builds a fresh SQLite file from a PostgreSQL source under the rollback write
barrier, reverses files/outbox from S3 to the local default directories,
verifies DB/file/reference consistency, replaces the configured SQLite file
(keeping the previous file as a backup), writes a rollback commit marker, and
atomically switches ``config.json`` back to SQLite.
"""

from __future__ import annotations

import base64
import datetime as _dt
import decimal
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from polyopus.config import Settings, resolved_config_path
from polyopus.domains.audit import service as audit
from polyopus.domains.storage import barrier, coordinator, migrate, references
from polyopus.platform.db import dual_run, migrator
from polyopus.platform.db.connection import open_connection
from polyopus.platform.db.dialect import (
    POSTGRESQL,
    dialect_of_connection,
    dialect_of_dsn,
)
from polyopus.platform.errors import AppError
from polyopus.platform.jobs import JobCancelled, JobRuntime
from polyopus.platform.security import secretbox
from polyopus.platform.storage_sync import verify_sync

QUEUE = coordinator.QUEUE
MIGRATIONS_DIR = coordinator.MIGRATIONS_DIR
STEP_DEFS: tuple[tuple[str, str], ...] = (
    ("preflight", "回滚前检查"),
    ("barrier_open", "开启回滚写屏障"),
    ("file_reverse_sync", "文件反向同步"),
    ("outbox_drain", "文件变更追平"),
    ("file_verify", "文件与引用校验"),
    ("pg_snapshot", "获取 PostgreSQL 快照"),
    ("sqlite_schema", "构建临时 SQLite"),
    ("db_reverse_sync", "PostgreSQL 反向迁移到 SQLite"),
    ("db_verify", "数据库一致性校验"),
    ("cutover", "切换回 SQLite 配置"),
    ("barrier_release", "解除写屏障"),
)
DERIVED_PREFIXES = ("kb_chunks_fts_", "kb_vec_")


def _now() -> int:
    return int(time.time())


def _clean_tables(value: Any) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise AppError("VALIDATION_FAILED", details={"field": "tables"})
    cleaned = [item.strip() for item in value if item.strip()]
    return cleaned or None


def _resolve_rollback_source(
    raw: dict[str, Any], settings: Settings,
) -> str:
    source_pg = str(
        raw.get("sourceDatabaseUrl") or raw.get("databaseUrl") or "",
    ).strip()
    if not source_pg:
        target = settings.resolved_database_target()
        if getattr(target, "is_postgres", False):
            source_pg = str(getattr(target, "url", "") or "")
    if not source_pg:
        source_pg = str(settings.database_url or "").strip()
    if not source_pg or dialect_of_dsn(source_pg) != POSTGRESQL:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "sourceDatabaseUrl", "reason": "postgresql_required"},
        )
    return source_pg


def create_rollback_run(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str | None,
    settings: Settings,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate rollback options, persist a queued run, and enqueue the job."""
    raw = dict(options or {})
    source_pg = _resolve_rollback_source(raw, settings)
    target_sqlite = str(
        raw.get("targetSqlitePath")
        or raw.get("sqlitePath")
        or settings.resolved_db_path()
    ).strip()
    if not target_sqlite:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "targetSqlitePath", "reason": "required"},
        )
    target_sqlite = str(Path(target_sqlite).expanduser().resolve())
    categories = list(migrate.normalize_categories(raw.get("categories")))
    tables = _clean_tables(raw.get("tables"))
    if raw.get("fileDirection"):
        if migrate.normalize_direction(str(raw["fileDirection"])) != "s3_to_local":
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "fileDirection", "reason": "s3_to_local_required"},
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
        "kind": "pg_to_sqlite",
        "sourceDatabaseUrlEnc": secretbox.encrypt(
            source_pg, settings.secret_key, purpose="migration",
        ),
        "sourceDatabaseUrlMasked": coordinator._mask_target(source_pg),
        "targetSqlitePath": target_sqlite,
        "sourceSqlitePath": target_sqlite,
        "fileDirection": "s3_to_local",
        "categories": categories,
        "delete": bool(raw.get("delete", True)),
        "applySwitch": bool(raw.get("applySwitch", True)),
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
        " VALUES (?, ?, '', 'pg_to_sqlite', 'queued', '', ?, '{}', ?, ?)",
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
        {"runId": run_id, "tenantId": tenant_id, "mode": "rollback"},
        tenant_id=tenant_id,
        kind="rollback_migration",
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
        action="migration.rollback.queued",
        result="ok",
        resource_type="migration_run",
        resource_id=run_id,
        detail={
            "runId": run_id,
            "jobId": job.job_id,
            "source": normalized["sourceDatabaseUrlMasked"],
            "targetSqlitePath": target_sqlite,
            "categories": categories,
            "applySwitch": normalized["applySwitch"],
        },
    )
    coordinator._commit(conn)
    row = coordinator._run_row(conn, tenant_id=tenant_id, run_id=run_id)
    return coordinator._run_view(conn, row)


# ---- reverse DB helpers ---------------------------------------------------


def _sqlite_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, memoryview):
        return bytes(value)
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    return value


def _canonical_value(value: Any) -> Any:
    if isinstance(value, memoryview):
        value = bytes(value)
    if isinstance(value, (bytes, bytearray)):
        return {
            "__bytes__": base64.b64encode(bytes(value)).decode("ascii"),
        }
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, dict):
        return {str(k): _canonical_value(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_canonical_value(v) for v in value]
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    return value


def _row_value(row: Any, column: str) -> Any:
    if isinstance(row, dict):
        return row.get(column)
    return row[column]


def _columns(conn: Any, table: str) -> list[str]:
    if dialect_of_connection(conn) == POSTGRESQL:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = current_schema() AND table_name = ?"
            " ORDER BY ordinal_position",
            (table,),
        ).fetchall()
        out: list[str] = []
        for row in rows:
            if isinstance(row, dict):
                out.append(str(row.get("column_name") or row[0]))
            else:
                out.append(str(row[0]))
        return out
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    out = []
    for row in rows:
        if isinstance(row, dict):
            out.append(str(row.get("name")))
        else:
            out.append(str(row["name"]))
    return out


def _ordered_tables(target: sqlite3.Connection, tables: list[str]) -> list[str]:
    remaining = list(tables)
    ordered: list[str] = []
    selected = set(tables)
    while remaining:
        progressed = False
        for table in list(remaining):
            deps: set[str] = set()
            try:
                rows = target.execute(
                    f'PRAGMA foreign_key_list("{table}")',
                ).fetchall()
            except sqlite3.Error:
                rows = []
            for row in rows:
                ref = (
                    row["table"] if hasattr(row, "keys")
                    else row[2]
                )
                if ref and ref != table and ref in selected:
                    deps.add(str(ref))
            if not deps:
                ordered.append(table)
                remaining.remove(table)
                progressed = True
        if not progressed:
            ordered.extend(remaining)
            break
    return ordered


def _quote_ident(name: str) -> str:
    if not name or any(ch in name for ch in ('"', "\x00")):
        raise AppError("VALIDATION_FAILED", details={"field": "table"})
    return '"' + name.replace('"', '""') + '"'


def _digest_add(state: list[int], row: dict[str, Any]) -> None:
    canonical = json.dumps(
        {key: _canonical_value(value) for key, value in sorted(row.items())},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).digest()
    state[0] += 1
    state[1] = (state[1] + int.from_bytes(digest, "big")) % (1 << 256)


def _signature_from_state(state: list[int]) -> dict[str, Any]:
    return {
        "count": int(state[0]),
        "digest": f"{int(state[1]):064x}",
    }


def _table_signature(
    conn: Any, table: str, columns: list[str],
) -> dict[str, Any]:
    state = [0, 0]
    selected = ", ".join(_quote_ident(col) for col in columns)
    rows = conn.execute(
        f"SELECT {selected} FROM {_quote_ident(table)}",
    ).fetchall()
    for row in rows:
        item = {col: _row_value(row, col) for col in columns}
        _digest_add(state, item)
    return _signature_from_state(state)


def _ensure_sequences(
    target: sqlite3.Connection, tables: list[str],
) -> None:
    try:
        seq_rows = target.execute("SELECT name FROM sqlite_sequence").fetchall()
    except sqlite3.Error:
        return
    known = {str(row[0]) for row in seq_rows}
    for table in tables:
        if table not in known:
            continue
        cols = _columns(target, table)
        if "id" not in cols:
            continue
        row = target.execute(
            f"SELECT COALESCE(MAX(id), 0) FROM {_quote_ident(table)}",
        ).fetchone()
        max_id = int(row[0] or 0) if row is not None else 0
        current = target.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = ?", (table,),
        ).fetchone()
        if current is not None and int(current[0] or 0) < max_id:
            target.execute(
                "UPDATE sqlite_sequence SET seq = ? WHERE name = ?",
                (max_id, table),
            )


def _rebuild_knowledge_indexes(target: sqlite3.Connection) -> list[str]:
    warnings: list[str] = []
    try:
        kbs = target.execute(
            "SELECT kb_id, embedding_dim FROM knowledge_bases"
            " WHERE deleted_at IS NULL",
        ).fetchall()
    except sqlite3.Error:
        return warnings
    if not kbs:
        return warnings
    from polyopus.domains.knowledge import vector_index
    from polyopus.domains.knowledge.chunking import _reindex_lexical

    vector_ok = bool(vector_index.backend_info(target).get("available"))
    for kb_row in kbs:
        kb_id = str(kb_row["kb_id"])
        try:
            _reindex_lexical(target, kb_id)
        except Exception as exc:  # noqa: BLE001 - derived index is rebuildable
            warnings.append(f"{kb_id}:lexical:{str(exc)[:160]}")
        if not vector_ok:
            continue
        try:
            rows = target.execute(
                "SELECT id, embedding_json FROM knowledge_chunks"
                " WHERE kb_id = ? AND embedding_json IS NOT NULL"
                " AND embedding_json != '' ORDER BY id",
                (kb_id,),
            ).fetchall()
            parsed: list[tuple[int, list[float]]] = []
            for row in rows:
                try:
                    raw = json.loads(str(row["embedding_json"]))
                except (TypeError, ValueError):
                    continue
                if isinstance(raw, list) and raw and all(
                    isinstance(v, (int, float)) for v in raw
                ):
                    parsed.append((int(row["id"]), [float(v) for v in raw]))
            if not parsed:
                continue
            dimension = int(kb_row["embedding_dim"] or 0)
            if dimension <= 0:
                dimension = len(parsed[0][1])
            parsed = [
                (rid, vec) for rid, vec in parsed if len(vec) == dimension
            ]
            if parsed:
                vector_index.rebuild(
                    target, kb_id, dimension=dimension, vectors=parsed,
                )
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"{kb_id}:vector:{str(exc)[:160]}")
    target.commit()
    return warnings


def _backup_sqlite(target: Path, backup: Path) -> None:
    source = sqlite3.connect(str(target))
    destination = sqlite3.connect(str(backup))
    try:
        source.backup(destination)
    finally:
        source.close()
        destination.close()


def _clean_sqlite_sidecars(path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        side = path.with_name(path.name + suffix)
        try:
            side.unlink()
        except FileNotFoundError:
            pass


# ---- execution ------------------------------------------------------------


def run_rollback_migration(
    conn: sqlite3.Connection,
    run_id: str,
    settings: Settings,
    *,
    check_cancelled: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Execute a queued/running pg_to_sqlite rollback run."""
    row = conn.execute(
        "SELECT * FROM migration_runs WHERE run_id = ?", (run_id,),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    tenant_id = str(row["tenant_id"])
    if str(row["status"]) in ("done", "cancelled"):
        return coordinator._run_view(conn, row)
    options = coordinator._options_for_run(row, settings)
    source_dsn = str(options["sourceDatabaseUrl"])
    target_path = Path(options["targetSqlitePath"]).expanduser().resolve()
    candidate = target_path.with_name(f"{target_path.name}.rollback-{run_id}.tmp")
    categories = migrate.normalize_categories(options["categories"])
    tables = _clean_tables(options.get("tables"))
    delete = bool(options["delete"])
    apply_switch = bool(options["applySwitch"])
    config_path = Path(options["configPath"])
    drain_timeout = float(options.get("drainTimeoutSeconds") or 15.0)
    summary: dict[str, Any] = {}
    barrier_opened = False
    commit_marker_written = False
    candidate_replaced = False
    source_version = 0
    snapshot_signatures: dict[str, dict[str, Any]] = {}
    snapshot_rows: dict[str, int] = {}

    def cancelled() -> None:
        if check_cancelled is not None:
            check_cancelled()

    def step_start(key: str, message: str = "") -> None:
        cancelled()
        coordinator._update_run(conn, run_id, current_step=key)
        coordinator._update_step(
            conn, run_id, key, status="running", progress=0.02,
            message=message, started=True,
        )

    def step_done(
        key: str, *, progress: float = 1.0, message: str = "",
        detail: dict[str, Any] | None = None, status: str = "done",
    ) -> None:
        coordinator._update_step(
            conn, run_id, key, status=status, progress=progress,
            message=message, detail=detail or {}, finished=True,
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
        except Exception as exc:  # noqa: BLE001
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

    coordinator._update_run(
        conn, run_id, status="running", started=True, error="",
        current_step="preflight",
    )
    try:
        # 1. preflight
        def do_preflight() -> dict[str, Any]:
            source = open_connection(source_dsn)
            try:
                if dialect_of_connection(source) != POSTGRESQL:
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={"field": "sourceDatabaseUrl"},
                    )
                applied = migrator.applied(source)
                nonlocal source_version
                source_version = max(applied) if applied else 0
                expected = max(
                    (item.version for item in migrator.discover(MIGRATIONS_DIR)),
                    default=0,
                )
                if source_version < expected:
                    raise AppError(
                        "CONFLICT",
                        details={
                            "reason": "source_migration_outdated",
                            "applied": source_version,
                            "expected": expected,
                        },
                    )
                source.execute("SELECT 1").fetchone()
                size_row = source.execute(
                    "SELECT pg_database_size(current_database())",
                ).fetchone()
                source_bytes = int(size_row[0] or 0) if size_row is not None else 0
            finally:
                source.close()
            target_path.parent.mkdir(parents=True, exist_ok=True)
            free_bytes = int(shutil.disk_usage(target_path.parent).free)
            required_bytes = int(source_bytes * 1.2) + 64 * 1024 * 1024
            if free_bytes < required_bytes:
                raise AppError(
                    "CONFLICT",
                    details={
                        "reason": "insufficient_disk_space",
                        "freeBytes": free_bytes,
                        "requiredBytes": required_bytes,
                        "sourceBytes": source_bytes,
                    },
                )
            # Default S3 storage remains the source until cutover.
            migrate.category_stores(
                conn, tenant_id=tenant_id, settings=settings,
                category=categories[0],
            )
            return {
                "source": options["sourceDatabaseUrlMasked"],
                "targetSqlitePath": str(target_path),
                "sourceVersion": source_version,
                "categories": list(categories),
                "applySwitch": apply_switch,
            }

        preflight = run_step("preflight", do_preflight, "检查回滚源与目标")
        summary["preflight"] = preflight

        # 2. open barrier / drain workers
        def do_barrier_open() -> dict[str, Any]:
            nonlocal barrier_opened
            barrier.start_barrier(
                conn, run_id=run_id, tenant_id=tenant_id,
                reason="rollback to SQLite + local files",
            )
            barrier_opened = True
            coordinator._update_step(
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

        # 3. reverse file sync S3 -> local
        def do_file_reverse() -> dict[str, Any]:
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
                    coordinator._update_step(
                        conn, run_id, "file_reverse_sync", status="running",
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
                direction="s3_to_local",
                categories=categories,
                delete=delete,
                dry_run=False,
                progress=on_file,
            )
            view = migrate.result_view(result)
            if not view["ok"]:
                failed = {
                    name: {
                        "failed": info["failed"],
                        "verified": info["verified"],
                        "missing": len(info["missing"]),
                        "extra": len(info["extra"]),
                        "changed": len(info["changed"]),
                        "errors": info["errors"],
                    }
                    for name, info in view["categories"].items()
                    if not info["verified"] or info["failed"] > 0
                }
                raise AppError(
                    "STORAGE_IO_FAILED",
                    details={
                        "reason": "file_reverse_sync_failed",
                        "categories": failed,
                    },
                )
            return view

        file_sync = run_step(
            "file_reverse_sync", do_file_reverse, "从对象存储恢复本地文件",
        )
        summary["fileReverse"] = {
            name: {
                "copied": info["copied"],
                "skipped": info["skipped"],
                "deleted": info["deleted"],
                "verified": info["verified"],
            }
            for name, info in file_sync["categories"].items()
        }

        # 4. drain reverse outbox events
        def do_outbox_drain() -> dict[str, Any]:
            last_emit = 0.0

            def on_event(event: dict[str, Any]) -> None:
                nonlocal last_emit
                cancelled()
                now = time.monotonic()
                if now - last_emit >= 0.4 or event.get("status") == "failed":
                    last_emit = now
                    coordinator._update_step(
                        conn, run_id, "outbox_drain", status="running",
                        progress=0.5,
                        message=f"{event.get('category')}:{event.get('key')}",
                    )
            drained = migrate.drain_outbox(
                conn,
                tenant_id=tenant_id,
                settings=settings,
                direction="s3_to_local",
                categories=categories,
                dry_run=False,
                progress=on_event,
                processed_by=run_id,
            )
            if not drained["ok"]:
                raise AppError(
                    "STORAGE_IO_FAILED",
                    details={
                        "reason": "outbox_reverse_drain_failed",
                        "failed": drained["failed"],
                        "errors": drained["errors"][:10],
                    },
                )
            return drained

        outbox_result = run_step(
            "outbox_drain", do_outbox_drain, "追平回滚期间文件变更",
        )
        summary["outbox"] = {
            "total": outbox_result["total"],
            "applied": outbox_result["applied"],
            "deleted": outbox_result["deleted"],
            "trashed": outbox_result["trashed"],
        }

        # 5. file + DB reference verification against local target
        def do_file_verify() -> dict[str, Any]:
            file_results: dict[str, Any] = {}
            total = max(1, len(categories))
            for index, category in enumerate(categories):
                cancelled()
                local, s3, _info = migrate.category_stores(
                    conn, tenant_id=tenant_id, settings=settings,
                    category=category,
                )
                prefix = "tenants" if category == "workspace" else ""
                report = coordinator._compact_verify(
                    verify_sync(s3, local, prefix=prefix),
                )
                file_results[category] = report
                coordinator._update_step(
                    conn, run_id, "file_verify", status="running",
                    progress=min(0.5, 0.5 * (index + 1) / total),
                    message=f"verify {category}",
                )
                cancelled()
            refs = references.validate_file_references(
                conn, tenant_id=tenant_id, settings=settings,
                direction="s3_to_local",
            )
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
            return {"files": file_results, "references": refs}

        verify_detail = run_step(
            "file_verify", do_file_verify, "校验本地文件与数据库引用",
        )
        summary["references"] = {
            "checked": verify_detail["references"]["checked"],
            "ok": verify_detail["references"]["ok"],
        }

        # 6. snapshot descriptor (writes are paused; source is stable)
        def do_pg_snapshot() -> dict[str, Any]:
            source = open_connection(source_dsn, readonly=True)
            try:
                if dialect_of_connection(source) != POSTGRESQL:
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={"field": "sourceDatabaseUrl"},
                    )
                source.execute("BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                applied = migrator.applied(source)
                version = max(applied) if applied else 0
                source_tables = dual_run.list_tables(source)
                source.execute("COMMIT")
                return {
                    "sourceVersion": version,
                    "tableCount": len(source_tables),
                    "tables": source_tables,
                    "snapshotAt": _now(),
                }
            finally:
                source.close()

        snapshot = run_step(
            "pg_snapshot", do_pg_snapshot, "获取 PostgreSQL 一致性快照",
        )
        source_version = max(source_version, int(snapshot["sourceVersion"]))

        # 7. build fresh SQLite schema at candidate path
        def do_sqlite_schema() -> dict[str, Any]:
            if candidate.exists():
                candidate.unlink()
            _clean_sqlite_sidecars(candidate)
            target = migrator.connect(candidate)
            try:
                migrations = migrator.discover(MIGRATIONS_DIR)
                applied = migrator.apply(target, migrations)
                return {
                    "candidatePath": str(candidate),
                    "applied": [item.path.name for item in applied],
                    "total": len(migrations),
                }
            finally:
                target.close()

        schema_detail = run_step(
            "sqlite_schema", do_sqlite_schema, "构建临时 SQLite 结构",
        )
        summary["sqliteSchema"] = {
            "candidatePath": str(candidate),
            "applied": len(schema_detail["applied"]),
            "total": schema_detail["total"],
        }

        # 8. copy PostgreSQL rows into SQLite and rebuild derived indexes
        def do_db_reverse() -> dict[str, Any]:
            nonlocal source_version
            source = open_connection(source_dsn, readonly=True)
            target = migrator.connect(candidate)
            try:
                dialect = dialect_of_connection(source)
                if dialect != POSTGRESQL:
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={"field": "sourceDatabaseUrl"},
                    )
                source_tables = dual_run.list_tables(source)
                target_tables = set(dual_run.list_tables(target))
                if tables:
                    missing = [
                        name for name in tables
                        if name not in source_tables or name not in target_tables
                    ]
                    if missing:
                        raise AppError(
                            "VALIDATION_FAILED",
                            details={"field": "tables", "missing": missing},
                        )
                    selected = list(tables)
                else:
                    selected = [
                        name for name in source_tables
                        if name in target_tables
                    ]
                    missing = [
                        name for name in source_tables
                        if name not in target_tables
                        and not name.startswith(DERIVED_PREFIXES)
                    ]
                    if missing:
                        raise AppError(
                            "CONFLICT",
                            details={
                                "reason": "target_table_missing",
                                "tables": missing[:50],
                            },
                        )
                ordered = _ordered_tables(target, selected)
                target.execute("PRAGMA foreign_keys=OFF")
                total_rows = 0
                total_tables = max(1, len(ordered))
                for index, table in enumerate(ordered, start=1):
                    cancelled()
                    source_cols = _columns(source, table)
                    target_cols = set(_columns(target, table))
                    missing_cols = [
                        col for col in source_cols if col not in target_cols
                    ]
                    if missing_cols:
                        raise AppError(
                            "CONFLICT",
                            details={
                                "reason": "target_column_missing",
                                "table": table,
                                "columns": missing_cols[:30],
                            },
                        )
                    cols = source_cols
                    col_sql = ", ".join(_quote_ident(col) for col in cols)
                    rows = source.execute(
                        f"SELECT {col_sql} FROM {_quote_ident(table)}",
                    ).fetchall()
                    state = [0, 0]
                    batch: list[tuple[Any, ...]] = []
                    insert_sql = (
                        f"INSERT INTO {_quote_ident(table)} ({col_sql})"
                        f" VALUES ({', '.join('?' for _ in cols)})"
                    )
                    # The candidate schema seeds some rows (model prices,
                    # builtins); replace them with the authoritative source.
                    target.execute(f"DELETE FROM {_quote_ident(table)}")
                    for row in rows:
                        item = {
                            col: _row_value(row, col) for col in cols
                        }
                        _digest_add(state, item)
                        batch.append(tuple(
                            _sqlite_value(item[col]) for col in cols
                        ))
                        if len(batch) >= 500:
                            target.executemany(insert_sql, batch)
                            batch.clear()
                            cancelled()
                    if batch:
                        target.executemany(insert_sql, batch)
                    target.commit()
                    snapshot_signatures[table] = _signature_from_state(state)
                    snapshot_rows[table] = int(state[0])
                    total_rows += int(state[0])
                    coordinator._update_step(
                        conn, run_id, "db_reverse_sync", status="running",
                        progress=min(0.98, index / total_tables),
                        message=f"{table} ({state[0]} rows)",
                    )
                _ensure_sequences(target, ordered)
                target.execute("PRAGMA foreign_keys=ON")
                index_warnings = _rebuild_knowledge_indexes(target)
                target.commit()
                return {
                    "tableCount": len(ordered),
                    "totalRows": total_rows,
                    "indexWarnings": index_warnings,
                }
            finally:
                source.close()
                target.close()

        db_sync = run_step(
            "db_reverse_sync", do_db_reverse,
            "反向迁移 PostgreSQL 数据到 SQLite",
        )
        summary["dbReverse"] = db_sync

        # 9. verify target SQLite matches captured source snapshot
        def do_db_verify() -> dict[str, Any]:
            target = migrator.connect(candidate)
            try:
                mismatches: list[dict[str, Any]] = []
                for table, expected in snapshot_signatures.items():
                    cancelled()
                    cols = _columns(target, table)
                    actual = _table_signature(target, table, cols)
                    if (
                        actual["count"] != expected["count"]
                        or actual["digest"] != expected["digest"]
                    ):
                        mismatches.append({
                            "table": table,
                            "expected": expected,
                            "actual": actual,
                        })
                integrity_row = target.execute(
                    "PRAGMA integrity_check",
                ).fetchone()
                integrity = (
                    str(integrity_row[0]) if integrity_row is not None else ""
                )
                fk_rows = target.execute(
                    "PRAGMA foreign_key_check",
                ).fetchall()
                if mismatches:
                    raise AppError(
                        "CONFLICT",
                        details={
                            "reason": "reverse_db_drift",
                            "tables": mismatches[:20],
                        },
                    )
                if integrity != "ok" or fk_rows:
                    raise AppError(
                        "CONFLICT",
                        details={
                            "reason": "sqlite_integrity_failed",
                            "integrityCheck": integrity,
                            "foreignKeyViolations": len(fk_rows),
                        },
                    )
                return {
                    "tablesVerified": len(snapshot_signatures),
                    "totalRows": sum(snapshot_rows.values()),
                    "integrityCheck": integrity,
                    "foreignKeyViolations": 0,
                }
            finally:
                target.close()

        db_verify = run_step(
            "db_verify", do_db_verify, "校验反向数据库一致性",
        )
        summary["dbVerify"] = db_verify

        # 10. cutover: marker, backup old SQLite, replace file, switch config
        if apply_switch:
            def do_cutover() -> dict[str, Any]:
                nonlocal commit_marker_written, candidate_replaced
                cancelled()
                switch_id = "sw_" + secrets.token_hex(12)
                epoch_row = conn.execute(
                    "SELECT COALESCE(MAX(epoch), 0) + 1 AS next_epoch"
                    " FROM migration_commit_markers WHERE tenant_id = ?",
                    (tenant_id,),
                ).fetchone()
                epoch = int(epoch_row[0] or 1) if epoch_row is not None else 1
                schema_version = max(
                    (item.version for item in migrator.discover(MIGRATIONS_DIR)),
                    default=0,
                )
                source_snapshot = (
                    f"pg-v{source_version}:{target_path.name}"
                )
                candidate_conn = migrator.connect(candidate)
                try:
                    coordinator._write_commit_marker(
                        candidate_conn,
                        run_id=run_id,
                        tenant_id=tenant_id,
                        switch_id=switch_id,
                        epoch=epoch,
                        schema_version=schema_version,
                        source_snapshot=source_snapshot,
                        target_masked=str(target_path),
                        state="rolled_back",
                    )
                    now = _now()
                    candidate_conn.execute(
                        "UPDATE migration_barriers SET status = 'released',"
                        " released_at = ? WHERE status IN ('pausing', 'open')",
                        (now,),
                    )
                    candidate_conn.execute(
                        "UPDATE migration_steps SET status = 'done',"
                        " progress = 1, finished_at = COALESCE(finished_at, ?),"
                        " updated_at = ? WHERE run_id = ?"
                        " AND status IN ('pending', 'running')",
                        (now, now, run_id),
                    )
                    job_row = candidate_conn.execute(
                        "SELECT job_id FROM migration_runs WHERE run_id = ?",
                        (run_id,),
                    ).fetchone()
                    job_id = (
                        str(job_row["job_id"] or "")
                        if job_row is not None else ""
                    )
                    candidate_conn.execute(
                        "UPDATE migration_runs SET status = 'done',"
                        " current_step = '', error = '', finished_at = ?,"
                        " updated_at = ? WHERE run_id = ?",
                        (now, now, run_id),
                    )
                    if job_id:
                        candidate_conn.execute(
                            "UPDATE jobs SET status = 'done',"
                            " lease_owner = NULL, lease_until = NULL,"
                            " error_code = '', error_text = '', finished_at = ?,"
                            " updated_at = ? WHERE job_id = ?",
                            (now, now, job_id),
                        )
                    candidate_conn.commit()
                    try:
                        candidate_conn.execute(
                            "PRAGMA wal_checkpoint(TRUNCATE)",
                        )
                    except sqlite3.Error:
                        pass
                    try:
                        candidate_conn.execute("PRAGMA journal_mode=DELETE")
                    except sqlite3.Error:
                        pass
                finally:
                    candidate_conn.close()
                _clean_sqlite_sidecars(candidate)
                backup_path = target_path.with_name(
                    f"{target_path.name}.pre-rollback-{run_id}.bak",
                )
                backup_created = False
                if target_path.is_file():
                    _backup_sqlite(target_path, backup_path)
                    backup_created = True
                    _clean_sqlite_sidecars(target_path)
                os.replace(candidate, target_path)
                candidate_replaced = True
                coordinator._write_commit_marker(
                    conn,
                    run_id=run_id,
                    tenant_id=tenant_id,
                    switch_id=switch_id,
                    epoch=epoch,
                    schema_version=schema_version,
                    source_snapshot=source_snapshot,
                    target_masked=str(target_path),
                    state="rolled_back",
                )
                commit_marker_written = True
                raw = dual_run.switch_config_to_target(
                    config_path, target=str(target_path),
                    source_sqlite_path=str(target_path),
                    secret_key=str(settings.secret_key),
                )
                return {
                    "applied": True,
                    "configPath": str(config_path),
                    "targetSqlitePath": str(target_path),
                    "backupPath": str(backup_path) if backup_created else "",
                    "driver": str(raw["database"]["driver"]),
                    "switchId": switch_id,
                    "epoch": epoch,
                    "schemaVersion": schema_version,
                    "sourceSnapshot": source_snapshot,
                    "committedAt": _now(),
                }

            cutover = run_step("cutover", do_cutover, "备份旧 SQLite 并切回配置")
            summary["cutover"] = cutover
            summary["commitMarker"] = {
                "switchId": cutover["switchId"],
                "epoch": cutover["epoch"],
                "schemaVersion": cutover["schemaVersion"],
                "committedAt": cutover["committedAt"],
                "state": "rolled_back",
            }
        else:
            step_start("cutover", "applySwitch=false")
            step_done(
                "cutover", status="skipped", progress=1.0,
                message="applySwitch=false",
                detail={
                    "applied": False,
                    "candidatePath": str(candidate),
                    "reason": "applySwitch_disabled",
                },
            )
            summary["cutover"] = {
                "applied": False,
                "candidatePath": str(candidate),
            }

        # 11. release barrier on the source database
        def do_release() -> dict[str, Any]:
            nonlocal barrier_opened
            released = barrier.release_barrier(conn, run_id=run_id)
            barrier_opened = False
            return {"released": bool(released)}

        run_step("barrier_release", do_release, "恢复写入")
        coordinator._update_run(
            conn, run_id, status="done", summary=summary, current_step="",
        )
    except JobCancelled:
        if barrier_opened and not commit_marker_written:
            barrier.release_barrier(conn, run_id=run_id)
        if candidate.exists() and not candidate_replaced:
            try:
                candidate.unlink()
                _clean_sqlite_sidecars(candidate)
            except OSError:
                pass
        coordinator._update_run(
            conn, run_id, status="cancelled", error="cancelled",
            finished=True, current_step="",
        )
        raise
    except Exception as exc:  # noqa: BLE001
        if candidate.exists() and not candidate_replaced:
            try:
                candidate.unlink()
                _clean_sqlite_sidecars(candidate)
            except OSError:
                pass
        if barrier_opened and not commit_marker_written:
            try:
                barrier.release_barrier(conn, run_id=run_id)
                coordinator._update_step(
                    conn, run_id, "barrier_release", status="done",
                    progress=1.0, message="released after abort",
                    detail={"released": True, "afterAbort": True},
                    finished=True,
                )
            except Exception:  # noqa: BLE001
                pass
        error_text = coordinator._error_message(exc)
        if commit_marker_written:
            error_text = (
                "rollback marker written but config cutover did not complete; "
                "restart to recover config: " + error_text
            )
        coordinator._update_run(
            conn, run_id, status="failed", error=error_text,
            finished=True, current_step="",
        )
        raise
    final_row = coordinator._run_row(conn, tenant_id=tenant_id, run_id=run_id)
    return coordinator._run_view(conn, final_row)


__all__ = [
    "QUEUE",
    "STEP_DEFS",
    "create_rollback_run",
    "run_rollback_migration",
]

"""Data export / tenant purge jobs (V1-06).

Every export and purge is a `data_jobs` row so progress, the storage ref and
the "export before delete" evidence survive the request that created it.
The actual work is synchronous per job (the embedded worker calls
`run_pending`); the HTTP API only enqueues and reads.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import secrets
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from polyopus.domains.audit import service as audit
from polyopus.domains.storage import barrier, outbox
from polyopus.platform.errors import AppError
from polyopus.platform.security import pii
from polyopus.platform.storage import (
    BlobStorage,
    LocalBlobStorage,
    S3BlobStorage,
)

JOB_KINDS = ("export", "delete")
TENANT_EXPORT_TABLES = (
    "tenants", "users", "threads", "messages", "turns", "tickets", "reports",
    "timeline_events", "usage_ledger", "artifacts", "audit_log",
    "memory_atoms", "memory_events", "knowledge_bases", "knowledge_docs",
    "knowledge_chunks", "agents", "agent_versions", "agent_files",
    "notifications", "attentions", "channels", "connector_instances",
)
# Never copy credentials or password verifiers into purge evidence files.
_SENSITIVE_EXPORT_COLUMNS = frozenset({
    "password_hash", "secret_enc", "recovery_codes_enc", "credential_json",
    "credential_ref", "config_enc", "key_hash", "refresh_hash",
})
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def _now() -> int:
    return int(time.time())


def _safe(value: str, fallback: str = "tenant") -> str:
    cleaned = _SAFE.sub("_", value).strip("._-")
    return cleaned or fallback


def _view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["job_id"],
        "jobId": row["job_id"],
        "kind": row["kind"],
        "status": row["status"],
        "progress": float(row["progress"]),
        "storageRef": row["storage_ref"],
        "error": row["error"],
        "createdAt": row["created_at"],
        "finishedAt": row["finished_at"],
    }


def _insert(
    conn: sqlite3.Connection, *, tenant_id: str, user_id: str | None,
    kind: str, scope: dict[str, Any],
) -> dict[str, Any]:
    job_id = "dj_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO data_jobs (job_id, tenant_id, user_id, kind, scope_json,"
        " status, progress, created_at) VALUES (?, ?, ?, ?, ?, 'queued', 0, ?)",
        (job_id, tenant_id, user_id, kind,
         json.dumps(scope, ensure_ascii=False, separators=(",", ":")), _now()),
    )
    conn.commit()
    return get_job(conn, tenant_id=tenant_id, job_id=job_id, user_id=user_id)


def create_export(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    user_id: str,
    fmt: str = "jsonl",
    include_artifacts: bool = True,
) -> dict[str, Any]:
    if fmt not in ("jsonl", "json"):
        raise AppError("VALIDATION_FAILED", details={"format": fmt})
    job = _insert(
        conn, tenant_id=tenant_id, user_id=user_id, kind="export",
        scope={"scope": "user", "userId": user_id, "format": fmt,
               "includeArtifacts": include_artifacts},
    )
    audit.record(
        conn, tenant_id=tenant_id, actor_id=user_id,
        action="data.export.queued", result="ok",
        resource_type="data_job", resource_id=str(job["jobId"]),
        detail={"scope": "user", "format": fmt,
                "includeArtifacts": include_artifacts},
    )
    conn.commit()
    return job


def create_tenant_purge(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    target_tenant_id: str,
    user_id: str,
    confirm_name: str,
    reason: str,
) -> dict[str, Any]:
    if target_tenant_id == tenant_id:
        raise AppError("CONFLICT", details={"reason": "cannot_purge_current_tenant"})
    if target_tenant_id in ("default", ""):
        raise AppError("CONFLICT", details={"reason": "cannot_purge_default_tenant"})
    if confirm_name != target_tenant_id:
        raise AppError(
            "VALIDATION_FAILED", details={"confirmName": "tenant name mismatch"}
        )
    row = conn.execute(
        "SELECT 1 FROM tenants WHERE tenant_id = ?", (target_tenant_id,)
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"tenantId": target_tenant_id})
    job = _insert(
        conn, tenant_id=tenant_id, user_id=user_id, kind="delete",
        scope={"scope": "tenant", "tenantId": target_tenant_id,
               "reason": reason},
    )
    audit.record(
        conn, tenant_id=tenant_id, actor_id=user_id,
        action="data.purge.queued", result="ok",
        resource_type="tenant", resource_id=target_tenant_id,
        detail={"jobId": str(job["jobId"]), "targetTenantId": target_tenant_id,
                "reason": reason, "confirmed": True},
    )
    conn.commit()
    return job


def get_job(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    job_id: str,
    user_id: str | None = None,
) -> dict[str, Any]:
    sql = "SELECT * FROM data_jobs WHERE tenant_id = ? AND job_id = ?"
    params: list[object] = [tenant_id, job_id]
    if user_id is not None:
        sql += " AND user_id = ?"
        params.append(user_id)
    row = conn.execute(sql, params).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"jobId": job_id})
    return _view(row)


def list_jobs(
    conn: sqlite3.Connection, *, tenant_id: str, limit: int = 50,
) -> list[dict[str, Any]]:
    """P2-7 admin console: most recent export/purge jobs."""
    rows = conn.execute(
        "SELECT job_id, kind, status, progress, storage_ref, error, created_at,"
        " finished_at FROM data_jobs WHERE tenant_id = ?"
        " ORDER BY id DESC LIMIT ?",
        (tenant_id, max(1, min(limit, 200))),
    ).fetchall()
    return [_view(row) for row in rows]


def run_pending(
    conn: sqlite3.Connection, data_dir: Path, *, limit: int = 5,
    workspace_dir: Path | None = None,
) -> int:
    """Claim and run queued jobs; failures are recorded, never raised."""
    completed = 0
    for _ in range(max(0, limit)):
        row = conn.execute(
            "SELECT job_id FROM data_jobs WHERE status = 'queued' "
            "ORDER BY id LIMIT 1"
        ).fetchone()
        if row is None:
            break
        job_id = str(row[0])
        cur = conn.execute(
            "UPDATE data_jobs SET status = 'running', progress = 0.1 "
            "WHERE job_id = ? AND status = 'queued'", (job_id,),
        )
        conn.commit()
        if cur.rowcount != 1:
            continue
        try:
            run_job(
                conn, job_id, data_dir, workspace_dir=workspace_dir,
            )
        except Exception as exc:  # noqa: BLE001 - the worker loop must survive
            _fail(conn, job_id, str(exc))
        completed += 1
    return completed


def run_job(
    conn: sqlite3.Connection, job_id: str, data_dir: Path, *,
    workspace_dir: Path | None = None,
) -> None:
    row = conn.execute(
        "SELECT * FROM data_jobs WHERE job_id = ?", (job_id,)
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"jobId": job_id})
    if str(row["status"]) in ("ready", "done"):
        return
    conn.execute(
        "UPDATE data_jobs SET status = 'running', progress = 0.1, error = NULL "
        "WHERE job_id = ?", (job_id,),
    )
    conn.commit()
    try:
        scope = json.loads(row["scope_json"] or "{}")
        if str(row["kind"]) == "export":
            storage_ref = _export_user(conn, row, scope, data_dir)
            status = "ready"
        elif str(row["kind"]) == "delete":
            storage_ref = _purge_tenant(
                conn, row, scope, data_dir, workspace_dir=workspace_dir,
            )
            status = "done"
        else:
            raise AppError("VALIDATION_FAILED", details={"kind": row["kind"]})
    except Exception as exc:  # noqa: BLE001 - job status carries the failure
        _fail(conn, job_id, str(exc))
        raise
    conn.execute(
        "UPDATE data_jobs SET status = ?, progress = 1, storage_ref = ?,"
        " finished_at = ? WHERE job_id = ?",
        (status, storage_ref, _now(), job_id),
    )
    conn.commit()
    audit.record(
        conn,
        tenant_id=str(row["tenant_id"]),
        actor_id=str(row["user_id"]) if row["user_id"] else None,
        action=f"data.{str(row['kind'])}.completed",
        result="ok",
        resource_type="data_job",
        resource_id=job_id,
        detail={
            "jobId": job_id,
            "kind": str(row["kind"]),
            "targetTenantId": (
                scope.get("tenantId") if str(row["kind"]) == "delete" else None
            ),
            "storageFile": Path(storage_ref).name if storage_ref else "",
        },
    )
    conn.commit()
    if str(row["kind"]) == "export" and row["user_id"]:
        from polyopus.domains.notifications import service as notifications

        notifications.notify(
            conn, tenant_id=str(row["tenant_id"]), user_id=str(row["user_id"]),
            kind="export", title="数据导出完成",
            body=f"导出文件已生成：{storage_ref}", link="/settings",
            dedupe_key=f"export:{job_id}",
        )


def _fail(conn: sqlite3.Connection, job_id: str, error: str) -> None:
    conn.execute(
        "UPDATE data_jobs SET status = 'failed', error = ?, finished_at = ? "
        "WHERE job_id = ?", (error[:2000], _now(), job_id),
    )
    conn.commit()


def _export_storage(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    data_dir: Path | str,
    settings: Any | None = None,
) -> BlobStorage:
    """Resolve the export backend; local keeps the historical data/exports layout."""
    try:
        row = conn.execute(
            "SELECT * FROM storage_backends WHERE tenant_id = ? AND is_default = 1",
            (tenant_id,),
        ).fetchone()
    except sqlite3.Error:
        row = None
    if row is not None and str(row["kind"]) == "s3" and str(row["status"]) == "active":
        from polyopus.domains.storage import objects
        from polyopus.domains.storage import service as storage_service

        config = storage_service.config_of(row)
        bucket = str(config.get("bucket") or "").strip()
        if bucket:
            secret_key = getattr(settings, "secret_key", None)
            if not secret_key:
                from polyopus.config import load_settings

                secret_key = load_settings().secret_key
            client = objects.build_client(
                config,
                storage_service.secret_of(row, str(secret_key)),
            )
            prefix = str(config.get("prefix") or "").strip("/")
            remote_prefix = f"{prefix}/exports" if prefix else "exports"
            return S3BlobStorage(
                client=client,
                bucket=bucket,
                prefix=remote_prefix,
                cache_root=Path(data_dir) / "exports",
                backend_id=str(row["backend_id"]),
            )
    return LocalBlobStorage(Path(data_dir) / "exports")


def _export_key(tenant_id: str, job_id: str, filename: str) -> str:
    return f"{_safe(tenant_id)}/{_safe(job_id, 'job')}/{filename}"


def _export_ref(store: BlobStorage, key: str) -> str:
    if isinstance(store, S3BlobStorage):
        remote = f"{store.prefix}/{key}" if store.prefix else key
        return f"s3://{store.bucket}/{remote}"
    return str(store.materialize(key))


def download_path(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    job_id: str,
    user_id: str,
    data_dir: Path,
    settings: Any | None = None,
) -> Path:
    """Resolve a finished personal export, jailed under data/exports or S3."""
    job = get_job(conn, tenant_id=tenant_id, job_id=job_id, user_id=user_id)
    if job.get("kind") != "export" or job.get("status") != "ready":
        raise AppError("NOT_FOUND", details={"jobId": job_id})
    ref = str(job.get("storageRef") or "")
    if not ref:
        raise AppError("NOT_FOUND", details={"jobId": job_id})
    if ref.startswith("s3://"):
        store = _export_storage(
            conn, tenant_id=tenant_id, data_dir=data_dir, settings=settings,
        )
        if not isinstance(store, S3BlobStorage):
            raise AppError("NOT_FOUND", details={"jobId": job_id})
        object_key = ref[len("s3://"):].partition("/")[2]
        if store.prefix and object_key.startswith(f"{store.prefix}/"):
            object_key = object_key[len(store.prefix) + 1:]
        try:
            return store.materialize(object_key)
        except AppError as exc:
            raise AppError("NOT_FOUND", details={"jobId": job_id}) from exc
    path = Path(ref).resolve()
    root = (Path(data_dir) / "exports").resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise AppError("NOT_FOUND", details={"jobId": job_id})
    return path


def _in(values: list[str]) -> str:
    return ",".join("?" for _ in values)


def _rows(
    conn: sqlite3.Connection, sql: str, params: list[object],
) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _user_data(
    conn: sqlite3.Connection, tenant_id: str, user_id: str,
    include_artifacts: bool,
) -> dict[str, list[dict[str, Any]]]:
    user = _rows(
        conn,
        "SELECT user_id, tenant_id, username, display_name, email, is_owner,"
        " status, preferences_json, created_at, last_login_at"
        " FROM users WHERE tenant_id = ? AND user_id = ?",
        [tenant_id, user_id],
    )
    for row in user:
        raw = row.pop("preferences_json", None)
        try:
            row["preferences"] = json.loads(str(raw)) if raw else {}
        except (TypeError, ValueError):
            row["preferences"] = {}
    threads = _rows(
        conn, "SELECT * FROM threads WHERE tenant_id = ? AND owner_id = ?",
        [tenant_id, user_id],
    )
    thread_ids = [str(r["thread_id"]) for r in threads]
    messages = turns = runs = steps = events = artifacts = []
    if thread_ids:
        place = _in(thread_ids)
        messages = _rows(
            conn, f"SELECT * FROM messages WHERE thread_id IN ({place})",
            list(thread_ids),
        )
        turns = _rows(
            conn, f"SELECT * FROM turns WHERE thread_id IN ({place})",
            list(thread_ids),
        )
        events = _rows(
            conn, f"SELECT * FROM events WHERE thread_id IN ({place})",
            list(thread_ids),
        )
        if include_artifacts:
            artifacts = _rows(
                conn, f"SELECT * FROM artifacts WHERE thread_id IN ({place})",
                list(thread_ids),
            )
    turn_ids = [str(r["turn_id"]) for r in turns]
    if turn_ids:
        place = _in(turn_ids)
        runs = _rows(
            conn, f"SELECT * FROM runs WHERE turn_id IN ({place})", list(turn_ids)
        )
    run_ids = [str(r["run_id"]) for r in runs]
    if run_ids:
        place = _in(run_ids)
        steps = _rows(
            conn, f"SELECT * FROM steps WHERE run_id IN ({place})", list(run_ids)
        )
    tickets = _rows(
        conn,
        "SELECT * FROM tickets WHERE tenant_id = ? AND ("
        " json_extract(actor_json, '$.id') = ?"
        " OR owner_id = ? OR assignee_id = ?)",
        [tenant_id, user_id, user_id, user_id],
    )
    memory_atoms = _rows(
        conn,
        "SELECT atom_id, tenant_id, agent_id, owner_id, scope, kind, text,"
        " confidence, status, valid_from, valid_to, supersedes, source,"
        " evidence_json, payload_json, created_at, updated_at"
        " FROM memory_atoms WHERE tenant_id = ? AND owner_id = ?",
        [tenant_id, user_id],
    )
    atom_ids = [str(row["atom_id"]) for row in memory_atoms]
    memory_events: list[dict[str, Any]] = []
    if atom_ids:
        place = _in(atom_ids)
        memory_events = _rows(
            conn,
            f"SELECT * FROM memory_events WHERE tenant_id = ?"
            f" AND atom_id IN ({place})",
            [tenant_id, *atom_ids],
        )
    agents = _rows(
        conn,
        "SELECT * FROM agents WHERE tenant_id = ? AND created_by = ?",
        [tenant_id, user_id],
    )
    agent_ids = [str(row["agent_id"]) for row in agents]
    agent_versions: list[dict[str, Any]] = []
    agent_files: list[dict[str, Any]] = []
    if agent_ids:
        place = _in(agent_ids)
        agent_versions = _rows(
            conn,
            f"SELECT * FROM agent_versions WHERE tenant_id = ?"
            f" AND agent_id IN ({place})",
            [tenant_id, *agent_ids],
        )
        agent_files = _rows(
            conn,
            f"SELECT * FROM agent_files WHERE tenant_id = ?"
            f" AND agent_id IN ({place})",
            [tenant_id, *agent_ids],
        )
    knowledge_bases = _rows(
        conn,
        "SELECT * FROM knowledge_bases WHERE tenant_id = ? AND created_by = ?",
        [tenant_id, user_id],
    )
    kb_ids = [str(row["kb_id"]) for row in knowledge_bases]
    knowledge_docs: list[dict[str, Any]] = []
    knowledge_chunks: list[dict[str, Any]] = []
    if kb_ids:
        place = _in(kb_ids)
        knowledge_docs = _rows(
            conn,
            f"SELECT * FROM knowledge_docs WHERE tenant_id = ?"
            f" AND kb_id IN ({place})",
            [tenant_id, *kb_ids],
        )
        knowledge_chunks = _rows(
            conn,
            "SELECT chunk_id, tenant_id, doc_id, kb_id, idx, content,"
            " token_count, heading_path, page_from, page_to, char_start,"
            f" char_end, embedding_json, metadata_json FROM knowledge_chunks"
            f" WHERE tenant_id = ? AND kb_id IN ({place})",
            [tenant_id, *kb_ids],
        )
    return {
        "user": user,
        "threads": threads,
        "messages": messages,
        "turns": turns,
        "runs": runs,
        "steps": steps,
        "events": events,
        "artifacts": artifacts,
        "tickets": tickets,
        "memory_atoms": memory_atoms,
        "memory_events": memory_events,
        "agents": agents,
        "agent_versions": agent_versions,
        "agent_files": agent_files,
        "knowledge_bases": knowledge_bases,
        "knowledge_docs": knowledge_docs,
        "knowledge_chunks": knowledge_chunks,
        "notifications": _rows(
            conn,
            "SELECT * FROM notifications WHERE tenant_id = ? AND user_id = ?",
            [tenant_id, user_id],
        ),
        "connector_instances": _rows(
            conn,
            "SELECT instance_id, kind, display_name, auth_kind, status,"
            " owner_id, shared, default_open, tools_count, last_probe_at,"
            " created_at, updated_at FROM connector_instances"
            " WHERE tenant_id = ? AND owner_id = ?",
            [tenant_id, user_id],
        ),
        "channels": _rows(
            conn,
            "SELECT channel_id, kind, display_name, status, last_error,"
            " created_by, visibility, created_at, updated_at FROM channels"
            " WHERE tenant_id = ? AND created_by = ?",
            [tenant_id, user_id],
        ),
        "api_keys": _rows(
            conn,
            "SELECT api_key_id, name, prefix, scopes_json, last_used_at,"
            " expires_at, revoked_at, created_at FROM api_keys"
            " WHERE tenant_id = ? AND user_id = ?",
            [tenant_id, user_id],
        ),
        "usage": _rows(
            conn, "SELECT * FROM usage_ledger WHERE tenant_id = ? AND user_id = ?",
            [tenant_id, user_id],
        ),
        "audit": _rows(
            conn, "SELECT * FROM audit_log WHERE tenant_id = ? AND actor_id = ?",
            [tenant_id, user_id],
        ),
    }


def _write_export(
    conn: sqlite3.Connection,
    data_dir: Path, tenant_id: str, job_id: str,
    tables: dict[str, list[dict[str, Any]]],
    *, fmt: str, include_artifacts: bool,
    settings: Any | None = None,
) -> str:
    barrier.assert_writes_allowed(conn, tenant_id=tenant_id)
    store = _export_storage(
        conn, tenant_id=tenant_id, data_dir=data_dir, settings=settings,
    )
    counts = {name: len(items) for name, items in tables.items()}
    manifest = {
        "jobId": job_id,
        "tenantId": tenant_id,
        "format": fmt,
        "includeArtifacts": include_artifacts,
        "counts": counts,
        "piiRedacted": True,
        "piiSummary": pii.summarize_pii(tables),
        "createdAt": _now(),
    }
    manifest_bytes = (
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    manifest_key = _export_key(tenant_id, job_id, "manifest.json")
    store.put(manifest_key, manifest_bytes)
    if fmt == "json":
        data_key = _export_key(tenant_id, job_id, "export.json")
        data = (
            json.dumps(
                {"tables": tables, "counts": counts},
                ensure_ascii=False, indent=2,
            ) + "\n"
        ).encode("utf-8")
    else:
        data_key = _export_key(tenant_id, job_id, "export.jsonl")
        buffer = io.StringIO()
        for name, items in tables.items():
            for item in items:
                buffer.write(json.dumps(
                    {"type": name, "data": item}, ensure_ascii=False,
                    separators=(",", ":"),
                ) + "\n")
        data = buffer.getvalue().encode("utf-8")
    store.put(data_key, data)
    outbox.record_change(
        conn,
        tenant_id=tenant_id,
        category="exports",
        key=manifest_key,
        action="upsert",
        size=len(manifest_bytes),
        sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        source="export.write",
    )
    outbox.record_change(
        conn,
        tenant_id=tenant_id,
        category="exports",
        key=data_key,
        action="upsert",
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        source="export.write",
    )
    return _export_ref(store, data_key)


def _export_user(
    conn: sqlite3.Connection, job: sqlite3.Row, scope: dict[str, Any],
    data_dir: Path,
) -> str:
    tenant_id = str(job["tenant_id"])
    user_id = str(job["user_id"] or scope.get("userId") or "")
    if not user_id:
        raise AppError("VALIDATION_FAILED", details={"userId": "required"})
    raw = _user_data(
        conn, tenant_id, user_id, bool(scope.get("includeArtifacts", True))
    )
    tables = {
        name: [_sanitize_row(item) for item in items]
        for name, items in raw.items()
    }
    return _write_export(
        conn, data_dir, tenant_id, str(job["job_id"]), tables,
        fmt=str(scope.get("format") or "jsonl"),
        include_artifacts=bool(scope.get("includeArtifacts", True)),
    )


def _sanitize_row(row: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in row.items():
        if key in _SENSITIVE_EXPORT_COLUMNS:
            clean[key] = "[redacted]"
        elif isinstance(value, (bytes, bytearray, memoryview)):
            clean[key] = f"<binary {len(value)} bytes omitted>"
        else:
            clean[key] = pii.redact_pii(value)
    return clean


def _tenant_data(conn: sqlite3.Connection, tenant_id: str) -> dict[str, list[dict[str, Any]]]:
    return {
        name: [
            _sanitize_row(row) for row in _rows(
                conn, f'SELECT * FROM "{name}" WHERE tenant_id = ?', [tenant_id]
            )
        ]
        for name in TENANT_EXPORT_TABLES
    }


def _tenant_tables(conn: sqlite3.Connection) -> list[str]:
    from polyopus.platform.db.dialect import list_tables, table_columns

    out: list[str] = []
    for name in list_tables(conn):
        if "tenant_id" in table_columns(conn, name):
            out.append(name)
    return out


def _remove_tree_within(root: Path, target: Path) -> None:
    root_resolved = root.resolve()
    target_resolved = target.resolve()
    if (
        target_resolved == root_resolved
        or not target_resolved.is_relative_to(root_resolved)
    ):
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "unsafe_purge_path"},
        )
    if target_resolved.is_dir():
        shutil.rmtree(target_resolved)
    elif target_resolved.exists():
        target_resolved.unlink()


def _cleanup_tenant_files(
    *,
    data_dir: Path, workspace_dir: Path | None, tenant_id: str,
    backend_ids: list[str],
) -> None:
    exports_root = (Path(data_dir) / "exports").resolve()
    _remove_tree_within(exports_root, exports_root / _safe(tenant_id))
    cache_root = (Path(data_dir) / "storage-cache").resolve()
    for backend_id in backend_ids:
        _remove_tree_within(cache_root, cache_root / backend_id)
    if workspace_dir is not None:
        tenants_root = (Path(workspace_dir) / "tenants").resolve()
        _remove_tree_within(tenants_root, tenants_root / tenant_id)


def _purge_tenant(
    conn: sqlite3.Connection, job: sqlite3.Row, scope: dict[str, Any],
    data_dir: Path, *, workspace_dir: Path | None = None,
) -> str:
    target = str(scope.get("tenantId") or "")
    if not target:
        raise AppError("VALIDATION_FAILED", details={"tenantId": "required"})
    barrier.assert_writes_allowed(conn, tenant_id=str(job["tenant_id"]))
    # 1. Export first: nothing is deleted until the evidence file exists.
    tables = _tenant_data(conn, target)
    storage_ref = _write_export(
        conn, data_dir, str(job["tenant_id"]), str(job["job_id"]), tables,
        fmt="jsonl", include_artifacts=True,
    )
    user_ids = [
        str(row[0]) for row in conn.execute(
            "SELECT user_id FROM users WHERE tenant_id = ?", (target,)
        ).fetchall()
    ]
    kb_ids = [
        str(row[0]) for row in conn.execute(
            "SELECT kb_id FROM knowledge_bases WHERE tenant_id = ?", (target,)
        ).fetchall()
    ]
    plugin_ids = [
        str(row[0]) for row in conn.execute(
            "SELECT plugin_id FROM plugins WHERE tenant_id = ?", (target,)
        ).fetchall()
    ]
    backend_ids = [
        str(row[0]) for row in conn.execute(
            "SELECT backend_id FROM storage_backends WHERE tenant_id = ?",
            (target,),
        ).fetchall()
    ]
    group_ids = [
        str(row[0]) for row in conn.execute(
            "SELECT group_id FROM groups WHERE tenant_id = ?", (target,)
        ).fetchall()
    ]
    # 2. Remove tenant-owned files before touching the database so a failed
    #    cleanup leaves the tenant intact and retryable.
    target_exports = _export_storage(
        conn, tenant_id=target, data_dir=data_dir,
    )
    if isinstance(target_exports, S3BlobStorage):
        for key in target_exports.list(_safe(target)):
            outbox.record_change(
                conn, tenant_id=target, category="exports", key=key,
                action="delete", source="tenant.purge",
            )
            target_exports.delete(key)
    export_root = (Path(data_dir) / "exports").resolve()
    local_exports = export_root / _safe(target)
    if local_exports.is_dir():
        for path in sorted(local_exports.rglob("*")):
            if path.is_file():
                outbox.record_change(
                    conn, tenant_id=target, category="exports",
                    key=path.relative_to(export_root).as_posix(),
                    action="delete", source="tenant.purge",
                )
    if workspace_dir is not None:
        ws_root = Path(workspace_dir).resolve()
        tenant_ws = ws_root / "tenants" / target
        if tenant_ws.is_dir():
            for path in sorted(tenant_ws.rglob("*")):
                if path.is_file():
                    outbox.record_change(
                        conn, tenant_id=target, category="workspace",
                        key=path.relative_to(ws_root).as_posix(),
                        action="delete", source="tenant.purge",
                    )
    _cleanup_tenant_files(
        data_dir=data_dir, workspace_dir=workspace_dir, tenant_id=target,
        backend_ids=backend_ids,
    )
    now = _now()
    # 3. Soft delete in a separate committed step.
    conn.execute(
        "UPDATE users SET deleted_at = ?, status = 'disabled', updated_at = ? "
        "WHERE tenant_id = ?", (now, now, target),
    )
    conn.execute(
        "UPDATE threads SET deleted_at = ?, status = 'deleted', updated_at = ? "
        "WHERE tenant_id = ?", (now, now, target),
    )
    conn.commit()
    # 4. Rows without tenant_id but keyed by target users/groups/resources.
    if user_ids:
        place = _in(user_ids)
        conn.execute(f"DELETE FROM user_mfa WHERE user_id IN ({place})", user_ids)
        conn.execute(f"DELETE FROM user_roles WHERE user_id IN ({place})", user_ids)
    if group_ids:
        place = _in(group_ids)
        conn.execute(
            f"DELETE FROM group_members WHERE group_id IN ({place})", group_ids,
        )
    if kb_ids:
        place = _in(kb_ids)
        conn.execute(
            f"DELETE FROM knowledge_acl WHERE kb_id IN ({place})", kb_ids,
        )
        from polyopus.platform.db.dialect import list_tables

        existing = {
            name for name in list_tables(conn)
            if name.startswith("kb_chunks_fts_") or name.startswith("kb_vec_")
        }
        for kb_id in kb_ids:
            for table in (
                f"kb_chunks_fts_{kb_id}", f"kb_vec_{kb_id}",
            ):
                if table in existing:
                    quoted = table.replace('"', '""')
                    conn.execute(f'DROP TABLE IF EXISTS "{quoted}"')
    for plugin_id in plugin_ids:
        keys = [
            str(row[0]) for row in conn.execute(
                "SELECT tool_key FROM tools WHERE source = 'plugin'"
                " AND json_extract(spec_json, '$.pluginId') = ?",
                (plugin_id,),
            ).fetchall()
        ]
        for key in keys:
            conn.execute("DELETE FROM tool_settings WHERE tool_key = ?", (key,))
            conn.execute("DELETE FROM tools WHERE tool_key = ?", (key,))
    # 5. Business/event/object rows, then the tenant itself.
    for name in _tenant_tables(conn):
        if name in ("audit_log", "data_jobs", "tenants"):
            continue
        conn.execute(f'DELETE FROM "{name}" WHERE tenant_id = ?', (target,))
    conn.execute(
        "DELETE FROM plugin_signatures WHERE plugin_id NOT IN"
        " (SELECT plugin_id FROM plugins)"
    )
    conn.execute("DELETE FROM tenants WHERE tenant_id = ?", (target,))
    conn.commit()
    # 6. Audit rows survive anonymized (docs/31: never physically delete).
    audit.anonymize_tenant(conn, target)
    return storage_ref

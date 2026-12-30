"""Flood-impact report library, extraction runs and output file service."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, cast

from polyopus.domains.reports import extractor, parser, render, review, template
from polyopus.domains.reports.storage import report_key, report_storage
from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.storage import sha256_file

RUN_QUEUE = "report.extract"
_MEDIA_TYPES = {
    "md": "text/markdown; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "json": "application/json; charset=utf-8",
}


def _now() -> int:
    return int(time.time())


def _row(row: Any) -> dict[str, Any]:
    return dict(row) if row is not None else {}


def _clean_filename(raw: str) -> str:
    name = str(raw or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    name = "".join(ch for ch in name if ch >= " " and ch != "\x7f")
    return name[:200] or "report"


def _report_view(row: Any, *, latest_run: dict[str, Any] | None = None) -> dict[str, Any]:
    data = _row(row)
    out: dict[str, Any] = {
        "reportId": str(data.get("report_id") or ""),
        "filename": str(data.get("filename") or ""),
        "mime": str(data.get("mime") or ""),
        "size": int(data.get("size") or 0),
        "sha256": str(data.get("sha256") or ""),
        "pageCount": int(data.get("page_count") or 0),
        "parseStatus": str(data.get("parse_status") or "stored"),
        "parseError": str(data.get("parse_error") or ""),
        "attachmentId": str(data.get("attachment_id") or ""),
        "threadId": str(data.get("thread_id") or ""),
        "kbId": str(data.get("kb_id") or ""),
        "createdBy": str(data.get("created_by") or ""),
        "createdAt": int(data.get("created_at") or 0),
        "updatedAt": int(data.get("updated_at") or 0),
    }
    if latest_run is not None:
        out["latestRun"] = _run_summary(latest_run)
    return out


def _run_summary(row: Any) -> dict[str, Any]:
    data = _row(row)
    def parsed(raw: Any, fallback: Any) -> Any:
        try:
            value = json.loads(str(raw or ""))
        except (TypeError, ValueError):
            return fallback
        return value if isinstance(value, type(fallback)) else fallback

    parsed_params = parsed(data.get("params_json"), {})
    if not isinstance(parsed_params, dict):
        parsed_params = {}
    return {
        "runId": str(data.get("run_id") or ""),
        "reportId": str(data.get("report_id") or ""),
        "jobId": str(data.get("job_id") or ""),
        "status": str(data.get("status") or "queued"),
        "stage": str(data.get("stage") or "queued"),
        "progress": float(data.get("progress") or 0),
        "templateId": str(data.get("template_id") or ""),
        "modelHint": str(data.get("model_hint") or ""),
        "provider": str(data.get("provider") or ""),
        "model": str(data.get("model") or ""),
        "requestedModel": str(data.get("requested_model") or ""),
        "cacheKey": str(data.get("cache_key") or ""),
        "params": parsed_params,
        "budget": (
            parsed_params.get("budget")
            if isinstance(parsed_params.get("budget"), dict) else {}
        ),
        "retryOf": str(parsed_params.get("retryOf") or "") or None,
        "groupStatuses": parsed(data.get("group_status_json"), []),
        "coverage": parsed(data.get("coverage_json"), {}),
        "review": parsed(data.get("review_json"), {}),
        "errorCode": str(data.get("error_code") or ""),
        "errorText": str(data.get("error_text") or ""),
        "createdAt": int(data.get("created_at") or 0),
        "updatedAt": int(data.get("updated_at") or 0),
        "finishedAt": data.get("finished_at"),
    }


def _download_stem(raw: str) -> str:
    name = Path(str(raw or "")).stem or "report"
    clean = "".join(
        ch for ch in name if ch >= " " and ch not in r'\/:*?"<>|'
    ).strip()[:80]
    return clean or "report"


def _run_usage(
    conn: sqlite3.Connection, tenant_id: str, run_id: str,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT COUNT(*) AS calls,"
        " COALESCE(SUM(input_tokens + output_tokens), 0) AS tokens,"
        " COALESCE(SUM(cost_micros), 0) AS cost"
        " FROM usage_ledger"
        " WHERE tenant_id = ? AND run_id = ? AND source = 'report'",
        (tenant_id, run_id),
    ).fetchone()
    return {
        "calls": int(row["calls"] or 0) if row is not None else 0,
        "tokens": int(row["tokens"] or 0) if row is not None else 0,
        "costMicros": int(row["cost"] or 0) if row is not None else 0,
    }


def _run_view(row: Any) -> dict[str, Any]:
    data = _row(row)
    out = _run_summary(data)
    status = str(data.get("status") or "")
    run_id = str(data.get("run_id") or "")
    files: list[dict[str, Any]] = []
    if status in ("done", "partial", "failed"):
        stem = _download_stem(str(data.get("filename") or data.get("report_id") or "report") or "report")
        for fmt, label in (("md", "Markdown"), ("docx", "DOCX"), ("json", "JSON")):
            key = data.get(
                {"md": "markdown_key", "docx": "docx_key", "json": "json_key"}[fmt]
            )
            if not key:
                continue
            ext = fmt
            files.append({
                "format": fmt,
                "label": label,
                "filename": f"{stem}.{ext}",
                "url": f"/api/v1/reports/extractions/{run_id}/download?format={fmt}",
            })
    out["files"] = files
    out["hasResult"] = (
        status in ("done", "partial", "failed")
        and bool(data.get("result_json"))
    )
    return out


def _latest_run(
    conn: sqlite3.Connection, tenant_id: str, report_id: str,
    *, user_id: str | None = None,
) -> dict[str, Any] | None:
    sql = (
        "SELECT * FROM report_extraction_runs"
        " WHERE tenant_id = ? AND report_id = ?"
    )
    params: list[Any] = [tenant_id, report_id]
    if user_id:
        sql += " AND created_by = ?"
        params.append(user_id)
    sql += " ORDER BY id DESC LIMIT 1"
    row = conn.execute(sql, tuple(params)).fetchone()
    return _row(row) if row is not None else None


def reconcile_runs(
    conn: sqlite3.Connection,
    *,
    tenant_id: str | None = None,
    report_id: str | None = None,
    now: int | None = None,
) -> dict[str, int]:
    """P1-09: reconcile active report runs against their durable job.

    Expired worker leases are first settled by JobRuntime, then queued/running
    extraction runs mirror the resulting job state. This makes cancellation,
    worker crashes and lost jobs visible instead of leaving runs stuck active.
    """
    from polyopus.platform.jobs import JobRuntime

    try:
        JobRuntime(conn).reconcile_expired(now=now)
    except Exception:  # noqa: BLE001 - reconciliation is best effort
        return {"checked": 0, "updated": 0, "errors": 1}
    sql = (
        "SELECT r.run_id, r.status, r.job_id, j.status AS job_status,"
        " j.error_code AS job_error_code, j.error_text AS job_error_text"
        " FROM report_extraction_runs r"
        " LEFT JOIN jobs j ON j.job_id = r.job_id"
        " WHERE r.status IN ('queued', 'running')"
    )
    params: list[Any] = []
    if tenant_id:
        sql += " AND r.tenant_id = ?"
        params.append(tenant_id)
    if report_id:
        sql += " AND r.report_id = ?"
        params.append(report_id)
    rows = conn.execute(sql, tuple(params)).fetchall()
    checked = 0
    updated = 0
    for row in rows:
        checked += 1
        run_id = str(row["run_id"])
        job_id = str(row["job_id"] or "")
        job_status = str(row["job_status"] or "")
        run_status = str(row["status"] or "")
        updates: dict[str, Any] | None = None
        if not job_id or not job_status:
            updates = {
                "status": "failed", "stage": "failed",
                "error_code": "JOB_LOST",
                "error_text": "提取作业不存在或已丢失，请重新发起",
                "finished": True,
            }
        elif job_status == "cancelled":
            updates = {
                "status": "cancelled", "stage": "cancelled",
                "error_code": "cancelled",
                "error_text": str(row["job_error_text"] or "已取消"),
                "finished": True,
            }
        elif job_status in ("dead", "failed"):
            updates = {
                "status": "failed", "stage": "failed",
                "error_code": str(row["job_error_code"] or "JOB_FAILED")[:80],
                "error_text": str(row["job_error_text"] or "提取作业失败"),
                "finished": True,
            }
        elif job_status == "done":
            updates = {
                "status": "failed", "stage": "failed",
                "error_code": "RESULT_MISSING",
                "error_text": "作业已完成但提取结果未落库，请重新发起",
                "finished": True,
            }
        elif job_status == "pending" and run_status != "queued":
            updates = {
                "status": "queued", "stage": "queued", "progress": 0.0,
            }
        elif job_status == "running" and run_status != "running":
            updates = {"status": "running", "stage": "running"}
        if updates is not None:
            _set_run(
                conn, run_id,
                status=str(updates["status"]),
                stage=str(updates["stage"]),
                progress=(
                    float(updates["progress"])
                    if "progress" in updates else None
                ),
                error_code=(
                    str(updates["error_code"])
                    if "error_code" in updates else None
                ),
                error_text=(
                    str(updates["error_text"])
                    if "error_text" in updates else None
                ),
                finished=bool(updates.get("finished")),
            )
            updated += 1
    return {"checked": checked, "updated": updated, "errors": 0}


def upload_report(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str,
    filename: str,
    mime: str,
    source_path: Path,
    data_dir: Path | str,
    settings: Any | None = None,
    attachment_id: str = "",
    thread_id: str = "",
    kb_id: str = "",
) -> dict[str, Any]:
    source = Path(source_path)
    if not source.is_file():
        raise AppError("VALIDATION_FAILED", details={"field": "file"})
    clean = _clean_filename(filename)
    suffix = Path(clean).suffix.lower()
    if suffix not in (".pdf", ".docx", ".md", ".markdown", ".txt"):
        raise AppError(
            "KB_UNSUPPORTED_TYPE",
            details={"filename": clean, "supported": [".pdf", ".docx", ".md", ".txt"]},
        )
    size = source.stat().st_size
    if size <= 0:
        raise AppError("VALIDATION_FAILED", details={"field": "file", "reason": "empty"})
    sha = sha256_file(source)
    report_id = "rp_" + secrets.token_hex(8)
    storage = report_storage(
        conn, tenant_id=tenant_id, data_dir=data_dir, settings=settings,
    )
    key = report_key(tenant_id, report_id, "source" + suffix)
    storage.put_file(key, source)
    now = _now()
    with transaction(conn):
        conn.execute(
            "INSERT INTO report_documents"
            " (tenant_id, report_id, filename, mime, size, sha256, storage_key,"
            "  page_count, parse_status, parse_error, parsed_key, attachment_id,"
            "  thread_id, kb_id, created_by, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 0, 'stored', '', '', ?, ?, ?, ?, ?, ?)",
            (
                tenant_id, report_id, clean, mime or "", size, sha, key,
                attachment_id, thread_id, kb_id, user_id, now, now,
            ),
        )
        from polyopus.domains.documents import service as document_service

        document = document_service.ensure_document(
            conn,
            tenant_id=tenant_id,
            sha256=sha,
            size=size,
            mime=mime or "",
            filename=clean,
            blob_kind="exports",
            blob_key=key,
            created_by=user_id,
        )
        document_service.link_reference(
            conn, tenant_id=tenant_id,
            document_id=str(document["documentId"]),
            kind="report", view_id=report_id,
            filename=clean,
            metadata={
                "mime": mime or "",
                "size": size,
                "attachmentId": attachment_id,
                "threadId": thread_id,
                "storageKey": key,
            },
        )
    row = conn.execute(
        "SELECT * FROM report_documents WHERE tenant_id = ? AND report_id = ?",
        (tenant_id, report_id),
    ).fetchone()
    out = _report_view(row)
    out["documentId"] = str(document["documentId"])
    return out


def list_reports(
    conn: sqlite3.Connection,
    *, tenant_id: str, user_id: str | None = None, limit: int = 100,
) -> list[dict[str, Any]]:
    reconcile_runs(conn, tenant_id=tenant_id)
    sql = "SELECT * FROM report_documents WHERE tenant_id = ?"
    params: list[Any] = [tenant_id]
    if user_id:
        sql += " AND created_by = ?"
        params.append(user_id)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(max(1, min(500, int(limit))))
    rows = conn.execute(sql, tuple(params)).fetchall()
    from polyopus.domains.documents import service as document_service

    out: list[dict[str, Any]] = []
    for row in rows:
        data = _row(row)
        report_id = str(data.get("report_id") or "")
        latest = _latest_run(
            conn, tenant_id, report_id, user_id=user_id,
        )
        view = _report_view(data, latest_run=latest)
        document_id = document_service.document_id_for_view(
            conn, tenant_id=tenant_id, kind="report", view_id=report_id,
        )
        if document_id:
            view["documentId"] = document_id
        out.append(view)
    return out


def get_report(
    conn: sqlite3.Connection,
    *, tenant_id: str, report_id: str, user_id: str | None = None,
) -> dict[str, Any]:
    sql = "SELECT * FROM report_documents WHERE tenant_id = ? AND report_id = ?"
    params: list[Any] = [tenant_id, report_id]
    if user_id:
        sql += " AND created_by = ?"
        params.append(user_id)
    row = conn.execute(sql, tuple(params)).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"reportId": report_id})
    reconcile_runs(conn, tenant_id=tenant_id, report_id=report_id)
    data = _row(row)
    latest = _latest_run(conn, tenant_id, report_id, user_id=user_id)
    out = _report_view(data, latest_run=latest)
    from polyopus.domains.documents import service as document_service

    document_id = document_service.document_id_for_view(
        conn, tenant_id=tenant_id, kind="report", view_id=report_id,
    )
    if document_id:
        out["documentId"] = document_id
    runs_sql = (
        "SELECT * FROM report_extraction_runs"
        " WHERE tenant_id = ? AND report_id = ?"
    )
    run_params: list[Any] = [tenant_id, report_id]
    if user_id:
        runs_sql += " AND created_by = ?"
        run_params.append(user_id)
    runs_sql += " ORDER BY id DESC LIMIT 20"
    out["runs"] = [
        _run_summary(item)
        for item in conn.execute(runs_sql, tuple(run_params)).fetchall()
    ]
    return out


def source_path(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    report_id: str,
    data_dir: Path | str,
    settings: Any | None = None,
    user_id: str | None = None,
) -> tuple[Path, str, str]:
    report = get_report(
        conn, tenant_id=tenant_id, report_id=report_id, user_id=user_id,
    )
    sql = "SELECT * FROM report_documents WHERE tenant_id = ? AND report_id = ?"
    params: list[Any] = [tenant_id, report_id]
    if user_id:
        sql += " AND created_by = ?"
        params.append(user_id)
    row = conn.execute(sql, tuple(params)).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"reportId": report_id})
    key = str(_row(row).get("storage_key") or "")
    if not key:
        raise AppError("NOT_FOUND", details={"reportId": report_id})
    storage = report_storage(
        conn, tenant_id=tenant_id, data_dir=data_dir, settings=settings,
    )
    return storage.materialize(key), str(report.get("filename") or "report"), str(
        report.get("mime") or "application/octet-stream"
    )


def create_extraction(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    report_id: str,
    user_id: str,
    template_id: str = template.TEMPLATE_ID,
    model_hint: str = "",
    force: bool = False,
    retry_of: str | None = None,
) -> dict[str, Any]:
    report = get_report(
        conn, tenant_id=tenant_id, report_id=report_id, user_id=user_id,
    )
    if retry_of:
        previous = conn.execute(
            "SELECT * FROM report_extraction_runs"
            " WHERE tenant_id = ? AND run_id = ?",
            (tenant_id, retry_of),
        ).fetchone()
        if previous is None or str(previous["report_id"]) != report_id:
            raise AppError("NOT_FOUND", details={"runId": retry_of})
        if str(previous["status"] or "") not in ("partial", "failed"):
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": "retryOf",
                    "reason": "retry_requires_partial_or_failed",
                },
            )
    template_snapshot = template.load_template(template_id)
    thread_model = ""
    thread_agent = ""
    thread_id = str(report.get("threadId") or report.get("thread_id") or "")
    if thread_id:
        thread_row = conn.execute(
            "SELECT agent_id, settings_json FROM threads"
            " WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        ).fetchone()
        if thread_row is not None:
            thread_agent = str(thread_row["agent_id"] or "")
            try:
                settings = json.loads(str(thread_row["settings_json"] or "{}"))
            except (TypeError, ValueError):
                settings = {}
            if isinstance(settings, dict):
                thread_model = str(settings.get("model") or "").strip()

    def active_run() -> sqlite3.Row | None:
        return cast(sqlite3.Row | None, conn.execute(
            "SELECT * FROM report_extraction_runs"
            " WHERE tenant_id = ? AND report_id = ?"
            " AND status IN ('queued', 'running')"
            " ORDER BY id DESC LIMIT 1",
            (tenant_id, report_id),
        ).fetchone())

    def latest_run() -> sqlite3.Row | None:
        return cast(sqlite3.Row | None, conn.execute(
            "SELECT * FROM report_extraction_runs"
            " WHERE tenant_id = ? AND report_id = ?"
            " ORDER BY id DESC LIMIT 1",
            (tenant_id, report_id),
        ).fetchone())

    effective_force = force or bool(retry_of)
    latest = latest_run()
    if latest is not None and not effective_force:
        # Default creation is idempotent per report; rerunning requires the
        # explicit force flag (even when the previous run is terminal).
        return _run_view(latest)
    existing = active_run()
    if existing is not None:
        return _run_view(existing)
    run_id = "rx_" + secrets.token_hex(8)
    now = _now()
    from polyopus.domains.models.router import ModelRouter
    from polyopus.domains.usage import quota as quota_service
    from polyopus.platform.jobs import JobRuntime

    requested_hint = model_hint.strip() or thread_model
    resolved = ModelRouter(conn, tenant_id=tenant_id).resolve(
        requested_hint or None,
    )
    effective_model = str(resolved.model or "")
    provider_id = str(resolved.provider_id or "")
    requested_model = requested_hint or effective_model
    violation = quota_service.check(
        conn, tenant_id=tenant_id, user_id=user_id,
        model=effective_model, agent_id=thread_agent or None,
    )
    if violation is not None:
        raise AppError(
            "EXPERT_ACCESS_DENIED" if violation.denied else "QUOTA_EXCEEDED",
            details=violation.details(),
        )
    template_hash = hashlib.sha256(
        json.dumps(
            template_snapshot, sort_keys=True, ensure_ascii=False,
        ).encode(),
    ).hexdigest()
    from polyopus.config import load_settings

    runtime_settings = load_settings()
    budget = {
        "maxCalls": int(
            getattr(runtime_settings, "report_run_max_calls", 200) or 0
        ),
        "maxTokens": int(
            getattr(runtime_settings, "report_run_max_tokens", 1_000_000) or 0
        ),
        "maxCostMicros": int(
            getattr(runtime_settings, "report_run_max_cost_micros", 0) or 0
        ),
        "maxSeconds": float(
            getattr(runtime_settings, "report_run_max_seconds", 1800.0) or 0
        ),
    }
    params_json = json.dumps({
        "template": template_snapshot,
        "templateId": template_id,
        "templateHash": template_hash,
        "modelHint": model_hint,
        "sessionModel": thread_model,
        "temperature": 0.1,
        "responseFormat": "json_object",
        "maxOutputTokens": int(
            getattr(resolved.caps, "max_output_tokens", 4096) or 4096
        ),
        "budget": budget,
        **({"retryOf": retry_of} if retry_of else {}),
    }, ensure_ascii=False, default=str)
    runtime = JobRuntime(conn)
    try:
        with transaction(conn):
            # The run row, its job, and the run->job link commit together.
            # The partial unique index is the cross-worker arbiter when two
            # callers both pass the fast active_run() check above.
            latest = latest_run()
            if latest is not None and not effective_force:
                return _run_view(latest)
            existing = active_run()
            if existing is not None:
                return _run_view(existing)
            conn.execute(
                "INSERT INTO report_extraction_runs"
                " (tenant_id, run_id, report_id, job_id, template_id, model_hint,"
                "  status, stage, progress, created_by, provider, model,"
                "  requested_model, params_json, created_at, updated_at)"
                " VALUES (?, ?, ?, '', ?, ?, 'queued', 'queued', 0, ?, ?, ?,"
                "  ?, ?, ?, ?)",
                (
                    tenant_id, run_id, report_id, template_id, model_hint,
                    user_id, provider_id, effective_model, requested_model,
                    params_json, now, now,
                ),
            )
            job = runtime.enqueue(
                RUN_QUEUE,
                {
                    "runId": run_id,
                    "reportId": report_id,
                    "tenantId": tenant_id,
                    "templateId": template_id,
                    "modelHint": model_hint,
                },
                tenant_id=tenant_id,
                kind="report.extract",
                idempotency_key=run_id,
                max_attempts=1,
            )
            conn.execute(
                "UPDATE report_extraction_runs SET job_id = ?, updated_at = ?"
                " WHERE tenant_id = ? AND run_id = ?",
                (job.job_id, _now(), tenant_id, run_id),
            )
            from polyopus.domains.audit import service as audit_service

            audit_service.record(
                conn,
                action=(
                    "report.extract.retry" if retry_of
                    else "report.extract.force" if effective_force
                    else "report.extract.submit"
                ),
                result="ok",
                tenant_id=tenant_id,
                actor_id=user_id,
                resource_type="report",
                resource_id=report_id,
                detail={
                    "runId": run_id,
                    "templateId": template_id,
                    "provider": provider_id,
                    "model": effective_model,
                    "requestedModel": requested_model,
                    "force": force,
                    "retryOf": retry_of,
                },
            )
    except Exception:
        active = active_run() or latest_run()
        if active is not None:
            return _run_view(active)
        raise
    row = conn.execute(
        "SELECT * FROM report_extraction_runs WHERE tenant_id = ? AND run_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    return _run_view(row)


def cancel_extraction(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    run_id: str,
    user_id: str,
) -> dict[str, Any]:
    """P1-09: cooperatively cancel a queued/running extraction run."""
    sql = (
        "SELECT * FROM report_extraction_runs"
        " WHERE tenant_id = ? AND run_id = ?"
    )
    params: list[Any] = [tenant_id, run_id]
    if user_id:
        sql += " AND created_by = ?"
        params.append(user_id)
    row = conn.execute(sql, tuple(params)).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    status = str(row["status"] or "")
    if status == "cancelled":
        return _run_view(row)
    if status not in ("queued", "running"):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "runId", "reason": "not_active"},
        )
    job_id = str(row["job_id"] or "")
    if job_id:
        from polyopus.platform.jobs import JobRuntime

        JobRuntime(conn).cancel(
            job_id, tenant_id=tenant_id, reason="cancelled by user",
        )
    _set_run(
        conn, run_id,
        status="cancelled", stage="cancelled",
        error_code="cancelled", error_text="用户取消",
        finished=True,
    )
    from polyopus.domains.audit import service as audit_service

    audit_service.record(
        conn,
        action="report.extract.cancel",
        result="ok",
        tenant_id=tenant_id,
        actor_id=user_id,
        resource_type="report",
        resource_id=str(row["report_id"] or ""),
        detail={"runId": run_id, "jobId": job_id},
    )
    refreshed = conn.execute(
        "SELECT * FROM report_extraction_runs WHERE tenant_id = ? AND run_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    return _run_view(refreshed)


def list_extractions(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    report_id: str | None = None,
    user_id: str | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    reconcile_runs(conn, tenant_id=tenant_id, report_id=report_id)
    sql = "SELECT * FROM report_extraction_runs WHERE tenant_id = ?"
    params: list[Any] = [tenant_id]
    if user_id:
        sql += " AND created_by = ?"
        params.append(user_id)
    if report_id:
        sql += " AND report_id = ?"
        params.append(report_id)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(500, int(limit))))
    return [_run_summary(row) for row in conn.execute(sql, tuple(params)).fetchall()]


def get_extraction(
    conn: sqlite3.Connection,
    *, tenant_id: str, run_id: str, user_id: str | None = None,
) -> dict[str, Any]:
    reconcile_runs(conn, tenant_id=tenant_id)
    sql = (
        "SELECT * FROM report_extraction_runs"
        " WHERE tenant_id = ? AND run_id = ?"
    )
    params: list[Any] = [tenant_id, run_id]
    if user_id:
        sql += " AND created_by = ?"
        params.append(user_id)
    row = conn.execute(sql, tuple(params)).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    data = _row(row)
    report_row = conn.execute(
        "SELECT filename FROM report_documents WHERE tenant_id = ? AND report_id = ?",
        (tenant_id, str(data.get("report_id") or "")),
    ).fetchone()
    if report_row is not None:
        data["filename"] = str(_row(report_row).get("filename") or "")
    view = _run_view(data)
    view["usage"] = _run_usage(conn, tenant_id, run_id)
    return view


def extraction_result(
    conn: sqlite3.Connection,
    *, tenant_id: str, run_id: str, user_id: str | None = None,
) -> dict[str, Any]:
    sql = (
        "SELECT result_json FROM report_extraction_runs"
        " WHERE tenant_id = ? AND run_id = ?"
    )
    params: list[Any] = [tenant_id, run_id]
    if user_id:
        sql += " AND created_by = ?"
        params.append(user_id)
    row = conn.execute(sql, tuple(params)).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    raw = str(_row(row).get("result_json") or "")
    if not raw:
        raise AppError("NOT_FOUND", details={"runId": run_id, "reason": "not_ready"})
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise AppError("NOT_FOUND", details={"runId": run_id, "reason": "not_ready"}) from exc
    return parsed if isinstance(parsed, dict) else {"结果": parsed}


def run_file(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    run_id: str,
    fmt: str,
    data_dir: Path | str,
    settings: Any | None = None,
    user_id: str | None = None,
) -> tuple[Path, str, str]:
    clean_fmt = str(fmt or "md").lower()
    if clean_fmt in ("markdown", "md"):
        clean_fmt = "md"
    elif clean_fmt in ("doc", "docx", "word"):
        clean_fmt = "docx"
    elif clean_fmt != "json":
        raise AppError("VALIDATION_FAILED", details={"field": "format"})
    sql = (
        "SELECT r.*, d.filename AS report_filename FROM report_extraction_runs r"
        " LEFT JOIN report_documents d"
        " ON d.tenant_id = r.tenant_id AND d.report_id = r.report_id"
        " WHERE r.tenant_id = ? AND r.run_id = ?"
    )
    params: list[Any] = [tenant_id, run_id]
    if user_id:
        sql += " AND r.created_by = ?"
        params.append(user_id)
    row = conn.execute(sql, tuple(params)).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    data = _row(row)
    if str(data.get("status") or "") not in ("done", "partial", "failed"):
        raise AppError("NOT_FOUND", details={"runId": run_id, "reason": "not_ready"})
    key = str(data.get(
        {"md": "markdown_key", "docx": "docx_key", "json": "json_key"}[clean_fmt]
    ) or "")
    if not key:
        raise AppError("NOT_FOUND", details={"runId": run_id, "format": clean_fmt})
    storage = report_storage(
        conn, tenant_id=tenant_id, data_dir=data_dir, settings=settings,
    )
    target = storage.materialize(key)
    stem = _download_stem(
        str(data.get("report_filename") or data.get("report_id") or "report")
    )
    return target, f"{stem}_提取结果.{clean_fmt}", _MEDIA_TYPES[clean_fmt]


def _set_run(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    status: str | None = None,
    stage: str | None = None,
    progress: float | None = None,
    result_json: str | None = None,
    markdown_key: str | None = None,
    docx_key: str | None = None,
    json_key: str | None = None,
    error_code: str | None = None,
    error_text: str | None = None,
    group_status_json: str | None = None,
    coverage_json: str | None = None,
    checkpoint_json: str | None = None,
    finished: bool = False,
) -> None:
    sets: list[str] = ["updated_at = ?"]
    params: list[Any] = [_now()]
    for column, value in (
        ("status", status),
        ("stage", stage),
        ("progress", progress),
        ("result_json", result_json),
        ("markdown_key", markdown_key),
        ("docx_key", docx_key),
        ("json_key", json_key),
        ("error_code", error_code),
        ("error_text", error_text),
        ("group_status_json", group_status_json),
        ("coverage_json", coverage_json),
        ("checkpoint_json", checkpoint_json),
    ):
        if value is not None:
            sets.append(f"{column} = ?")
            params.append(value)
    if finished:
        sets.append("finished_at = ?")
        params.append(_now())
    params.append(run_id)
    with transaction(conn):
        conn.execute(
            "UPDATE report_extraction_runs SET " + ", ".join(sets) + " WHERE run_id = ?",
            tuple(params),
        )


def _link_report_export(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    report_id: str,
    run_id: str,
    fmt: str,
    filename: str,
    data: bytes,
    blob_key: str,
    created_by: str = "",
) -> None:
    """P1-11: link report exports to their own logical Documents."""
    from polyopus.domains.documents import service as document_service

    sha = hashlib.sha256(data).hexdigest()
    document = document_service.ensure_document(
        conn, tenant_id=tenant_id, sha256=sha, size=len(data),
        mime=_MEDIA_TYPES.get(fmt, "application/octet-stream"),
        filename=filename, blob_kind="exports", blob_key=blob_key,
        created_by=created_by,
    )
    document_service.link_reference(
        conn, tenant_id=tenant_id,
        document_id=str(document["documentId"]),
        kind="export", view_id=f"{run_id}:{fmt}",
        filename=filename,
        metadata={
            "reportId": report_id,
            "runId": run_id,
            "format": fmt,
            "storageKey": blob_key,
        },
    )


def run_extraction_job(ctx: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """JobRuntime handler: parse report, run LLM extraction, render outputs."""
    from polyopus.config import load_settings

    conn = ctx.conn
    run_id = str(payload.get("runId") or payload.get("run_id") or "")
    if not run_id:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "payload.runId", "reason": "required"},
        )
    run_row = conn.execute(
        "SELECT * FROM report_extraction_runs WHERE run_id = ?", (run_id,),
    ).fetchone()
    if run_row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    run = _row(run_row)
    tenant_id = str(run.get("tenant_id") or payload.get("tenantId") or "default")
    report_id = str(run.get("report_id") or payload.get("reportId") or "")
    template_id = str(run.get("template_id") or payload.get("templateId") or template.TEMPLATE_ID)
    model_hint = str(run.get("model_hint") or payload.get("modelHint") or "") or None
    frozen_model = str(run.get("model") or model_hint or "") or None
    provider_id = str(run.get("provider") or "") or None
    requested_model = str(run.get("requested_model") or "") or ""
    try:
        run_params = json.loads(str(run.get("params_json") or "{}"))
    except (TypeError, ValueError):
        run_params = {}
    if not isinstance(run_params, dict):
        run_params = {}
    frozen_template = run_params.get("template")
    if not isinstance(frozen_template, dict):
        frozen_template = None
    report_row = conn.execute(
        "SELECT * FROM report_documents WHERE tenant_id = ? AND report_id = ?",
        (tenant_id, report_id),
    ).fetchone()
    if report_row is None:
        raise AppError("NOT_FOUND", details={"reportId": report_id})
    report_data = _row(report_row)
    thread_agent = ""
    report_thread = str(report_data.get("thread_id") or "")
    if report_thread:
        thread_row = conn.execute(
            "SELECT agent_id FROM threads WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, report_thread),
        ).fetchone()
        if thread_row is not None:
            thread_agent = str(thread_row["agent_id"] or "")
    settings = load_settings()
    data_dir = Path(settings.data_dir)
    storage = report_storage(
        conn, tenant_id=tenant_id, data_dir=data_dir, settings=settings,
    )

    _set_run(conn, run_id, status="running", stage="parsing", progress=2)
    ctx.update_result({
        "phase": "running", "runId": run_id, "stage": "parsing", "progress": 2,
    })
    try:
        parsed_key = str(report_data.get("parsed_key") or "")
        parsed: parser.ParsedReport | None = None
        if parsed_key and storage.exists(parsed_key):
            try:
                raw_parsed = json.loads(storage.materialize(parsed_key).read_text(encoding="utf-8"))
                if isinstance(raw_parsed, dict):
                    parsed = parser.ParsedReport.from_dict(raw_parsed)
            except (OSError, ValueError):
                parsed = None
        if parsed is None:
            source_key = str(report_data.get("storage_key") or "")
            if not source_key:
                raise AppError("NOT_FOUND", details={"reportId": report_id})
            source = storage.materialize(source_key)
            parsed = parser.parse_report(
                data=source.read_bytes(),
                filename=str(report_data.get("filename") or "report"),
                mime=str(report_data.get("mime") or ""),
            )
            parsed_key = report_key(tenant_id, report_id, "parsed.json")
            storage.put(
                parsed_key,
                json.dumps(parsed.to_dict(), ensure_ascii=False).encode("utf-8"),
            )
            _link_report_export(
                conn, tenant_id=tenant_id, report_id=report_id,
                run_id=report_id, fmt="parsed",
                filename=f"{report_id}.parsed.json",
                data=json.dumps(
                    parsed.to_dict(), ensure_ascii=False,
                ).encode("utf-8"),
                blob_key=parsed_key,
                created_by=str(run.get("created_by") or ""),
            )
            with transaction(conn):
                conn.execute(
                    "UPDATE report_documents SET page_count = ?, parse_status = 'parsed',"
                    " parse_error = '', parsed_key = ?, updated_at = ?"
                    " WHERE tenant_id = ? AND report_id = ?",
                    (parsed.page_count, parsed_key, _now(), tenant_id, report_id),
                )
        _set_run(conn, run_id, stage="extracting", progress=10)
        ctx.update_result({
            "phase": "running", "runId": run_id, "stage": "extracting", "progress": 10,
        })

        def progress(stage: str, percent: float, detail: str = "") -> None:
            ctx.check_cancelled()
            ctx.heartbeat()
            mapped = 10 + percent * 0.85
            _set_run(conn, run_id, stage=stage, progress=round(mapped, 1))
            ctx.update_result({
                "phase": "running",
                "runId": run_id,
                "stage": stage,
                "progress": round(mapped, 1),
                "detail": detail,
            })

        checkpoint: dict[str, Any] | None = None
        retry_of = str(run_params.get("retryOf") or "")
        if retry_of:
            previous = conn.execute(
                "SELECT checkpoint_json FROM report_extraction_runs"
                " WHERE tenant_id = ? AND run_id = ?",
                (tenant_id, retry_of),
            ).fetchone()
            if previous is not None:
                try:
                    raw_checkpoint = json.loads(
                        str(previous["checkpoint_json"] or "{}")
                    )
                except (TypeError, ValueError):
                    raw_checkpoint = {}
                if isinstance(raw_checkpoint, dict):
                    checkpoint = raw_checkpoint

        result = extractor.extract_report(
            conn,
            tenant_id=tenant_id,
            report=parsed,
            template_id=template_id,
            model_hint=frozen_model,
            template_snapshot=frozen_template,
            provider_id=provider_id,
            run_id=run_id,
            user_id=str(run.get("created_by") or "") or None,
            agent_id=thread_agent or None,
            requested_model=requested_model,
            progress=progress,
            checkpoint=checkpoint,
            on_checkpoint=lambda payload: _set_run(
                conn, run_id,
                checkpoint_json=json.dumps(payload, ensure_ascii=False),
            ),
        )
        result_status = str(result.get("抽取状态") or "done")
        if result_status not in ("done", "partial", "failed"):
            result_status = "partial"
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        markdown_text = render.render_markdown(result, generated_at=stamp)
        docx_bytes = render.render_docx(result, generated_at=stamp)
        json_text = json.dumps(result, ensure_ascii=False, indent=2)
        md_key = report_key(tenant_id, report_id, f"{run_id}/result.md")
        docx_key = report_key(tenant_id, report_id, f"{run_id}/result.docx")
        json_key = report_key(tenant_id, report_id, f"{run_id}/result.json")
        storage.put(md_key, markdown_text.encode("utf-8"))
        storage.put(docx_key, docx_bytes)
        storage.put(json_key, json_text.encode("utf-8"))
        _link_report_export(
            conn, tenant_id=tenant_id, report_id=report_id,
            run_id=run_id, fmt="md", filename=f"{run_id}.md",
            data=markdown_text.encode("utf-8"), blob_key=md_key,
            created_by=str(run.get("created_by") or ""),
        )
        _link_report_export(
            conn, tenant_id=tenant_id, report_id=report_id,
            run_id=run_id, fmt="docx", filename=f"{run_id}.docx",
            data=docx_bytes, blob_key=docx_key,
            created_by=str(run.get("created_by") or ""),
        )
        _link_report_export(
            conn, tenant_id=tenant_id, report_id=report_id,
            run_id=run_id, fmt="json", filename=f"{run_id}.json",
            data=json_text.encode("utf-8"), blob_key=json_key,
            created_by=str(run.get("created_by") or ""),
        )
        _set_run(
            conn,
            run_id,
            status=result_status,
            stage=result_status,
            progress=100,
            result_json=json_text,
            markdown_key=md_key,
            docx_key=docx_key,
            json_key=json_key,
            error_code=(
                "CRITICAL_GROUPS_FAILED"
                if result_status == "failed" else ""
            ),
            error_text=(
                "；".join(str(item) for item in result.get("警告") or [])[:2000]
                if result_status in ("partial", "failed") else ""
            ),
            group_status_json=json.dumps(
                result.get("组状态") or [], ensure_ascii=False,
            ),
            coverage_json=json.dumps(
                result.get("解析覆盖") or {}, ensure_ascii=False,
            ),
            finished=True,
        )
        summary = {
            "phase": result_status,
            "runId": run_id,
            "status": result_status,
            "progress": 100,
            "categories": [str(item.get("编码") or "") for item in result.get("工程大类") or []],
            "warnings": list(result.get("警告") or []),
        }
        ctx.update_result(summary)
        return summary
    except BaseException as exc:
        from polyopus.platform.jobs import JobCancelled, JobLeaseLost

        if isinstance(exc, JobCancelled):
            _set_run(
                conn, run_id,
                status="cancelled", stage="cancelled",
                error_code="cancelled", error_text="用户取消",
                finished=True,
            )
            raise
        if isinstance(exc, JobLeaseLost):
            _set_run(
                conn, run_id,
                status="failed", stage="failed",
                error_code="LEASE_LOST",
                error_text="作业租约已丢失，工作进程不再持有该任务",
                finished=True,
            )
            raise
        code = exc.code if isinstance(exc, AppError) else "INTERNAL_ERROR"
        message = exc.message if isinstance(exc, AppError) else str(exc)
        text = str(message or code)[:2000]
        if isinstance(exc, AppError) and exc.code == "KB_DOC_PARSE_FAILED":
            with transaction(conn):
                conn.execute(
                    "UPDATE report_documents SET parse_status = 'failed', parse_error = ?,"
                    " updated_at = ? WHERE tenant_id = ? AND report_id = ?",
                    (text, _now(), tenant_id, report_id),
                )
        _set_run(
            conn,
            run_id,
            status="failed",
            stage="failed",
            error_code=str(code)[:80],
            error_text=text,
            finished=True,
        )
        raise


def _review_edits(
    conn: sqlite3.Connection, tenant_id: str, run_id: str,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT edit_id, field_key, field_name, action, value, note,"
        " actor_id, before_json, after_json, created_at"
        " FROM report_review_edits"
        " WHERE tenant_id = ? AND run_id = ? ORDER BY id DESC LIMIT 500",
        (tenant_id, run_id),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        data = _row(row)
        out.append({
            "editId": str(data.get("edit_id") or ""),
            "fieldKey": str(data.get("field_key") or ""),
            "fieldName": str(data.get("field_name") or ""),
            "action": str(data.get("action") or ""),
            "value": data.get("value"),
            "note": str(data.get("note") or ""),
            "actorId": str(data.get("actor_id") or ""),
            "before": json.loads(str(data.get("before_json") or "{}")),
            "after": json.loads(str(data.get("after_json") or "{}")),
            "createdAt": int(data.get("created_at") or 0),
        })
    return out


def review_view(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    run_id: str,
    user_id: str | None = None,
) -> dict[str, Any]:
    sql = (
        "SELECT * FROM report_extraction_runs"
        " WHERE tenant_id = ? AND run_id = ?"
    )
    params: list[Any] = [tenant_id, run_id]
    if user_id:
        sql += " AND created_by = ?"
        params.append(user_id)
    row = conn.execute(sql, tuple(params)).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    data = _row(row)
    raw = str(data.get("result_json") or "")
    if not raw:
        raise AppError("NOT_FOUND", details={"runId": run_id, "reason": "not_ready"})
    try:
        result = json.loads(raw)
    except ValueError as exc:
        raise AppError("NOT_FOUND", details={"runId": run_id, "reason": "not_ready"}) from exc
    if not isinstance(result, dict):
        raise AppError("NOT_FOUND", details={"runId": run_id, "reason": "not_ready"})
    try:
        summary = json.loads(str(data.get("review_json") or "{}"))
    except ValueError:
        summary = {}
    return {
        "runId": run_id,
        "review": summary if isinstance(summary, dict) else {},
        "fields": review.list_fields(result),
        "edits": _review_edits(conn, tenant_id, run_id),
        "result": result,
    }


def apply_review(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    run_id: str,
    user_id: str,
    field_key: str,
    action: str,
    value: str | None = None,
    note: str = "",
    data_dir: Path | str,
    settings: Any | None = None,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM report_extraction_runs"
        " WHERE tenant_id = ? AND run_id = ? AND created_by = ?",
        (tenant_id, run_id, user_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    data = _row(row)
    if str(data.get("status") or "") not in ("done", "partial", "failed"):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "runId", "reason": "not_reviewable"},
        )
    try:
        result = json.loads(str(data.get("result_json") or "{}"))
    except ValueError as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "runId", "reason": "no_result"},
        ) from exc
    if not isinstance(result, dict):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "runId", "reason": "no_result"},
        )
    field = review.resolve_field(result, field_key)
    now = _now()
    before, after = review.apply_action(
        field, action=action, value=value, actor_id=user_id,
        note=note, now=now,
    )
    result_json = json.dumps(result, ensure_ascii=False, indent=2)
    report_row = conn.execute(
        "SELECT filename FROM report_documents"
        " WHERE tenant_id = ? AND report_id = ?",
        (tenant_id, str(data.get("report_id") or "")),
    ).fetchone()
    filename = (
        str(report_row["filename"]) if report_row is not None else ""
    )
    if filename and isinstance(result.get("报告信息"), dict):
        result["报告信息"]["文件名"] = filename
        result_json = json.dumps(result, ensure_ascii=False, indent=2)

    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    storage = report_storage(
        conn, tenant_id=tenant_id, data_dir=data_dir, settings=settings,
    )
    md_key = str(data.get("markdown_key") or "") or report_key(
        tenant_id, str(data.get("report_id") or ""), f"{run_id}/result.md",
    )
    docx_key = str(data.get("docx_key") or "") or report_key(
        tenant_id, str(data.get("report_id") or ""), f"{run_id}/result.docx",
    )
    json_key = str(data.get("json_key") or "") or report_key(
        tenant_id, str(data.get("report_id") or ""), f"{run_id}/result.json",
    )
    markdown_bytes = render.render_markdown(
        result, generated_at=stamp,
    ).encode("utf-8")
    review_docx = render.render_docx(result, generated_at=stamp)
    json_bytes = result_json.encode("utf-8")
    storage.put(md_key, markdown_bytes)
    storage.put(docx_key, review_docx)
    storage.put(json_key, json_bytes)
    for fmt, payload, filename, blob_key in (
        ("md", markdown_bytes, f"{run_id}.md", md_key),
        ("docx", review_docx, f"{run_id}.docx", docx_key),
        ("json", json_bytes, f"{run_id}.json", json_key),
    ):
        _link_report_export(
            conn, tenant_id=tenant_id,
            report_id=str(data.get("report_id") or ""),
            run_id=run_id, fmt=fmt, filename=filename, data=payload,
            blob_key=blob_key, created_by=str(data.get("created_by") or ""),
        )

    count = int(conn.execute(
        "SELECT COUNT(*) FROM report_review_edits"
        " WHERE tenant_id = ? AND run_id = ?",
        (tenant_id, run_id),
    ).fetchone()[0] or 0) + 1
    summary = {
        "status": "reviewed",
        "editCount": count,
        "lastAction": action,
        "lastActor": user_id,
        "lastAt": now,
        "lastField": str(before.get("字段名") or ""),
    }
    edit_id = "re_" + secrets.token_hex(8)
    with transaction(conn):
        conn.execute(
            "INSERT INTO report_review_edits"
            " (tenant_id, edit_id, run_id, report_id, field_key, field_name,"
            "  action, value, note, actor_id, before_json, after_json,"
            "  created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tenant_id, edit_id, run_id, str(data.get("report_id") or ""),
                field_key, str(before.get("字段名") or ""), action, value,
                str(note or ""), user_id,
                json.dumps(before, ensure_ascii=False),
                json.dumps(after, ensure_ascii=False), now,
            ),
        )
        conn.execute(
            "UPDATE report_extraction_runs SET result_json = ?,"
            " markdown_key = ?, docx_key = ?, json_key = ?,"
            " review_json = ?, updated_at = ?"
            " WHERE tenant_id = ? AND run_id = ?",
            (
                result_json, md_key, docx_key, json_key,
                json.dumps(summary, ensure_ascii=False), now,
                tenant_id, run_id,
            ),
        )
    from polyopus.domains.audit import service as audit_service

    audit_service.record(
        conn,
        action="report.review",
        result="ok",
        tenant_id=tenant_id,
        actor_id=user_id,
        resource_type="report",
        resource_id=str(data.get("report_id") or ""),
        detail={
            "runId": run_id,
            "editId": edit_id,
            "fieldKey": field_key,
            "fieldName": str(before.get("字段名") or ""),
            "reviewAction": action,
            "note": str(note or ""),
            "beforeValue": str(before.get("值") or ""),
            "afterValue": str(after.get("值") or ""),
        },
    )
    return review_view(
        conn, tenant_id=tenant_id, run_id=run_id, user_id=user_id,
    )


def latest_for_attachment(
    conn: sqlite3.Connection, *, tenant_id: str, attachment_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM report_documents"
        " WHERE tenant_id = ? AND attachment_id = ?"
        " ORDER BY id DESC LIMIT 1",
        (tenant_id, attachment_id),
    ).fetchone()
    if row is None:
        return None
    data = _row(row)
    latest = _latest_run(
        conn, tenant_id, str(data.get("report_id") or ""),
        user_id=str(data.get("created_by") or "") or None,
    )
    return {
        "reportId": str(data.get("report_id") or ""),
        "filename": str(data.get("filename") or ""),
        "latestRun": _run_summary(latest) if latest else None,
    }


__all__ = [
    "RUN_QUEUE",
    "latest_for_attachment",
    "create_extraction",
    "extraction_result",
    "get_extraction",
    "get_report",
    "list_extractions",
    "list_reports",
    "run_extraction_job",
    "run_file",
    "source_path",
    "upload_report",
]

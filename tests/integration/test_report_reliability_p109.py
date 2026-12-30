"""P1-09: cancellation and crash/lease reconciliation for report runs."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from polyopus.config import Settings
from polyopus.domains.reports import extractor, service
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError
from polyopus.platform.jobs import (
    JobCancelled,
    JobContext,
    JobLeaseLost,
    JobRuntime,
)

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _setup(tmp_path: Path) -> tuple[object, Settings]:
    db = tmp_path / "reliability.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    settings = Settings(
        db_path=db, secret_key="s", data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "ws", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    return conn, settings


def _upload(conn: object, settings: Settings, tmp_path: Path, name: str) -> str:
    source = tmp_path / f"{name}.txt"
    source.write_text("报告名称：可靠性测试工程\n", encoding="utf-8")
    report = service.upload_report(
        conn, tenant_id="default", user_id="u", filename=f"{name}.txt",
        mime="text/plain", source_path=source, data_dir=settings.data_dir,
        settings=settings,
    )
    return str(report["reportId"])


def _start(conn: object, report_id: str, *, force: bool = False) -> dict[str, object]:
    return service.create_extraction(
        conn, tenant_id="default", report_id=report_id, user_id="u",
        force=force,
    )


def test_cancel_extraction_marks_run_and_job(tmp_path: Path) -> None:
    conn, settings = _setup(tmp_path)
    try:
        report_id = _upload(conn, settings, tmp_path, "cancel")
        run = _start(conn, report_id)
        run_id = str(run["runId"])
        job_id = str(run["jobId"])
        cancelled = service.cancel_extraction(
            conn, tenant_id="default", run_id=run_id, user_id="u",
        )
        assert cancelled["status"] == "cancelled"
        assert cancelled["errorCode"] == "cancelled"
        assert cancelled["finishedAt"] is not None
        job = JobRuntime(conn).get_job(job_id)
        assert job is not None and job.status == "cancelled"
        assert service.cancel_extraction(
            conn, tenant_id="default", run_id=run_id, user_id="u",
        )["status"] == "cancelled"
        audits = conn.execute(
            "SELECT COUNT(*) FROM audit_log"
            " WHERE action = 'report.extract.cancel'",
        ).fetchone()
        assert audits is not None and int(audits[0]) == 1
        fresh = _start(conn, report_id, force=True)
        assert str(fresh["runId"]) != run_id
        assert fresh["status"] == "queued"
        # Cancelling an already-cancelled run is idempotent.
        assert service.cancel_extraction(
            conn, tenant_id="default", run_id=run_id, user_id="u",
        )["status"] == "cancelled"
        service.cancel_extraction(
            conn, tenant_id="default", run_id=str(fresh["runId"]), user_id="u",
        )
        conn.execute(
            "UPDATE report_extraction_runs SET status = 'done' WHERE run_id = ?",
            (str(fresh["runId"]),),
        )
        conn.commit()
        with pytest.raises(AppError):
            service.cancel_extraction(
                conn, tenant_id="default",
                run_id=str(fresh["runId"]), user_id="u",
            )
    finally:
        conn.close()


def test_reconcile_expired_lease_marks_run_failed(tmp_path: Path) -> None:
    conn, settings = _setup(tmp_path)
    try:
        report_id = _upload(conn, settings, tmp_path, "lease")
        run = _start(conn, report_id)
        run_id = str(run["runId"])
        now = int(time.time())
        conn.execute(
            "UPDATE jobs SET status = 'running', lease_owner = 'crashed',"
            " lease_token = 'jt_crash', lease_until = ?, attempts = 1,"
            " max_attempts = 1 WHERE job_id = ?",
            (now - 10, str(run["jobId"])),
        )
        conn.execute(
            "UPDATE report_extraction_runs SET status = 'running',"
            " stage = 'extracting', progress = 30 WHERE run_id = ?",
            (run_id,),
        )
        conn.commit()
        stats = service.reconcile_runs(
            conn, tenant_id="default", report_id=report_id,
        )
        assert stats["updated"] == 1
        job = JobRuntime(conn).get_job(str(run["jobId"]))
        assert job is not None and job.status == "dead"
        assert job.error_code == "lease_expired"
        failed = service.get_extraction(
            conn, tenant_id="default", run_id=run_id, user_id="u",
        )
        assert failed["status"] == "failed"
        assert failed["errorCode"] == "lease_expired"
        assert failed["finishedAt"] is not None
    finally:
        conn.close()


def test_reconcile_handles_lost_done_cancelled_and_requeued_jobs(
    tmp_path: Path,
) -> None:
    conn, settings = _setup(tmp_path)
    try:
        now = int(time.time())
        cases: list[tuple[str, str, str]] = []
        for index, name in enumerate(("lost", "done", "cancelled", "requeue")):
            report_id = _upload(conn, settings, tmp_path, f"r{index}_{name}")
            run = _start(conn, report_id)
            run_id = str(run["runId"])
            job_id = str(run["jobId"])
            if name == "lost":
                conn.execute(
                    "UPDATE report_extraction_runs SET job_id = '' WHERE run_id = ?",
                    (run_id,),
                )
            elif name == "done":
                conn.execute(
                    "UPDATE jobs SET status = 'done', finished_at = ?"
                    " WHERE job_id = ?",
                    (now, job_id),
                )
                conn.execute(
                    "UPDATE report_extraction_runs SET status = 'running'"
                    " WHERE run_id = ?",
                    (run_id,),
                )
            elif name == "cancelled":
                JobRuntime(conn).cancel(job_id, tenant_id="default")
            else:
                conn.execute(
                    "UPDATE report_extraction_runs SET status = 'running',"
                    " stage = 'extracting' WHERE run_id = ?",
                    (run_id,),
                )
            conn.commit()
            cases.append((name, report_id, run_id))
        stats = service.reconcile_runs(conn, tenant_id="default")
        assert stats["updated"] == 4 and stats["errors"] == 0
        by_name = {name: service.get_extraction(
            conn, tenant_id="default", run_id=run_id, user_id="u",
        ) for name, _report, run_id in cases}
        assert by_name["lost"]["status"] == "failed"
        assert by_name["lost"]["errorCode"] == "JOB_LOST"
        assert by_name["done"]["status"] == "failed"
        assert by_name["done"]["errorCode"] == "RESULT_MISSING"
        assert by_name["cancelled"]["status"] == "cancelled"
        assert by_name["requeue"]["status"] == "queued"
        assert by_name["requeue"]["progress"] == 0.0
    finally:
        conn.close()


def _claim_job(conn: object, run: dict[str, object]) -> tuple[JobRuntime, JobContext]:
    runtime = JobRuntime(conn)
    claimed = runtime.claim(queue="report.extract")
    assert claimed is not None and claimed.job_id == str(run["jobId"])
    ctx = JobContext(runtime, claimed, claimed.lease_owner or runtime.owner)
    return runtime, ctx


def test_cancelled_handler_marks_run_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, settings = _setup(tmp_path)
    try:
        report_id = _upload(conn, settings, tmp_path, "handler-cancel")
        run = _start(conn, report_id)
        runtime, ctx = _claim_job(conn, run)
        assert runtime.cancel(str(run["jobId"]), tenant_id="default")
        monkeypatch.setattr("polyopus.config.load_settings", lambda: settings)

        def cancelled(*_args: object, **_kwargs: object) -> object:
            raise JobCancelled(str(run["jobId"]))

        monkeypatch.setattr(extractor, "extract_report", cancelled)
        with pytest.raises(JobCancelled):
            service.run_extraction_job(ctx, {
                "runId": str(run["runId"]),
                "reportId": report_id,
                "tenantId": "default",
            })
        current = service.get_extraction(
            conn, tenant_id="default", run_id=str(run["runId"]), user_id="u",
        )
        assert current["status"] == "cancelled"
        assert current["errorCode"] == "cancelled"
    finally:
        conn.close()


def test_lease_lost_handler_marks_run_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, settings = _setup(tmp_path)
    try:
        report_id = _upload(conn, settings, tmp_path, "handler-lease")
        run = _start(conn, report_id)
        _runtime, ctx = _claim_job(conn, run)
        monkeypatch.setattr("polyopus.config.load_settings", lambda: settings)

        def lost(*_args: object, **_kwargs: object) -> object:
            raise JobLeaseLost(str(run["jobId"]))

        monkeypatch.setattr(extractor, "extract_report", lost)
        with pytest.raises(JobLeaseLost):
            service.run_extraction_job(ctx, {
                "runId": str(run["runId"]),
                "reportId": report_id,
                "tenantId": "default",
            })
        current = service.get_extraction(
            conn, tenant_id="default", run_id=str(run["runId"]), user_id="u",
        )
        assert current["status"] == "failed"
        assert current["errorCode"] == "LEASE_LOST"
    finally:
        conn.close()

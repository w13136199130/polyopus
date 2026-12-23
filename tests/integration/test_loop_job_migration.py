"""O-10b: periodic loops are JobRuntime handlers; knowledge has one path."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from polyopus.platform.db import migrator as m
from polyopus.platform.jobs import JobRuntime
from polyopus.workers import jobs_loop, loop_jobs

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _db(tmp_path: Path) -> Path:
    db = tmp_path / "loops.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    conn.close()
    return db


def test_all_periodic_handlers_execute_through_job_runtime(
    tmp_path: Path,
) -> None:
    db = _db(tmp_path)
    conn = m.connect(db)
    try:
        runtime = jobs_loop.register_builtin_handlers(
            JobRuntime(conn, owner="loop-test"),
        )
        assert set(loop_jobs.registered_queues()) <= set(runtime.handlers)
        assert "tool.call" in runtime.handlers
        assert "knowledge.embed" in runtime.handlers
        for queue in loop_jobs.registered_queues():
            job = runtime.enqueue(
                queue, {"periodic": True},
                idempotency_key=f"test:{queue}", tenant_id="",
            )
            outcome = runtime.run_one(queue=queue)
            assert outcome == "done", queue
            final = runtime.get_job(job.job_id)
            assert final is not None and final.status == "done"
    finally:
        conn.close()


def test_periodic_runner_creates_and_completes_jobruntime_tick(
    tmp_path: Path,
) -> None:
    db = _db(tmp_path)
    stop = threading.Event()
    result: list[int] = []
    thread = threading.Thread(
        target=lambda: result.append(loop_jobs.run_periodic_job_loop(
            "scheduler.tick", lambda: db, stop=stop, poll_seconds=0.05,
        )),
        daemon=True,
    )
    thread.start()
    try:
        deadline = time.time() + 4
        row = None
        conn = m.connect(db)
        try:
            while time.time() < deadline:
                row = conn.execute(
                    "SELECT status, queue, idempotency_key FROM jobs"
                    " WHERE queue = 'scheduler.tick' LIMIT 1",
                ).fetchone()
                if row is not None and row["status"] == "done":
                    break
                time.sleep(0.05)
        finally:
            conn.close()
        assert row is not None
        assert row["queue"] == "scheduler.tick"
        assert row["idempotency_key"] == loop_jobs.PERIODIC_KEY
        assert row["status"] == "done"
    finally:
        stop.set()
        thread.join(timeout=3)
    assert thread.is_alive() is False


def test_periodic_tick_state_is_resumable_after_crash(tmp_path: Path) -> None:
    db = _db(tmp_path)
    conn = m.connect(db)
    try:
        runtime = jobs_loop.register_builtin_handlers(JobRuntime(conn, owner="w"))
        # Simulate a crashed tick worker: running periodic job with expired lease.
        job = runtime.enqueue(
            "outbox.tick", {"periodic": True}, idempotency_key="periodic",
            now=1000,
        )
        claimed = runtime.claim(queue="outbox.tick", now=1000)
        assert claimed is not None and claimed.job_id == job.job_id
        conn.execute(
            "UPDATE jobs SET lease_until = 1010, heartbeat_at = 1000"
            " WHERE job_id = ?", (job.job_id,),
        )
        conn.commit()
        runtime2 = JobRuntime(conn, owner="w2")
        loop_jobs.register_periodic_handlers(runtime2, only=("outbox.tick",))
        outcome = runtime2.run_one(queue="outbox.tick")
        # Lease expiry is reconciled on claim; the replacement worker runs it.
        assert outcome == "done"
        row = conn.execute(
            "SELECT attempts, result_json FROM jobs WHERE job_id = ?",
            (job.job_id,),
        ).fetchone()
        assert int(row["attempts"]) == 2
        result = json.loads(str(row["result_json"]))
        assert result["work"] == 0
    finally:
        conn.close()


def test_knowledge_legacy_execution_helpers_removed() -> None:
    from polyopus.domains.knowledge import jobs

    assert not hasattr(jobs, "claim_next")
    assert not hasattr(jobs, "process_pending")
    assert "knowledge.embed" in jobs_loop.builtin_queue_names()

"""LV2-01: unified durable job runtime, fault injection and dead-letter replay."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError
from polyopus.platform.jobs import (
    JobCancelled,
    JobContext,
    JobHandler,
    JobLeaseLost,
    JobRuntime,
)
from polyopus.workers import jobs_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    db = tmp_path / "jobs.db"
    c = m.connect(db)
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def test_handler_contract_enqueue_execute_and_priority(
    conn: sqlite3.Connection,
) -> None:
    seen: list[tuple[str, str]] = []
    runtime = JobRuntime(conn, owner="worker-a")

    class EchoHandler(JobHandler):
        queue = "test.echo"

        def handle(self, ctx: JobContext, payload: dict[str, Any]) -> Any:
            ctx.check_cancelled()
            seen.append((ctx.job.job_id, str(payload.get("value"))))
            return {"echo": payload.get("value")}

    runtime.register(EchoHandler())
    first = runtime.enqueue(
        "test.echo", {"value": "later"}, priority=1, idempotency_key="k-1",
    )
    high = runtime.enqueue(
        "test.echo", {"value": "first"}, priority=10, idempotency_key="k-2",
    )
    duplicate = runtime.enqueue(
        "test.echo", {"value": "ignored"}, priority=99,
        idempotency_key="k-1",
    )
    assert duplicate.job_id == first.job_id
    assert _job_count(conn) == 2

    result = runtime.run_pending(max_jobs=10)
    assert result["done"] == 2
    assert [item[1] for item in seen] == ["first", "later"]
    assert seen[0][0] == high.job_id
    done = runtime.get_job(high.job_id)
    assert done is not None and done.status == "done"
    assert done.result == {"echo": "first"}
    assert done.attempts == 1

    delayed = runtime.enqueue(
        "test.echo", {"value": "delayed"}, delay_seconds=60, now=1_000,
    )
    assert delayed.run_after == 1_060
    assert runtime.claim(now=1_059) is None
    claimed = runtime.claim(now=1_060)
    assert claimed is not None and claimed.job_id == delayed.job_id


def _job_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0])


def test_transactional_claim_has_no_duplicate_workers(
    tmp_path: Path,
) -> None:
    db = tmp_path / "jobs-race.db"
    setup = m.connect(db)
    m.apply(setup, m.discover(MIGRATIONS))
    runtime = JobRuntime(setup)
    for index in range(20):
        runtime.enqueue("race", {"i": index}, idempotency_key=f"race-{index}")
    setup.close()

    claimed: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(8)

    def worker(number: int) -> None:
        c = m.connect(db)
        try:
            rt = JobRuntime(c, owner=f"worker-{number}")
            barrier.wait()
            while True:
                job = rt.claim(queue="race")
                if job is None:
                    break
                with lock:
                    claimed.append(job.job_id)
                rt.complete(
                    job.job_id, owner=job.lease_owner,
                    lease_token=job.lease_token or "", result={"ok": 1},
                )
        finally:
            c.close()

    threads = [
        threading.Thread(target=worker, args=(i,)) for i in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(claimed) == 20
    assert len(set(claimed)) == 20


def test_lease_heartbeat_expiry_and_worker_takeover(conn: sqlite3.Connection) -> None:
    runtime_a = JobRuntime(conn, owner="worker-a", lease_seconds=10)
    runtime_b = JobRuntime(conn, owner="worker-b", lease_seconds=10)
    job = runtime_a.enqueue("lease", {}, now=1_000)

    claimed = runtime_a.claim(now=1_000)
    assert claimed is not None
    assert claimed.lease_owner == "worker-a"
    assert claimed.lease_until == 1_010
    assert claimed.attempts == 1
    assert runtime_b.claim(now=1_009) is None

    assert runtime_a.heartbeat(
        job.job_id, now=1_005, lease_token=claimed.lease_token or "",
    ) is True
    refreshed = runtime_a.get_job(job.job_id)
    assert refreshed is not None
    assert refreshed.lease_until == 1_015
    assert refreshed.heartbeat_at == 1_005
    assert runtime_b.claim(now=1_014) is None

    # A crashed worker stops heartbeating; another worker takes over after TTL.
    taken = runtime_b.claim(now=1_016)
    assert taken is not None
    assert taken.job_id == job.job_id
    assert taken.lease_owner == "worker-b"
    assert taken.attempts == 2
    assert runtime_a.complete(
        job.job_id, owner="worker-a", lease_token=claimed.lease_token or "",
    ) is False
    assert runtime_a.heartbeat(
        job.job_id, owner="worker-a", now=1_020,
        lease_token=claimed.lease_token or "",
    ) is False
    assert runtime_b.complete(
        job.job_id, owner="worker-b", lease_token=taken.lease_token or "",
        result=True, now=1_016,
    ) is True
    final = runtime_b.get_job(job.job_id)
    assert final is not None and final.status == "done"


def test_auto_heartbeat_renews_lease_while_handler_runs(
    tmp_path: Path,
) -> None:
    db = tmp_path / "heartbeat.db"
    c = m.connect(db)
    m.apply(c, m.discover(MIGRATIONS))
    try:
        runtime = JobRuntime(
            c, owner="hb", lease_seconds=1, heartbeat_seconds=0.05,
        )
        observed: dict[str, int | None] = {}

        def slow(ctx: JobContext, payload: dict[str, Any]) -> str:
            observed["initial_lease"] = ctx.job.lease_until
            time.sleep(1.25)
            current = runtime.get_job(ctx.job.job_id)
            observed["later_lease"] = (
                current.lease_until if current is not None else None
            )
            observed["later_heartbeat"] = (
                current.heartbeat_at if current is not None else None
            )
            return "ok"

        runtime.register("slow", slow)
        job = runtime.enqueue("slow", {})
        outcome = runtime.run_one()
        assert outcome == "done"
        assert observed["initial_lease"] is not None
        assert observed["later_lease"] is not None
        assert observed["later_lease"] > observed["initial_lease"]
        assert observed["later_heartbeat"] is not None
        final = runtime.get_job(job.job_id)
        assert final is not None and final.status == "done"
    finally:
        c.close()


def test_retry_backoff_dead_letter_and_replay(
    conn: sqlite3.Connection,
) -> None:
    runtime = JobRuntime(conn, owner="retry-worker", backoff_base=5)
    calls: list[int] = []

    def failing(ctx: JobContext, payload: dict[str, Any]) -> str:
        calls.append(ctx.attempts)
        raise AppError("RATE_LIMITED", details={"reason": "downstream"})

    runtime.register(JobHandler(
        "flaky", failing, max_attempts=3, backoff_base=5, backoff_max=60,
    ))
    job = runtime.enqueue("flaky", {})

    outcome = runtime.run_one(owner="retry-worker")
    assert outcome == "pending"
    failed = runtime.get_job(job.job_id)
    assert failed is not None
    assert failed.status == "pending"
    assert failed.attempts == 1
    assert failed.error_code == "RATE_LIMITED"
    assert failed.run_after >= failed.updated_at + 5
    # Not due until backoff elapses.
    assert runtime.claim(owner="retry-worker") is None

    # Force due dates for deterministic retry/dead-letter assertions.
    for _ in range(2):
        conn.execute(
            "UPDATE jobs SET run_after = 0 WHERE job_id = ?", (job.job_id,),
        )
        conn.commit()
        runtime.run_one(owner="retry-worker")
    dead = runtime.get_job(job.job_id)
    assert dead is not None
    assert dead.status == "dead"
    assert dead.attempts == 3
    assert dead.finished_at is not None
    assert calls == [1, 2, 3]

    replayed = runtime.replay(job.job_id)
    assert replayed is not None
    assert replayed.status == "pending"
    assert replayed.attempts == 0
    assert replayed.error_code == ""

    runtime.register("flaky", lambda ctx, payload: {"recovered": True})
    outcome = runtime.run_one(owner="retry-worker")
    assert outcome == "done"
    assert runtime.get_job(job.job_id).result == {"recovered": True}


def test_replay_dead_batch_and_no_handler_dead(
    conn: sqlite3.Connection,
) -> None:
    runtime = JobRuntime(conn, owner="w")
    runtime.register("ok", lambda ctx, payload: "ok")
    dead_jobs = [
        runtime.enqueue("ok", {"i": index}) for index in range(3)
    ]
    for job in dead_jobs:
        conn.execute(
            "UPDATE jobs SET status = 'dead', attempts = 5,"
            " error_code = 'JOB_FAILED' WHERE job_id = ?",
            (job.job_id,),
        )
    conn.commit()
    assert runtime.replay_dead(queue="ok") == 3
    assert runtime.run_pending(max_jobs=10)["done"] == 3

    orphan = runtime.enqueue("missing.handler", {})
    outcome = runtime.run_one()
    assert outcome == "dead"
    row = runtime.get_job(orphan.job_id)
    assert row is not None and row.error_code == "NO_HANDLER"


def test_cancel_pending_and_running_handler(
    conn: sqlite3.Connection,
) -> None:
    runtime = JobRuntime(conn, owner="canceller")
    pending = runtime.enqueue("cancelme", {})
    assert runtime.cancel(pending.job_id, reason="user") is True
    row = runtime.get_job(pending.job_id)
    assert row is not None
    assert row.status == "cancelled"
    assert row.error_text == "user"
    assert runtime.claim(queue="cancelme") is None

    started = threading.Event()
    release = threading.Event()

    def cooperative(ctx: JobContext, payload: dict[str, Any]) -> str:
        started.set()
        release.wait(timeout=5)
        ctx.check_cancelled()  # raises JobCancelled after cancellation
        return "should-not-complete"

    runtime.register("cooperative", cooperative)
    running = runtime.enqueue("cooperative", {})
    result: list[str | None] = []

    def run() -> None:
        result.append(runtime.run_one(queue="cooperative"))

    thread = threading.Thread(target=run)
    thread.start()
    assert started.wait(timeout=3)
    assert runtime.cancel(running.job_id, reason="stop") is True
    assert runtime.heartbeat(
        running.job_id, owner="canceller", lease_token="",
    ) is False
    release.set()
    thread.join(timeout=5)
    assert result == ["cancelled"]
    final = runtime.get_job(running.job_id)
    assert final is not None
    assert final.status == "cancelled"

    # Explicit JobCancelled and JobLeaseLost are handled as outcomes.
    def raises_cancel(ctx: JobContext, payload: dict[str, Any]) -> str:
        raise JobCancelled("manual")

    runtime.register("manual.cancel", raises_cancel)
    manual = runtime.enqueue("manual.cancel", {})
    assert runtime.run_one() == "cancelled"
    manual_row = runtime.get_job(manual.job_id)
    assert manual_row is not None and manual_row.status == "cancelled"

    def raises_lost(ctx: JobContext, payload: dict[str, Any]) -> str:
        raise JobLeaseLost("lost")

    runtime.register("lost", raises_lost)
    runtime.enqueue("lost", {})
    assert runtime.run_one() == "lease_lost"


def test_fault_injection_retry_does_not_duplicate_side_effect(
    tmp_path: Path,
) -> None:
    db = tmp_path / "fault.db"
    conn_a = m.connect(db)
    conn_b = m.connect(db)
    m.apply(conn_a, m.discover(MIGRATIONS))
    try:
        setup = JobRuntime(conn_a, owner="seed")
        job = setup.enqueue(
            "sidefx", {"order": "42"}, idempotency_key="order-42",
        )
        # The same idempotency key never creates a second job.
        assert setup.enqueue(
            "sidefx", {}, idempotency_key="order-42",
        ).job_id == job.job_id

        conn_a.execute(
            "CREATE TABLE side_effects (key TEXT PRIMARY KEY, value TEXT)"
        )
        conn_a.commit()
        attempts: list[int] = []

        def side_effect_handler(
            ctx: JobContext, payload: dict[str, Any],
        ) -> str:
            attempts.append(ctx.attempts)
            # Idempotent effect keyed by the job's idempotency key.
            ctx.conn.execute(
                "INSERT OR IGNORE INTO side_effects (key, value)"
                " VALUES (?, ?)",
                (ctx.idempotency_key, str(payload.get("order"))),
            )
            ctx.conn.commit()
            if ctx.attempts == 1:
                raise RuntimeError("simulated crash after side effect")
            return "done"

        runtime_a = JobRuntime(conn_a, owner="worker-a", lease_seconds=10)
        runtime_a.register("sidefx", side_effect_handler, max_attempts=3)
        runtime_b = JobRuntime(conn_b, owner="worker-b", lease_seconds=10)
        runtime_b.register("sidefx", side_effect_handler, max_attempts=3)

        # Worker A runs attempt 1, writes the idempotent side effect, and
        # fails before completing (simulated crash/exception window).
        outcome_a = runtime_a.run_one(owner="worker-a")
        assert outcome_a == "pending"

        # Worker B retries and succeeds; the effect row exists once.
        conn_b.execute("UPDATE jobs SET run_after = 0")
        conn_b.commit()
        outcome_b = runtime_b.run_one(owner="worker-b")
        assert outcome_b == "done"
        effect = conn_a.execute(
            "SELECT count(*), min(value) FROM side_effects"
        ).fetchone()
        assert effect is not None
        assert int(effect[0]) == 1
        assert str(effect[1]) == "42"
        final = runtime_b.get_job(job.job_id)
        assert final is not None and final.status == "done"
        assert final.attempts == 2
        assert attempts == [1, 2]

        # A completed job's late client cannot complete/replay incorrectly.
        assert runtime_a.complete(
            job.job_id, owner="worker-a", lease_token=job.lease_token or "",
        ) is False
        with pytest.raises(AppError) as conflict:
            runtime_a.replay(job.job_id)
        assert conflict.value.code == "CONFLICT"
    finally:
        conn_a.close()
        conn_b.close()


def test_builtin_handlers_and_legacy_adoption_are_idempotent(
    conn: sqlite3.Connection,
) -> None:
    runtime = jobs_loop.register_builtin_handlers(JobRuntime(conn, owner="w"))
    assert {"data_jobs", "knowledge.embed"} <= set(runtime.handlers)
    assert not ({"memory.extract", "outbox.reply"} & set(runtime.handlers))
    now = int(time.time())
    conn.execute(
        "INSERT INTO data_jobs (job_id, tenant_id, user_id, kind, scope_json,"
        " status, progress, created_at)"
        " VALUES ('dj_adopt', 'default', 'u', 'export', '{}', 'queued', 0, ?)",
        (now,),
    )
    conn.commit()
    assert jobs_loop.adopt_legacy_jobs(runtime) == 1
    assert jobs_loop.adopt_legacy_jobs(runtime) == 1
    jobs = runtime.list_jobs(queue="data_jobs")
    assert len(jobs) == 1
    assert jobs[0].idempotency_key == "data_jobs:dj_adopt"
    assert jobs[0].tenant_id == "default"

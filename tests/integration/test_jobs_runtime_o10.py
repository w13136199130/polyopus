"""O-10: JobRuntime terminal key reopen, lease backoff, fairness and knowledge resume."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from polyopus.platform.db import migrator as m
from polyopus.platform.jobs import JobHandler, JobRuntime
from polyopus.workers import jobs_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "jobs-o10.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def test_terminal_idempotency_key_reopens_as_fresh_job(
    conn: sqlite3.Connection,
) -> None:
    runtime = JobRuntime(conn, owner="w")
    runtime.register("q", lambda ctx, payload: {"echo": payload.get("v")})
    first = runtime.enqueue("q", {"v": 1}, idempotency_key="k")
    assert runtime.run_one(queue="q") == "done"
    assert runtime.get_job(first.job_id).status == "done"

    reopened = runtime.enqueue("q", {"v": 2}, idempotency_key="k")
    assert reopened.job_id == first.job_id
    assert reopened.status == "pending"
    assert reopened.attempts == 0
    assert reopened.result is None
    assert runtime.run_one(queue="q") == "done"
    assert runtime.get_job(first.job_id).result == {"echo": 2}


def test_repeated_lease_expiry_backs_off_with_jitter(
    conn: sqlite3.Connection,
) -> None:
    runtime = JobRuntime(conn, owner="w1", lease_seconds=10, backoff_base=5)
    job = runtime.enqueue("lease", now=1000)
    # First crash/takeover is immediate.
    assert runtime.claim(now=1000) is not None
    taken = runtime.claim(now=1011)
    assert taken is not None and taken.attempts == 2
    assert taken.lease_until == 1021
    # Second lease loss requires backoff instead of immediate hot-looping.
    assert runtime.claim(now=1030) is None
    row = runtime.get_job(job.job_id)
    assert row is not None and row.status == "pending"
    assert row.attempts == 2
    assert row.run_after > 1030
    assert row.error_code == "lease_expired"


def test_claim_fairness_skips_saturated_queue(
    conn: sqlite3.Connection,
) -> None:
    runtime = JobRuntime(conn, owner="w")
    runtime.register(JobHandler(
        "noisy", lambda ctx, payload: "ok", max_concurrency=1,
    ))
    runtime.register("quiet", lambda ctx, payload: "ok")
    runtime.enqueue("noisy", {"i": 0}, idempotency_key="n0")
    assert runtime.claim(queue="noisy") is not None  # saturates noisy
    for index in range(1, 205):
        runtime.enqueue("noisy", {"i": index}, idempotency_key=f"n{index}")
    quiet = runtime.enqueue("quiet", {"i": 0})
    claimed = runtime.claim()
    assert claimed is not None
    assert claimed.job_id == quiet.job_id


def test_knowledge_handler_resumes_stale_running_legacy_row(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = int(time.time())
    conn.execute(
        "INSERT INTO knowledge_embedding_jobs (tenant_id, job_id, kb_id, doc_id,"
        " kind, status, attempts, max_attempts, locked_at, created_at, updated_at)"
        " VALUES ('default', 'kj_stale', 'kb_1', '', 'rebuild', 'running', 1, 3,"
        " ?, ?, ?)",
        (now - 100, now - 100, now - 100),
    )
    conn.commit()

    from polyopus.domains.knowledge import service as knowledge_service

    seen: list[str] = []

    def fake_process(conn_: sqlite3.Connection, job: dict[str, Any]) -> None:
        del conn_
        seen.append(str(job["jobId"]))

    monkeypatch.setattr(
        knowledge_service, "_process_embedding_job", fake_process,
    )
    runtime = jobs_loop.register_builtin_handlers(JobRuntime(conn, owner="w"))
    job = runtime.enqueue(
        "knowledge.embed",
        {"jobId": "kj_stale", "tenantId": "default"},
        tenant_id="default",
        idempotency_key="knowledge:kj_stale",
    )
    outcome = runtime.run_one(queue="knowledge.embed")
    assert outcome == "done"
    assert seen == ["kj_stale"]
    row = conn.execute(
        "SELECT status, attempts FROM knowledge_embedding_jobs"
        " WHERE job_id = 'kj_stale'",
    ).fetchone()
    assert row["status"] == "done"
    assert int(row["attempts"]) == 1
    final = runtime.get_job(job.job_id)
    assert final is not None and final.status == "done"

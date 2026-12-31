"""LV2-02: real PostgreSQL integration (Testcontainers, skipped if unavailable).

Runs only when ``psycopg`` + ``testcontainers`` are installed and a Docker
daemon is reachable (e.g. CI matrix). Covers PG twin migration application,
transactions/rollback, identity/JSON/time differences and ``SKIP LOCKED``
concurrent job leases.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.platform.db import migrator
from polyopus.platform.db.connection import open_connection
from polyopus.platform.db.dialect import translate_sql
from polyopus.platform.db.tx import transaction
from polyopus.platform.jobs.runtime import JobRuntime

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture(scope="module")
def pg_dsn() -> Iterator[str]:
    # O-22: CI supplies a real PostgreSQL service via POLY_TEST_PG_DSN so this
    # suite is a required release gate; local dev without the env falls back to
    # Testcontainers and skips only when Docker/psycopg are unavailable.
    env_dsn = os.environ.get("POLY_TEST_PG_DSN", "").strip()
    if env_dsn:
        pytest.importorskip("psycopg")
        yield env_dsn
        return
    pytest.importorskip("psycopg")
    pytest.importorskip("testcontainers.postgres")
    from testcontainers.postgres import PostgresContainer  # type: ignore[import-not-found]

    try:
        container = PostgresContainer("postgres:16-alpine")
        container.start()
    except Exception as exc:  # noqa: BLE001 - no Docker daemon -> skip
        pytest.skip(f"PostgreSQL Testcontainer unavailable: {exc}")
    try:
        dsn = container.get_connection_url()
        dsn = dsn.replace("postgresql+psycopg2://", "postgresql://")
        yield dsn
    finally:
        container.stop()


def test_pg_migrations_transactions_json_time_identity(pg_dsn: str) -> None:
    conn = open_connection(pg_dsn)
    try:
        migrations = migrator.discover(MIGRATIONS, dialect="postgresql")
        assert len(migrations) == 136
        applied = migrator.apply(conn, migrations)
        assert len(applied) == 136
        assert migrator.pending(conn, migrations) == []
        done = migrator.applied(conn)
        assert max(done) == 136

        # identity/autoincrement + JSON/time expression differences
        now_row = conn.execute("SELECT CAST(strftime('%s','now') AS INTEGER)").fetchone()
        assert int(now_row[0]) > 1_700_000_000
        conn.execute(
            "INSERT INTO tenants (tenant_id, name, status, plan, created_at,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            ("pg_t", "PG租户", "active", "free", 1000, 1000),
        )
        conn.commit()
        row = conn.execute(
            "SELECT json_extract(config_json, '$.x') AS x FROM tenants"
            " LEFT JOIN (SELECT '{\"x\":\"v\"}'::text AS config_json) q ON 1=1"
            " WHERE tenant_id = ?",
            ("pg_t",),
        ).fetchone()
        assert row["x"] == "v"
        assert translate_sql("SELECT json_extract(a, '$.k')", "postgresql") == (
            "SELECT (a::jsonb ->> 'k')"
        )

        # transaction rollback leaves no partial row
        with pytest.raises(RuntimeError):
            with transaction(conn):
                conn.execute(
                    "INSERT INTO tenants (tenant_id, name, status, plan,"
                    " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    ("pg_rollback", "回滚", "active", "free", 1000, 1000),
                )
                raise RuntimeError("boom")
        assert conn.execute(
            "SELECT count(*) FROM tenants WHERE tenant_id = ?", ("pg_rollback",),
        ).fetchone()[0] == 0
        conn.execute(
            "DELETE FROM tenants WHERE tenant_id = ?", ("pg_t",),
        )
        conn.commit()
    finally:
        conn.close()


def test_pg_job_runtime_skip_locked_concurrent_claims(pg_dsn: str) -> None:
    setup = open_connection(pg_dsn)
    try:
        migrations = migrator.discover(MIGRATIONS, dialect="postgresql")
        migrator.apply(setup, migrations)
        runtime = JobRuntime(setup, owner="seed")
        job_ids: list[str] = []
        for index in range(40):
            job = runtime.enqueue(
                "pg.race", {"i": index}, idempotency_key=f"pg-race-{index}",
            )
            job_ids.append(job.job_id)
        assert len(set(job_ids)) == 40
    finally:
        setup.close()

    claimed: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(8)
    errors: list[str] = []

    def worker(number: int) -> None:
        conn = open_connection(pg_dsn)
        try:
            rt = JobRuntime(conn, owner=f"pg-worker-{number}")
            barrier.wait(timeout=10)
            while True:
                job = rt.claim(queue="pg.race")
                if job is None:
                    break
                with lock:
                    claimed.append(job.job_id)
                rt.complete(
                    job.job_id, owner=job.lease_owner,
                    lease_token=job.lease_token or "", result={"ok": 1},
                )
        except Exception as exc:  # noqa: BLE001 - surface in main thread
            with lock:
                errors.append(str(exc))
        finally:
            conn.close()

    threads = [
        threading.Thread(target=worker, args=(i,)) for i in range(8)
    ]
    started = time.time()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not errors, errors
    assert len(claimed) == 40
    assert len(set(claimed)) == 40
    assert time.time() - started < 60

    check = open_connection(pg_dsn)
    try:
        done = check.execute(
            "SELECT count(*) FROM jobs WHERE queue = 'pg.race' AND status = 'done'",
        ).fetchone()[0]
        assert int(done) == 40
    finally:
        check.close()


def test_pg_concurrent_event_append_never_hits_unique_conflict(pg_dsn: str) -> None:
    """O-16: per-thread advisory lock + retry keeps PG appends conflict-free."""
    from polyopus.platform.events.store import EventStore

    setup = open_connection(pg_dsn)
    try:
        migrations = migrator.discover(MIGRATIONS, dialect="postgresql")
        migrator.apply(setup, migrations)
        setup.execute(
            "DELETE FROM events WHERE thread_id = ?", ("pg_evt_thread",),
        )
        setup.commit()
    finally:
        setup.close()

    errors: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(8)
    per_worker = 5

    def worker(number: int) -> None:
        conn = open_connection(pg_dsn)
        try:
            store = EventStore(conn)
            barrier.wait(timeout=10)
            for index in range(per_worker):
                store.append(
                    "pg_evt_thread", "step.completed",
                    {"worker": number, "index": index},
                )
        except Exception as exc:  # noqa: BLE001 - surface in main thread
            with lock:
                errors.append(repr(exc))
        finally:
            conn.close()

    threads = [
        threading.Thread(target=worker, args=(i,)) for i in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not errors, errors

    check = open_connection(pg_dsn)
    try:
        rows = check.execute(
            "SELECT seq FROM events WHERE thread_id = ? ORDER BY seq",
            ("pg_evt_thread",),
        ).fetchall()
        seqs = [int(row["seq"]) for row in rows]
        assert seqs == list(range(1, 8 * per_worker + 1))
        check.execute(
            "DELETE FROM events WHERE thread_id = ?", ("pg_evt_thread",),
        )
        check.commit()
    finally:
        check.close()


def test_pg_runtime_api_readyz_and_login(pg_dsn: str, tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from polyopus.api.app import create_app
    from polyopus.config import Settings
    from polyopus.platform.db.seed import ensure_admin

    setup = open_connection(pg_dsn)
    try:
        migrator.apply(setup, migrator.discover(MIGRATIONS, dialect="postgresql"))
        ensure_admin(setup, password="pg-runtime-pw")
    finally:
        setup.close()
    settings = Settings(
        env="test",
        db_driver="postgresql",
        database_url=pg_dsn,
        secret_key="pg-runtime-secret",
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        ready = client.get("/readyz")
        assert ready.status_code == 200, ready.text
        assert ready.json()["status"] == "ready"
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "pg-runtime-pw",
        })
        assert login.status_code == 200, login.text


def test_pg_report_cancel_and_lease_reconciliation(pg_dsn: str) -> None:
    import secrets

    from polyopus.domains.reports import service as report_service

    conn = open_connection(pg_dsn)
    try:
        migrator.apply(
            conn, migrator.discover(MIGRATIONS, dialect="postgresql"),
        )
        tenant = "pg_p109_" + secrets.token_hex(4)
        report_id = "rp_" + secrets.token_hex(6)
        now = int(time.time())
        conn.execute(
            "INSERT INTO report_documents (tenant_id, report_id, filename,"
            " mime, size, created_by, created_at, updated_at)"
            " VALUES (?, ?, 'pg-report.md', 'text/markdown', 1, 'u', ?, ?)",
            (tenant, report_id, now, now),
        )
        conn.commit()
        run = report_service.create_extraction(
            conn, tenant_id=tenant, report_id=report_id, user_id="u",
        )
        cancelled = report_service.cancel_extraction(
            conn, tenant_id=tenant, run_id=str(run["runId"]), user_id="u",
        )
        assert cancelled["status"] == "cancelled"
        job = JobRuntime(conn).get_job(str(run["jobId"]))
        assert job is not None and job.status == "cancelled"

        fresh = report_service.create_extraction(
            conn, tenant_id=tenant, report_id=report_id, user_id="u",
            force=True,
        )
        conn.execute(
            "UPDATE jobs SET status = 'running', lease_owner = 'crashed',"
            " lease_token = 'jt_crashed', lease_until = ?, attempts = 1,"
            " max_attempts = 1 WHERE job_id = ?",
            (now - 10, str(fresh["jobId"])),
        )
        conn.execute(
            "UPDATE report_extraction_runs SET status = 'running',"
            " stage = 'extracting' WHERE run_id = ?",
            (str(fresh["runId"]),),
        )
        conn.commit()
        stats = report_service.reconcile_runs(conn, tenant_id=tenant)
        assert stats["updated"] == 1 and stats["errors"] == 0
        failed = report_service.get_extraction(
            conn, tenant_id=tenant, run_id=str(fresh["runId"]), user_id="u",
        )
        assert failed["status"] == "failed"
        assert failed["errorCode"] == "lease_expired"
    finally:
        conn.close()


def test_pg_followup_retrieval_query_accepts_current_turn(pg_dsn: str) -> None:
    """P1-07 regression: the nullable current-turn filter must type-check on PG."""
    import secrets

    from polyopus.domains.conversations import retrieval_query

    conn = open_connection(pg_dsn)
    try:
        migrator.apply(
            conn, migrator.discover(MIGRATIONS, dialect="postgresql"),
        )
        tenant = "pg_followup_" + secrets.token_hex(4)
        thread_id = "th_pg_followup"
        now = int(time.time())
        conn.execute(
            "INSERT INTO threads (tenant_id, thread_id, owner_id, title,"
            " status, settings_json, created_at, updated_at)"
            " VALUES (?, ?, 'u', 'followup', 'active', '{}', ?, ?)",
            (tenant, thread_id, now, now),
        )
        conn.execute(
            "INSERT INTO messages (tenant_id, message_id, thread_id, turn_id,"
            " role, content, status, seq, created_at, updated_at)"
            " VALUES (?, 'm_prev', ?, 'tu_prev', 'user', '上一轮问题内容',"
            " 'completed', 1, ?, ?)",
            (tenant, thread_id, now, now),
        )
        conn.commit()
        result = retrieval_query.build_retrieval_query(
            conn, tenant_id=tenant, thread_id=thread_id,
            query="刚才那个字段在哪一行", current_turn_id="tu_now",
        )
        assert "previous_user" in result["contexts"]
        assert "上一轮问题内容" in result["rewrittenQuery"]
        without_turn = retrieval_query.build_retrieval_query(
            conn, tenant_id=tenant, thread_id=thread_id,
            query="刚才那个字段在哪一行", current_turn_id=None,
        )
        assert without_turn["rewrittenQuery"] == result["rewrittenQuery"]
    finally:
        conn.close()

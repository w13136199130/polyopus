"""O-08b: async tools execute through the unified JobRuntime tool.call queue."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.conversations import service as conversations
from polyopus.domains.tools import service as tools_service
from polyopus.kernel.tools import FS_GREP_SPEC, WEB_FETCH_SPEC
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.platform.jobs import JobRuntime
from polyopus.workers import async_tools

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[sqlite3.Connection, Path, str, str]]:
    db = tmp_path / "async-job.db"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="async-job",
    )
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread.thread_id, content="异步任务",
    )
    async_tools.configure_limits(async_tools.AsyncToolLimits(
        max_workers=4, max_per_tenant=4, max_per_turn=4,
    ))
    try:
        yield conn, workspace, thread.thread_id, turn_id
    finally:
        async_tools.configure_limits(None)
        conn.close()


def _wait(predicate, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not reached before timeout")


def _events(conn: sqlite3.Connection, type_: str, turn_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT payload_json FROM events WHERE type = ? AND turn_id = ?"
        " ORDER BY id", (type_, turn_id),
    ).fetchall()


def test_start_async_call_enqueues_tool_call_job_with_idempotency_key(
    env: tuple[sqlite3.Connection, Path, str, str],
) -> None:
    conn, workspace, thread_id, turn_id = env
    handle = async_tools.start_async_call(
        conn, EventStore(conn), internal="demo.sleep",
        arguments_json=json.dumps({"seconds": 0.05}), risk="low",
        workspace=workspace, timeout_seconds=5.0, tenant_id="default",
        thread_id=thread_id, turn_id=turn_id, run_id="run_job_queue",
    )
    tool_call_id = str(handle["tool_call_id"])
    job_row = conn.execute(
        "SELECT job_id, queue, idempotency_key, status, payload_json"
        " FROM jobs WHERE queue = 'tool.call' AND idempotency_key = ?",
        (tool_call_id,),
    ).fetchone()
    assert job_row is not None
    assert job_row["job_id"] == handle["job_id"]
    assert job_row["queue"] == "tool.call"
    payload = json.loads(str(job_row["payload_json"]))
    assert payload["tool_call_id"] == tool_call_id
    assert payload["internal"] == "demo.sleep"
    _wait(lambda: conn.execute(
        "SELECT status FROM jobs WHERE job_id = ?", (job_row["job_id"],),
    ).fetchone()["status"] == "done")
    _wait(lambda: bool(_events(conn, "tool.async_completed", turn_id)))
    assert async_tools.active_job_count() == 0


def test_tool_call_job_retry_dead_letter_and_replay(
    env: tuple[sqlite3.Connection, Path, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, workspace, thread_id, turn_id = env
    tool_call_id = "tc_retry_job"
    now = int(time.time())
    conn.execute(
        "INSERT INTO tool_calls (tool_call_id, tenant_id, turn_id, run_id,"
        " tool_key, args_json, status, risk, started_at, executor_id,"
        " heartbeat_at)"
        " VALUES (?, 'default', ?, 'run_retry', 'demo.sleep', ?, 'running',"
        " 'low', ?, ?, ?)",
        (tool_call_id, turn_id, json.dumps({"seconds": 0}),
         now, "dead:1:x", now),
    )
    conn.commit()
    calls = {"n": 0}
    original_spawn = async_tools._spawn_child

    def flaky_spawn(**kwargs: object):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("transient spawn error")
        return original_spawn(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(async_tools, "_spawn_child", flaky_spawn)
    runtime = JobRuntime(conn, owner="tool-worker")
    async_tools.register_tool_handler(runtime)
    payload = {
        "tool_call_id": tool_call_id,
        "handle_id": tool_call_id,
        "internal": "demo.sleep",
        "arguments_json": json.dumps({"seconds": 0}),
        "workspace": str(workspace),
        "timeout_seconds": 5.0,
        "tenant_id": "default",
        "thread_id": thread_id,
        "turn_id": turn_id,
        "run_id": "run_retry",
    }
    job = runtime.enqueue(
        "tool.call", payload, tenant_id="default", kind="demo.sleep",
        idempotency_key=tool_call_id, max_attempts=2,
    )
    assert runtime.run_one(queue="tool.call") == "pending"
    first = runtime.get_job(job.job_id)
    assert first is not None and first.attempts == 1 and first.status == "pending"
    conn.execute("UPDATE jobs SET run_after = 0 WHERE job_id = ?", (job.job_id,))
    conn.commit()
    assert runtime.run_one(queue="tool.call") == "dead"
    dead = runtime.get_job(job.job_id)
    assert dead is not None and dead.status == "dead" and dead.attempts == 2
    row = conn.execute(
        "SELECT status, error_code FROM tool_calls WHERE tool_call_id = ?",
        (tool_call_id,),
    ).fetchone()
    assert (row["status"], row["error_code"]) == ("failed", "TOOL_FAILED")

    replayed = runtime.replay(job.job_id)
    assert replayed is not None and replayed.status == "pending"
    assert runtime.run_one(queue="tool.call") == "done"
    final = runtime.get_job(job.job_id)
    assert final is not None and final.status == "done"
    row = conn.execute(
        "SELECT status, result_json FROM tool_calls WHERE tool_call_id = ?",
        (tool_call_id,),
    ).fetchone()
    assert row["status"] == "completed"
    assert json.loads(str(row["result_json"])) == {"slept_seconds": 0.0}
    assert calls["n"] == 3
    assert len(_events(conn, "tool.async_completed", turn_id)) == 1


def test_real_long_tasks_are_async_and_run_via_job_queue(
    env: tuple[sqlite3.Connection, Path, str, str],
) -> None:
    conn, workspace, thread_id, turn_id = env
    assert WEB_FETCH_SPEC.execution == "async"
    assert FS_GREP_SPEC.execution == "async"
    (workspace / "notes.txt").write_text(
        "alpha\nneedle in a haystack\nomega\n", encoding="utf-8",
    )
    handle = async_tools.start_async_call(
        conn, EventStore(conn), internal="fs.grep",
        arguments_json=json.dumps(
            {"pattern": "needle", "path": "notes.txt", "max_results": 5},
        ),
        risk="low", workspace=workspace, timeout_seconds=10.0,
        tenant_id="default", thread_id=thread_id, turn_id=turn_id,
        run_id="run_real_long",
    )
    tool_call_id = str(handle["tool_call_id"])
    _wait(lambda: bool(_events(conn, "tool.async_completed", turn_id)))
    row = conn.execute(
        "SELECT status, result_json FROM tool_calls WHERE tool_call_id = ?",
        (tool_call_id,),
    ).fetchone()
    assert row["status"] == "completed"
    assert "needle" in str(row["result_json"])
    job = conn.execute(
        "SELECT status FROM jobs WHERE queue = 'tool.call'"
        " AND idempotency_key = ?", (tool_call_id,),
    ).fetchone()
    assert job["status"] == "done"


def test_demo_sleep_is_dev_demo_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_ENV", "production")
    monkeypatch.setenv("POLY_ENABLE_DEMO_TOOLS", "0")
    assert tools_service.demo_tools_enabled() is False
    db = tmp_path / "demo-gate.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        with pytest.raises(AppError) as exc:
            async_tools.start_async_call(
                conn, EventStore(conn), internal="demo.sleep",
                arguments_json=json.dumps({"seconds": 0}), risk="low",
                workspace=workspace, tenant_id="default",
                thread_id="th_demo", turn_id="tu_demo", run_id="run_gate",
            )
        assert exc.value.code == "TOOL_NOT_FOUND"
        assert exc.value.details["reason"] == "demo_tool_disabled"
        tools_service.ensure_builtin_tools(conn)
        row = conn.execute(
            "SELECT 1 FROM tools WHERE tool_key = 'demo.sleep'",
        ).fetchone()
        # A fresh DB in production never materialises the demo tool.
        assert row is None or tools_service.effective_enabled(
            conn, tenant_id="default", agent_id=None, tool_key="demo.sleep",
        ) is False
    finally:
        conn.close()

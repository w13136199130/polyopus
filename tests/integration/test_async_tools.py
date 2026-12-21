"""V05-17 async tools: start returns, worker stays free, result returns.

covers: docs/48 V05-17 验收 — 10s 工具执行中 worker 仍能处理另一 turn；
结果回原 turn；超时/取消可观测。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.kernel.tools import DEMO_SLEEP_SPEC, GATEWAY_SPECS
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers import async_tools
from polyopus.workers.worker_loop import run_worker_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, Path, TestClient]]:
    db = tmp_path / "async.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    workspace = tmp_path / "ws"
    workspace.mkdir()
    settings = Settings(db_path=db, secret_key="s", access_ttl_seconds=3600,
                        session_ttl_seconds=86400, embedded_worker=False,
                        workspace_dir=workspace)
    with TestClient(create_app(settings)) as client:
        client.post("/api/v1/auth/login", json={"username": "admin", "password": "p"})
        yield db, workspace, client


def _post_turn(client: TestClient, thread_id: str, content: str) -> str:
    response = client.post(
        f"/api/v1/threads/{thread_id}/turns", json={"content": content}
    )
    assert response.status_code == 202, response.text
    return str(response.json()["turnId"])


def _rows(db: Path, sql: str, *params: object) -> list[sqlite3.Row]:
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _run_workers(db: Path, max_turns: int) -> int:
    stop = threading.Event()
    try:
        return run_worker_loop(lambda: db, stop=stop, max_turns=max_turns)
    finally:
        stop.set()


def _wait_event(
    db: Path, turn_id: str, event_type: str, timeout: float = 15.0
) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows = _rows(
            db,
            "SELECT payload_json FROM events WHERE type = ? "
            "AND turn_id = ? ORDER BY id DESC LIMIT 1",
            event_type, turn_id,
        )
        if rows:
            return json.loads(rows[0]["payload_json"])
        time.sleep(0.05)
    raise AssertionError(f"no {event_type} for {turn_id}")


# ---- acceptance: a 10s async tool does not block the worker -----------------


def test_async_tool_does_not_block_the_worker_and_returns_to_same_turn(
    env: tuple[Path, Path, TestClient]
) -> None:
    db, _workspace, client = env
    thread_a = client.post("/api/v1/threads", json={"title": "a"}).json()["threadId"]
    thread_b = client.post("/api/v1/threads", json={"title": "b"}).json()["threadId"]
    turn_a = _post_turn(client, thread_a, "异步工具 10 秒")
    turn_b = _post_turn(client, thread_b, "hello while the tool runs")

    started = time.monotonic()
    processed = _run_workers(db, max_turns=2)
    elapsed = time.monotonic() - started

    assert processed == 2
    assert elapsed < 5, f"worker blocked for {elapsed:.1f}s by the async tool"
    statuses = {
        str(row["turn_id"]): str(row["status"])
        for row in _rows(db, "SELECT turn_id, status FROM turns")
    }
    assert statuses[turn_a] == "completed"
    assert statuses[turn_b] == "completed"

    # The job was still running when both turns finished; its result lands
    # later on the original turn (turn_id, no continuation turn).
    payload = _wait_event(db, turn_a, "tool.async_completed", timeout=15.0)
    assert payload["output"] == {"slept_seconds": 10.0}
    event = _rows(
        db,
        "SELECT turn_id FROM events WHERE type = 'tool.async_completed' "
        "AND turn_id = ? ORDER BY id DESC LIMIT 1",
        turn_a,
    )[0]
    assert event["turn_id"] == turn_a  # result stays on the original turn
    row = _rows(db, "SELECT status, result_json FROM tool_calls WHERE turn_id = ?",
                turn_a)[0]
    assert row["status"] == "completed"
    assert json.loads(row["result_json"]) == {"slept_seconds": 10.0}


# ---- timeout is observable --------------------------------------------------


def test_async_timeout_is_recorded_and_emitted(
    env: tuple[Path, Path, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _workspace, client = env
    monkeypatch.setitem(
        GATEWAY_SPECS, "demo.sleep", replace(DEMO_SLEEP_SPEC, timeout_seconds=0.2)
    )
    thread_id = client.post("/api/v1/threads", json={"title": "t"}).json()["threadId"]
    turn_id = _post_turn(client, thread_id, "异步 2 秒")

    assert _run_workers(db, max_turns=1) == 1
    payload = _wait_event(db, turn_id, "tool.failed", timeout=5.0)
    assert payload["code"] == "timeout"
    row = _rows(db, "SELECT status, error_code FROM tool_calls WHERE turn_id = ?",
                turn_id)[0]
    assert (row["status"], row["error_code"]) == ("failed", "timeout")


# ---- cancellation wins the race and does not get overwritten -----------------


def test_async_cancel_is_observable_and_terminal(
    env: tuple[Path, Path, TestClient]
) -> None:
    db, _workspace, client = env
    thread_id = client.post("/api/v1/threads", json={"title": "c"}).json()["threadId"]
    turn_id = _post_turn(client, thread_id, "异步 1 秒")
    assert _run_workers(db, max_turns=1) == 1

    handle = str(_rows(
        db, "SELECT tool_call_id FROM tool_calls WHERE turn_id = ?", turn_id
    )[0]["tool_call_id"])
    conn = m.connect(db)
    try:
        assert async_tools.cancel_async(conn, EventStore(conn), handle) is True
    finally:
        conn.close()

    payload = _wait_event(db, turn_id, "tool.async_cancelled", timeout=5.0)
    assert payload["reason"] == "cancelled by user"

    # The runner thread wakes up later; the CAS must not overwrite the cancel.
    time.sleep(1.5)
    row = _rows(db, "SELECT status, error_code FROM tool_calls WHERE tool_call_id = ?",
                handle)[0]
    assert (row["status"], row["error_code"]) == ("failed", "cancelled")
    events = _rows(
        db,
        "SELECT type FROM events WHERE turn_id = ? AND type IN "
        "('tool.async_completed', 'tool.failed', 'tool.async_cancelled')",
        turn_id,
    )
    assert [str(e["type"]) for e in events] == ["tool.async_cancelled"]


# ---- LV1-05: bounded execution, quotas, process cleanup, restart recovery ----


def _async_call(
    db: Path,
    workspace: Path,
    *,
    turn_id: str,
    thread_id: str,
    seconds: float,
    timeout_seconds: float = 5.0,
) -> tuple[dict, str]:
    conn = m.connect(db)
    try:
        handle = async_tools.start_async_call(
            conn, EventStore(conn),
            internal="demo.sleep",
            arguments_json=json.dumps({"seconds": seconds}),
            risk="low",
            workspace=workspace,
            timeout_seconds=timeout_seconds,
            tenant_id="default",
            thread_id=thread_id,
            turn_id=turn_id,
            run_id="run_async_test",
        )
        return handle, str(handle["tool_call_id"])
    finally:
        conn.close()


def _wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not reached before timeout")


def _cancel_call(db: Path, tool_call_id: str) -> None:
    conn = m.connect(db)
    try:
        async_tools.cancel_async(conn, EventStore(conn), tool_call_id)
    finally:
        conn.close()


def test_async_concurrency_quota_scopes_return_clear_error(
    env: tuple[Path, Path, TestClient],
) -> None:
    db, workspace, client = env
    thread = client.post("/api/v1/threads", json={"title": "quota"}).json()["threadId"]
    turn_a = _post_turn(client, thread, "a")
    turn_b = _post_turn(client, thread, "b")
    try:
        async_tools.configure_limits(async_tools.AsyncToolLimits(
            max_workers=8, max_per_tenant=4, max_per_turn=1,
        ))
        _, first = _async_call(
            db, workspace, turn_id=turn_a, thread_id=thread, seconds=5,
        )
        with pytest.raises(AppError) as turn_limited:
            _async_call(
                db, workspace, turn_id=turn_a, thread_id=thread, seconds=5,
            )
        assert turn_limited.value.code == "RATE_LIMITED"
        assert turn_limited.value.details["reason"] == "async_tool_concurrency_limit"
        assert turn_limited.value.details["scope"] == "turn"
        _cancel_call(db, first)
        _wait_event(db, turn_a, "tool.async_cancelled")
        _wait_until(lambda: async_tools.active_job_count() == 0)

        async_tools.configure_limits(async_tools.AsyncToolLimits(
            max_workers=8, max_per_tenant=1, max_per_turn=4,
        ))
        _, first = _async_call(
            db, workspace, turn_id=turn_a, thread_id=thread, seconds=5,
        )
        with pytest.raises(AppError) as tenant_limited:
            _async_call(
                db, workspace, turn_id=turn_b, thread_id=thread, seconds=5,
            )
        assert tenant_limited.value.details["scope"] == "tenant"
        _cancel_call(db, first)
        _wait_event(db, turn_a, "tool.async_cancelled")
        _wait_until(lambda: async_tools.active_job_count() == 0)

        async_tools.configure_limits(async_tools.AsyncToolLimits(
            max_workers=1, max_per_tenant=4, max_per_turn=4,
        ))
        _, first = _async_call(
            db, workspace, turn_id=turn_a, thread_id=thread, seconds=5,
        )
        with pytest.raises(AppError) as global_limited:
            _async_call(
                db, workspace, turn_id=turn_b, thread_id=thread, seconds=5,
            )
        assert global_limited.value.details["scope"] == "global"
        _cancel_call(db, first)
        _wait_event(db, turn_a, "tool.async_cancelled")
        _wait_until(lambda: async_tools.active_job_count() == 0)

        rows = _rows(
            db,
            "SELECT status, error_code FROM tool_calls WHERE error_code = 'concurrency_limit'",
        )
        assert len(rows) == 3
        assert all(row["status"] == "failed" for row in rows)
        events = _rows(
            db,
            "SELECT payload_json FROM events WHERE type = 'tool.failed'"
            " AND payload_json LIKE '%concurrency_limit%'",
        )
        assert len(events) == 3
    finally:
        async_tools.configure_limits(Settings())


def test_timeout_kills_child_process_and_leaves_no_worker(
    env: tuple[Path, Path, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, workspace, client = env
    thread = client.post("/api/v1/threads", json={"title": "kill"}).json()["threadId"]
    turn_id = _post_turn(client, thread, "timeout")
    spawned: list[object] = []
    original = async_tools._spawn_child

    def recording_spawn(**kwargs: object):
        proc = original(**kwargs)  # type: ignore[arg-type]
        spawned.append(proc)
        return proc

    monkeypatch.setattr(async_tools, "_spawn_child", recording_spawn)
    async_tools.configure_limits(async_tools.AsyncToolLimits(
        max_workers=4, max_per_tenant=4, max_per_turn=4,
    ))
    try:
        _async_call(
            db, workspace, turn_id=turn_id, thread_id=thread,
            seconds=5, timeout_seconds=0.3,
        )
        payload = _wait_event(db, turn_id, "tool.failed", timeout=5.0)
        assert payload["code"] == "timeout"
        assert spawned
        proc = spawned[0]
        assert proc.poll() is not None  # type: ignore[attr-defined]
        _wait_until(lambda: async_tools.active_job_count() == 0)
    finally:
        async_tools.configure_limits(Settings())


def test_cancel_kills_child_process_and_leaves_no_worker(
    env: tuple[Path, Path, TestClient], monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, workspace, client = env
    thread = client.post("/api/v1/threads", json={"title": "cancel-kill"}).json()["threadId"]
    turn_id = _post_turn(client, thread, "cancel")
    spawned: list[object] = []
    original = async_tools._spawn_child

    def recording_spawn(**kwargs: object):
        proc = original(**kwargs)  # type: ignore[arg-type]
        spawned.append(proc)
        return proc

    monkeypatch.setattr(async_tools, "_spawn_child", recording_spawn)
    async_tools.configure_limits(async_tools.AsyncToolLimits(
        max_workers=4, max_per_tenant=4, max_per_turn=4,
    ))
    try:
        handle, tool_call_id = _async_call(
            db, workspace, turn_id=turn_id, thread_id=thread, seconds=5,
        )
        _wait_until(lambda: bool(spawned))
        _cancel_call(db, tool_call_id)
        payload = _wait_event(db, turn_id, "tool.async_cancelled", timeout=5.0)
        assert payload["reason"] == "cancelled by user"
        proc = spawned[0]
        _wait_until(
            lambda: proc.poll() is not None  # type: ignore[attr-defined]
            and async_tools.active_job_count() == 0,
        )
        assert handle["status"] == "running"
    finally:
        async_tools.configure_limits(Settings())


def test_restart_recovery_marks_orphaned_async_call_failed(
    env: tuple[Path, Path, TestClient],
) -> None:
    from polyopus.workers.recovery import recover_expired

    db, _workspace, client = env
    thread = client.post("/api/v1/threads", json={"title": "recover"}).json()["threadId"]
    turn_id = _post_turn(client, thread, "orphan")
    now = int(time.time())
    conn = m.connect(db)
    try:
        conn.execute(
            "INSERT INTO tool_calls"
            " (tool_call_id, tenant_id, turn_id, run_id, tool_key, args_json,"
            "  status, risk, started_at, executor_id, heartbeat_at)"
            " VALUES ('tc_orphan', 'default', ?, 'run_old', 'demo.sleep',"
            " '{\"seconds\": 5}', 'running', 'low', ?, 'old-host:999999:dead', ?)",
            (turn_id, now, now - 1000),
        )
        conn.commit()
        assert recover_expired(
            conn, EventStore(conn), owner="restart-test", now=now,
        ) == []
    finally:
        conn.close()
    row = _rows(
        db, "SELECT status, error_code FROM tool_calls WHERE tool_call_id = 'tc_orphan'",
    )[0]
    assert (row["status"], row["error_code"]) == ("failed", "interrupted")
    payload = _wait_event(db, turn_id, "tool.failed", timeout=2.0)
    assert payload["code"] == "interrupted"
    assert payload["retryable"] is True


def test_recovery_skips_live_local_async_call(
    env: tuple[Path, Path, TestClient],
) -> None:
    from polyopus.domains.tools.async_control import recover_orphaned_async_calls

    db, workspace, client = env
    thread = client.post("/api/v1/threads", json={"title": "live"}).json()["threadId"]
    turn_id = _post_turn(client, thread, "live")
    async_tools.configure_limits(async_tools.AsyncToolLimits(
        max_workers=4, max_per_tenant=4, max_per_turn=4,
    ))
    try:
        _handle, live_id = _async_call(
            db, workspace, turn_id=turn_id, thread_id=thread, seconds=5,
        )
        conn = m.connect(db)
        try:
            recovered = recover_orphaned_async_calls(conn, EventStore(conn))
        finally:
            conn.close()
        assert live_id not in recovered
        row = _rows(
            db, "SELECT status FROM tool_calls WHERE tool_call_id = ?", live_id,
        )[0]
        assert row["status"] == "running"
        _cancel_call(db, live_id)
        _wait_event(db, turn_id, "tool.async_cancelled")
        _wait_until(lambda: async_tools.active_job_count() == 0)
    finally:
        async_tools.configure_limits(Settings())

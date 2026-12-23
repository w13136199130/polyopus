"""O-08: async tool cross-process cancel, atomic finalize, artifacts and PG gate."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.conversations import service as conversations
from polyopus.domains.tools import async_control
from polyopus.kernel.tools import GATEWAY_SPECS, ToolError, dispatch
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers import async_tools

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[sqlite3.Connection, Path, str, str]]:
    db = tmp_path / "async-rel.db"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="async",
    )
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread.thread_id, content="异步任务",
    )
    async_tools.configure_limits(async_tools.AsyncToolLimits(
        max_workers=8, max_per_tenant=4, max_per_turn=4,
    ))
    try:
        yield conn, workspace, thread.thread_id, turn_id
    finally:
        async_tools.configure_limits(None)
        conn.close()


def _wait(predicate, timeout: float = 6.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("condition not reached before timeout")


def _start(env: tuple[sqlite3.Connection, Path, str, str], *, seconds: float = 5.0):
    conn, workspace, thread_id, turn_id = env
    handle = async_tools.start_async_call(
        conn, EventStore(conn), internal="demo.sleep",
        arguments_json=json.dumps({"seconds": seconds}), risk="low",
        workspace=workspace, timeout_seconds=5.0, tenant_id="default",
        thread_id=thread_id, turn_id=turn_id, run_id="run_async_rel",
    )
    return str(handle["tool_call_id"])


def _events(conn: sqlite3.Connection, type_: str, turn_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT payload_json FROM events WHERE type = ? AND turn_id = ?"
        " ORDER BY id", (type_, turn_id),
    ).fetchall()


def test_cross_process_cancel_kills_child_without_duplicate_event(
    env: tuple[sqlite3.Connection, Path, str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, workspace, thread_id, turn_id = env
    spawned: list[subprocess.Popen[bytes]] = []
    original = async_tools._spawn_child

    def recording_spawn(**kwargs: object):
        proc = original(**kwargs)  # type: ignore[arg-type]
        spawned.append(proc)
        return proc

    monkeypatch.setattr(async_tools, "_spawn_child", recording_spawn)
    tool_call_id = _start(env)
    _wait(lambda: bool(spawned))
    # Simulate another process cancelling: no local cancel-flag set.
    async_control.drop_cancel_event(tool_call_id)
    canceller = m.connect(Path(conn.execute("PRAGMA database_list").fetchone()[2]))
    try:
        assert async_tools.cancel_async(
            canceller, EventStore(canceller), tool_call_id,
        ) is True
    finally:
        canceller.close()
    _wait(lambda: spawned[0].poll() is not None)
    _wait(lambda: not _events(conn, "tool.async_cancelled", turn_id) == [])
    row = conn.execute(
        "SELECT status, error_code FROM tool_calls WHERE tool_call_id = ?",
        (tool_call_id,),
    ).fetchone()
    assert (row["status"], row["error_code"]) == ("failed", "cancelled")
    assert _events(conn, "tool.async_completed", turn_id) == []
    assert len(_events(conn, "tool.async_cancelled", turn_id)) == 1
    _wait(lambda: async_tools.active_job_count() == 0)


def test_finalize_losing_cas_writes_no_artifact_or_event(
    env: tuple[sqlite3.Connection, Path, str, str],
) -> None:
    conn, workspace, thread_id, turn_id = env
    now = int(time.time())
    conn.execute(
        "INSERT INTO tool_calls (tool_call_id, tenant_id, turn_id, run_id,"
        " tool_key, args_json, status, risk, started_at, ended_at, error_code)"
        " VALUES ('tc_lost', 'default', ?, 'r', 'demo.sleep', '{}', 'failed',"
        " 'low', ?, ?, 'cancelled')",
        (turn_id, now, now),
    )
    conn.commit()
    ok = async_tools._finalize(
        conn, workspace=workspace, tool_call_id="tc_lost", handle_id="tc_lost",
        tenant_id="default", thread_id=thread_id, turn_id=turn_id, run_id="r",
        status="completed", output={"value": "x" * 9000},
    )
    assert ok is False
    assert conn.execute(
        "SELECT count(*) FROM artifacts WHERE thread_id = ?", (thread_id,),
    ).fetchone()[0] == 0
    assert _events(conn, "tool.async_completed", turn_id) == []


def test_large_async_output_is_readable_artifact(
    env: tuple[sqlite3.Connection, Path, str, str],
) -> None:
    conn, workspace, thread_id, turn_id = env
    now = int(time.time())
    conn.execute(
        "INSERT INTO tool_calls (tool_call_id, tenant_id, turn_id, run_id,"
        " tool_key, args_json, status, risk, started_at)"
        " VALUES ('tc_big', 'default', ?, 'r', 'demo.sleep', '{}', 'running',"
        " 'low', ?)",
        (turn_id, now),
    )
    conn.commit()
    assert async_tools._finalize(
        conn, workspace=workspace, tool_call_id="tc_big", handle_id="tc_big",
        tenant_id="default", thread_id=thread_id, turn_id=turn_id, run_id="r",
        status="completed", output={"value": "x" * 9000},
    ) is True
    artifact = conn.execute(
        "SELECT artifact_id, ref FROM artifacts WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()
    assert artifact is not None
    assert str(artifact["ref"]).startswith("tool_outputs/")
    assert (workspace / str(artifact["ref"])).is_file()
    events = _events(conn, "tool.async_completed", turn_id)
    assert len(events) == 1
    payload = json.loads(str(events[0][0]))
    assert artifact["artifact_id"] in payload["output"]["artifact_ids"]
    # artifact.read resolves the stored JSON content from the workspace.
    read = dispatch(
        "artifact.read", workspace,
        json.dumps({"artifactId": str(artifact["artifact_id"]), "limit": 100}),
        conn=conn, tenant_id="default",
    )
    assert read.ok
    assert "xxxxxxxx" in str(read.output["content"])


def test_orphan_recovery_kills_local_child_pid(
    env: tuple[sqlite3.Connection, Path, str, str],
) -> None:
    conn, _workspace, thread_id, turn_id = env
    popen_kwargs: dict[str, object] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        **popen_kwargs,  # type: ignore[arg-type]
    )
    now = int(time.time())
    try:
        conn.execute(
            "INSERT INTO tool_calls (tool_call_id, tenant_id, turn_id, run_id,"
            " tool_key, args_json, status, risk, started_at, executor_id,"
            " heartbeat_at, child_pid)"
            " VALUES ('tc_orphan', 'default', ?, 'r', 'demo.sleep', '{}',"
            " 'running', 'low', ?, ?, ?, ?)",
            (turn_id, now - 1000,
             f"{socket.gethostname()}:999999:dead", now - 1000, proc.pid),
        )
        conn.commit()
        recovered = async_control.recover_orphaned_async_calls(
            conn, EventStore(conn), now=now, ttl_seconds=300,
        )
        assert recovered == ["tc_orphan"]
        assert proc.wait(timeout=5) is not None
    finally:
        if proc.poll() is None:
            proc.kill()
    row = conn.execute(
        "SELECT status, error_code FROM tool_calls WHERE tool_call_id = 'tc_orphan'",
    ).fetchone()
    assert (row["status"], row["error_code"]) == ("failed", "interrupted")
    assert len(_events(conn, "tool.failed", turn_id)) == 1


def test_stale_running_row_does_not_block_quota(
    env: tuple[sqlite3.Connection, Path, str, str],
) -> None:
    conn, _workspace, _thread_id, turn_id = env
    async_tools.configure_limits(async_tools.AsyncToolLimits(
        max_workers=8, max_per_tenant=4, max_per_turn=1,
    ))
    old = int(time.time()) - 1000
    conn.execute(
        "INSERT INTO tool_calls (tool_call_id, tenant_id, turn_id, run_id,"
        " tool_key, args_json, status, risk, started_at, executor_id,"
        " heartbeat_at)"
        " VALUES ('tc_stale', 'default', ?, 'r', 'demo.sleep', '{}', 'running',"
        " 'low', ?, 'dead-host:1:x', ?)",
        (turn_id, old, old),
    )
    conn.commit()
    tool_call_id = _start(env, seconds=1.0)
    row = conn.execute(
        "SELECT status FROM tool_calls WHERE tool_call_id = ?", (tool_call_id,),
    ).fetchone()
    assert row["status"] == "running"
    async_control.drop_cancel_event(tool_call_id)
    async_tools.cancel_async(conn, EventStore(conn), tool_call_id)
    _wait(lambda: async_tools.active_job_count() == 0)


def test_async_result_tool_reads_and_enforces_thread(
    env: tuple[sqlite3.Connection, Path, str, str],
) -> None:
    conn, _workspace, thread_id, turn_id = env
    now = int(time.time())
    conn.execute(
        "INSERT INTO tool_calls (tool_call_id, tenant_id, turn_id, run_id,"
        " tool_key, args_json, status, risk, started_at, ended_at, result_json)"
        " VALUES ('tc_done', 'default', ?, 'r', 'demo.sleep', '{}', 'completed',"
        " 'low', ?, ?, '{\"slept_seconds\": 3}')",
        (turn_id, now, now),
    )
    conn.execute(
        "INSERT INTO tool_calls (tool_call_id, tenant_id, turn_id, run_id,"
        " tool_key, args_json, status, risk, started_at)"
        " VALUES ('tc_run', 'default', ?, 'r', 'demo.sleep', '{}', 'running',"
        " 'low', ?)",
        (turn_id, now),
    )
    conn.commit()
    assert "async.result" in GATEWAY_SPECS
    result = dispatch(
        "async.result", Path("."), json.dumps({"tool_call_id": "tc_done"}),
        conn=conn, tenant_id="default", thread_id=thread_id,
    )
    assert result.ok and result.output["status"] == "completed"
    assert result.output["output"] == {"slept_seconds": 3}
    running = dispatch(
        "async.result", Path("."), json.dumps({"tool_call_id": "tc_run"}),
        conn=conn, tenant_id="default", thread_id=thread_id,
    )
    assert running.output["status"] == "running"
    assert running.output["pollAfterSeconds"] == 2
    with pytest.raises(ToolError) as wrong_thread:
        dispatch(
            "async.result", Path("."), json.dumps({"tool_call_id": "tc_done"}),
            conn=conn, tenant_id="default", thread_id="th_other",
        )
    assert wrong_thread.value.code == "TOOL_NOT_ALLOWED"


def test_postgres_backend_fails_fast() -> None:
    class FakePgConnection:
        dialect = "postgresql"

    with pytest.raises(AppError) as exc:
        async_tools._db_path(FakePgConnection())  # type: ignore[arg-type]
    assert exc.value.code == "SERVICE_UNAVAILABLE"
    assert exc.value.details["reason"] == "ASYNC_TOOL_UNSUPPORTED"

"""O-18: graceful shutdown drains turns, cancels leftovers and cleans resources."""

from __future__ import annotations

import argparse
import json
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from polyopus.cli import main as cli_main
from polyopus.config import Settings
from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import async_tools, tool_loop, worker_loop, worker_loops
from polyopus.workers.shutdown import shutdown_workers

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def db(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "o18.db"
    conn = m.connect(path)
    m.apply(conn, m.discover(MIGRATIONS))
    conn.close()
    yield path


def _queued_turn(db: Path) -> tuple[str, str]:
    conn = m.connect(db)
    try:
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id="u", title="shutdown",
        )
        turn_id, _ = conversations.post_turn(
            conn, EventStore(conn), tenant_id="default", owner_id="u",
            thread_id=thread.thread_id, content="graceful",
        )
        return thread.thread_id, turn_id
    finally:
        conn.close()


def _wait_started(event: threading.Event, timeout: float = 5.0) -> None:
    assert event.wait(timeout), "turn worker did not start"


def test_shutdown_grace_lets_running_turn_finish_without_cancel(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, turn_id = _queued_turn(db)
    started = threading.Event()

    def fake_process(
        conn: sqlite3.Connection, target: str, *, owner: str | None = None,
    ) -> str:
        started.set()
        time.sleep(0.15)
        conn.execute(
            "UPDATE turns SET status = 'completed', updated_at = ?"
            " WHERE turn_id = ?",
            (int(time.time()), target),
        )
        conn.commit()
        return "completed"

    monkeypatch.setattr(worker_loop, "process_one", fake_process)
    stop = threading.Event()
    thread = threading.Thread(
        target=worker_loop.run_worker_loop,
        args=(lambda: db,),
        kwargs={"stop": stop, "executor_id": "turn-worker:test:grace"},
        daemon=True,
    )
    thread.start()
    _wait_started(started)
    report = shutdown_workers(
        db, stop=stop, threads=[thread], reason="test_grace",
        grace_seconds=1.0, join_timeout_seconds=1.0,
    )
    assert report.cancelled_turns == []
    assert report.alive_threads == []
    assert not thread.is_alive()
    assert report.waited_seconds < 1.0
    assert report.recorded is True
    conn = m.connect(db)
    try:
        assert conn.execute(
            "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
        ).fetchone()[0] == "completed"
        audit = conn.execute(
            "SELECT detail_json FROM audit_log WHERE action = 'service.shutdown'"
            " ORDER BY id DESC LIMIT 1",
        ).fetchone()
        assert audit is not None
        detail = json.loads(str(audit[0]))
        assert detail["reason"] == "test_grace"
        assert detail["cancelled_turns"] == []
    finally:
        conn.close()


def test_shutdown_after_grace_cancels_active_turn_and_async_tools(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, turn_id = _queued_turn(db)
    conn = m.connect(db)
    conn.execute(
        "INSERT INTO tool_calls (tool_call_id, tenant_id, turn_id, tool_key,"
        " args_json, status, risk, started_at, executor_id, heartbeat_at)"
        " VALUES ('tc_shutdown', 'default', ?, 'web.fetch', '{}', 'running',"
        " 'low', ?, ?, ?)",
        (turn_id, int(time.time()), async_tools._EXECUTOR_ID, int(time.time())),
    )
    conn.commit()
    conn.close()

    started = threading.Event()
    saw_cancel = threading.Event()

    def fake_process(
        conn: sqlite3.Connection, target: str, *, owner: str | None = None,
    ) -> str:
        started.set()
        deadline = time.time() + 5
        while time.time() < deadline:
            row = conn.execute(
                "SELECT status FROM turns WHERE turn_id = ?", (target,),
            ).fetchone()
            if row is not None and str(row[0]) == "cancel_requested":
                saw_cancel.set()
                conn.execute(
                    "UPDATE turns SET status = 'cancelled', updated_at = ?"
                    " WHERE turn_id = ?",
                    (int(time.time()), target),
                )
                conn.commit()
                return "cancelled"
            time.sleep(0.01)
        return "timeout"

    monkeypatch.setattr(worker_loop, "process_one", fake_process)
    stop = threading.Event()
    thread = threading.Thread(
        target=worker_loop.run_worker_loop,
        args=(lambda: db,),
        kwargs={"stop": stop, "executor_id": "turn-worker:test:cancel"},
        daemon=True,
    )
    thread.start()
    _wait_started(started)
    began = time.monotonic()
    report = shutdown_workers(
        db, stop=stop, threads=[thread], reason="test_cancel",
        grace_seconds=0.15, join_timeout_seconds=2.0,
    )
    elapsed = time.monotonic() - began
    assert saw_cancel.is_set()
    assert report.cancelled_turns == [turn_id]
    assert report.alive_threads == []
    assert not thread.is_alive()
    assert 0.15 <= elapsed < 2.5
    assert worker_loop.active_turn_ids() == []

    conn = m.connect(db)
    try:
        assert conn.execute(
            "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
        ).fetchone()[0] == "cancelled"
        tool_row = conn.execute(
            "SELECT status, error_code FROM tool_calls WHERE tool_call_id = 'tc_shutdown'",
        ).fetchone()
        assert (tool_row["status"], tool_row["error_code"]) == (
            "failed", "cancelled",
        )
        events = conn.execute(
            "SELECT payload_json FROM events WHERE type = 'turn.cancel_requested'"
            " AND turn_id = ?", (turn_id,),
        ).fetchall()
        assert len(events) == 1
        assert json.loads(str(events[0][0]))["reason"] == "test_cancel"
        audit = conn.execute(
            "SELECT detail_json FROM audit_log WHERE action = 'service.shutdown'"
            " ORDER BY id DESC LIMIT 1",
        ).fetchone()
        detail = json.loads(str(audit[0]))
        assert detail["reason"] == "test_cancel"
        assert detail["cancelled_turns"] == [turn_id]
    finally:
        conn.close()


def test_shutdown_closes_executors_and_kills_tracked_children_then_recovers(
    db: Path,
) -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        conn = m.connect(db)
        now = int(time.time())
        conn.execute(
            "INSERT INTO tool_calls (tool_call_id, tenant_id, turn_id, tool_key,"
            " args_json, status, risk, started_at, executor_id, heartbeat_at,"
            " child_pid) VALUES ('tc_child', 'default', 'turn_child', 'web.fetch',"
            " '{}', 'running', 'low', ?, ?, ?, ?)",
            (now, async_tools._EXECUTOR_ID, now, child.pid),
        )
        conn.commit()
        conn.close()
        tool_loop.tool_pool()
        async_tools._executor(1)
        assert tool_loop._TOOL_POOL is not None
        assert async_tools._EXECUTOR is not None

        report = shutdown_workers(
            db, threads=[], reason="test_resources",
            grace_seconds=0.05, join_timeout_seconds=0.05,
        )
        assert report.killed_children == 1
        assert set(report.executors_closed) == {
            "async-tool-supervisor", "tool-inline",
        }
        assert tool_loop._TOOL_POOL is None
        assert async_tools._EXECUTOR is None
        deadline = time.time() + 5
        while child.poll() is None and time.time() < deadline:
            time.sleep(0.05)
        assert child.poll() is not None

        # Restart recovery marks the interrupted call terminal and dead-letters
        # its job for explicit replay (no orphan stays 'running').
        from polyopus.domains.tools import async_control

        conn = m.connect(db)
        try:
            client = EventStore(conn)
            recovered = async_control.recover_orphaned_async_calls(
                conn, client, now=now + 3600,
            )
            assert recovered == ["tc_child"]
            row = conn.execute(
                "SELECT status, error_code FROM tool_calls"
                " WHERE tool_call_id = 'tc_child'",
            ).fetchone()
            assert (row["status"], row["error_code"]) == (
                "failed", "interrupted",
            )
        finally:
            conn.close()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


def test_cli_worker_handles_sigterm_and_shuts_down_cleanly(
    db: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any,
) -> None:
    settings = Settings(
        env="test", db_path=db, secret_key="s", embedded_worker=False,
        shutdown_grace_seconds=1.0, shutdown_join_timeout_seconds=1.0,
    )
    monkeypatch.setattr(cli_main, "_migrate_and_seed", lambda: 0)
    monkeypatch.setattr(cli_main, "load_settings", lambda: settings)
    handlers: dict[int, Any] = {}

    def fake_signal(sig: int, handler: Any) -> None:
        handlers[int(sig)] = handler

    monkeypatch.setattr(signal, "signal", fake_signal)
    monkeypatch.setattr(signal, "getsignal", lambda _sig: None)

    def fake_start(_factory: Any, **kwargs: Any) -> worker_loops.RunningLoops:
        stop = kwargs.get("stop") or threading.Event()
        # start_loops creates its own stop event; emulate a long-running loop.
        stop = threading.Event()
        def runner() -> None:
            stop.wait(5.0)
        thread = threading.Thread(target=runner, name="fake-loop", daemon=True)
        thread.start()
        return worker_loops.RunningLoops(
            stop=stop, threads=[thread], enabled=("turns",),
            disabled=(), reasons={},
        )

    monkeypatch.setattr(worker_loops, "start_loops", fake_start)

    def send_sigterm() -> None:
        deadline = time.time() + 3
        while time.time() < deadline:
            sig = getattr(signal, "SIGTERM", None)
            if sig is not None and int(sig) in handlers:
                handlers[int(sig)](int(sig), None)
                return
            time.sleep(0.01)

    sender = threading.Thread(target=send_sigterm, daemon=True)
    sender.start()
    args = argparse.Namespace(once=None, concurrency=1, only=None, without=None)
    began = time.monotonic()
    code = cli_main.cmd_worker(args)
    assert code == 0
    assert time.monotonic() - began < 3.0
    sender.join(timeout=3)
    out = capsys.readouterr().out
    assert "worker: stopped (signal)" in out
    conn = m.connect(db)
    try:
        row = conn.execute(
            "SELECT detail_json FROM audit_log WHERE action = 'service.shutdown'"
            " ORDER BY id DESC LIMIT 1",
        ).fetchone()
        assert row is not None
        assert json.loads(str(row[0]))["reason"] == "signal"
    finally:
        conn.close()


def test_shutdown_join_timeout_bounds_wait_when_turn_is_stuck(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, turn_id = _queued_turn(db)
    started = threading.Event()
    release = threading.Event()

    def stuck_process(
        conn: sqlite3.Connection, target: str, *, owner: str | None = None,
    ) -> str:
        started.set()
        release.wait(5.0)
        return "completed"

    monkeypatch.setattr(worker_loop, "process_one", stuck_process)
    stop = threading.Event()
    thread = threading.Thread(
        target=worker_loop.run_worker_loop,
        args=(lambda: db,),
        kwargs={"stop": stop, "executor_id": "turn-worker:test:stuck"},
        daemon=True,
    )
    thread.start()
    _wait_started(started)
    began = time.monotonic()
    try:
        report = shutdown_workers(
            db, stop=stop, threads=[thread], reason="test_stuck",
            grace_seconds=0.1, join_timeout_seconds=0.15,
        )
        elapsed = time.monotonic() - began
        assert report.alive_threads == [thread.name]
        assert report.cancelled_turns == [turn_id]
        assert 0.1 <= elapsed < 1.5
        conn = m.connect(db)
        try:
            # Lease of a stuck turn is left for restart recovery; the turn is
            # cooperatively marked cancel_requested.
            assert conn.execute(
                "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
            ).fetchone()[0] == "cancel_requested"
        finally:
            conn.close()
    finally:
        release.set()
        thread.join(timeout=3.0)
        assert not thread.is_alive()
        assert worker_loop.active_turn_ids() == []

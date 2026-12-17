"""P0-02/P0-01: atomic claims, terminal failures, checkpoint safety."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine, worker_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, sqlite3.Connection]]:
    db = tmp_path / "state.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    yield db, conn
    conn.close()


def _turn(conn: sqlite3.Connection, content: str = "你好") -> tuple[str, str]:
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="state"
    )
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread.thread_id, content=content,
    )
    return thread.thread_id, turn_id


def test_claim_next_sets_running_atomically_without_picking(
    env: tuple[Path, sqlite3.Connection],
) -> None:
    _db, conn = env
    _thread_id, turn_id = _turn(conn)
    claimed = worker_loop.claim_next(conn)
    assert claimed == turn_id
    status = conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()[0]
    assert status == "running"
    assert worker_loop.claim_next(conn) is None


def test_failed_turn_is_terminal_and_does_not_block_queue(
    env: tuple[Path, sqlite3.Connection], monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, conn = env
    first_thread, first = _turn(conn, "第一条")
    second_thread, second = _turn(conn, "第二条")

    original = engine._run_turn

    async def flaky(
        conn_: sqlite3.Connection, store: EventStore, turn_id: str, **kwargs: object
    ) -> str:
        if turn_id == first:
            raise AppError("VALIDATION_FAILED", message="bad turn")
        return await original(conn_, store, turn_id, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(engine, "_run_turn", flaky)
    stop = threading.Event()
    processed = worker_loop.run_worker_loop(
        lambda: db, stop=stop, poll_seconds=0.05, max_turns=2
    )
    assert processed == 2
    statuses = {
        str(row["turn_id"]): str(row["status"])
        for row in conn.execute(
            "SELECT turn_id, status FROM turns WHERE turn_id IN (?, ?)",
            (first, second),
        )
    }
    assert statuses[first] == "failed"
    assert statuses[second] == "completed"
    finished = [
        e for e in EventStore(conn).read(first_thread)
        if e.type == "turn.finished"
    ]
    assert any(e.payload.get("status") == "failed" for e in finished)
    finished_second = [
        e for e in EventStore(conn).read(second_thread)
        if e.type == "turn.finished"
    ]
    assert any(e.payload.get("status") == "completed" for e in finished_second)


def test_thread_turn_active_does_not_fail_turn(
    env: tuple[Path, sqlite3.Connection],
) -> None:
    _db, conn = env
    _thread_id, turn_id = _turn(conn)
    now = int(time.time())
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " lease_owner, lease_until, heartbeat_at, last_step_idx, started_at)"
        " VALUES ('default', 'run_active', ?, 1, 'running', 'other', ?, ?, -1, ?)",
        (turn_id, now + 60, now, now),
    )
    conn.commit()

    with pytest.raises(AppError) as exc:
        asyncio.run(engine.run_turn(conn, EventStore(conn), turn_id, owner="w"))
    assert exc.value.normalized_code() == "THREAD_TURN_ACTIVE"
    status = conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()[0]
    assert status == "queued"  # another worker's active run owns the terminal state


def test_worker_loop_recovers_expired_checkpointed_turn_on_start(
    env: tuple[Path, sqlite3.Connection],
) -> None:
    db, conn = env
    _thread_id, turn_id = _turn(conn)
    now = int(time.time())
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " lease_owner, lease_until, heartbeat_at, last_step_idx, started_at)"
        " VALUES ('default', 'run_dead', ?, 1, 'running', 'dead', ?, ?, -1, ?)",
        (turn_id, now - 10, now - 20, now - 20),
    )
    conn.execute(
        "UPDATE turns SET status = 'running' WHERE turn_id = ?", (turn_id,)
    )
    conn.commit()
    engine._save_checkpoint(
        conn, tenant_id="default", turn_id=turn_id, run_id="run_dead",
        messages=[
            engine.gateway_types.ChatMessage(role="system", content="sys"),
            engine.gateway_types.ChatMessage(role="user", content="你好"),
        ],
        state=engine._StreamState(),
        tool_round=0, delegations=0, message_id="msg_resume",
        model_in_flight=True, pending_calls=[], batch_in_flight=False,
    )
    stop = threading.Event()
    processed = worker_loop.run_worker_loop(
        lambda: db, stop=stop, poll_seconds=0.05, max_turns=1
    )
    assert processed == 1
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()[0] == "completed"


def test_batch_in_flight_checkpoint_fails_without_replaying_tool(
    env: tuple[Path, sqlite3.Connection],
) -> None:
    _db, conn = env
    thread_id, turn_id = _turn(conn)
    now = int(time.time())
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " lease_owner, lease_until, heartbeat_at, last_step_idx, started_at)"
        " VALUES ('default', 'run_old', ?, 1, 'failed', NULL, NULL, NULL, -1, ?)",
        (turn_id, now),
    )
    conn.commit()
    engine._save_checkpoint(
        conn, tenant_id="default", turn_id=turn_id, run_id="run_old",
        messages=[], state=engine._StreamState(),
        tool_round=1, delegations=0, message_id="msg_x",
        model_in_flight=False, pending_calls=[], batch_in_flight=True,
    )

    result = worker_loop.process_one(conn, turn_id)
    assert result == "failed"
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()[0] == "failed"
    types = [e.type for e in EventStore(conn).read(thread_id)]
    assert "turn.finished" in types
    finished = [
        e for e in EventStore(conn).read(thread_id)
        if e.type == "turn.finished"
    ][-1]
    assert finished.payload["status"] == "failed"
    assert "tool execution" in finished.payload["error"]["message"]

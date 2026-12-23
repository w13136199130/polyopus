"""O-01/O-02: run lease fencing, producer identity and background heartbeat."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.workers import engine, turn_checkpoint, worker_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "lease.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _run(conn: sqlite3.Connection, *, status: str = "running",
         owner: str = "w1") -> tuple[str, str, str]:
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="lease",
    )
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread.thread_id, content="你好",
    )
    now = int(time.time())
    run_id = "run_lease_test"
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " lease_owner, lease_until, heartbeat_at, last_step_idx, started_at)"
        " VALUES ('default', ?, ?, 1, ?, ?, ?, ?, -1, ?)",
        (run_id, turn_id, status, owner, now + 60, now, now),
    )
    conn.execute(
        "UPDATE turns SET status = 'running', updated_at = ? WHERE turn_id = ?",
        (now, turn_id),
    )
    conn.commit()
    return thread.thread_id, turn_id, run_id


def test_executor_id_is_process_unique_not_literal() -> None:
    first = lease.new_executor_id("turn-worker")
    second = lease.new_executor_id("turn-worker")
    assert first != second
    assert first.startswith("turn-worker:")
    assert worker_loop._EXECUTOR_ID != "worker"
    assert ":" in worker_loop._EXECUTOR_ID


def test_live_lease_cannot_be_stolen_and_token_fences_writes(
    conn: sqlite3.Connection,
) -> None:
    _thread_id, turn_id, run_id = _run(conn, owner="w1")
    # Another worker cannot take an unexpired running lease.
    assert lease.claim(conn, run_id, "w2") is None
    assert lease.claim(conn, run_id, "w1") is None

    # First owner holds token from its original claim.
    conn.execute("UPDATE runs SET status = 'waiting', lease_owner = NULL,"
                 " lease_until = NULL WHERE run_id = ?", (run_id,))
    conn.commit()
    token_a = lease.claim(conn, run_id, "w1")
    assert token_a
    # Same-owner claim of an active running lease must not rotate the token.
    assert lease.claim(conn, run_id, "w1") is None

    # Simulate expiry then takeover by w2.
    old = int(time.time()) - 10
    conn.execute(
        "UPDATE runs SET lease_until = ? WHERE run_id = ?", (old, run_id),
    )
    conn.commit()
    token_b = lease.claim(conn, run_id, "w2")
    assert token_b and token_b != token_a

    with pytest.raises(lease.LeaseLost):
        lease.assert_owned(conn, run_id, owner="w1", token=token_a)
    lease.assert_owned(conn, run_id, owner="w2", token=token_b)
    assert lease.heartbeat(conn, run_id, "w1", token=token_a) is False
    assert lease.heartbeat(conn, run_id, "w2", token=token_b) is True

    old_token = token_a
    with pytest.raises(lease.LeaseLost):
        turn_checkpoint._save_checkpoint(
            conn, tenant_id="default", turn_id=turn_id, run_id=run_id,
            messages=[], state=engine._StreamState(), tool_round=0,
            delegations=0, message_id="msg_x", model_in_flight=False,
            pending_calls=[], batch_in_flight=False,
            owner="w1", lease_token=old_token,
        )


def test_background_heartbeat_renews_through_blocking_work(
    conn: sqlite3.Connection,
) -> None:
    _thread_id, _turn_id, run_id = _run(conn, status="waiting", owner="")
    conn.execute("UPDATE runs SET lease_owner = NULL, lease_until = NULL,"
                 " status = 'waiting' WHERE run_id = ?", (run_id,))
    conn.commit()
    token = lease.claim(conn, run_id, "w1", ttl=1)
    assert token
    lease.start_heartbeat(
        conn, run_id, "w1", token, ttl=1, interval=0.1,
    )
    try:
        # Blocking work longer than the lease TTL; the monitor thread renews.
        time.sleep(1.5)
        lease.assert_owned(conn, run_id, owner="w1", token=token)
    finally:
        lease.stop_heartbeat(run_id, token)
    assert lease.active_heartbeats() >= 0


def test_engine_turn_survives_blocking_round_longer_than_lease(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(turn_checkpoint, "LEASE_TTL_SECONDS", 1)
    monkeypatch.setattr(engine, "LEASE_TTL_SECONDS", 1)
    monkeypatch.setattr(engine, "HEARTBEAT_INTERVAL_SECONDS", 0.1)
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="blocking",
    )
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread.thread_id, content="你好",
    )

    async def slow_stream(*args: object, **kwargs: object) -> list[object]:
        time.sleep(1.8)  # blocks the event loop like a sync tool
        return []

    monkeypatch.setattr(engine, "_stream_round", slow_stream)
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), turn_id, owner="w-engine",
    ))
    assert result == "completed"
    row = conn.execute(
        "SELECT status, lease_owner, lease_token FROM runs WHERE turn_id = ?",
        (turn_id,),
    ).fetchone()
    assert row["status"] == "completed"
    assert row["lease_owner"] is None
    assert row["lease_token"] is None

"""O-03: atomic recovery, orphaned turns and periodic worker sweep."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine, recovery, worker_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "recover.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _queue_turn(conn: sqlite3.Connection) -> tuple[str, str]:
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="orphan",
    )
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread.thread_id, content="你好",
    )
    return thread.thread_id, turn_id


def _expired_run(conn: sqlite3.Connection, turn_id: str) -> str:
    now = int(time.time())
    run_id = "run_exp"
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " lease_owner, lease_until, heartbeat_at, last_step_idx, started_at)"
        " VALUES ('default', ?, ?, 1, 'running', 'dead', ?, ?, -1, ?)",
        (run_id, turn_id, now - 10, now - 20, now - 20),
    )
    conn.execute(
        "UPDATE turns SET status = 'running', updated_at = ? WHERE turn_id = ?",
        (now, turn_id),
    )
    conn.commit()
    return run_id


def test_failed_recovery_rolls_back_run_cas_and_turn(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    thread_id, turn_id = _queue_turn(conn)
    run_id = _expired_run(conn, turn_id)

    original_append = EventStore.append

    def boom(self: EventStore, thread: str, type_: str, *args: object,
             **kwargs: object) -> object:
        if type_ == "turn.finished":
            raise RuntimeError("simulated crash mid-recovery")
        return original_append(self, thread, type_, *args, **kwargs)

    monkeypatch.setattr(EventStore, "append", boom)
    with pytest.raises(RuntimeError):
        recovery.recover_expired(conn, EventStore(conn), owner="w2")

    # The whole recovery decision rolled back: still reclaimable.
    row = conn.execute(
        "SELECT status, lease_owner FROM runs WHERE run_id = ?", (run_id,),
    ).fetchone()
    assert row["status"] == "running"
    assert row["lease_owner"] == "dead"
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
    ).fetchone()[0] == "running"

    monkeypatch.setattr(EventStore, "append", original_append)
    recovered = recovery.recover_expired(conn, EventStore(conn), owner="w2")
    assert recovered == []
    assert conn.execute(
        "SELECT status FROM runs WHERE run_id = ?", (run_id,),
    ).fetchone()[0] == "failed"
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
    ).fetchone()[0] == "failed"
    finished = [
        e for e in EventStore(conn).read(thread_id)
        if e.type == "turn.finished"
    ]
    assert len(finished) == 1
    assert finished[0].payload["status"] == "failed"


def test_orphaned_running_turn_without_run_is_failed(
    conn: sqlite3.Connection,
) -> None:
    thread_id, turn_id = _queue_turn(conn)
    claimed = worker_loop.claim_next(conn)
    assert claimed == turn_id
    old = int(time.time()) - 120
    conn.execute(
        "UPDATE turns SET updated_at = ? WHERE turn_id = ?", (old, turn_id),
    )
    conn.commit()
    assert conn.execute(
        "SELECT count(*) FROM runs WHERE turn_id = ?", (turn_id,),
    ).fetchone()[0] == 0

    future = int(time.time()) + 60
    recovery.recover_expired(
        conn, EventStore(conn), owner="w3", now=future,
        orphan_grace_seconds=30,
    )
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
    ).fetchone()[0] == "failed"
    finished = [
        e for e in EventStore(conn).read(thread_id)
        if e.type == "turn.finished"
    ]
    assert finished[-1].payload["error"]["code"] == "INTERNAL_ERROR"


def test_orphaned_turn_reconciles_terminal_run_status(
    conn: sqlite3.Connection,
) -> None:
    thread_id, turn_id = _queue_turn(conn)
    now = int(time.time())
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " last_step_idx, started_at, finished_at)"
        " VALUES ('default', 'run_done', ?, 1, 'completed', -1, ?, ?)",
        (turn_id, now - 120, now - 100),
    )
    conn.execute(
        "UPDATE turns SET status = 'running', updated_at = ? WHERE turn_id = ?",
        (now - 100, turn_id),
    )
    conn.commit()
    recovery.recover_expired(
        conn, EventStore(conn), owner="w3", now=now,
        orphan_grace_seconds=30,
    )
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
    ).fetchone()[0] == "completed"
    finished = [
        e for e in EventStore(conn).read(thread_id)
        if e.type == "turn.finished"
    ]
    assert len(finished) == 1
    assert finished[0].payload["status"] == "completed"


def test_worker_loop_periodically_sweeps_orphaned_turns(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    db = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    thread_id, turn_id = _queue_turn(conn)
    assert worker_loop.claim_next(conn) == turn_id
    old = int(time.time()) - 120
    conn.execute(
        "UPDATE turns SET updated_at = ? WHERE turn_id = ?", (old, turn_id),
    )
    conn.commit()

    stop = threading.Event()
    thread = threading.Thread(
        target=worker_loop.run_worker_loop,
        args=(lambda: db,),
        kwargs={
            "stop": stop, "poll_seconds": 0.02,
            "sweep_seconds": 0.05,
        },
        daemon=True,
    )
    thread.start()
    try:
        deadline = time.time() + 5
        status = "running"
        while time.time() < deadline:
            status = str(conn.execute(
                "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
            ).fetchone()[0])
            if status == "failed":
                break
            time.sleep(0.05)
        assert status == "failed"
    finally:
        stop.set()
        thread.join(timeout=3)
    assert not thread.is_alive()
    finished = [
        e for e in EventStore(conn).read(thread_id)
        if e.type == "turn.finished"
    ]
    assert any(e.payload.get("status") == "failed" for e in finished)


def test_orphan_requeues_when_resumable_checkpoint_exists(
    conn: sqlite3.Connection,
) -> None:
    thread_id, turn_id = _queue_turn(conn)
    run_id = _expired_run(conn, turn_id)
    engine._save_checkpoint(
        conn, tenant_id="default", turn_id=turn_id, run_id=run_id,
        messages=[], state=engine._StreamState(), tool_round=0,
        delegations=0, message_id="msg_partial", model_in_flight=False,
        pending_calls=[], batch_in_flight=False,
    )
    # Simulate the old worker dying right after the run row was terminalized;
    # the turn was left running with no active run.
    now = int(time.time())
    conn.execute(
        "UPDATE runs SET status = 'failed', lease_owner = NULL,"
        " lease_until = NULL, lease_token = NULL, finished_at = ?"
        " WHERE run_id = ?",
        (now - 100, run_id),
    )
    conn.execute(
        "UPDATE turns SET status = 'running', updated_at = ? WHERE turn_id = ?",
        (now - 100, turn_id),
    )
    conn.commit()
    recovered = recovery.recover_expired(
        conn, EventStore(conn), owner="w3", now=now,
        orphan_grace_seconds=30,
    )
    assert [item.turn_id for item in recovered] == [turn_id]
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
    ).fetchone()[0] == "queued"

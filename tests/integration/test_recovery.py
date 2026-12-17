"""P0-01: expired-lease recovery uses real checkpoints, not the fake runner."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.events import projection
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine, worker_loop
from polyopus.workers.recovery import recover_and_resume, recover_expired

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "t.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _turn(conn: sqlite3.Connection) -> tuple[str, str]:
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="recovery"
    )
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread.thread_id, content="你好",
    )
    return thread.thread_id, turn_id


def _checkpointed_expired_run(conn: sqlite3.Connection) -> tuple[str, str, str]:
    thread_id, turn_id = _turn(conn)
    store = EventStore(conn)
    run_id = "run_old"
    now = int(time.time())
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
    message_id = "msg_partial"
    started = store.append(
        thread_id, "message.started",
        {"message_id": message_id, "role": "assistant", "index": 0},
        tenant_id="default", turn_id=turn_id, run_id=run_id,
    )
    projection.apply(conn, started)
    store.append(
        thread_id, "message.delta",
        {"message_id": message_id, "index": 0, "text": "半截回答"},
        tenant_id="default", turn_id=turn_id, run_id=run_id,
    )
    conn.commit()
    engine._save_checkpoint(
        conn, tenant_id="default", turn_id=turn_id, run_id=run_id,
        messages=[
            engine.gateway_types.ChatMessage(role="system", content="sys"),
            engine.gateway_types.ChatMessage(role="user", content="你好"),
        ],
        state=engine._StreamState(),
        tool_round=0, delegations=0, message_id=message_id,
        model_in_flight=True, pending_calls=[], batch_in_flight=False,
    )
    return thread_id, turn_id, run_id


def test_no_checkpoint_expired_run_fails_turn(conn: sqlite3.Connection) -> None:
    thread_id, turn_id = _turn(conn)
    now = int(time.time())
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " lease_owner, lease_until, heartbeat_at, last_step_idx, started_at)"
        " VALUES ('default', 'run_legacy', ?, 1, 'running', 'dead', ?, ?, -1, ?)",
        (turn_id, now - 10, now - 20, now - 20),
    )
    conn.execute(
        "UPDATE turns SET status = 'running' WHERE turn_id = ?", (turn_id,)
    )
    conn.commit()

    recovered = recover_expired(conn, EventStore(conn), owner="w2")
    assert recovered == []
    status = conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()[0]
    assert status == "failed"
    types = [e.type for e in EventStore(conn).read(thread_id)]
    assert "turn.finished" in types
    finished = [e for e in EventStore(conn).read(thread_id)
                if e.type == "turn.finished"][-1]
    assert finished.payload["status"] == "failed"
    assert "fake answer" not in str(finished.payload)


def test_checkpointed_turn_requeues_and_resumes_with_real_engine(
    conn: sqlite3.Connection,
) -> None:
    thread_id, turn_id, _old_run = _checkpointed_expired_run(conn)

    recovered = recover_expired(conn, EventStore(conn), owner="w2")
    assert len(recovered) == 1
    assert recovered[0].turn_id == turn_id
    assert recovered[0].attempt == 2
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()[0] == "queued"

    result = worker_loop.process_one(conn, turn_id)
    assert result == "completed"

    runs = conn.execute(
        "SELECT attempt, status FROM runs WHERE turn_id = ? ORDER BY attempt",
        (turn_id,),
    ).fetchall()
    assert [(int(r[0]), str(r[1])) for r in runs] == [
        (1, "failed"), (2, "completed")
    ]
    events = list(EventStore(conn).read(thread_id))
    types = [e.type for e in events]
    assert types.count("turn.resumed") == 1
    assert types.count("turn.finished") == 1
    finished = [e for e in events if e.type == "turn.finished"][-1]
    assert finished.payload["status"] == "completed"

    messages = conn.execute(
        "SELECT status FROM messages WHERE thread_id = ? AND role = 'assistant'"
        " ORDER BY seq",
        (thread_id,),
    ).fetchall()
    assert any(r[0] == "failed" for r in messages)   # old partial cleaned
    assert sum(1 for r in messages if r[0] == "completed") == 1
    assert "fake answer" not in conn.execute(
        "SELECT group_concat(content) FROM messages WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()[0]


def test_recover_and_resume_drives_checkpointed_turn(
    conn: sqlite3.Connection,
) -> None:
    _thread_id, turn_id, _old = _checkpointed_expired_run(conn)
    recovered = recover_and_resume(conn, EventStore(conn), owner="w2")
    assert len(recovered) == 1
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()[0] == "completed"


def test_concurrent_recovery_claims_expired_run_once(tmp_path: Path) -> None:
    import concurrent.futures
    import threading

    db = tmp_path / "concurrent-recovery.db"
    setup = m.connect(db)
    m.apply(setup, m.discover(MIGRATIONS))
    _thread_id, turn_id, old_run = _checkpointed_expired_run(setup)
    setup.close()
    barrier = threading.Barrier(2)

    def recover(owner: str) -> int:
        local = m.connect(db)
        try:
            barrier.wait(timeout=5)
            return len(recover_expired(local, EventStore(local), owner=owner))
        finally:
            local.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        counts = sorted(pool.map(recover, ["w1", "w2"]))
    assert counts == [0, 1]
    check = m.connect(db)
    try:
        assert int(check.execute(
            "SELECT count(*) FROM runs WHERE turn_id = ? AND run_id = ?"
            " AND status = 'failed'",
            (turn_id, old_run),
        ).fetchone()[0]) == 1
        assert check.execute(
            "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
        ).fetchone()[0] == "queued"
    finally:
        check.close()

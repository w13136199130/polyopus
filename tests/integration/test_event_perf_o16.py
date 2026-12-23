"""O-16: batched event appends, delta window, hot-path indexes and retention."""

from __future__ import annotations

import asyncio
import gzip
import json
import sqlite3
import threading
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.events.bus import bus
from polyopus.platform.events.retention import purge_expired
from polyopus.platform.events.store import EventDraft, EventStore
from polyopus.workers.stream_runner import _stream_round, delta_window
from polyopus.workers.turn_checkpoint import _StreamState

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "o16.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def test_append_many_allocates_contiguous_seqs_per_thread_in_one_batch(
    conn: sqlite3.Connection,
) -> None:
    store = EventStore(conn)
    events = store.append_many([
        EventDraft("t1", "message.delta", {"text": "a"}),
        EventDraft("t2", "message.delta", {"text": "x"}),
        EventDraft("t1", "message.delta", {"text": "b"}),
        EventDraft("t1", "message.completed", {"ok": True}),
        EventDraft("t2", "message.completed", {"ok": True}),
    ])
    assert [(e.thread_id, e.seq) for e in events] == [
        ("t1", 1), ("t2", 1), ("t1", 2), ("t1", 3), ("t2", 2),
    ]
    assert [e.seq for e in store.read("t1")] == [1, 2, 3]
    assert [e.seq for e in store.read("t2")] == [1, 2]
    assert store.last_seq("t1") == 3


def test_append_many_notifies_each_touched_thread_once(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    notified: list[str] = []
    monkeypatch.setattr(bus, "notify", notified.append)
    store = EventStore(conn)
    store.append_many([
        EventDraft("t1", "step.completed", {"i": 0}),
        EventDraft("t1", "step.completed", {"i": 1}),
        EventDraft("t2", "step.completed", {"i": 2}),
        EventDraft("t1", "step.completed", {"i": 3}),
    ])
    assert notified == ["t1", "t2"]


def test_append_many_is_atomic_on_failure_and_retry_is_safe(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(EventStore, "APPEND_RETRIES", 2)
    # One transient unique conflict is retried and succeeds.
    calls = {"n": 0}
    original = EventStore._write_batch

    def flaky(self: EventStore, items: list[EventDraft], ts: int):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.IntegrityError("UNIQUE constraint failed: events.thread_id, events.seq")
        return original(self, items, ts)

    monkeypatch.setattr(EventStore, "_write_batch", flaky)
    store = EventStore(conn)
    event = store.append("retry", "turn.started", {})
    assert event.seq == 1
    assert calls["n"] == 2
    assert store.count("retry") == 1

    # A persistent failure rolls the whole batch back: no partial seq gaps.
    conn.execute(
        "CREATE TRIGGER fail_boom BEFORE INSERT ON events"
        " WHEN NEW.type = 'boom' BEGIN SELECT RAISE(ABORT, 'boom'); END"
    )
    with pytest.raises(sqlite3.IntegrityError):
        store.append_many([
            EventDraft("fail", "turn.started", {}),
            EventDraft("fail", "boom", {}),
            EventDraft("fail", "turn.completed", {}),
        ])
    assert store.count("fail") == 0
    assert store.append("fail", "turn.started", {}).seq == 1


def test_append_many_in_outer_transaction_can_be_rolled_back(
    conn: sqlite3.Connection,
) -> None:
    from polyopus.platform.db.tx import transaction

    store = EventStore(conn)
    with pytest.raises(RuntimeError):
        with transaction(conn):
            store.append_many([
                EventDraft("tx", "step.completed", {"i": 0}),
                EventDraft("tx", "step.completed", {"i": 1}),
            ], commit=False)
            raise RuntimeError("abort")
    assert store.count("tx") == 0
    assert store.append("tx", "step.completed", {}).seq == 1


def _fake_turn_store(db: Path) -> sqlite3.Connection:
    c = m.connect(db)
    m.apply(c, m.discover(MIGRATIONS))
    return c


def test_fifty_turns_batch_append_reduces_write_amplification(
    tmp_path: Path,
) -> None:
    turns = 50
    per_turn = 4

    # Baseline: each event appended in its own SELECT MAX + INSERT transaction.
    base_db = tmp_path / "base.db"
    conn = _fake_turn_store(base_db)
    baseline_stmts: list[str] = []
    conn.set_trace_callback(baseline_stmts.append)
    store = EventStore(conn)
    for i in range(turns):
        for j in range(per_turn):
            store.append(
                f"turn-{i}", "message.delta", {"i": j}, tenant_id=f"t{i % 5}",
            )
    conn.set_trace_callback(None)
    conn.close()

    # O-16: concurrent turns each append their stream events in one batch.
    batch_db = tmp_path / "batch.db"
    seed = _fake_turn_store(batch_db)
    seed.close()
    batched_stmts: list[str] = []
    lock = threading.Lock()
    errors: list[BaseException] = []

    def worker(i: int) -> None:
        c = m.connect(batch_db)

        def trace(sql: str) -> None:
            with lock:
                batched_stmts.append(sql)

        c.set_trace_callback(trace)
        try:
            EventStore(c).append_many([
                EventDraft(
                    f"turn-{i}", "message.delta", {"i": j},
                    tenant_id=f"t{i % 5}",
                )
                for j in range(per_turn)
            ])
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(turns)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    check = m.connect(batch_db)
    try:
        assert check.execute("SELECT COUNT(*) FROM events").fetchone()[0] == turns * per_turn
        for i in range(turns):
            seqs = [
                int(row[0]) for row in check.execute(
                    "SELECT seq FROM events WHERE thread_id = ? ORDER BY seq",
                    (f"turn-{i}",),
                ).fetchall()
            ]
            assert seqs == list(range(1, per_turn + 1))
    finally:
        check.close()
    assert len(batched_stmts) < len(baseline_stmts) * 0.6, (
        len(batched_stmts), len(baseline_stmts),
    )


def test_stream_delta_window_is_configurable(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_CONFIG_FILE", str(tmp_path / "missing.json"))
    monkeypatch.setenv("POLY_STREAM_DELTA_BATCH_DELTAS", "2")
    monkeypatch.setenv("POLY_STREAM_DELTA_FLUSH_MS", "10000")
    assert delta_window() == (2, 10.0)

    class _Gateway:
        def capabilities(self, model: str) -> gt.ModelCaps:
            return gt.ModelCaps()

        async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
            for piece in ("a", "b", "c"):
                yield gt.TextDelta(text=piece)
            yield gt.FinishDelta(reason="stop")

    store = EventStore(conn)
    state = _StreamState()
    asyncio.run(_stream_round(
        store, _Gateway(), gt.ModelRequest(model="m", messages=()),
        state, thread_id="s1", turn_id="turn-1", run_id="run-1",
        tenant_id="default", message_id="msg-1",
    ))
    deltas = [
        e.payload for e in store.read("s1") if e.type == "message.delta"
    ]
    # batch=2 flushes after the second delta, then the trailing third.
    assert [d["text"] for d in deltas] == ["ab", "c"]
    assert [d["index"] for d in deltas] == [0, 1]
    assert state.text == "abc"


def test_migration_0110_hot_path_indexes_and_wal_tuning(
    conn: sqlite3.Connection,
) -> None:
    indexes = {
        str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
    }
    assert {
        "idx_turns_thread_status",
        "idx_turns_tenant_updated",
        "idx_deleg_child_thread",
        "idx_deleg_run_state",
        "idx_toolcall_status_heartbeat",
        "idx_events_ts",
    } <= indexes
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 1000
    assert conn.execute("PRAGMA journal_size_limit").fetchone()[0] == 67108864
    plan = " ".join(
        str(row[-1]) for row in conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM delegations"
            " WHERE tenant_id = ? AND child_thread_id = ? ORDER BY id DESC LIMIT 1",
            ("default", "child"),
        ).fetchall()
    )
    assert "idx_deleg_child_thread" in plan


def test_retention_archives_then_prunes_old_events_and_tool_calls(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    now = 1_800_000_000
    old = now - 10 * 86400
    recent = now - 3600
    old_store = EventStore(conn, clock=lambda: old)
    old_store.append("old-thread", "message.delta", {"n": 1}, tenant_id="t1")
    old_store.append("old-thread", "message.delta", {"n": 2}, tenant_id="t1")
    recent_store = EventStore(conn, clock=lambda: recent)
    recent_store.append("new-thread", "message.delta", {"n": 3}, tenant_id="t1")
    conn.execute(
        "INSERT INTO tool_calls (tool_call_id, tenant_id, turn_id, run_id,"
        " tool_key, args_json, status, risk, started_at, ended_at, heartbeat_at)"
        " VALUES ('tc_old_done', 't1', 'turn', 'run', 'web.fetch', '{}',"
        " 'completed', 'low', ?, ?, NULL),"
        " ('tc_old_running', 't1', 'turn', 'run', 'web.fetch', '{}',"
        " 'running', 'low', ?, NULL, ?),"
        " ('tc_new_done', 't1', 'turn', 'run', 'web.fetch', '{}',"
        " 'completed', 'low', ?, ?, NULL)",
        (old, old, old, old, recent, recent),
    )
    conn.commit()

    # 0 days keeps everything.
    assert purge_expired(conn, now=now) == {"events": 0, "tool_calls": 0}

    archive = tmp_path / "archive"
    counts = purge_expired(
        conn,
        event_retention_days=1,
        tool_call_retention_days=1,
        archive_dir=archive,
        now=now,
        batch_size=1,
    )
    assert counts == {"events": 2, "tool_calls": 1}
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE thread_id = 'old-thread'"
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM events WHERE thread_id = 'new-thread'"
    ).fetchone()[0] == 1
    remaining_tc = {
        str(row[0]) for row in conn.execute(
            "SELECT tool_call_id FROM tool_calls"
        ).fetchall()
    }
    assert remaining_tc == {"tc_old_running", "tc_new_done"}

    event_files = list(archive.glob("events-before-*.jsonl.gz"))
    tool_files = list(archive.glob("tool_calls-before-*.jsonl.gz"))
    assert len(event_files) == 1 and len(tool_files) == 1
    with gzip.open(event_files[0], "rt", encoding="utf-8") as handle:
        archived = [json.loads(line) for line in handle if line.strip()]
    assert sorted(item["type"] for item in archived) == [
        "message.delta", "message.delta",
    ]
    with gzip.open(tool_files[0], "rt", encoding="utf-8") as handle:
        archived_tc = [json.loads(line) for line in handle if line.strip()]
    assert [item["tool_call_id"] for item in archived_tc] == ["tc_old_done"]

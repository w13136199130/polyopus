"""O-04: per-thread turn serialization and worker concurrency."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.cli.main import build_parser
from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import worker_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "threads.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _thread(conn: sqlite3.Connection, title: str = "t") -> str:
    return conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title=title,
    ).thread_id


def _turn(conn: sqlite3.Connection, thread_id: str, text: str = "hi") -> str:
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread_id, content=text,
    )
    return turn_id


def _finish(conn: sqlite3.Connection, turn_id: str, status: str = "completed") -> None:
    conn.execute(
        "UPDATE turns SET status = ?, updated_at = ? WHERE turn_id = ?",
        (status, int(time.time()), turn_id),
    )
    conn.commit()


def test_same_thread_turns_are_serialized_but_other_threads_run(
    conn: sqlite3.Connection,
) -> None:
    thread_a = _thread(conn, "A")
    thread_b = _thread(conn, "B")
    a1 = _turn(conn, thread_a, "a1")
    a2 = _turn(conn, thread_a, "a2")
    b1 = _turn(conn, thread_b, "b1")

    assert worker_loop.claim_next(conn) == a1
    # a2 is blocked behind the running a1; b1 is still eligible.
    assert worker_loop.claim_next(conn) == b1
    assert worker_loop.claim_next(conn) is None

    _finish(conn, a1)
    assert worker_loop.claim_next(conn) == a2


def test_waiting_approval_also_blocks_same_thread_queue(
    conn: sqlite3.Connection,
) -> None:
    thread_id = _thread(conn)
    first = _turn(conn, thread_id, "first")
    second = _turn(conn, thread_id, "second")
    assert worker_loop.claim_next(conn) == first
    _finish(conn, first, "waiting_approval")
    assert worker_loop.claim_next(conn) is None
    _finish(conn, first, "completed")
    assert worker_loop.claim_next(conn) == second


def test_waiting_approval_yields_to_human_followup_on_system_thread(
    conn: sqlite3.Connection,
) -> None:
    thread_id = conversations.create_thread(
        conn, tenant_id="default", owner_id="system", title="ticket",
    ).thread_id
    first, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread_id, content="parked", system_thread_ok=True,
    )
    second, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread_id, content="human follow-up", system_thread_ok=True,
    )
    third, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread_id, content="later follow-up", system_thread_ok=True,
    )
    assert worker_loop.claim_next(conn) == first
    _finish(conn, first, "waiting_approval")
    # Ticket S8: the human follow-up may run while the old turn waits on a
    # decision; follow-ups still run one at a time (serial runs).
    assert worker_loop.claim_next(conn) == second
    assert worker_loop.claim_next(conn) is None
    _finish(conn, second)
    assert worker_loop.claim_next(conn) == third


def test_concurrent_claims_only_one_wins_for_a_thread(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    thread_id = _thread(conn)
    _turn(conn, thread_id, "one")
    _turn(conn, thread_id, "two")
    db = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    barrier = threading.Barrier(2)
    results: list[str | None] = []

    def claim() -> None:
        local = m.connect(db)
        try:
            barrier.wait(timeout=5)
            results.append(worker_loop.claim_next(local))
        finally:
            local.close()

    workers = [threading.Thread(target=claim) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=10)
    claimed = [item for item in results if item is not None]
    assert len(claimed) == 1
    assert results.count(None) == 1
    # The other turn is still queued behind the running one.
    statuses = [
        str(row[0]) for row in conn.execute(
            "SELECT status FROM turns WHERE thread_id = ? ORDER BY id",
            (thread_id,),
        ).fetchall()
    ]
    assert sorted(statuses) == ["queued", "running"]


def test_embedded_workers_use_distinct_executor_identities(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    seen: list[str | None] = []
    seen_lock = threading.Lock()
    ready = threading.Event()

    def fake_loop(db_path_factory: object, *, stop: threading.Event,
                  executor_id: str | None = None, **kwargs: object) -> int:
        del db_path_factory, kwargs
        with seen_lock:
            seen.append(executor_id)
            if len(seen) >= 3:
                ready.set()
        stop.wait(2.0)
        return 0

    monkeypatch.setattr(worker_loop, "run_worker_loop", fake_loop)
    stop = worker_loop.start_embedded(lambda: tmp_path / "x.db", concurrency=3)
    try:
        assert ready.wait(timeout=5)
    finally:
        stop.set()
    assert len(seen) == 3
    assert all(executor_id for executor_id in seen)
    assert len(set(seen)) == 3


def test_cli_worker_accepts_concurrency_flag() -> None:
    parser = build_parser()
    args = parser.parse_args(["worker", "--concurrency", "3", "--once", "6"])
    assert args.concurrency == 3
    assert args.once == 6

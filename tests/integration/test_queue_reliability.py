"""O-09: ticket heartbeat/watchdog, outbox lease CAS, intake poison backoff."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.tickets import runner as ticket_runner
from polyopus.domains.tickets import service as tickets
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue.outbox import Outbox, OutboxItem
from polyopus.workers import intake_loop, outbox_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "queue-rel.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _ticket_world(conn: sqlite3.Connection) -> str:
    now = int(time.time())
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES ('default', 'th_wd', 'system', 'wd',"
        " 'active', ?, ?)", (now, now),
    )
    conn.execute(
        "INSERT INTO tickets (tenant_id, ticket_id, title, state, bucket,"
        " actor_json, strength, policy_version, scope_json, created_at,"
        " updated_at) VALUES ('default', 'tk_wd', 'wd', 'open', 'queued',"
        " '{\"id\": \"us_wd\"}', 'explicit', 1, '[]', ?, ?)", (now, now),
    )
    conn.execute(
        "INSERT INTO timeline_events (event_id, tenant_id, ticket_id, kind,"
        " title, actor, payload_json, created_at) VALUES ('tl_wd', 'default',"
        " 'tk_wd', 'execution_thread', 'thread', 'system', ?, ?)",
        (json.dumps({"thread_id": "th_wd"}), now),
    )
    conn.commit()
    assignment_id = tickets.assign(conn, EventStore(conn), "tk_wd")
    conn.execute(
        "UPDATE assignments SET state = 'running', heartbeat_at = ?"
        " WHERE assignment_id = ?",
        (now - 400, assignment_id),
    )
    conn.commit()
    return assignment_id


def test_assignment_heartbeat_renews_while_running(
    conn: sqlite3.Connection,
) -> None:
    assignment_id = _ticket_world(conn)
    before = conn.execute(
        "SELECT heartbeat_at FROM assignments WHERE assignment_id = ?",
        (assignment_id,),
    ).fetchone()[0]
    stop = ticket_runner._start_assignment_heartbeat(
        conn, assignment_id, interval=0.05,
    )
    try:
        deadline = time.time() + 3
        updated = before
        while time.time() < deadline:
            updated = conn.execute(
                "SELECT heartbeat_at FROM assignments WHERE assignment_id = ?",
                (assignment_id,),
            ).fetchone()[0]
            if int(updated) > int(before):
                break
            time.sleep(0.05)
        assert int(updated) > int(before)
    finally:
        stop.set()


def test_watchdog_skips_assignment_with_active_turn(
    conn: sqlite3.Connection,
) -> None:
    assignment_id = _ticket_world(conn)
    now = int(time.time())
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, seq, mode, status,"
        " created_at, updated_at) VALUES ('default', 'tu_active', 'th_wd', 1,"
        " 'act', 'running', ?, ?)", (now, now),
    )
    conn.commit()
    alerts = tickets.watchdog_scan(conn, EventStore(conn), stale_seconds=1)
    assert alerts == []
    row = conn.execute(
        "SELECT state FROM assignments WHERE assignment_id = ?",
        (assignment_id,),
    ).fetchone()
    assert row[0] == "running"


def test_outbox_default_event_id_is_deterministic_across_instances(
    conn: sqlite3.Connection,
) -> None:
    first = Outbox(conn, clock=lambda: 1000.0).enqueue(
        "default", "reply", {"a": 1, "b": "x"},
    )
    second = Outbox(conn, clock=lambda: 2000.0).enqueue(
        "default", "reply", {"a": 1, "b": "x"},
    )
    assert first == second
    assert conn.execute("SELECT count(*) FROM outbox").fetchone()[0] == 1


def test_outbox_stale_worker_cannot_overwrite_new_lease(
    conn: sqlite3.Connection,
) -> None:
    box = Outbox(conn)
    box.enqueue("default", "notify", {"x": 1}, event_id="e_lease")
    first = box.lease_batch(now=1000, lease_seconds=10)[0]
    assert isinstance(first, OutboxItem)
    assert first.attempts == 1
    second = box.lease_batch(now=1011, lease_seconds=10)[0]
    assert second.attempts == 2
    assert first.lease_until != second.lease_until
    assert box.mark_sent(first) is False
    assert box.mark_failed(first) is None
    assert box.mark_dead(first) is False
    row = conn.execute(
        "SELECT status, attempts FROM outbox WHERE event_id = 'e_lease'",
    ).fetchone()
    assert (row[0], int(row[1])) == ("pending", 2)
    assert box.mark_sent(second) is True
    assert conn.execute(
        "SELECT status FROM outbox WHERE event_id = 'e_lease'",
    ).fetchone()[0] == "sent"


def test_outbox_notify_failure_does_not_abort_batch(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    box = Outbox(conn)
    now = int(time.time())
    conn.execute(
        "INSERT INTO sources (tenant_id, source_id, kind, name, config_json,"
        " status, created_at, updated_at) VALUES"
        " ('default','src_n','webhook','n',?, 'active', ?, ?)",
        (json.dumps({"secret": "s", "callback_url": "https://example.com/h"}),
         now, now),
    )
    conn.commit()
    for index in range(2):
        payload = json.dumps({
            "kind": "reply", "sourceId": "src_n",
            "ticketId": f"tk_{index}", "reportId": f"rp_{index}",
            "state": "ready", "summary": "ok",
            "idemKey": f"reply:tk_{index}:rp_{index}",
        })
        box.enqueue(
            "default", "reply", json.loads(payload), event_id=f"reply:e_{index}",
        )

    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("notify broke")

    monkeypatch.setattr(outbox_loop, "_notify", boom)
    # Avoid requiring a full ticket timeline in this unit test.
    monkeypatch.setattr(
        outbox_loop, "_reconcile_missing_replies", lambda _conn: 0,
    )
    from polyopus.domains.outbound import port

    class OkTransport:
        def post(self, url: str, body: bytes, headers: dict[str, str],
                 *, timeout: float):
            del url, body, headers, timeout
            return port.DeliveryResult(200, True, None, None)

    stats = outbox_loop.dispatch_once(conn, OkTransport())
    assert stats["sent"] == 2
    assert conn.execute(
        "SELECT count(*) FROM outbox WHERE status = 'sent'",
    ).fetchone()[0] == 2


def _trigger_world(conn: sqlite3.Connection) -> None:
    now = int(time.time())
    conn.execute(
        "INSERT INTO sources (tenant_id, source_id, kind, name, config_json,"
        " status, created_at, updated_at) VALUES"
        " ('default','src_i','webhook','i',?, 'active', ?, ?)",
        (json.dumps({"secret": "s"}), now, now),
    )
    for index in range(2):
        conn.execute(
            "INSERT INTO triggers (tenant_id, trigger_id, source_id, dedupe_key,"
            " thread_key, payload_json, disposition, received_at)"
            " VALUES ('default', ?, 'src_i', ?, ?, '{}', 'pending', ?)",
            (f"tg_{index}", f"d_{index}", f"t_{index}", now),
        )
    conn.commit()


def test_intake_poison_trigger_backs_off_dead_letters_and_replays(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _trigger_world(conn)
    monkeypatch.setattr(intake_loop, "MAX_ATTEMPTS", 3)
    monkeypatch.setattr(intake_loop, "RETRY_BASE_SECONDS", 1.0)

    def poison(*args: object, **kwargs: object) -> None:
        raise RuntimeError("always fails")

    monkeypatch.setattr(intake_loop.intake, "process", poison)
    assert intake_loop.intake_once(
        conn, EventStore(conn), owner="w1", now=1000,
    ) == 0
    rows = conn.execute(
        "SELECT trigger_id, disposition, attempts, next_retry_at, last_error"
        " FROM triggers ORDER BY trigger_id",
    ).fetchall()
    assert all(row["disposition"] == "pending" for row in rows)
    assert all(int(row["attempts"]) == 1 for row in rows)
    assert all(int(row["next_retry_at"]) == 1001 for row in rows)
    assert all("always fails" in str(row["last_error"]) for row in rows)

    # Not due yet -> nothing attempted.
    assert intake_loop.intake_once(
        conn, EventStore(conn), owner="w1", now=1000,
    ) == 0

    def succeed(conn_: sqlite3.Connection, store: object, source: object,
                trigger_id: str) -> str:
        conn_.execute(
            "UPDATE triggers SET disposition = 'evaluated' WHERE trigger_id = ?",
            (trigger_id,),
        )
        conn_.commit()
        return "tk"

    monkeypatch.setattr(intake_loop.intake, "process", succeed)
    # Second attempt (backoff 2s from ts=1001 -> due at 1003): succeeds.
    assert intake_loop.intake_once(
        conn, EventStore(conn), owner="w1", now=1003,
    ) == 2
    assert conn.execute(
        "SELECT count(*) FROM triggers WHERE disposition = 'evaluated'",
    ).fetchone()[0] == 2

    # Restore a poison job, push it to dead-letter, then replay.
    conn.execute(
        "UPDATE triggers SET disposition = 'pending', attempts = 0,"
        " next_retry_at = NULL, last_error = '' WHERE trigger_id = 'tg_0'",
    )
    conn.commit()
    monkeypatch.setattr(intake_loop.intake, "process", poison)
    for now in (2000, 2001, 2003):
        intake_loop.intake_once(conn, EventStore(conn), owner="w1", now=now)
    row = conn.execute(
        "SELECT disposition, attempts FROM triggers WHERE trigger_id = 'tg_0'",
    ).fetchone()
    assert row["disposition"] == "dead"
    assert int(row["attempts"]) == 3
    assert intake_loop.replay_dead_triggers(conn, trigger_id="tg_0") == 1
    row = conn.execute(
        "SELECT disposition, attempts, next_retry_at FROM triggers"
        " WHERE trigger_id = 'tg_0'",
    ).fetchone()
    assert (row["disposition"], int(row["attempts"]), row["next_retry_at"]) == (
        "pending", 0, None,
    )

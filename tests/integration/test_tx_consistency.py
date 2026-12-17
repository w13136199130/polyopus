"""P0-08: open_ticket is atomic and events join the caller transaction."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from polyopus.domains.intake import service as intake
from polyopus.domains.tickets import service as tickets
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _source(conn) -> None:
    now = 1
    conn.execute(
        "INSERT INTO sources (tenant_id, source_id, kind, name, config_json,"
        " status, created_at, updated_at) VALUES"
        " ('default','src_tx','webhook','tx',?, 'active', ?, ?)",
        (json.dumps({"secret": "s", "allow_actors": []}), now, now),
    )
    conn.commit()


def _trigger(conn, trigger_id: str) -> None:
    now = 1
    body = {
        "kind": "webhook.received", "actor_id": "alice", "actor_kind": "user",
        "thread_key": "tx", "text": "/polyopus 修复构建", "external_id": trigger_id,
        "raw": {},
    }
    conn.execute(
        "INSERT INTO triggers (tenant_id, trigger_id, source_id, dedupe_key,"
        " thread_key, actor_id, actor_kind, payload_json, disposition, received_at)"
        " VALUES ('default', ?, 'src_tx', ?, 'tx', 'alice', 'user', ?, 'pending', ?)",
        (trigger_id, f"k-{trigger_id}", json.dumps(body, ensure_ascii=False), now),
    )
    conn.commit()


def test_open_ticket_rolls_back_all_rows_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = m.connect(tmp_path / "tx.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        _source(conn)
        _trigger(conn, "tr_fail")
        source = intake.get_source(conn, "src_tx")

        def boom(*args, **kwargs):
            raise RuntimeError("injected failure")

        monkeypatch.setattr(tickets, "link_thread", boom)
        with pytest.raises(RuntimeError, match="injected failure"):
            intake.open_ticket(conn, EventStore(conn), source, "tr_fail")

        for table in ("tickets", "mandates", "threads", "subscriptions"):
            count = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            assert count == 0, f"{table} leaked rows after rollback"
        disposition = conn.execute(
            "SELECT disposition FROM triggers WHERE trigger_id = 'tr_fail'"
        ).fetchone()[0]
        assert disposition == "pending"
        assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 0
    finally:
        conn.close()


def test_event_append_can_join_external_transaction(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "ev.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        conn.execute(
            "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
            " created_at, updated_at) VALUES ('default','th_tx','u','t','active',1,1)"
        )
        conn.execute("BEGIN IMMEDIATE")
        store = EventStore(conn)
        store.append(
            "th_tx", "turn.queued", {"x": 1},
            tenant_id="default", commit=False,
        )
        conn.execute("ROLLBACK")
        assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 0
    finally:
        conn.close()

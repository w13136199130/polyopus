"""P0-09: scoped idempotency keys and untruncated webhook payloads."""

from __future__ import annotations

import json
from pathlib import Path

from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def test_idempotency_key_is_scoped_to_thread_and_tenant(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "idem.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        store = EventStore(conn)
        thread_a = conversations.create_thread(
            conn, tenant_id="default", owner_id="u", title="a"
        )
        thread_b = conversations.create_thread(
            conn, tenant_id="default", owner_id="u", title="b"
        )
        turn_a1, msg_a1 = conversations.post_turn(
            conn, store, tenant_id="default", owner_id="u",
            thread_id=thread_a.thread_id, content="hi", idempotency_key="same",
        )
        turn_a2, msg_a2 = conversations.post_turn(
            conn, store, tenant_id="default", owner_id="u",
            thread_id=thread_a.thread_id, content="hi", idempotency_key="same",
        )
        assert (turn_a1, msg_a1) == (turn_a2, msg_a2)

        turn_b, msg_b = conversations.post_turn(
            conn, store, tenant_id="default", owner_id="u",
            thread_id=thread_b.thread_id, content="hi", idempotency_key="same",
        )
        assert turn_b != turn_a1
        assert msg_b != msg_a1
        messages = conn.execute(
            "SELECT count(*) FROM messages WHERE content = 'hi'"
        ).fetchone()[0]
        assert messages == 2
    finally:
        conn.close()


def test_large_webhook_payload_is_stored_without_truncation(tmp_path: Path) -> None:
    from polyopus.domains.intake import service as intake

    conn = m.connect(tmp_path / "large.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        now = 1
        conn.execute(
            "INSERT INTO sources (tenant_id, source_id, kind, name, config_json,"
            " status, created_at, updated_at) VALUES"
            " ('default','src_large','webhook','large',?, 'active', ?, ?)",
            (json.dumps({"secret": "s", "allow_actors": []}), now, now),
        )
        conn.commit()
        source = intake.get_source(conn, "src_large")
        big_text = "/polyopus " + ("长" * 5000)
        body = {
            "external_id": "big-1",
            "thread_key": "large",
            "actor": {"id": "alice", "kind": "user"},
            "text": big_text,
        }
        trigger_id, _, duplicate = intake.receive(
            conn, EventStore(conn), source, body, None
        )
        assert duplicate is False
        row = conn.execute(
            "SELECT payload_json FROM triggers WHERE trigger_id = ?",
            (trigger_id,),
        ).fetchone()
        stored = json.loads(str(row[0]))
        assert stored["text"] == big_text
        assert stored["raw"]["text"] == big_text
    finally:
        conn.close()

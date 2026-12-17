"""P0-08: terminal reports missing an outbox row are reconciled idempotently."""

from __future__ import annotations

import json
import time
from pathlib import Path

from polyopus.domains.outbound import service as outbound
from polyopus.platform.db import migrator as m
from polyopus.workers import outbox_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def test_missing_report_reply_is_reconciled_once(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "reconcile.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        now = int(time.time())
        conn.execute(
            "INSERT INTO sources (tenant_id, source_id, kind, name, config_json,"
            " status, created_at, updated_at) VALUES"
            " ('default','src_rec','webhook','rec',?, 'active', ?, ?)",
            (json.dumps({"secret": "s", "callback_url": "http://127.0.0.1:9/hook"}),
             now, now),
        )
        conn.execute(
            "INSERT INTO tickets (tenant_id, ticket_id, title, state, bucket,"
            " source_id, strength, policy_version, scope_json, created_at,"
            " updated_at) VALUES ('default','tk_rec','title','open','attention',"
            " 'src_rec','explicit',1,'[]',?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO reports (report_id, tenant_id, ticket_id, assignment_id,"
            " state, summary, progress, facts_json, created_at) VALUES"
            " ('rp_rec','default','tk_rec','as_rec','ready','done',1.0,'{}',?)",
            (now,),
        )
        conn.commit()
        assert conn.execute("SELECT count(*) FROM outbox").fetchone()[0] == 0

        assert outbox_loop._reconcile_missing_replies(conn) == 1
        rows = conn.execute(
            "SELECT event_id, topic, payload_json FROM outbox"
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["event_id"] == "reply:tk_rec:rp_rec"
        assert rows[0]["topic"] == "reply"
        assert json.loads(rows[0]["payload_json"])["state"] == "ready"

        # Idempotent second sweep.
        assert outbox_loop._reconcile_missing_replies(conn) == 0
        assert conn.execute("SELECT count(*) FROM outbox").fetchone()[0] == 1
        assert outbound.reply_event_id("tk_rec", "rp_rec") == "reply:tk_rec:rp_rec"
    finally:
        conn.close()

"""P1-08: hot queue/list queries use the indexes added in 0089."""

from __future__ import annotations

from pathlib import Path

from polyopus.platform.db import migrator as m

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _plan(conn, sql: str, params: tuple[object, ...]) -> str:
    rows = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
    return " ".join(str(row[3]) for row in rows)


def test_hot_path_queries_use_indexes(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "plans.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        turns = _plan(
            conn,
            "SELECT turn_id FROM turns WHERE status = 'queued'"
            " ORDER BY id LIMIT 1",
            (),
        )
        triggers = _plan(
            conn,
            "SELECT trigger_id, tenant_id, source_id FROM triggers"
            " WHERE disposition = 'pending' ORDER BY id LIMIT 20",
            (),
        )
        tickets = _plan(
            conn,
            "SELECT ticket_id FROM tickets WHERE tenant_id = ?"
            " AND state = 'open' ORDER BY id DESC LIMIT 100",
            ("default",),
        )
    finally:
        conn.close()
    assert "idx_turns_status_id" in turns
    assert "idx_triggers_disposition_id" in triggers
    assert "idx_tickets_tenant_state_id" in tickets

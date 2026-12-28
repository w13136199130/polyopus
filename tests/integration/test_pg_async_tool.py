"""PostgreSQL async tool execution through JobRuntime + child process."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.db.connection import open_connection
from polyopus.platform.events.store import EventStore
from polyopus.workers import async_tools

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PG_DSN = os.environ.get("POLY_TEST_PG_DSN", "").strip()

pytestmark = pytest.mark.skipif(
    not PG_DSN, reason="POLY_TEST_PG_DSN not configured",
)


@pytest.fixture(scope="module")
def pg_conn() -> Iterator[object]:
    conn = open_connection(PG_DSN)
    try:
        m.apply(conn, m.discover(MIGRATIONS, dialect="postgresql"))
        yield conn
    finally:
        conn.close()


def test_pg_async_tool_runs_and_finalizes(pg_conn: object, tmp_path: Path) -> None:
    conn = pg_conn
    workspace = tmp_path / "ws"
    workspace.mkdir()
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="pg-async",
    )
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread.thread_id, content="运行异步工具",
    )
    async_tools.configure_limits(async_tools.AsyncToolLimits(
        max_workers=4, max_per_tenant=2, max_per_turn=2,
    ))
    try:
        handle = async_tools.start_async_call(
            conn, EventStore(conn), internal="demo.sleep",
            arguments_json=json.dumps({"seconds": 0.1}), risk="low",
            workspace=workspace, timeout_seconds=5.0, tenant_id="default",
            thread_id=thread.thread_id, turn_id=turn_id, run_id="pg_async",
        )
        tool_call_id = str(handle["tool_call_id"])
        deadline = time.time() + 10.0
        status = ""
        while time.time() < deadline:
            row = conn.execute(
                "SELECT status FROM tool_calls WHERE tool_call_id = ?",
                (tool_call_id,),
            ).fetchone()
            status = str(row["status"]) if row is not None else ""
            if status in ("completed", "failed", "timeout", "cancelled"):
                break
            time.sleep(0.05)
        assert status == "completed", status
        event = conn.execute(
            "SELECT type FROM events WHERE turn_id = ?"
            " AND type = 'tool.async_completed' LIMIT 1",
            (turn_id,),
        ).fetchone()
        assert event is not None
    finally:
        async_tools.configure_limits(None)

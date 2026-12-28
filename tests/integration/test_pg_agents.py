"""PostgreSQL agent creation must not depend on sqlite_master."""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.agents import service as agents
from polyopus.platform.db import migrator as m
from polyopus.platform.db.connection import open_connection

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


def test_pg_create_agent_and_default_subagent(
    pg_conn: object, tmp_path: Path,
) -> None:
    conn = pg_conn
    created = agents.create_agent(
        conn,
        tenant_id="default",
        created_by="u1",
        name="pg-agent-" + secrets.token_hex(4),
        description="created on PostgreSQL",
        system_prompt="hello",
        workspace_root=tmp_path / "workspace",
    )
    assert created["agentId"]
    subagent = conn.execute(
        "SELECT count(*) FROM subagents WHERE tenant_id = 'default'"
        " AND agent_id = ?",
        (created["agentId"],),
    ).fetchone()
    assert int(subagent[0]) >= 1

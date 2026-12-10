"""CAP-25: stop writing the dead config.tools field, keep legacy reads."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.capabilities.resolver import resolve_capabilities
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


@dataclass(frozen=True)
class World:
    conn: sqlite3.Connection
    workspace: Path
    agent_id: str


@pytest.fixture()
def world(tmp_path: Path) -> Iterator[World]:
    conn = m.connect(tmp_path / "cleanup.db")
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="cleanup-pass")
    admin = str(conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()[0])
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by=admin, name="清理专家",
        model="fake", system_prompt="x", workspace_root=workspace,
    )
    try:
        yield World(conn=conn, workspace=workspace,
                    agent_id=str(agent["agentId"]))
    finally:
        conn.close()


def _draft_config(conn: sqlite3.Connection, agent_id: str) -> dict:
    row = conn.execute(
        "SELECT config_json FROM agent_versions WHERE tenant_id = ?"
        " AND agent_id = ? AND version = 0",
        (TENANT, agent_id),
    ).fetchone()
    assert row is not None
    return json.loads(str(row[0]))


def test_new_draft_does_not_write_config_tools(world: World) -> None:
    config = _draft_config(world.conn, world.agent_id)
    assert "tools" not in config
    # knowledge is still the live expert-default KB list (CAP-17).
    assert config["knowledge"] == []


def test_legacy_config_tools_is_still_readable(world: World) -> None:
    conn = world.conn
    config = _draft_config(conn, world.agent_id)
    config["tools"] = ["legacy.tool"]
    conn.execute(
        "UPDATE agent_versions SET config_json = ?"
        " WHERE tenant_id = ? AND agent_id = ? AND version = 0",
        (json.dumps(config), TENANT, world.agent_id),
    )
    conn.commit()
    view = agents.get_agent(
        conn, tenant_id=TENANT, agent_id=world.agent_id,
    )
    assert view["tools"] == ["legacy.tool"]


def test_expert_knowledge_remains_a_live_expert_default(world: World) -> None:
    conn = world.conn
    now = int(time.time())
    conn.execute(
        "INSERT INTO knowledge_bases"
        " (tenant_id, kb_id, name, status, created_at, updated_at)"
        " VALUES (?, 'kb_cleanup', '清理知识库', 'ready', ?, ?)",
        (TENANT, now, now),
    )
    conn.commit()
    agents.update_agent(
        conn, tenant_id=TENANT, agent_id=world.agent_id,
        knowledge=["kb_cleanup"],
    )
    assert _draft_config(conn, world.agent_id)["knowledge"] == ["kb_cleanup"]
    resolved = resolve_capabilities(
        conn, tenant_id=TENANT, agent_id=world.agent_id,
        workspace_root=world.workspace,
    )
    assert resolved.knowledge == ("kb_cleanup",)

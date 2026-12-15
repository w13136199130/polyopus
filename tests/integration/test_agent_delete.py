"""CAP-21: deleting an expert cascades its bindings instead of leaving orphans."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.channels import service as channels
from polyopus.domains.conversations import service as conversations
from polyopus.domains.subagents import service as subagents
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


@dataclass(frozen=True)
class World:
    conn: sqlite3.Connection
    agent_id: str
    thread_id: str


@pytest.fixture()
def world(tmp_path: Path) -> Iterator[World]:
    conn = m.connect(tmp_path / "delete.db")
    m.apply(conn, m.discover(MIGRATIONS))
    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by="admin", name="待删除专家",
        model="fake", system_prompt="x",
    )
    agent_id = str(agent["agentId"])
    subagents.create_subagent(
        conn, tenant_id=TENANT, agent_id=agent_id,
        slug="reviewer", name="审查员",
        description="只读审查。", instructions="给结论。", by="admin",
    )
    agents.publish_agent(conn, tenant_id=TENANT, agent_id=agent_id, by="admin")

    now = int(time.time())
    conn.execute(
        "INSERT INTO channels"
        " (channel_id, tenant_id, kind, display_name, config_json,"
        "  credential_ref, status, created_by, created_at, updated_at)"
        " VALUES ('ch_delete', ?, 'feishu', '删除通道', '{}', NULL,"
        " 'active', 'admin', ?, ?)",
        (TENANT, now, now),
    )
    channels.set_agent_channels(
        conn, tenant_id=TENANT, agent_id=agent_id,
        channel_ids=["ch_delete"], by="admin",
    )
    conn.execute(
        "INSERT INTO agent_files"
        " (tenant_id, agent_id, name, content, updated_at)"
        " VALUES (?, ?, 'NOTES.md', 'keep?', ?)",
        (TENANT, agent_id, now),
    )
    conn.commit()

    thread = conversations.create_thread(
        conn, tenant_id=TENANT, owner_id="alice",
        title="活跃会话", agent_id=agent_id,
    )
    try:
        yield World(conn=conn, agent_id=agent_id, thread_id=thread.thread_id)
    finally:
        conn.close()


def _count(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    row = conn.execute(sql, params).fetchone()
    assert row is not None
    return int(row[0])


def test_delete_agent_cascades_bindings_and_archives_threads(world: World) -> None:
    agents.delete_agent(
        world.conn, tenant_id=TENANT, agent_id=world.agent_id, by="admin",
    )

    agent = world.conn.execute(
        "SELECT deleted_at, name FROM agents WHERE agent_id = ?",
        (world.agent_id,),
    ).fetchone()
    assert agent is not None
    assert agent["deleted_at"] is not None
    assert str(agent["name"]).endswith("deleted-" + world.agent_id)

    assert _count(
        world.conn,
        "SELECT COUNT(*) FROM agent_channels WHERE agent_id = ?",
        (world.agent_id,),
    ) == 0
    assert _count(
        world.conn,
        "SELECT COUNT(*) FROM subagents WHERE agent_id = ?",
        (world.agent_id,),
    ) == 0
    assert _count(
        world.conn,
        "SELECT COUNT(*) FROM agent_files WHERE agent_id = ?",
        (world.agent_id,),
    ) == 0

    thread = world.conn.execute(
        "SELECT status FROM threads WHERE thread_id = ?", (world.thread_id,),
    ).fetchone()
    assert thread is not None
    assert str(thread["status"]) == "archived"


def test_delete_agent_records_before_counts_for_audit(world: World) -> None:
    agents.delete_agent(
        world.conn, tenant_id=TENANT, agent_id=world.agent_id, by="admin",
    )

    row = world.conn.execute(
        "SELECT detail_json FROM audit_log WHERE action = 'agent.delete'"
        " ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert row is not None
    detail = json.loads(str(row["detail_json"]))
    assert detail["channels"] == ["ch_delete"]
    # The reviewer plus the built-in 通用子智能体 seeded by create_agent.
    assert detail["subagents"] == 2
    assert detail["archivedThreads"] == 1


def test_deleted_agent_is_invisible_and_cannot_be_republished(
    world: World,
) -> None:
    agents.delete_agent(
        world.conn, tenant_id=TENANT, agent_id=world.agent_id, by="admin",
    )

    with pytest.raises(AppError) as not_found:
        agents.get_agent(
            world.conn, tenant_id=TENANT, agent_id=world.agent_id,
        )
    assert not_found.value.code == "NOT_FOUND"

    with pytest.raises(AppError):
        agents.publish_agent(
            world.conn, tenant_id=TENANT, agent_id=world.agent_id, by="admin",
        )

# T-CAP-EXP-07

"""CAP-06: every entry creates threads through one factory."""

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
from polyopus.domains.intake import service as intake
from polyopus.domains.subagents import service as subagents
from polyopus.domains.tickets import service as tickets
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events.store import EventStore

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


@dataclass(frozen=True)
class World:
    conn: sqlite3.Connection
    admin_id: str
    agent_id: str
    source_id: str


@pytest.fixture()
def world(tmp_path: Path) -> Iterator[World]:
    db = tmp_path / "factory.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="factory-pass")
    row = conn.execute("SELECT user_id FROM users WHERE username = 'admin'").fetchone()
    assert row is not None
    admin_id = str(row[0])

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by=admin_id,
        name="通道专家", model="fake", system_prompt="x",
        workspace_root=workspace,
    )
    agent_id = str(agent["agentId"])
    subagents.create_subagent(
        conn, tenant_id=TENANT, agent_id=agent_id,
        slug="reviewer", name="审查员",
        description="只读审查。", instructions="给结论。",
        by=admin_id,
    )
    agents.publish_agent(
        conn, tenant_id=TENANT, agent_id=agent_id, by=admin_id,
        workspace_root=workspace,
    )

    source_id = "src_factory"
    now = int(time.time())
    conn.execute(
        "INSERT INTO channels"
        " (channel_id, tenant_id, kind, display_name, config_json,"
        "  credential_ref, status, created_by, created_at, updated_at)"
        " VALUES ('ch_factory', ?, 'feishu', '工厂通道', '{}', NULL,"
        " 'active', ?, ?, ?)",
        (TENANT, admin_id, now, now),
    )
    channels.set_agent_channels(
        conn, tenant_id=TENANT, agent_id=agent_id,
        channel_ids=["ch_factory"], by=admin_id,
    )
    conn.execute(
        "INSERT INTO sources"
        " (tenant_id, source_id, kind, name, config_json, status, created_at, updated_at)"
        " VALUES (?, ?, 'webhook', 'factory', ?, 'active', ?, ?)",
        (
            TENANT, source_id,
            json.dumps({
                # Stale mirror must lose to agent_channels.
                "agent_id": "ag_stale_mirror",
                "channel_id": "ch_factory",
                "allow_actors": [],
                "explicit_patterns": [],
                "default_scope": ["workspace:default", "fs:write"],
                "reply_style": "full",
            }, ensure_ascii=False),
            now, now,
        ),
    )
    conn.commit()
    try:
        yield World(conn=conn, admin_id=admin_id, agent_id=agent_id,
                    source_id=source_id)
    finally:
        conn.close()


def _thread_row(conn: sqlite3.Connection, thread_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM threads WHERE thread_id = ?", (thread_id,),
    ).fetchone()
    assert row is not None
    return row


def test_factory_inherits_expert_subagents_for_system_owner(world: World) -> None:
    thread = conversations.create_thread(
        world.conn, tenant_id=TENANT, owner_id="system",
        title="系统入口", agent_id=world.agent_id,
    )
    assert thread.agent_id == world.agent_id
    assert thread.agent_version_id is not None
    assert set(thread.settings["subagentIds"]) == {
        "general-purpose", "reviewer",
    }


def test_explicit_empty_override_is_kept(world: World) -> None:
    thread = conversations.create_thread(
        world.conn, tenant_id=TENANT, owner_id="system",
        title="显式关闭", agent_id=world.agent_id,
        settings={"subagentIds": []},
    )
    assert thread.settings["subagentIds"] == []


def _open_channel_ticket(world: World, suffix: str = "1") -> str:
    trigger_id = f"trg_factory_{suffix}"
    now = int(time.time())
    world.conn.execute(
        "INSERT INTO triggers"
        " (tenant_id, trigger_id, source_id, dedupe_key, thread_key,"
        "  actor_id, actor_kind, payload_json, disposition, received_at)"
        " VALUES (?, ?, ?, ?, 'ci:main', 'alice', 'user', ?, 'accepted', ?)",
        (
            TENANT, trigger_id, world.source_id, f"d{suffix}",
            json.dumps({"text": "/polyopus 排查构建失败"}, ensure_ascii=False),
            now,
        ),
    )
    world.conn.commit()
    source = world.conn.execute(
        "SELECT * FROM sources WHERE source_id = ?", (world.source_id,),
    ).fetchone()
    assert source is not None
    ticket_id = intake.open_ticket(
        world.conn, EventStore(world.conn), source, trigger_id,
    )
    return tickets.thread_of_ticket(world.conn, ticket_id)


def test_channel_ticket_uses_the_same_factory(world: World) -> None:
    thread_id = _open_channel_ticket(world)
    row = _thread_row(world.conn, thread_id)

    assert str(row["owner_id"]) == "system"
    assert str(row["agent_id"]) == world.agent_id
    assert row["agent_version_id"] is not None
    settings = json.loads(str(row["settings_json"]))
    assert set(settings["subagentIds"]) == {"general-purpose", "reviewer"}


def test_manual_ticket_gets_a_plain_system_thread(world: World) -> None:
    ticket_id = tickets.create_manual(
        world.conn, EventStore(world.conn),
        tenant_id=TENANT, created_by=world.admin_id, title="手动任务",
    )
    thread_id = tickets.thread_of_ticket(world.conn, ticket_id)
    row = _thread_row(world.conn, thread_id)
    assert str(row["owner_id"]) == "system"
    assert row["agent_id"] is None
    assert json.loads(str(row["settings_json"])) == {}


def test_channel_and_ui_threads_resolve_the_same_capabilities(world: World) -> None:
    from polyopus.domains.capabilities.resolver import resolve_capabilities

    ui = conversations.create_thread(
        world.conn, tenant_id=TENANT, owner_id=world.admin_id,
        title="UI 入口", agent_id=world.agent_id,
    )
    channel_id = _open_channel_ticket(world, "cmp")
    channel = _thread_row(world.conn, channel_id)

    ui_effective = resolve_capabilities(
        world.conn, tenant_id=TENANT, agent_id=world.agent_id,
        settings=ui.settings, version_id=ui.agent_version_id,
    )
    channel_effective = resolve_capabilities(
        world.conn, tenant_id=TENANT, agent_id=world.agent_id,
        settings=json.loads(str(channel["settings_json"])),
        version_id=str(channel["agent_version_id"]),
    )

    assert channel_effective.model == ui_effective.model
    assert channel_effective.tools == ui_effective.tools
    assert channel_effective.subagents == ui_effective.subagents
    assert channel_effective.knowledge == ui_effective.knowledge
    assert channel_effective.connectors == ui_effective.connectors


def test_stale_channel_binding_warns_and_does_not_bind_an_expert(
    world: World,
) -> None:
    conn = world.conn
    now = int(time.time())
    conn.execute(
        "INSERT INTO sources"
        " (tenant_id, source_id, kind, name, config_json, status, created_at, updated_at)"
        " VALUES (?, 'src_missing', 'webhook', 'missing', ?, 'active', ?, ?)",
        (
            TENANT,
            json.dumps({
                "channel_id": "ch_missing",
                "allow_actors": [],
                "explicit_patterns": [],
                "default_scope": ["workspace:default"],
                "reply_style": "full",
            }, ensure_ascii=False),
            now, now,
        ),
    )
    conn.execute(
        "INSERT INTO agent_channels"
        " (tenant_id, agent_id, channel_id, enabled, created_at, updated_at)"
        " VALUES (?, 'ag_missing', 'ch_missing', 1, ?, ?)",
        (TENANT, now, now),
    )
    conn.execute(
        "INSERT INTO triggers"
        " (tenant_id, trigger_id, source_id, dedupe_key, thread_key,"
        "  actor_id, actor_kind, payload_json, disposition, received_at)"
        " VALUES (?, 'trg_missing', 'src_missing', 'd1', 'ci:main',"
        " 'alice', 'user', ?, 'accepted', ?)",
        (TENANT, json.dumps({"text": "build failed"}, ensure_ascii=False), now),
    )
    conn.commit()
    source = conn.execute(
        "SELECT * FROM sources WHERE source_id = 'src_missing'",
    ).fetchone()
    assert source is not None
    ticket_id = intake.open_ticket(
        conn, EventStore(conn), source, "trg_missing",
    )
    thread_id = tickets.thread_of_ticket(conn, ticket_id)
    row = _thread_row(conn, thread_id)
    assert row["agent_id"] is None

    assert conn.execute(
        "SELECT 1 FROM audit_log WHERE action = 'channel.agent_missing'"
        " ORDER BY id DESC LIMIT 1",
    ).fetchone() is not None
    assert conn.execute(
        "SELECT COUNT(*) FROM notifications WHERE kind = 'system'"
        " AND title = '通道绑定失效'",
    ).fetchone()[0] >= 1

# T-CAP-EXP-03

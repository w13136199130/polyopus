"""Channel multi-expert routing: rules, sticky threads and new-thread switch."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.channels import routing
from polyopus.domains.channels import service as channels
from polyopus.domains.intake import service as intake
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"
CHANNEL = "ch_route"
SOURCE = "src_route"


@dataclass(frozen=True)
class World:
    conn: sqlite3.Connection
    workspace: Path
    admin_id: str
    review_id: str
    data_id: str
    source: sqlite3.Row


def _agent(world_conn, admin, workspace, name):
    row = agents.create_agent(
        world_conn, tenant_id=TENANT, created_by=admin, name=name,
        model="fake", system_prompt=name, workspace_root=workspace,
    )
    agent_id = str(row["agentId"])
    agents.publish_agent(
        world_conn, tenant_id=TENANT, agent_id=agent_id, by=admin,
        workspace_root=workspace,
    )
    return agent_id


@pytest.fixture()
def world(tmp_path: Path) -> Iterator[World]:
    conn = m.connect(tmp_path / "routing.db")
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="route-pass")
    admin = str(conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()[0])
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    review = _agent(conn, admin, workspace, "审查专家")
    data = _agent(conn, admin, workspace, "数据专家")
    now = int(time.time())
    conn.execute(
        "INSERT INTO channels (channel_id, tenant_id, kind, display_name,"
        " config_json, credential_ref, status, created_by, created_at, updated_at)"
        " VALUES (?, ?, 'feishu', '路由通道', '{}', NULL, 'active', ?, ?, ?)",
        (CHANNEL, TENANT, admin, now, now),
    )
    channels.set_agent_channels(
        conn, tenant_id=TENANT, agent_id=review, channel_ids=[CHANNEL],
        by=admin,
    )
    conn.execute(
        "INSERT INTO sources (tenant_id, source_id, kind, name, config_json,"
        " status, created_at, updated_at) VALUES (?, ?, 'channel_feishu',"
        " '路由源', ?, 'active', ?, ?)",
        (TENANT, SOURCE, json.dumps({"channel_id": CHANNEL}), now, now),
    )
    conn.commit()
    source = conn.execute(
        "SELECT * FROM sources WHERE source_id = ?", (SOURCE,),
    ).fetchone()
    assert source is not None
    try:
        yield World(conn=conn, workspace=workspace, admin_id=admin,
                    review_id=review, data_id=data, source=source)
    finally:
        conn.close()


def _trigger(world: World, n: int, routed: str, text: str) -> str:
    body = {
        "kind": "feishu.message", "external_id": f"m{n}",
        "thread_key": "chat_route", "actor": {"id": "ou_a", "kind": "user"},
        "text": text,
        "routing": {"agentId": routed, "matchType": "command",
                    "routeId": "cr_test", "source": "explicit"},
    }
    trigger_id, _, duplicate = intake.receive(
        world.conn, EventStore(world.conn), world.source, body,
        headers_actor="ou_a",
    )
    assert duplicate is False
    return trigger_id


def test_rules_sticky_and_explicit_override(world: World) -> None:
    routing.set_routes(
        world.conn, tenant_id=TENANT, channel_id=CHANNEL, by=world.admin_id,
        items=[
            {"priority": 10, "matchType": "command", "pattern": "/review",
             "agentId": world.review_id},
            {"priority": 20, "matchType": "mention", "pattern": "数据专家",
             "agentId": world.data_id},
            {"priority": 100, "matchType": "default", "pattern": "",
             "agentId": world.review_id},
        ],
    )
    first = routing.resolve(
        world.conn, tenant_id=TENANT, channel_id=CHANNEL,
        thread_key="chat_route", text="你好",
    )
    assert first.agent_id == world.review_id and first.source == "rule"

    routing.set_state(
        world.conn, tenant_id=TENANT, channel_id=CHANNEL,
        thread_key="chat_route", agent_id=world.review_id,
    )
    sticky = routing.resolve(
        world.conn, tenant_id=TENANT, channel_id=CHANNEL,
        thread_key="chat_route", text="普通消息",
    )
    assert sticky.source == "sticky" and sticky.agent_id == world.review_id

    switched = routing.resolve(
        world.conn, tenant_id=TENANT, channel_id=CHANNEL,
        thread_key="chat_route", text="@数据专家 看下指标",
        mentions=("数据专家",),
    )
    assert switched.source == "explicit" and switched.agent_id == world.data_id


def test_switch_opens_a_new_thread_and_keeps_route_state(world: World) -> None:
    routing.set_routes(
        world.conn, tenant_id=TENANT, channel_id=CHANNEL, by=world.admin_id,
        items=[
            {"priority": 10, "matchType": "command", "pattern": "/review",
             "agentId": world.review_id},
            {"priority": 20, "matchType": "command", "pattern": "/data",
             "agentId": world.data_id},
            {"priority": 100, "matchType": "default", "pattern": "",
             "agentId": world.review_id},
        ],
    )
    first = intake.process(
        world.conn, EventStore(world.conn), world.source,
        _trigger(world, 1, world.review_id, "/review 查一下"),
    )
    assert first is not None
    second = intake.process(
        world.conn, EventStore(world.conn), world.source,
        _trigger(world, 2, world.review_id, "/review 再查"),
    )
    assert second == first  # same expert fans out into the same ticket
    third = intake.process(
        world.conn, EventStore(world.conn), world.source,
        _trigger(world, 3, world.data_id, "/data 看指标"),
    )
    assert third is not None and third != first

    threads = world.conn.execute(
        "SELECT thread_id, agent_id FROM threads WHERE agent_id IN (?, ?)"
        " ORDER BY id", (world.review_id, world.data_id),
    ).fetchall()
    assert {str(row["agent_id"]) for row in threads} == {
        world.review_id, world.data_id,
    }
    state = routing.state_of(
        world.conn, tenant_id=TENANT, channel_id=CHANNEL,
        thread_key="chat_route",
    )
    assert state is not None and state["agentId"] == world.data_id

    back = intake.process(
        world.conn, EventStore(world.conn), world.source,
        _trigger(world, 4, world.review_id, "/review 回到审查"),
    )
    assert back == first  # prior expert's open ticket is resumed
    state = routing.state_of(
        world.conn, tenant_id=TENANT, channel_id=CHANNEL,
        thread_key="chat_route",
    )
    assert state is not None and state["agentId"] == world.review_id


def test_route_validation_and_stale_state_fallback(world: World) -> None:
    with pytest.raises(AppError) as bad:
        routing.set_routes(
            world.conn, tenant_id=TENANT, channel_id=CHANNEL,
            items=[{"priority": 1, "matchType": "default",
                    "agentId": "ag_missing"}],
        )
    assert bad.value.code == "VALIDATION_FAILED"

    routing.set_state(
        world.conn, tenant_id=TENANT, channel_id=CHANNEL,
        thread_key="chat_route", agent_id="ag_missing",
    )
    decision = routing.resolve(
        world.conn, tenant_id=TENANT, channel_id=CHANNEL,
        thread_key="chat_route", text="hello",
    )
    assert decision.stale is True
    assert decision.source == "binding"
    assert decision.agent_id == world.review_id
    assert routing.state_of(
        world.conn, tenant_id=TENANT, channel_id=CHANNEL,
        thread_key="chat_route",
    ) is None

# T-CHANNEL-ROUTE

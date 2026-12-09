"""Shared capability fixtures (docs/53 CAP-01).

The world is deliberately small but realistic: two users, three experts
(draft / published / custom) and the two thread entry points that already go
through ``conversations.create_thread``. Channel and team entries join this
fixture once CAP-06 unifies the thread factory.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import service as conversations
from polyopus.domains.identity import admin as identity_admin
from polyopus.domains.subagents import service as subagents
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


@dataclass(frozen=True)
class CapabilityWorld:
    conn: sqlite3.Connection
    workspace: Path
    admin_id: str
    member_id: str
    experts: dict[str, str]
    threads: dict[str, str]


@pytest.fixture()
def capability_world(tmp_path: Path) -> Iterator[CapabilityWorld]:
    db = tmp_path / "capability.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="capability-pass")
    admin_row = conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()
    assert admin_row is not None
    admin_id = str(admin_row[0])

    member = identity_admin.create_user(
        conn,
        tenant_id=TENANT,
        username="member",
        display_name="Member",
        password="member-pass",
        roles=["member"],
        by=admin_id,
    )
    member_id = str(member["userId"])

    workspace = tmp_path / "workspace"
    workspace.mkdir()

    draft = agents.create_agent(
        conn,
        tenant_id=TENANT,
        created_by=admin_id,
        name="草稿专家",
        model="fake",
        system_prompt="draft",
        workspace_root=workspace,
    )
    draft_id = str(draft["agentId"])

    published = agents.create_agent(
        conn,
        tenant_id=TENANT,
        created_by=admin_id,
        name="已发布专家",
        model="fake",
        system_prompt="published",
        workspace_root=workspace,
    )
    published_id = str(published["agentId"])
    agents.publish_agent(
        conn,
        tenant_id=TENANT,
        agent_id=published_id,
        by=admin_id,
        workspace_root=workspace,
    )

    custom = agents.create_agent(
        conn,
        tenant_id=TENANT,
        created_by=admin_id,
        name="自定义专家",
        model="fake",
        system_prompt="custom",
        workspace_root=workspace,
    )
    custom_id = str(custom["agentId"])
    subagents.create_subagent(
        conn,
        tenant_id=TENANT,
        agent_id=custom_id,
        slug="reviewer",
        name="审查员",
        description="只读审查代码与文档。",
        instructions="只给结论、依据和未解决项。",
        by=admin_id,
    )
    agents.publish_agent(
        conn,
        tenant_id=TENANT,
        agent_id=custom_id,
        by=admin_id,
        workspace_root=workspace,
    )

    ui = conversations.create_thread(
        conn,
        tenant_id=TENANT,
        owner_id=member_id,
        title="UI 入口",
        agent_id=published_id,
    )
    branch = conversations.create_thread(
        conn,
        tenant_id=TENANT,
        owner_id=member_id,
        title="分支",
        agent_id=published_id,
        branch_of=ui.thread_id,
    )
    custom_thread = conversations.create_thread(
        conn,
        tenant_id=TENANT,
        owner_id=member_id,
        title="自定义入口",
        agent_id=custom_id,
    )

    try:
        yield CapabilityWorld(
            conn=conn,
            workspace=workspace,
            admin_id=admin_id,
            member_id=member_id,
            experts={
                "draft": draft_id,
                "published": published_id,
                "custom": custom_id,
            },
            threads={
                "ui": ui.thread_id,
                "branch": branch.thread_id,
                "custom": custom_thread.thread_id,
            },
        )
    finally:
        conn.close()

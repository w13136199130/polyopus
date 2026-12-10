"""CAP-02: the resolver is a pure merge of catalog, expert and session."""

from __future__ import annotations

import time

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.capabilities.resolver import resolve_capabilities
from polyopus.domains.conversations import service as conversations
from polyopus.domains.tools import service as tools_service
from polyopus.platform.errors import AppError

TENANT = "default"


def test_published_expert_baseline(capability_world) -> None:
    world = capability_world
    resolved = resolve_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["published"],
        workspace_root=world.workspace,
    )

    assert resolved.model == "fake"
    assert len(resolved.prompt_hash) == 64
    assert resolved.tools == tuple(sorted(tools_service.BASELINE_TOOLS))
    assert resolved.subagents == ("general-purpose",)
    assert resolved.skills == ()
    assert resolved.connectors == ()
    assert resolved.knowledge == ()
    assert resolved.channels == ()
    assert resolved.memory == {"enabled": True, "scope": "user"}
    assert resolved.provenance["tools"] == "expert"
    assert resolved.provenance["model"] == "expert"
    assert resolved.version_id is not None


def test_session_overrides_win_and_are_marked(capability_world) -> None:
    world = capability_world
    resolved = resolve_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["custom"],
        settings={
            "model": "session-model",
            "connectorIds": ["ci_1"],
            "kbIds": ["kb_1"],
            "subagentIds": ["reviewer", "ghost"],
        },
        workspace_root=world.workspace,
    )

    assert resolved.model == "session-model"
    assert resolved.connectors == ("ci_1",)
    assert resolved.knowledge == ("kb_1",)
    assert resolved.subagents == ("reviewer",)  # ghost is dropped
    assert resolved.provenance["model"] == "session"
    assert resolved.provenance["connectors"] == "session"
    assert resolved.provenance["knowledge"] == "session"
    assert resolved.provenance["subagents"] == "session"


def test_disabled_subagent_is_not_selectable(capability_world) -> None:
    world = capability_world
    world.conn.execute(
        "UPDATE subagents SET enabled = 0"
        " WHERE tenant_id = ? AND agent_id = ? AND subagent_id = 'reviewer'",
        (TENANT, world.experts["custom"]),
    )
    world.conn.commit()

    resolved = resolve_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["custom"],
        settings={"subagentIds": ["reviewer"]},
        workspace_root=world.workspace,
    )
    assert resolved.subagents == ()


def test_explicit_tool_setting_excludes_a_builtin(capability_world) -> None:
    world = capability_world
    tools_service.ensure_builtin_tools(world.conn)
    world.conn.execute(
        "INSERT INTO tool_settings"
        " (tenant_id, agent_id, tool_key, enabled, updated_at)"
        " VALUES (?, ?, 'fs.write', 0, ?)"
        " ON CONFLICT(tenant_id, agent_id, tool_key) DO UPDATE SET"
        " enabled = 0, updated_at = excluded.updated_at",
        (TENANT, world.experts["published"], int(time.time())),
    )
    world.conn.commit()

    resolved = resolve_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["published"],
        workspace_root=world.workspace,
    )
    assert "fs.write" not in resolved.tools
    assert "fs.read" in resolved.tools
    assert resolved.provenance["tools"] == "expert"


def test_global_disable_wins_over_expert_default(capability_world) -> None:
    world = capability_world
    tools_service.ensure_builtin_tools(world.conn)
    tools_service.set_global_enabled(world.conn, "time.now", False)

    resolved = resolve_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["published"],
        workspace_root=world.workspace,
    )
    assert "time.now" not in resolved.tools
    assert "fs.read" in resolved.tools


def test_version_pin_ignores_later_publishes(capability_world) -> None:
    world = capability_world
    thread = conversations.get_thread(
        world.conn,
        tenant_id=TENANT,
        owner_id=world.member_id,
        thread_id=world.threads["ui"],
    )
    pinned = thread.agent_version_id
    assert pinned is not None

    agents.update_agent(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["published"],
        model="model-v2",
    )
    agents.publish_agent(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["published"],
        by=world.admin_id,
        workspace_root=world.workspace,
    )

    old = resolve_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["published"],
        version_id=pinned,
        workspace_root=world.workspace,
    )
    latest = resolve_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["published"],
        workspace_root=world.workspace,
    )
    assert old.model == "fake"
    assert latest.model == "model-v2"
    assert old.version_id == pinned
    assert latest.version_id != pinned


def test_unknown_expert_raises_not_found(capability_world) -> None:
    with pytest.raises(AppError) as raised:
        resolve_capabilities(
            capability_world.conn,
            tenant_id=TENANT,
            agent_id="ag_missing",
        )
    assert raised.value.code == "NOT_FOUND"


def test_to_dict_is_api_shaped(capability_world) -> None:
    world = capability_world
    payload = resolve_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["published"],
        workspace_root=world.workspace,
    ).to_dict()

    assert payload["agentId"] == world.experts["published"]
    assert isinstance(payload["tools"], list)
    assert payload["provenance"]["tools"] == "expert"

# T-CAP-EXP-01

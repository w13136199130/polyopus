"""CAP-01: the golden world covers draft/published/custom and both entries."""

from __future__ import annotations

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import service as conversations
from polyopus.domains.subagents import service as subagents


def test_world_has_two_users_and_three_experts(capability_world) -> None:
    world = capability_world
    users = world.conn.execute("SELECT COUNT(*) FROM users").fetchone()
    assert users is not None and users[0] == 2
    assert set(world.experts) == {"draft", "published", "custom"}

    draft = agents.get_agent(
        world.conn,
        tenant_id="default",
        agent_id=world.experts["draft"],
    )
    published = agents.get_agent(
        world.conn,
        tenant_id="default",
        agent_id=world.experts["published"],
    )
    assert draft["status"] == "draft"
    assert published["status"] == "published"


def test_custom_expert_installs_a_second_subagent(capability_world) -> None:
    world = capability_world
    items = subagents.list_subagents(
        world.conn,
        tenant_id="default",
        agent_id=world.experts["custom"],
    )
    assert {item["subagentId"] for item in items} == {"general-purpose", "reviewer"}


def test_threads_pin_the_expert_and_branch_from_the_ui_thread(
    capability_world,
) -> None:
    world = capability_world
    ui = conversations.get_thread(
        world.conn,
        tenant_id="default",
        owner_id=world.member_id,
        thread_id=world.threads["ui"],
    )
    branch = conversations.get_thread(
        world.conn,
        tenant_id="default",
        owner_id=world.member_id,
        thread_id=world.threads["branch"],
    )
    assert ui.agent_id == world.experts["published"]
    assert branch.branch_of == ui.thread_id
    assert branch.agent_version_id == ui.agent_version_id


def test_custom_thread_inherits_enabled_subagents(capability_world) -> None:
    world = capability_world
    thread = conversations.get_thread(
        world.conn,
        tenant_id="default",
        owner_id=world.member_id,
        thread_id=world.threads["custom"],
    )
    assert set(thread.settings["subagentIds"]) == {"general-purpose", "reviewer"}


@pytest.mark.parametrize("entry", ["ui", "branch", "custom"])
def test_every_entry_pins_a_version(capability_world, entry: str) -> None:
    world = capability_world
    thread = conversations.get_thread(
        world.conn,
        tenant_id="default",
        owner_id=world.member_id,
        thread_id=world.threads[entry],
    )
    assert thread.agent_version_id is not None

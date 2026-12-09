"""CAP-17: expert-default knowledge bases with session overrides."""

from __future__ import annotations

import time

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.capabilities.resolver import resolve_capabilities
from polyopus.platform.errors import AppError

TENANT = "default"


def _kb(world, kb_id: str, name: str) -> None:
    now = int(time.time())
    world.conn.execute(
        "INSERT INTO knowledge_bases"
        " (tenant_id, kb_id, name, status, created_at, updated_at)"
        " VALUES (?, ?, ?, 'ready', ?, ?)",
        (TENANT, kb_id, name, now, now),
    )
    world.conn.commit()


def test_expert_default_knowledge_is_published(capability_world) -> None:
    world = capability_world
    _kb(world, "kb_a", "知识库 A")
    _kb(world, "kb_b", "知识库 B")
    agents.update_agent(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"],
        knowledge=["kb_a", "kb_b"],
    )
    agents.publish_agent(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"], by=world.admin_id,
        workspace_root=world.workspace,
    )
    view = agents.get_agent(
        world.conn, tenant_id=TENANT, agent_id=world.experts["published"],
    )
    assert view["knowledge"] == ["kb_a", "kb_b"]

    resolved = resolve_capabilities(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"],
        workspace_root=world.workspace,
    )
    assert resolved.knowledge == ("kb_a", "kb_b")
    assert resolved.provenance["knowledge"] == "expert"


def test_session_kb_must_stay_inside_expert_defaults(capability_world) -> None:
    world = capability_world
    _kb(world, "kb_a", "知识库 A")
    _kb(world, "kb_b", "知识库 B")
    _kb(world, "kb_c", "知识库 C")
    agents.update_agent(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"],
        knowledge=["kb_a", "kb_b"],
    )
    agents.publish_agent(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"], by=world.admin_id,
        workspace_root=world.workspace,
    )
    resolved = resolve_capabilities(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"],
        settings={"kbIds": ["kb_b", "kb_c"]},
        workspace_root=world.workspace,
    )
    assert resolved.knowledge == ("kb_b",)
    assert resolved.provenance["knowledge"] == "session"


def test_no_expert_default_keeps_legacy_session_choice(capability_world) -> None:
    world = capability_world
    _kb(world, "kb_a", "知识库 A")
    resolved = resolve_capabilities(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"],
        settings={"kbIds": ["kb_a"]},
        workspace_root=world.workspace,
    )
    assert resolved.knowledge == ("kb_a",)


def test_unknown_kb_is_rejected(capability_world) -> None:
    with pytest.raises(AppError) as raised:
        agents.update_agent(
            capability_world.conn, tenant_id=TENANT,
            agent_id=capability_world.experts["published"],
            knowledge=["kb_missing"],
        )
    assert raised.value.code == "VALIDATION_FAILED"
    assert raised.value.details["field"] == "knowledge"


def test_publish_blocks_a_deleted_kb(capability_world) -> None:
    world = capability_world
    _kb(world, "kb_a", "知识库 A")
    agents.update_agent(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"], knowledge=["kb_a"],
    )
    world.conn.execute(
        "UPDATE knowledge_bases SET deleted_at = ? WHERE tenant_id = ?"
        " AND kb_id = 'kb_a'",
        (int(time.time()), TENANT),
    )
    world.conn.commit()
    with pytest.raises(AppError) as raised:
        agents.publish_agent(
            world.conn, tenant_id=TENANT,
            agent_id=world.experts["published"], by=world.admin_id,
            workspace_root=world.workspace,
        )
    assert raised.value.code == "VALIDATION_FAILED"
    assert any(
        "knowledge_missing:kb_a" in str(item)
        for item in raised.value.details.get("fields", [])
    )

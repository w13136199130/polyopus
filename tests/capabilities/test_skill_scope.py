"""CAP-13: skill enablement belongs to the expert, not the tenant."""

from __future__ import annotations

import json

from polyopus.domains.agents import files as agent_files
from polyopus.domains.capabilities.resolver import resolve_capabilities
from polyopus.domains.skills import service as skills

TENANT = "default"
SKILL = "bi_summary01"


def _bind(world, agent_id: str, enabled: bool) -> None:
    skills.set_agent_bindings(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        skill_ids=[SKILL], enabled={SKILL: enabled},
        by=world.admin_id, workspace_root=world.workspace,
    )


def _enabled(world, agent_id: str) -> bool:
    items = skills.agent_bindings(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        workspace_root=world.workspace,
    )
    return bool(items[0]["enabled"])


def test_disabling_for_one_expert_keeps_the_other(capability_world) -> None:
    world = capability_world
    a = world.experts["published"]
    b = world.experts["custom"]
    _bind(world, a, enabled=False)
    _bind(world, b, enabled=True)

    assert _enabled(world, a) is False
    assert _enabled(world, b) is True

    resolved = resolve_capabilities(
        world.conn, tenant_id=TENANT, agent_id=a,
        workspace_root=world.workspace,
    )
    assert SKILL not in resolved.skills


def test_binding_files_only_materialise_enabled_entries(capability_world) -> None:
    world = capability_world
    a = world.experts["published"]
    _bind(world, a, enabled=False)
    assert skills.binding_files(
        world.conn, tenant_id=TENANT, agent_id=a,
        workspace_root=world.workspace,
    ) == {}

    _bind(world, a, enabled=True)
    files = skills.binding_files(
        world.conn, tenant_id=TENANT, agent_id=a,
        workspace_root=world.workspace,
    )
    assert f"skills/{SKILL}/SKILL.md" in files


def test_legacy_skill_ids_format_is_enabled(capability_world) -> None:
    world = capability_world
    a = world.experts["published"]
    agent_files.put_file(
        world.conn, tenant_id=TENANT, agent_id=a, name="SKILLS.json",
        content=json.dumps({"skillIds": [SKILL]}),
        by=world.admin_id, workspace_root=world.workspace,
    )
    entries = skills.read_binding_entries(
        world.conn, tenant_id=TENANT, agent_id=a,
        workspace_root=world.workspace,
    )
    assert entries == [{"skillId": SKILL, "enabled": True}]
    assert _enabled(world, a) is True


def test_tenant_disable_still_wins(capability_world) -> None:
    world = capability_world
    a = world.experts["published"]
    _bind(world, a, enabled=True)
    skills.set_skill_enabled(
        world.workspace, tenant_id=TENANT, skill_id=SKILL, enabled=False,
    )
    assert _enabled(world, a) is False
    skills.set_skill_enabled(
        world.workspace, tenant_id=TENANT, skill_id=SKILL, enabled=True,
    )
    assert _enabled(world, a) is True


def test_written_binding_uses_the_versioned_shape(capability_world) -> None:
    world = capability_world
    a = world.experts["published"]
    _bind(world, a, enabled=False)
    row = world.conn.execute(
        "SELECT content FROM agent_files WHERE tenant_id = ? AND agent_id = ?"
        " AND name = 'SKILLS.json'",
        (TENANT, a),
    ).fetchone()
    assert row is not None
    payload = json.loads(str(row[0]))
    assert payload["version"] == 2
    assert payload["skills"] == [{"id": SKILL, "enabled": False}]

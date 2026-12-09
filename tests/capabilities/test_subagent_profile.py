"""CAP-15a: subagent capability profile schema and intersection helpers."""

from __future__ import annotations

from polyopus.domains.capabilities.resolver import resolve_capabilities
from polyopus.domains.capabilities.subagents import (
    child_knowledge,
    child_skills,
    child_tools,
    parse_profile,
)
from polyopus.domains.subagents import service as subagents

TENANT = "default"
PARENT_TOOLS = ("fs.read", "fs.write", "demo.sleep")


def test_default_profile_is_read_only_and_parent_scoped() -> None:
    profile = parse_profile(None)
    assert profile.tools is None
    assert profile.memory_scope == "parent"
    assert child_tools(PARENT_TOOLS, profile) == ("fs.read",)


def test_explicit_tool_allowlist_is_intersected_with_parent() -> None:
    profile = parse_profile({"tools": ["fs.read", "fs.write", "mcp.x"]})
    assert child_tools(PARENT_TOOLS, profile) == ("fs.read", "fs.write")

    write_only = parse_profile({"tools": ["fs.write"]})
    assert child_tools(PARENT_TOOLS, write_only) == ("fs.write",)


def test_skills_and_knowledge_inherit_or_restrict() -> None:
    parent_skills = ("a", "b")
    parent_kb = ("kb1", "kb2")
    inherited = parse_profile(None)
    assert child_skills(parent_skills, inherited) == parent_skills
    assert child_knowledge(parent_kb, inherited) == parent_kb

    restricted = parse_profile({"skills": ["b"], "knowledge": ["kb2"]})
    assert child_skills(parent_skills, restricted) == ("b",)
    assert child_knowledge(parent_kb, restricted) == ("kb2",)


def test_corrupt_profile_falls_back_to_defaults() -> None:
    profile = parse_profile("{not json")
    assert profile.tools is None
    assert profile.memory_scope == "parent"
    assert parse_profile({"memoryScope": "weird"}).memory_scope == "parent"


def test_service_round_trips_the_profile(capability_world) -> None:
    world = capability_world
    row = subagents.create_subagent(
        world.conn, tenant_id=TENANT, agent_id=world.experts["custom"],
        slug="limited", name="受限子智能体", description="只读",
        instructions="只读。",
        capabilities={"tools": ["fs.read"], "memoryScope": "user"},
        by=world.admin_id,
    )
    assert row["capabilities"]["tools"] == ["fs.read"]
    assert row["capabilities"]["memoryScope"] == "user"

    patched = subagents.update_subagent(
        world.conn, tenant_id=TENANT, agent_id=world.experts["custom"],
        subagent_id="limited", capabilities={"tools": ["fs.write"]},
        by=world.admin_id,
    )
    assert patched["capabilities"]["tools"] == ["fs.write"]
    assert patched["capabilities"]["memoryScope"] == "parent"


def test_resolver_includes_the_profile_in_subagent_specs(capability_world) -> None:
    world = capability_world
    subagents.update_subagent(
        world.conn, tenant_id=TENANT, agent_id=world.experts["custom"],
        subagent_id="reviewer",
        capabilities={"tools": ["fs.read"], "knowledge": ["kb_1"]},
        by=world.admin_id,
    )
    resolved = resolve_capabilities(
        world.conn, tenant_id=TENANT, agent_id=world.experts["custom"],
        workspace_root=world.workspace,
    )
    spec = resolved.subagent_specs["reviewer"]
    assert spec["capabilities"]["tools"] == ["fs.read"]
    assert spec["capabilities"]["knowledge"] == ["kb_1"]


def test_migration_adds_the_capabilities_column(capability_world) -> None:
    columns = {
        str(row[1])
        for row in capability_world.conn.execute(
            "PRAGMA table_info(subagents)",
        ).fetchall()
    }
    assert "capabilities_json" in columns

"""CAP-18: capability mutations leave before/after audit hashes."""

from __future__ import annotations

import json
import time

from polyopus.domains.agents import service as agents
from polyopus.domains.skills import service as skills
from polyopus.domains.subagents import service as subagents
from polyopus.domains.tools import service as tools

TENANT = "default"


def _last(conn, action: str) -> dict:
    row = conn.execute(
        "SELECT actor_id, resource_type, resource_id, detail_json"
        " FROM audit_log WHERE action = ? ORDER BY id DESC LIMIT 1",
        (action,),
    ).fetchone()
    assert row is not None, action
    return {
        "actorId": row["actor_id"],
        "resourceType": row["resource_type"],
        "resourceId": row["resource_id"],
        "detail": json.loads(str(row["detail_json"] or "{}")),
    }


def _kb(conn, kb_id: str) -> None:
    now = int(time.time())
    conn.execute(
        "INSERT INTO knowledge_bases"
        " (tenant_id, kb_id, name, status, created_at, updated_at)"
        " VALUES (?, ?, ?, 'ready', ?, ?)",
        (TENANT, kb_id, kb_id, now, now),
    )
    conn.commit()


def test_tool_binding_is_audited(capability_world) -> None:
    world = capability_world
    items = tools.agent_bindings(
        world.conn, tenant_id=TENANT, agent_id=world.experts["published"],
    )["items"]
    tools.set_agent_bindings(
        world.conn, tenant_id=TENANT, agent_id=world.experts["published"],
        items=[
            {**item, "enabled": False if item["toolKey"] == "fs.write"
             else item["enabled"]}
            for item in items
        ],
        by=world.admin_id,
    )
    entry = _last(world.conn, "tool.bind_agent")
    assert entry["actorId"] == world.admin_id
    assert entry["resourceId"] == world.experts["published"]
    assert entry["detail"]["changed"] is True
    assert entry["detail"]["beforeHash"] != entry["detail"]["afterHash"]


def test_skill_binding_is_audited(capability_world) -> None:
    world = capability_world
    skills.set_agent_bindings(
        world.conn, tenant_id=TENANT, agent_id=world.experts["published"],
        skill_ids=["bi_summary01"], by=world.admin_id,
        workspace_root=world.workspace,
    )
    entry = _last(world.conn, "skill.bind_agent")
    assert entry["resourceId"] == world.experts["published"]
    assert entry["detail"]["skillIds"] == ["bi_summary01"]
    assert entry["detail"]["changed"] is True


def test_knowledge_default_is_audited(capability_world) -> None:
    world = capability_world
    _kb(world.conn, "kb_audit")
    agents.update_agent(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"],
        knowledge=["kb_audit"], by=world.admin_id,
    )
    entry = _last(world.conn, "agent.knowledge_update")
    assert entry["resourceId"] == world.experts["published"]
    assert entry["detail"]["kbIds"] == ["kb_audit"]
    assert entry["detail"]["changed"] is True


def test_subagent_profile_change_is_audited(capability_world) -> None:
    world = capability_world
    subagents.update_subagent(
        world.conn, tenant_id=TENANT, agent_id=world.experts["custom"],
        subagent_id="reviewer",
        capabilities={"tools": ["fs.read"]}, by=world.admin_id,
    )
    entry = _last(world.conn, "subagent.update")
    assert entry["resourceId"] == "reviewer"
    assert entry["detail"]["capabilitiesBeforeHash"]
    assert entry["detail"]["capabilitiesAfterHash"]
    assert (
        entry["detail"]["capabilitiesBeforeHash"]
        != entry["detail"]["capabilitiesAfterHash"]
    )


def test_global_tool_toggle_is_audited(capability_world) -> None:
    world = capability_world
    tools.ensure_builtin_tools(world.conn)
    tools.set_global_enabled(
        world.conn, "time.now", False, by=world.admin_id,
    )
    entry = _last(world.conn, "tool.set_global")
    assert entry["resourceId"] == "time.now"
    assert entry["detail"]["changed"] is True

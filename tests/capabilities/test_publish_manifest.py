"""CAP-09: publish freezes the manifest, validates bindings and exposes a diff."""

from __future__ import annotations

import json

import pytest

from polyopus.domains.agents import files as agent_files
from polyopus.domains.agents import service as agents
from polyopus.domains.capabilities import manifest as capability_manifest
from polyopus.domains.tools import service as tools_service
from polyopus.platform.errors import AppError

TENANT = "default"


def _current_manifest(conn, agent_id: str) -> tuple[str, dict[str, object]]:
    row = conn.execute(
        "SELECT capabilities_json FROM agent_versions"
        " WHERE tenant_id = ? AND agent_id = ? AND is_current = 1",
        (TENANT, agent_id),
    ).fetchone()
    assert row is not None and row[0]
    text = str(row[0])
    parsed = capability_manifest.manifest_from_text(text)
    assert parsed is not None
    return text, parsed


def test_publish_writes_a_hashed_manifest(capability_world) -> None:
    text, manifest = _current_manifest(
        capability_world.conn, capability_world.experts["published"],
    )
    assert manifest["version"] == capability_manifest.MANIFEST_VERSION
    assert "fs.read" in manifest["tools"]
    assert manifest["subagents"] == ["general-purpose"]
    specs = manifest["subagentSpecs"]
    assert isinstance(specs, dict)
    assert "general-purpose" in specs
    assert "instructions" in specs["general-purpose"]
    assert capability_manifest.manifest_hash(text) == (
        capability_manifest.capabilities_hash(manifest)
    )


def test_publish_v2_keeps_v1_manifest(capability_world) -> None:
    world = capability_world
    v1_text, v1_manifest = _current_manifest(
        world.conn, world.experts["published"],
    )
    assert "fs.write" in v1_manifest["tools"]

    tools_service.ensure_builtin_tools(world.conn)
    tools_service.set_agent_bindings(
        world.conn, tenant_id=TENANT, agent_id=world.experts["published"],
        items=[{"toolKey": "fs.write", "enabled": False}],
    )
    agents.publish_agent(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"], by=world.admin_id,
        workspace_root=world.workspace,
    )

    old = world.conn.execute(
        "SELECT capabilities_json FROM agent_versions"
        " WHERE tenant_id = ? AND agent_id = ? AND version = 1",
        (TENANT, world.experts["published"]),
    ).fetchone()
    assert old is not None and str(old[0]) == v1_text

    _, v2_manifest = _current_manifest(
        world.conn, world.experts["published"],
    )
    assert "fs.write" not in v2_manifest["tools"]
    assert "fs.read" in v2_manifest["tools"]


def test_publish_diff_reports_model_and_tool_changes(capability_world) -> None:
    world = capability_world
    agents.update_agent(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"], model="model-v2",
    )
    tools_service.ensure_builtin_tools(world.conn)
    tools_service.set_agent_bindings(
        world.conn, tenant_id=TENANT, agent_id=world.experts["published"],
        items=[{"toolKey": "fs.write", "enabled": False}],
    )

    diff = agents.publish_diff(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"],
        workspace_root=world.workspace,
    )
    assert diff["published"] is not None
    assert diff["published"]["source"] == "snapshot"
    assert diff["draft"]["hash"] != diff["published"]["hash"]
    pairs = {(item["key"], item["kind"]) for item in diff["diffs"]}
    assert ("model", "changed") in pairs
    assert ("tools", "missing") in pairs


def test_publish_blocks_a_skill_that_no_longer_exists(capability_world) -> None:
    world = capability_world
    agent_files.put_file(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"], name="SKILLS.json",
        content=json.dumps({"skillIds": ["ghost_skill"]}),
        by=world.admin_id, workspace_root=world.workspace,
    )
    with pytest.raises(AppError) as raised:
        agents.publish_agent(
            world.conn, tenant_id=TENANT,
            agent_id=world.experts["published"], by=world.admin_id,
            workspace_root=world.workspace,
        )
    assert raised.value.code == "VALIDATION_FAILED"
    fields = raised.value.details.get("fields", [])
    assert any("skill_missing:ghost_skill" in str(item) for item in fields)

# T-CAP-EXP-02

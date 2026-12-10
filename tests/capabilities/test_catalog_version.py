"""CAP-24: catalog-installed subagents track their upstream version."""

from __future__ import annotations

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.capabilities.manifest import manifest_hash
from polyopus.domains.subagents import catalog
from polyopus.domains.subagents import service as subagents
from polyopus.platform.errors import AppError

TENANT = "default"
CATALOG_ID = "code-reviewer"


def _published_hash(world, agent_id: str) -> str:
    row = world.conn.execute(
        "SELECT capabilities_json FROM agent_versions WHERE tenant_id = ?"
        " AND agent_id = ? AND is_current = 1 ORDER BY version DESC LIMIT 1",
        (TENANT, agent_id),
    ).fetchone()
    assert row is not None
    value = manifest_hash(str(row[0]))
    assert value is not None
    return value


def test_install_records_version_and_is_not_upgradable(capability_world) -> None:
    world = capability_world
    agent_id = world.experts["published"]
    installed = subagents.install_catalog(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        catalog_id=CATALOG_ID, by=world.admin_id,
    )
    entry = catalog.get_entry(CATALOG_ID)
    assert entry is not None
    assert installed["catalogHash"] == catalog.content_hash(entry)
    assert installed["catalogLatestHash"] == installed["catalogHash"]
    assert installed["upgradeAvailable"] is False
    assert subagents.upgradable_subagents(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
    ) == []


def test_local_edit_marks_upgrade_available_and_upgrade_changes_hash(
    capability_world,
) -> None:
    world = capability_world
    agent_id = world.experts["published"]
    subagents.install_catalog(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        catalog_id=CATALOG_ID, by=world.admin_id,
    )
    subagents.update_subagent(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        subagent_id=CATALOG_ID, instructions="本地改过的旧副本。",
        by=world.admin_id,
    )
    stale = subagents.upgradable_subagents(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
    )
    assert [item["subagentId"] for item in stale] == [CATALOG_ID]
    assert stale[0]["upgradeAvailable"] is True

    agents.publish_agent(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        by=world.admin_id, workspace_root=world.workspace,
    )
    before = _published_hash(world, agent_id)

    upgraded = subagents.upgrade_catalog(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        subagent_id=CATALOG_ID, by=world.admin_id,
    )
    entry = catalog.get_entry(CATALOG_ID)
    assert entry is not None
    assert upgraded["instructions"] == entry["instructions"]
    assert upgraded["catalogHash"] == catalog.content_hash(entry)
    assert upgraded["upgradeAvailable"] is False

    agents.publish_agent(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        by=world.admin_id, workspace_root=world.workspace,
    )
    assert _published_hash(world, agent_id) != before


def test_install_again_never_silently_overwrites_a_local_copy(
    capability_world,
) -> None:
    world = capability_world
    agent_id = world.experts["published"]
    subagents.install_catalog(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        catalog_id=CATALOG_ID, by=world.admin_id,
    )
    subagents.update_subagent(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        subagent_id=CATALOG_ID, instructions="本地版本。",
        by=world.admin_id,
    )
    again = subagents.install_catalog(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        catalog_id=CATALOG_ID, by=world.admin_id,
    )
    assert again["instructions"] == "本地版本。"


def test_publish_rejects_a_removed_catalog_entry(capability_world) -> None:
    world = capability_world
    agent_id = world.experts["published"]
    subagents.install_catalog(
        world.conn, tenant_id=TENANT, agent_id=agent_id,
        catalog_id=CATALOG_ID, by=world.admin_id,
    )
    world.conn.execute(
        "UPDATE subagents SET catalog_id = 'ghost-entry'"
        " WHERE tenant_id = ? AND agent_id = ? AND subagent_id = ?",
        (TENANT, agent_id, CATALOG_ID),
    )
    world.conn.commit()
    with pytest.raises(AppError) as raised:
        agents.publish_agent(
            world.conn, tenant_id=TENANT, agent_id=agent_id,
            by=world.admin_id, workspace_root=world.workspace,
        )
    assert raised.value.code == "VALIDATION_FAILED"
    assert any(
        "subagent_catalog_missing" in str(item)
        for item in raised.value.details.get("fields", [])
    )

# T-CAP-EXP-10

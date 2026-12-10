"""CAP-12: new experts get an explicit baseline; legacy experts keep theirs."""

from __future__ import annotations

from polyopus.domains.tools import service as tools
from polyopus.kernel.tools import GATEWAY_SPECS

TENANT = "default"


def _bindings(conn, agent_id: str) -> dict[str, bool]:
    items = tools.agent_bindings(
        conn, tenant_id=TENANT, agent_id=agent_id,
    )["items"]
    return {str(item["toolKey"]): bool(item["enabled"]) for item in items}


def test_new_expert_gets_the_workspace_write_baseline(capability_world) -> None:
    world = capability_world
    bindings = _bindings(world.conn, world.experts["published"])

    assert bindings["fs.read"] is True
    assert bindings["fs.write"] is True
    assert bindings["demo.sleep"] is False
    assert tools.effective_enabled(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"], tool_key="demo.sleep",
    ) is False


def test_legacy_expert_keeps_default_open_until_backfilled(capability_world) -> None:
    world = capability_world
    agent_id = world.experts["published"]
    world.conn.execute(
        "DELETE FROM tool_settings WHERE tenant_id = ? AND agent_id = ?",
        (TENANT, agent_id),
    )
    world.conn.commit()

    # No rows = pre-CAP-12 expert: still default-open.
    assert tools.effective_enabled(
        world.conn, tenant_id=TENANT, agent_id=agent_id, tool_key="demo.sleep",
    ) is True
    before = {
        key for key in GATEWAY_SPECS
        if tools.effective_enabled(
            world.conn, tenant_id=TENANT, agent_id=agent_id, tool_key=key,
        )
    }

    tools.ensure_builtin_tools(world.conn)
    after = {
        key for key in GATEWAY_SPECS
        if tools.effective_enabled(
            world.conn, tenant_id=TENANT, agent_id=agent_id, tool_key=key,
        )
    }
    assert after == before  # upgrade behaviour == before behaviour


def test_new_tools_do_not_appear_on_an_existing_expert(capability_world) -> None:
    world = capability_world
    world.conn.execute(
        "INSERT INTO tools (tool_key, source, version, spec_json,"
        " enabled_global, created_at, updated_at)"
        " VALUES ('plugin.echo', 'plugin', '1', '{}', 1, 0, 0)"
    )
    world.conn.commit()

    assert tools.effective_enabled(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"], tool_key="plugin.echo",
    ) is False


def test_explicit_switch_can_enable_a_new_tool(capability_world) -> None:
    world = capability_world
    world.conn.execute(
        "INSERT INTO tools (tool_key, source, version, spec_json,"
        " enabled_global, created_at, updated_at)"
        " VALUES ('plugin.echo', 'plugin', '1', '{}', 1, 0, 0)"
    )
    world.conn.commit()
    tools.set_agent_bindings(
        world.conn, tenant_id=TENANT, agent_id=world.experts["published"],
        items=[
            {"toolKey": key, "enabled": key in {"fs.read", "plugin.echo"}}
            for key in (*GATEWAY_SPECS, "plugin.echo")
        ],
    )
    assert tools.effective_enabled(
        world.conn, tenant_id=TENANT,
        agent_id=world.experts["published"], tool_key="plugin.echo",
    ) is True


def test_presets_are_explicit() -> None:
    assert set(tools.READ_ONLY_TOOLS) <= set(tools.BASELINE_TOOLS)
    assert "fs.write" in tools.BASELINE_TOOLS
    assert "demo.sleep" not in tools.BASELINE_TOOLS

# T-CAP-EXP-04

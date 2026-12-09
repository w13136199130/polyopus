"""CAP-03: shadow comparison is log-only and catches real drift."""

from __future__ import annotations

from types import MappingProxyType

from polyopus.domains.agents import service as agents
from polyopus.domains.capabilities.resolver import EffectiveCapabilities
from polyopus.domains.capabilities.shadow import (
    ObservedCapabilities,
    collect,
    compare,
    observed_capabilities,
)
from polyopus.domains.conversations import service as conversations

TENANT = "default"


def _resolved(**overrides: object) -> EffectiveCapabilities:
    values: dict[str, object] = {
        "agent_id": "ag_test",
        "version_id": None,
        "model": "m",
        "prompt_hash": "x",
        "skills": (),
        "tools": ("fs.read",),
        "connectors": (),
        "knowledge": (),
        "subagents": (),
        "channels": (),
        "memory": MappingProxyType({}),
        "provenance": MappingProxyType({}),
    }
    values.update(overrides)
    return EffectiveCapabilities(**values)  # type: ignore[arg-type]


def test_observed_keeps_only_registry_tools(capability_world) -> None:
    world = capability_world
    observed = observed_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["published"],
        session={},
        runtime_tool_keys={"fs.read", "mcp.github.create_issue", "subagent.delegate"},
        model="fake",
        skills=(),
    )
    assert observed.tools == frozenset({"fs.read"})
    assert observed.subagents == frozenset()


def test_compare_reports_each_direction() -> None:
    observed = ObservedCapabilities(
        model="m2",
        skills=frozenset({"a", "b"}),
        tools=frozenset({"fs.read"}),
        connectors=frozenset(),
        knowledge=frozenset(),
        subagents=frozenset({"s"}),
    )
    resolved = _resolved(
        skills=("a",),
        knowledge=("kb",),
    )
    diffs = compare(observed, resolved)
    assert [(diff.capability, diff.kind) for diff in diffs] == [
        ("model", "changed"),
        ("skills", "missing"),  # engine has "b", resolver does not
        ("knowledge", "extra"),  # resolver has "kb", engine does not
        ("subagents", "missing"),
    ]


def test_shadow_agrees_when_engine_and_resolver_match(capability_world) -> None:
    world = capability_world
    session = {"subagentIds": ["general-purpose", "reviewer"]}
    thread = conversations.get_thread(
        world.conn,
        tenant_id=TENANT,
        owner_id=world.member_id,
        thread_id=world.threads["custom"],
    )
    from polyopus.domains.capabilities.resolver import resolve_capabilities

    resolved = resolve_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["custom"],
        settings=session,
        version_id=thread.agent_version_id,
        workspace_root=world.workspace,
    )
    observed = observed_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["custom"],
        session=session,
        runtime_tool_keys=set(resolved.tools) | {"subagent.delegate"},
        model=resolved.model,
        skills=resolved.skills,
    )
    assert compare(observed, resolved) == ()


def test_collect_uses_the_pinned_version(capability_world) -> None:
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
    observed = ObservedCapabilities(
        model="fake",
        skills=frozenset(),
        tools=frozenset(),
        connectors=frozenset(),
        knowledge=frozenset(),
        subagents=frozenset(),
    )
    pinned_diffs = collect(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["published"],
        session={},
        observed=observed,
        version_id=pinned,
        workspace_root=world.workspace,
    )
    latest_diffs = collect(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["published"],
        session={},
        observed=observed,
        workspace_root=world.workspace,
    )
    assert not [diff for diff in pinned_diffs if diff.capability == "model"]
    assert [diff for diff in latest_diffs if diff.capability == "model"]


def test_missing_session_selection_is_visible_drift(capability_world) -> None:
    world = capability_world
    from polyopus.domains.capabilities.resolver import resolve_capabilities

    resolved = resolve_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["custom"],
        settings={},
        workspace_root=world.workspace,
    )
    observed = observed_capabilities(
        world.conn,
        tenant_id=TENANT,
        agent_id=world.experts["custom"],
        session={},
        runtime_tool_keys=set(resolved.tools),
        model=resolved.model,
        skills=resolved.skills,
    )
    diffs = compare(observed, resolved)
    assert [(diff.capability, diff.kind) for diff in diffs] == [
        ("subagents", "extra"),
    ]


def test_shadow_metric_labels_are_whitelisted() -> None:
    from polyopus.platform.observability import metrics

    metrics.counter(
        "poly_capability_shadow_diff_total",
        capability="tools",
        kind="missing",
    )
    rendered = metrics.render()
    assert (
        'poly_capability_shadow_diff_total{capability="tools",kind="missing"}'
        in rendered
    )

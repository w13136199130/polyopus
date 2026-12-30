"""Tool runtime selection, security wrapping and policy rule resolution.

Extracted from ``workers/engine.py`` (P1-09) without behavior changes.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from polyopus.domains.connectors.tool_catalog import ConnectorToolBinding
from polyopus.domains.plugins.runtime import PluginToolBinding
from polyopus.kernel.models import gateway as gateway_types
from polyopus.kernel.tools import (
    GATEWAY_SPECS,
    NON_WORKSPACE_TOOLS,
    PLAN_READ_ONLY_TOOLS,
    PLAN_SUBMIT_TOOL,
    POLICY_SPECS,
    SKILL_READ_TOOL,
    SUBAGENT_TOOL,
    Decision,
    Rule,
    ToolPolicySpec,
)


class _HasPolicyRules(Protocol):
    @property
    def policy_rules(self) -> tuple[Rule, ...]: ...


@dataclass(frozen=True)
class _RuntimeTool:
    key: str
    gateway: gateway_types.ToolSpec
    policy: ToolPolicySpec
    connector: ConnectorToolBinding | None = None
    plugin: PluginToolBinding | None = None


def _global_tool_enabled(conn: sqlite3.Connection, tool_key: str) -> bool:
    """Instance-level kill switch; per-expert switches do not apply to a snapshot."""
    row = conn.execute(
        "SELECT enabled_global FROM tools WHERE tool_key = ?", (tool_key,),
    ).fetchone()
    return row is None or bool(row[0])


def _runtime_tools(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    workspace: Path | None,
    agent_id: str | None,
    session: dict[str, object],
    allowed_tools: frozenset[str] | None = None,
    allowed_subagents: frozenset[str] | None = None,
    subagent_specs: Mapping[str, Mapping[str, object]] | None = None,
    allowed_skills: frozenset[str] | None = None,
    tool_access: Any = None,
    mode: str = "act",
) -> dict[str, _RuntimeTool]:
    """Builtin + enabled MCP tools for this turn.

    `allowed_tools` / `allowed_subagents` come from the pinned capability
    snapshot (CAP-10); None means "no snapshot, use live tables".
    MCP tools are risk=high / side_effects=True so the policy engine asks by
    default; they are filtered by the session's connector selection or the
    connector's default-open flag (tool_catalog.bindings)."""
    from polyopus.domains.connectors import tool_catalog
    from polyopus.domains.tools import service as tools_svc

    if tool_access is None:
        tool_access = tools_svc.tool_enablement(
            conn, tenant_id=tenant_id, agent_id=agent_id,
        )
    demo_enabled = tools_svc.demo_tools_enabled()
    out: dict[str, _RuntimeTool] = {}
    for key, spec in GATEWAY_SPECS.items():
        if key == "demo.sleep" and not demo_enabled:
            continue
        if mode == "plan":
            if key == PLAN_SUBMIT_TOOL:
                # The plan-mode turn must be able to hand its structured plan
                # to the server even for snapshots published before the tool
                # existed (same rule as skill.read progressive disclosure).
                if tool_access.globally_enabled(key):
                    out[key] = _RuntimeTool(key, spec, POLICY_SPECS[key])
                continue
            if key not in PLAN_READ_ONLY_TOOLS:
                continue
        if key == SKILL_READ_TOOL:
            # Progressive disclosure: expose skill.read whenever the turn has
            # an allowlisted skill index, even for snapshots published before
            # the tool existed. The global kill switch still applies.
            if allowed_skills and tool_access.globally_enabled(key):
                out[key] = _RuntimeTool(key, spec, POLICY_SPECS[key])
            continue
        if workspace is None and key not in NON_WORKSPACE_TOOLS:
            continue
        if allowed_tools is not None:
            if key not in allowed_tools or not tool_access.enabled(key):
                continue
        elif not tool_access.enabled(key):
            continue
        out[key] = _RuntimeTool(key, spec, POLICY_SPECS[key])
    if mode == "plan":
        # Plan mode never exposes MCP/plugin/delegation tools: those can write,
        # spend money or leave the workspace.
        return out
    selected = session.get("connectorIds")
    try:
        bindings = tool_catalog.bindings(
            conn, tenant_id=tenant_id,
            selected_instance_ids=[str(x) for x in selected]
            if isinstance(selected, list) else None,
        )
    except Exception:  # noqa: BLE001 - a broken connector must not kill turns
        bindings = []
    for binding in bindings:
        if not tool_access.enabled(binding.tool_key):
            continue
        spec = gateway_types.ToolSpec(
            name=binding.wire_name,
            description=binding.description or f"MCP tool {binding.tool_name}",
            parameters_json_schema=binding.input_schema,
            cache_ttl_seconds=binding.cache_ttl_seconds,
            rate_limit_per_minute=binding.rate_limit_per_minute,
            cost_micros=binding.cost_micros,
        )
        policy = ToolPolicySpec(
            binding.tool_key, binding.risk, binding.side_effects,
            source=binding.source,
        )
        out[binding.tool_key] = _RuntimeTool(
            binding.tool_key, spec, policy, binding,
        )

    # D3 plugin runtime: signed MCP servers, discovered at install time.
    try:
        from polyopus.domains.plugins import runtime as plugin_runtime

        plugin_bindings = plugin_runtime.bindings(conn, tenant_id=tenant_id)
    except Exception:  # noqa: BLE001 - one bad plugin must not kill turns
        plugin_bindings = []
    for plugin_binding in plugin_bindings:
        if not tool_access.enabled(plugin_binding.tool_key):
            continue
        spec = gateway_types.ToolSpec(
            name=plugin_binding.wire_name,
            description=(
                plugin_binding.description
                or f"Plugin tool {plugin_binding.tool_name}"
            ),
            parameters_json_schema=plugin_binding.input_schema,
            cache_ttl_seconds=plugin_binding.cache_ttl_seconds,
            rate_limit_per_minute=plugin_binding.rate_limit_per_minute,
            cost_micros=plugin_binding.cost_micros,
        )
        policy = ToolPolicySpec(
            plugin_binding.tool_key, "high", True, source="plugin",
        )
        out[plugin_binding.tool_key] = _RuntimeTool(
            plugin_binding.tool_key, spec, policy, plugin=plugin_binding,
        )

    # v1.1 委派：只有会话显式选了该专家已安装的子智能体时才把工具交给模型。
    selected_subagents = session.get("subagentIds")
    if isinstance(selected_subagents, list) and selected_subagents:
        wanted = [str(item) for item in selected_subagents if item]
        if allowed_subagents is not None:
            wanted = [item for item in wanted if item in allowed_subagents]
        if wanted and agent_id:
            marks = ",".join("?" for _ in wanted)
            rows = conn.execute(
                "SELECT subagent_id, name, COALESCE(description, '') AS description"
                " FROM subagents WHERE tenant_id = ? AND agent_id = ?"
                f" AND enabled = 1 AND subagent_id IN ({marks})"
                " ORDER BY LOWER(name)",
                (tenant_id, agent_id, *wanted),
            ).fetchall()
            live = {str(row["subagent_id"]): row for row in rows}
            frozen = subagent_specs or {}
            entries: list[tuple[str, str, str]] = []
            for subagent_id in wanted:
                frozen_spec = frozen.get(subagent_id)
                if frozen_spec is not None:
                    entries.append((
                        subagent_id,
                        str(frozen_spec.get("name") or subagent_id),
                        str(frozen_spec.get("description") or "无描述"),
                    ))
                elif subagent_id in live:
                    row = live[subagent_id]
                    entries.append((
                        subagent_id, str(row["name"]),
                        str(row["description"] or "无描述"),
                    ))
            if entries:
                lines = [
                    f"- {name}（{subagent_id}）：{description}"
                    for subagent_id, name, description in entries
                ]
                spec = gateway_types.ToolSpec(
                    name=SUBAGENT_TOOL,
                    description=(
                        "把子任务委派给下列已安装子智能体之一。子智能体可读取"
                        "工作区文件，写文件需要人工批准，不能再次委派；返回结论"
                        "后由你整合成最终回答。\n" + "\n".join(lines)
                    ),
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "agent_id": {
                                "type": "string",
                                "enum": [item[0] for item in entries],
                                "description": "目标子智能体 ID",
                            },
                            "task": {
                                "type": "string",
                                "description": "交给子智能体的具体子任务",
                            },
                        },
                        "required": ["agent_id", "task"],
                    },
                )
                out[SUBAGENT_TOOL] = _RuntimeTool(
                    SUBAGENT_TOOL, spec, POLICY_SPECS[SUBAGENT_TOOL],
                )
    return out


def _auto_approve_of(
    conn: sqlite3.Connection, tenant_id: str, ticket_id: str | None
) -> tuple[tuple[str, ...], str]:
    """V05-16: source-scoped auto-approve whitelist for a ticket turn.

    Chat turns (no ticket) and sources without the config return an empty
    set — the default is still "every ask opens a card".
    """
    if not ticket_id:
        return (), "high"
    row = conn.execute(
        "SELECT source_id FROM tickets WHERE tenant_id = ? AND ticket_id = ?",
        (tenant_id, str(ticket_id)),
    ).fetchone()
    if row is None or not row["source_id"]:
        return (), "high"
    source = conn.execute(
        "SELECT * FROM sources WHERE tenant_id = ? AND source_id = ?",
        (tenant_id, str(row["source_id"])),
    ).fetchone()
    if source is None:
        return (), "high"
    from polyopus.domains.intake import service as intake

    cfg = intake.config_of(source)
    return cfg.auto_approve_tools, cfg.auto_approve_max_risk


def _security_options(
    conn: sqlite3.Connection, tenant_id: str,
) -> dict[str, Any]:
    from polyopus.domains.security import service as security_service

    return security_service.policy_engine_options(conn, tenant_id)


def _redact_args_preview(
    conn: sqlite3.Connection, tenant_id: str, arguments_json: str,
) -> str:
    from polyopus.domains.security import service as security_service

    return security_service.redact_arguments_json(
        conn, tenant_id, arguments_json[:200],
    )


def _security_decision(
    conn: sqlite3.Connection, tenant_id: str, decision: Decision, *,
    internal: str, args: dict[str, object], workspace: Path | None = None,
) -> Decision:
    from polyopus.domains.security import service as security_service

    return security_service.apply_decision(
        conn, tenant_id, decision, tool_key=internal, arguments=args,
        workspace=str(workspace) if workspace is not None else None,
    )


def _gate_rules(
    conn: sqlite3.Connection, cfg: _HasPolicyRules, ticket_id: str | None,
    tenant_id: str = "default",
) -> list[Rule]:
    """V05-12 rule source chain for the tool gate: explicit injection
    (tests) > the mandate's PINNED bundle snapshot (in-flight mandates keep
    executing their version across publishes) > the resolved active bundle
    (chat turns / empty DB fall back to in-memory defaults)."""
    if cfg.policy_rules:
        return list(cfg.policy_rules)
    from polyopus.domains.policy import service as policy_service

    if ticket_id:
        row = conn.execute(
            "SELECT policy_version FROM mandates WHERE ticket_id = ? "
            "AND invalidated_at IS NULL ORDER BY id DESC LIMIT 1",
            (str(ticket_id),),
        ).fetchone()
        if row is not None:
            pinned = policy_service.rules_for(conn, int(row[0]), tenant_id)
            if pinned is not None:
                return pinned
    return list(policy_service.resolve_rules(conn, tenant_id)[0])


def _scope_covers(
    conn: sqlite3.Connection, ticket_id: str, required_scope: str
) -> bool:
    """docs/09 §6.3: write-class scopes must appear explicitly in the
    mandate (no wildcard promotions)."""
    row = conn.execute(
        "SELECT scope_json FROM mandates WHERE ticket_id = ? "
        "AND invalidated_at IS NULL ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    if row is None or not row[0]:
        return False
    try:
        scope = json.loads(row[0])
    except ValueError:
        return False
    return required_scope in scope

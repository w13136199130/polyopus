"""CAP-03 shadow comparison: resolver vs the engine's live read path.

The comparison is deliberately conservative:

- only selection capabilities are compared (model / skills / tools /
  connectors / knowledge / subagents);
- MCP and the subagent tool are excluded from the tool set because the
  resolver tracks registry tools and the engine adds those at runtime;
- prompt text, channels and memory are not compared yet (CAP-10/CAP-20 give
  the resolver pinned semantics for them);
- the caller decides what to do with the differences; this module never
  changes a turn.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from polyopus.domains.capabilities.resolver import (
    EffectiveCapabilities,
    resolve_capabilities,
)
from polyopus.kernel.tools import GATEWAY_SPECS

COMPARED_KEYS = (
    "model",
    "skills",
    "tools",
    "connectors",
    "knowledge",
    "subagents",
)
NOT_COMPARED_KEYS = ("prompt", "channels", "memory")


@dataclass(frozen=True, slots=True)
class ObservedCapabilities:
    model: str | None
    skills: frozenset[str]
    tools: frozenset[str]
    connectors: frozenset[str]
    knowledge: frozenset[str]
    subagents: frozenset[str]


@dataclass(frozen=True, slots=True)
class ShadowDiff:
    capability: str
    # missing = the engine has it but the resolver does not;
    # extra   = the resolver has it but the engine does not;
    # changed = scalar value differs.
    kind: str
    old: tuple[str, ...]
    new: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "capability": self.capability,
            "kind": self.kind,
            "old": list(self.old),
            "new": list(self.new),
        }


def _ids(value: object) -> frozenset[str]:
    if not isinstance(value, (list, tuple)):
        return frozenset()
    return frozenset(str(item).strip() for item in value if isinstance(item, str) and item.strip())


def _enabled_subagents(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
) -> frozenset[str]:
    rows = conn.execute(
        "SELECT subagent_id FROM subagents WHERE tenant_id = ? AND agent_id = ? AND enabled = 1",
        (tenant_id, agent_id),
    ).fetchall()
    return frozenset(str(row["subagent_id"]) for row in rows)


def observed_capabilities(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    session: Mapping[str, object],
    runtime_tool_keys: frozenset[str] | set[str],
    model: str | None,
    skills: tuple[str, ...],
) -> ObservedCapabilities:
    """What the engine's existing read path decided for this turn."""
    enabled_subagents = _enabled_subagents(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
    )
    if "subagentIds" in session:
        selected = _ids(session.get("subagentIds"))
        subagents = selected & enabled_subagents
    else:
        # No explicit selection means the engine advertises no delegate tool,
        # even though the expert has enabled definitions.
        subagents = frozenset()
    return ObservedCapabilities(
        model=model,
        skills=frozenset(skills),
        tools=frozenset(key for key in runtime_tool_keys if key in GATEWAY_SPECS),
        connectors=_ids(session.get("connectorIds")),
        knowledge=_ids(session.get("kbIds")),
        subagents=subagents,
    )


def compare(
    observed: ObservedCapabilities,
    resolved: EffectiveCapabilities,
) -> tuple[ShadowDiff, ...]:
    diffs: list[ShadowDiff] = []
    if observed.model != resolved.model:
        diffs.append(
            ShadowDiff(
                capability="model",
                kind="changed",
                old=(observed.model or "",),
                new=(resolved.model or "",),
            )
        )
    pairs = (
        ("skills", observed.skills, frozenset(resolved.skills)),
        ("tools", observed.tools, frozenset(resolved.tools)),
        ("connectors", observed.connectors, frozenset(resolved.connectors)),
        ("knowledge", observed.knowledge, frozenset(resolved.knowledge)),
        ("subagents", observed.subagents, frozenset(resolved.subagents)),
    )
    for capability, old, new in pairs:
        missing = tuple(sorted(old - new))
        extra = tuple(sorted(new - old))
        if missing:
            diffs.append(ShadowDiff(capability, "missing", missing, ()))
        if extra:
            diffs.append(ShadowDiff(capability, "extra", (), extra))
    return tuple(diffs)


def collect(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    session: Mapping[str, object],
    observed: ObservedCapabilities,
    version_id: str | None = None,
    workspace_root: Path | None = None,
) -> tuple[ShadowDiff, ...]:
    resolved = resolve_capabilities(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
        settings=session,
        version_id=version_id,
        workspace_root=workspace_root,
    )
    return compare(observed, resolved)


__all__ = [
    "COMPARED_KEYS",
    "NOT_COMPARED_KEYS",
    "ObservedCapabilities",
    "ShadowDiff",
    "collect",
    "compare",
    "observed_capabilities",
]

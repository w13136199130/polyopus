"""CAP-04: explain why a capability is enabled for one expert.

The resolver tells the engine *what* is effective; this module tells a human
*why*. It is read-only and returns reason codes rather than rule text, so the
API never leaks policy internals.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from polyopus.domains.capabilities import registry
from polyopus.domains.capabilities.resolver import (
    EffectiveCapabilities,
    resolve_capabilities,
)
from polyopus.domains.skills import service as skills_service
from polyopus.kernel.tools import GATEWAY_SPECS
from polyopus.platform.errors import AppError

_EMPTY_PROMPT_HASH = hashlib.sha256(b"").hexdigest()


@dataclass(frozen=True, slots=True)
class CapabilityExplanation:
    agent_id: str
    version_id: str | None
    capability: str
    item: str | None
    enabled: bool
    source: str
    reason: str
    value: tuple[str, ...]
    provenance: Mapping[str, str]

    def to_dict(self) -> dict[str, object]:
        return {
            "agentId": self.agent_id,
            "versionId": self.version_id,
            "capability": self.capability,
            "item": self.item,
            "enabled": self.enabled,
            "source": self.source,
            "reason": self.reason,
            "value": list(self.value),
            "provenance": dict(self.provenance),
        }


def _value_of(resolved: EffectiveCapabilities, capability: str) -> tuple[str, ...]:
    if capability == "model":
        return (resolved.model,) if resolved.model else ()
    if capability == "prompt":
        return ()
    if capability == "memory":
        return (
            f"enabled={bool(resolved.memory.get('enabled'))}",
            f"scope={resolved.memory.get('scope', 'user')}",
        )
    values = {
        "skills": resolved.skills,
        "tools": resolved.tools,
        "connectors": resolved.connectors,
        "knowledge": resolved.knowledge,
        "subagents": resolved.subagents,
        "channels": resolved.channels,
    }
    return values.get(capability, ())


def _tool_state(
    conn: sqlite3.Connection, *,
    tenant_id: str, agent_id: str, tool_key: str,
) -> tuple[bool, str]:
    """(enabled, reason) for one registry tool, matching CAP-12's future policy."""
    if tool_key not in GATEWAY_SPECS:
        return False, "not_registered"
    global_row = conn.execute(
        "SELECT enabled_global FROM tools WHERE tool_key = ?", (tool_key,),
    ).fetchone()
    if global_row is not None and not int(global_row[0]):
        return False, "global_disabled"
    setting = conn.execute(
        "SELECT enabled FROM tool_settings"
        " WHERE tenant_id = ? AND agent_id = ? AND tool_key = ?",
        (tenant_id, agent_id, tool_key),
    ).fetchone()
    if setting is None:
        return True, "default_open"
    return bool(setting[0]), ("expert_allowlist" if setting[0] else "expert_disabled")


def _skill_state(
    conn: sqlite3.Connection, *,
    tenant_id: str, agent_id: str, skill_id: str,
    workspace_root: Path | None,
) -> tuple[bool, str]:
    entries = {
        str(entry["skillId"]): bool(entry["enabled"])
        for entry in skills_service.read_binding_entries(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            workspace_root=workspace_root,
        )
    }
    if workspace_root is not None and skill_id in skills_service.disabled_skills(
        workspace_root, tenant_id,
    ):
        return False, "tenant_disabled"
    if skill_id in entries:
        return (
            (True, "expert_bound") if entries[skill_id]
            else (False, "expert_disabled")
        )
    return False, "not_bound"


def _subagent_state(
    conn: sqlite3.Connection, *,
    tenant_id: str, agent_id: str, subagent_id: str,
    selected: tuple[str, ...] | None,
) -> tuple[bool, str]:
    row = conn.execute(
        "SELECT enabled FROM subagents"
        " WHERE tenant_id = ? AND agent_id = ? AND subagent_id = ?",
        (tenant_id, agent_id, subagent_id),
    ).fetchone()
    if row is None:
        return False, "missing"
    if not int(row[0]):
        return False, "expert_disabled"
    if selected is not None and subagent_id not in selected:
        return False, "not_selected"
    return True, "enabled"


def explain_capability(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    capability: str,
    item: str | None = None,
    settings: Mapping[str, object] | None = None,
    version_id: str | None = None,
    user_id: str | None = None,
    workspace_root: Path | None = None,
) -> CapabilityExplanation:
    try:
        registry.get(capability)
    except registry.UnknownCapability as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "capability", "value": exc.key},
        ) from exc

    resolved = resolve_capabilities(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
        settings=settings,
        version_id=version_id,
        user_id=user_id,
        workspace_root=workspace_root,
    )
    value = _value_of(resolved, capability)
    source = resolved.provenance.get(capability, "expert")
    session = dict(settings or {})

    if item is None:
        if capability == "memory":
            enabled = bool(resolved.memory.get("enabled"))
        elif capability == "prompt":
            enabled = resolved.prompt_hash != _EMPTY_PROMPT_HASH
        else:
            enabled = bool(value)
        reason = "configured" if enabled else "empty"
    elif capability == "tools":
        enabled, reason = _tool_state(
            conn, tenant_id=tenant_id, agent_id=agent_id, tool_key=item,
        )
        source = "expert" if reason.startswith("expert_") else "catalog"
    elif capability == "skills":
        enabled, reason = _skill_state(
            conn, tenant_id=tenant_id, agent_id=agent_id, skill_id=item,
            workspace_root=workspace_root,
        )
        source = "expert"
    elif capability == "subagents":
        raw_selected = session.get("subagentIds")
        selected = (
            tuple(str(x) for x in raw_selected)
            if isinstance(raw_selected, list) else None
        )
        enabled, reason = _subagent_state(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            subagent_id=item, selected=selected,
        )
    elif capability == "model":
        enabled = resolved.model == item
        reason = (
            "session_override" if source == "session" else "configured"
        ) if enabled else "model_mismatch"
    elif capability in ("knowledge", "connectors"):
        enabled = item in value
        reason = "selected" if enabled else "not_selected"
    elif capability == "channels":
        enabled = item in value
        reason = "bound" if enabled else "not_bound"
    else:  # prompt / memory are not item-addressable
        enabled = capability == "prompt" and resolved.prompt_hash != _EMPTY_PROMPT_HASH
        reason = "configured" if enabled else "not_item_addressable"

    return CapabilityExplanation(
        agent_id=agent_id,
        version_id=resolved.version_id,
        capability=capability,
        item=item,
        enabled=enabled,
        source=source,
        reason=reason,
        value=value,
        provenance=resolved.provenance,
    )


__all__ = ["CapabilityExplanation", "explain_capability"]

"""Read-only capability resolver (docs/53 CAP-02).

The resolver answers one question for a given expert and conversation:

    what would this turn actually be allowed to use, and who decided it?

It is deliberately free of writes, model calls and policy decisions. The
engine only adopts it once CAP-10 pins the published snapshot; until then it
is a second opinion used by the shadow comparison (CAP-03) and the explain
API (CAP-04).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

from polyopus.domains.capabilities.subagents import parse_profile
from polyopus.domains.skills import service as skills_service
from polyopus.kernel.tools import GATEWAY_SPECS
from polyopus.platform.errors import AppError

_AGENT_SQL = "SELECT * FROM agents WHERE tenant_id = ? AND agent_id = ? AND deleted_at IS NULL"


@dataclass(frozen=True, slots=True)
class EffectiveCapabilities:
    agent_id: str
    version_id: str | None
    model: str | None
    prompt_hash: str
    skills: tuple[str, ...]
    tools: tuple[str, ...]
    connectors: tuple[str, ...]
    knowledge: tuple[str, ...]
    subagents: tuple[str, ...]
    channels: tuple[str, ...]
    memory: Mapping[str, object]
    provenance: Mapping[str, str]
    # CAP-14: instructions/model/enabled frozen with the published version.
    subagent_specs: Mapping[str, Mapping[str, object]] = field(
        default_factory=lambda: MappingProxyType({}),
    )

    def to_dict(self) -> dict[str, object]:
        """Camel-case payload for the explain API (CAP-04)."""
        return {
            "agentId": self.agent_id,
            "versionId": self.version_id,
            "model": self.model,
            "promptHash": self.prompt_hash,
            "skills": list(self.skills),
            "tools": list(self.tools),
            "connectors": list(self.connectors),
            "knowledge": list(self.knowledge),
            "subagents": list(self.subagents),
            "channels": list(self.channels),
            "memory": dict(self.memory),
            "provenance": dict(self.provenance),
        }


def _text(value: object) -> str:
    return str(value or "").strip()


def _strings(value: object) -> tuple[str, ...]:
    """Normalise a list of ids; accepts plain strings and ``{kbId: ...}``."""
    if not isinstance(value, (list, tuple)):
        return ()
    out: list[str] = []
    for item in value:
        if isinstance(item, str):
            candidate = item.strip()
        elif isinstance(item, Mapping):
            candidate = _text(item.get("kbId") or item.get("id") or item.get("subagentId"))
        else:
            candidate = ""
        if candidate and candidate not in out:
            out.append(candidate)
    return tuple(out)


def _version_row(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    version_id: str | None,
) -> sqlite3.Row | None:
    if version_id:
        return cast(
            sqlite3.Row | None,
            conn.execute(
                "SELECT id, config_json, files_json, version FROM agent_versions"
                " WHERE tenant_id = ? AND agent_id = ? AND CAST(id AS TEXT) = ?",
                (tenant_id, agent_id, version_id),
            ).fetchone(),
        )
    row = cast(
        sqlite3.Row | None,
        conn.execute(
            "SELECT id, config_json, files_json, version FROM agent_versions"
            " WHERE tenant_id = ? AND agent_id = ? AND is_current = 1"
            " ORDER BY version DESC LIMIT 1",
            (tenant_id, agent_id),
        ).fetchone(),
    )
    if row is not None:
        return row
    return cast(
        sqlite3.Row | None,
        conn.execute(
            "SELECT id, config_json, files_json, version FROM agent_versions"
            " WHERE tenant_id = ? AND agent_id = ? AND version = 0",
            (tenant_id, agent_id),
        ).fetchone(),
    )


def _config_of(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None or not row["config_json"]:
        return {}
    try:
        parsed = json.loads(str(row["config_json"]))
    except ValueError:
        return {}
    return cast(dict[str, Any], parsed) if isinstance(parsed, dict) else {}


def _files_of(row: sqlite3.Row | None) -> dict[str, str] | None:
    if row is None or not row["files_json"]:
        return None
    try:
        parsed = json.loads(str(row["files_json"]))
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    return {str(key): str(value) for key, value in parsed.items()}


def _files_skill_ids(files: Mapping[str, str]) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                parts[1]
                for key in files
                if (parts := key.split("/")) and len(parts) >= 3 and parts[0] == "skills"
            }
        )
    )


def _skill_ids(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    workspace_root: Path | None,
    files: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    if files is not None:
        ids = _files_skill_ids(files)
    else:
        ids = tuple(
            skills_service.enabled_skill_ids(
                conn,
                tenant_id=tenant_id,
                agent_id=agent_id,
                workspace_root=workspace_root,
            )
        )
    if workspace_root is None:
        return ids
    disabled = skills_service.disabled_skills(workspace_root, tenant_id)
    return tuple(item for item in ids if item not in disabled)


def _tool_ids(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
) -> tuple[tuple[str, ...], str]:
    """Registry tools enabled for this expert, matching the engine's view.

    ``tool_settings`` has no row => today's default-open behaviour; CAP-12
    flips that to default-deny with an explicit backfill.
    """
    rows = conn.execute(
        "SELECT tool_key, enabled FROM tool_settings WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    ).fetchall()
    explicit = {str(row["tool_key"]): bool(row["enabled"]) for row in rows}
    global_rows = conn.execute(
        "SELECT tool_key, enabled_global FROM tools",
    ).fetchall()
    global_disabled = {
        str(row["tool_key"]) for row in global_rows if not int(row["enabled_global"])
    }
    enabled = [
        key
        for key in sorted(GATEWAY_SPECS)
        if key not in global_disabled and explicit.get(key, True)
    ]
    return tuple(enabled), ("expert" if explicit else "catalog")


def _subagent_ids(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    session_ids: tuple[str, ...] | None,
) -> tuple[str, ...]:
    rows = conn.execute(
        "SELECT subagent_id, enabled FROM subagents"
        " WHERE tenant_id = ? AND agent_id = ? ORDER BY subagent_id",
        (tenant_id, agent_id),
    ).fetchall()
    enabled = {str(row["subagent_id"]) for row in rows if int(row["enabled"])}
    if session_ids is None:
        return tuple(sorted(enabled))
    return tuple(item for item in session_ids if item in enabled)


def _subagent_specs(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    subagent_ids: tuple[str, ...],
) -> Mapping[str, Mapping[str, object]]:
    if not subagent_ids:
        return MappingProxyType({})
    marks = ",".join("?" for _ in subagent_ids)
    rows = conn.execute(
        "SELECT subagent_id, name, description, instructions, model, enabled,"
        " capabilities_json"
        " FROM subagents WHERE tenant_id = ? AND agent_id = ?"
        f" AND subagent_id IN ({marks})",
        (tenant_id, agent_id, *subagent_ids),
    ).fetchall()
    out: dict[str, Mapping[str, object]] = {}
    for row in rows:
        out[str(row["subagent_id"])] = MappingProxyType({
            "name": str(row["name"]),
            "description": str(row["description"] or ""),
            "instructions": str(row["instructions"] or ""),
            "model": str(row["model"]) if row["model"] else None,
            "enabled": bool(row["enabled"]),
            "capabilities": parse_profile(
                row["capabilities_json"],
            ).to_dict(),
        })
    return MappingProxyType(out)


def _channel_ids(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
) -> tuple[str, ...]:
    rows = conn.execute(
        "SELECT channel_id FROM agent_channels"
        " WHERE tenant_id = ? AND agent_id = ? AND enabled = 1"
        " ORDER BY channel_id",
        (tenant_id, agent_id),
    ).fetchall()
    return tuple(str(row["channel_id"]) for row in rows)


def _memory_view(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    user_id: str | None,
) -> dict[str, object]:
    view: dict[str, object] = {"enabled": True, "scope": "user"}
    if not user_id:
        return view
    row = conn.execute(
        "SELECT enabled, capture_mode FROM memory_settings"
        " WHERE tenant_id = ? AND user_id = ? AND agent_id = ?",
        (tenant_id, user_id, agent_id),
    ).fetchone()
    if row is not None:
        view["enabled"] = bool(row["enabled"])
        view["captureMode"] = str(row["capture_mode"])
    return view


def resolve_capabilities(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    settings: Mapping[str, object] | None = None,
    version_id: str | None = None,
    user_id: str | None = None,
    workspace_root: Path | None = None,
) -> EffectiveCapabilities:
    """Merge catalog, expert and session layers into one read-only view.

    ``version_id`` pins a published version; without it the resolver follows
    today's runtime (published ``is_current`` first, then the draft).
    """
    row = conn.execute(_AGENT_SQL, (tenant_id, agent_id)).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"agentId": agent_id})

    session = dict(settings or {})
    version = _version_row(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
        version_id=version_id,
    )
    config = _config_of(version)
    files = _files_of(version)
    provenance: dict[str, str] = {}

    session_model = _text(session.get("model"))
    config_model = _text(config.get("model"))
    model = session_model or config_model or None
    provenance["model"] = "session" if session_model else "expert"

    prompt = str(config.get("systemPrompt") or "")
    provenance["prompt"] = "expert"

    provenance["skills"] = "expert"

    if "connectorIds" in session:
        connectors = _strings(session.get("connectorIds"))
        provenance["connectors"] = "session"
    else:
        connectors = _strings(config.get("connectors"))
        provenance["connectors"] = "expert"

    expert_knowledge = _strings(config.get("knowledge"))
    if "kbIds" in session:
        requested = _strings(session.get("kbIds"))
        knowledge = (
            tuple(item for item in requested if item in expert_knowledge)
            if expert_knowledge else requested
        )
        provenance["knowledge"] = "session"
    else:
        knowledge = expert_knowledge
        provenance["knowledge"] = "expert"

    if user_id:
        # Sharing an expert must not expose the owner's private data
        # resources: each bound connector/KB is visible only if the viewer
        # can already read it (owner, explicit share or grant).
        from polyopus.domains.connectors import service as connector_service
        from polyopus.domains.knowledge import service as knowledge_service

        accessible_knowledge: list[str] = []
        for kb_id in knowledge:
            try:
                knowledge_service.ensure_access(
                    conn, kb_id, tenant_id=tenant_id, user_id=user_id,
                )
            except AppError:
                continue
            accessible_knowledge.append(kb_id)
        knowledge = tuple(accessible_knowledge)

        accessible_connectors: list[str] = []
        for connector_id in connectors:
            try:
                connector_service.ensure_access(
                    conn, tenant_id=tenant_id, instance_id=connector_id,
                    user_id=user_id,
                )
            except AppError:
                continue
            accessible_connectors.append(connector_id)
        connectors = tuple(accessible_connectors)

    if "subagentIds" in session:
        session_subagents: tuple[str, ...] | None = _strings(session.get("subagentIds"))
        provenance["subagents"] = "session"
    else:
        session_subagents = None
        provenance["subagents"] = "expert"

    tools, tools_source = _tool_ids(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
    )
    provenance["tools"] = tools_source
    provenance["channels"] = "expert"
    provenance["memory"] = "expert"
    subagent_ids = _subagent_ids(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
        session_ids=session_subagents,
    )

    return EffectiveCapabilities(
        agent_id=agent_id,
        version_id=str(version["id"]) if version is not None else None,
        model=model,
        prompt_hash=hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        skills=_skill_ids(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            workspace_root=workspace_root,
            files=files,
        ),
        tools=tools,
        connectors=connectors,
        knowledge=knowledge,
        subagents=subagent_ids,
        subagent_specs=_subagent_specs(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            subagent_ids=subagent_ids,
        ),
        channels=_channel_ids(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
        ),
        memory=MappingProxyType(
            _memory_view(
                conn,
                tenant_id=tenant_id,
                agent_id=agent_id,
                user_id=user_id,
            )
        ),
        provenance=MappingProxyType(provenance),
    )


__all__ = ["EffectiveCapabilities", "resolve_capabilities"]

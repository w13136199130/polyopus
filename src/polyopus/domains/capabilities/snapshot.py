"""CAP-10: the capability snapshot a pinned conversation must use.

The engine reads this instead of live `tool_settings` / `subagents` when a
thread pins a published version. A missing or corrupt snapshot falls back to
the live path and is counted by the caller; a draft thread has no snapshot by
design and must not be reported as drift.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast

from polyopus.domains.capabilities.manifest import (
    MANIFEST_VERSION,
    build_manifest,
    capabilities_hash,
    manifest_from_text,
)
from polyopus.platform.errors import AppError

SnapshotSource = Literal["snapshot", "draft", "missing", "disabled"]


@dataclass(frozen=True, slots=True)
class CapabilitySnapshot:
    version_id: str | None
    agent_id: str | None
    source: SnapshotSource
    manifest: dict[str, Any] | None
    model: str | None
    tools: frozenset[str] | None
    connectors: frozenset[str] | None
    knowledge: frozenset[str] | None
    subagents: frozenset[str] | None
    subagent_specs: Mapping[str, Mapping[str, object]] | None

    @property
    def frozen(self) -> bool:
        return self.source == "snapshot"


def _specs(value: object) -> Mapping[str, Mapping[str, object]] | None:
    if not isinstance(value, Mapping):
        return None
    out: dict[str, Mapping[str, object]] = {}
    for key, spec in value.items():
        if isinstance(key, str) and isinstance(spec, Mapping):
            out[key] = MappingProxyType(dict(spec))
    return MappingProxyType(out)


def _ids(value: object) -> frozenset[str] | None:
    if not isinstance(value, list):
        return None
    return frozenset(str(item) for item in value if isinstance(item, str))


def _model(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _empty(
    version_id: str | None,
    source: SnapshotSource,
    agent_id: str | None = None,
) -> CapabilitySnapshot:
    return CapabilitySnapshot(
        version_id=version_id,
        agent_id=agent_id,
        source=source,
        manifest=None,
        model=None,
        tools=None,
        connectors=None,
        knowledge=None,
        subagents=None,
        subagent_specs=None,
    )


def load_snapshot(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    enabled: bool = True,
    version_id: str | None = None,
) -> CapabilitySnapshot:
    """Load the pinned manifest for a thread or an explicit turn snapshot.

    D-12: a running turn keeps the `turns.agent_version_id` captured when it
    was posted, so upgrading the thread only affects future turns.
    """
    row = cast(
        sqlite3.Row | None,
        conn.execute(
            "SELECT agent_version_id, agent_id FROM threads"
            " WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        ).fetchone(),
    )
    if row is None:
        return _empty(None, "missing")
    version_id = (
        str(version_id) if version_id is not None
        else (str(row["agent_version_id"]) if row["agent_version_id"] else None)
    )
    agent_id = str(row["agent_id"]) if row["agent_id"] else None
    if not enabled:
        return _empty(version_id, "disabled", agent_id)
    if version_id is None:
        return _empty(None, "draft", agent_id)
    version_row = cast(
        sqlite3.Row | None,
        conn.execute(
            "SELECT version, capabilities_json FROM agent_versions"
            " WHERE tenant_id = ? AND agent_id = ?"
            " AND CAST(id AS TEXT) = ?",
            (tenant_id, agent_id, version_id),
        ).fetchone(),
    )
    if version_row is None:
        return _empty(version_id, "missing", agent_id)
    if version_row["version"] is not None and int(version_row["version"]) == 0:
        return _empty(version_id, "draft", agent_id)

    manifest = manifest_from_text(
        str(version_row["capabilities_json"])
        if version_row["capabilities_json"] else None,
    )
    if manifest is None:
        return _empty(version_id, "missing", agent_id)
    return CapabilitySnapshot(
        version_id=version_id,
        agent_id=agent_id,
        source="snapshot",
        manifest=manifest,
        model=_model(manifest.get("model")),
        tools=_ids(manifest.get("tools")),
        connectors=_ids(manifest.get("connectors")),
        knowledge=_ids(manifest.get("knowledge")),
        subagents=_ids(manifest.get("subagents")),
        subagent_specs=_specs(manifest.get("subagentSpecs")),
    )


def manifest_for_snapshot(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    snapshot: CapabilitySnapshot,
    settings: dict[str, object],
    workspace_root: Path | None,
) -> dict[str, object]:
    """Frozen manifest, or a live projection when the snapshot is absent."""
    if snapshot.manifest is not None:
        return snapshot.manifest
    if not snapshot.agent_id:
        return {"version": MANIFEST_VERSION}
    from polyopus.domains.capabilities.resolver import resolve_capabilities

    resolved = resolve_capabilities(
        conn,
        tenant_id=tenant_id,
        agent_id=snapshot.agent_id,
        settings=settings,
        version_id=snapshot.version_id,
        workspace_root=workspace_root,
    )
    return build_manifest(resolved)


def _settings(raw: object) -> dict[str, object]:
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def agent_capability_hash(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    version_id: str,
    workspace_root: Path | None = None,
) -> str:
    """Hash a specific expert version; used to freeze team delegations."""
    row = cast(
        sqlite3.Row | None,
        conn.execute(
            "SELECT capabilities_json FROM agent_versions"
            " WHERE tenant_id = ? AND agent_id = ? AND CAST(id AS TEXT) = ?",
            (tenant_id, agent_id, version_id),
        ).fetchone(),
    )
    if row is not None:
        stored = manifest_from_text(
            str(row["capabilities_json"]) if row["capabilities_json"] else None,
        )
        if stored is not None:
            return capabilities_hash(stored)
    from polyopus.domains.capabilities.resolver import resolve_capabilities

    resolved = resolve_capabilities(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        version_id=version_id, workspace_root=workspace_root,
    )
    return capabilities_hash(build_manifest(resolved))


def thread_capability_state(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    workspace_root: Path | None,
    enabled: bool = True,
) -> dict[str, object]:
    """Export/replay view: what this thread used, plus the hash to compare."""
    row = cast(
        sqlite3.Row | None,
        conn.execute(
            "SELECT agent_id, agent_version_id, settings_json FROM threads"
            " WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        ).fetchone(),
    )
    if row is None:
        raise AppError("NOT_FOUND", details={"threadId": thread_id})
    settings = _settings(row["settings_json"])
    snapshot = load_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id, enabled=enabled,
    )
    manifest = manifest_for_snapshot(
        conn, tenant_id=tenant_id, snapshot=snapshot,
        settings=settings, workspace_root=workspace_root,
    )
    return {
        "threadId": thread_id,
        "agentId": str(row["agent_id"]) if row["agent_id"] else None,
        "agentVersionId": (
            str(row["agent_version_id"]) if row["agent_version_id"] else None
        ),
        "source": snapshot.source,
        "capabilitiesHash": capabilities_hash(manifest),
        "settings": settings,
        "manifest": manifest,
    }


def snapshot_provenance(snapshot: CapabilitySnapshot) -> dict[str, str]:
    """Small explain payload for logs/tests (not exposed to the model)."""
    return {
        "source": snapshot.source,
        "versionId": snapshot.version_id or "",
    }


__all__ = [
    "CapabilitySnapshot",
    "SnapshotSource",
    "agent_capability_hash",
    "load_snapshot",
    "manifest_for_snapshot",
    "snapshot_provenance",
    "thread_capability_state",
]

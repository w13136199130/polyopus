"""Per-expert subagent definitions: CRUD and catalog installation.

A subagent is an independent definition (slug + instructions) owned by one
expert. It is not a published expert; delegation uses the definition directly.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Mapping
from typing import Any, cast

from polyopus.domains.agents.service import get_agent
from polyopus.domains.audit import service as audit
from polyopus.domains.capabilities.subagents import parse_profile
from polyopus.domains.subagents import catalog
from polyopus.platform.errors import AppError

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
MAX_NAME = 80
MAX_DESCRIPTION = 500
MAX_INSTRUCTIONS = 20_000


def _now() -> int:
    return int(time.time())


def _text(value: Any) -> str:
    return str(value or "").strip()


def _slug(raw: str) -> str:
    value = _text(raw).lower()
    if not SLUG_RE.match(value):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "slug", "reason": "slug_invalid"},
        )
    return value


def _name(raw: str) -> str:
    value = _text(raw)
    if not value or len(value) > MAX_NAME:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "name", "reason": "name_required"},
        )
    return value


def _description(raw: str) -> str:
    value = _text(raw)
    if not value or len(value) > MAX_DESCRIPTION:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "description", "reason": "description_required"},
        )
    return value


def _instructions(raw: str) -> str:
    value = str(raw or "").strip()
    if not value or len(value) > MAX_INSTRUCTIONS:
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "field": "instructions",
                "reason": "instructions_required",
            },
        )
    return value


def _emoji(raw: str | None) -> str:
    value = _text(raw)
    if len(value) > 16:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "emoji", "reason": "emoji_too_long"},
        )
    return value


def _color(raw: str | None) -> str:
    value = _text(raw)
    if value and not COLOR_RE.match(value):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "color", "reason": "color_invalid"},
        )
    return value


def _model(raw: str | None) -> str | None:
    value = _text(raw)
    return value or None


def _catalog_state(row: sqlite3.Row) -> dict[str, Any]:
    keys = row.keys()
    stored_hash = str(row["content_hash"] or "") if "content_hash" in keys else ""
    stored_version = (
        str(row["catalog_version"] or "") if "catalog_version" in keys else ""
    )
    catalog_id = str(row["catalog_id"] or "")
    entry = catalog.get_entry(catalog_id) if catalog_id else None
    if entry is None:
        return {
            "catalogVersion": stored_version,
            "catalogHash": stored_hash,
            "catalogLatestVersion": None,
            "catalogLatestHash": None,
            "upgradeAvailable": False,
        }
    latest_hash = catalog.content_hash(entry)
    latest_version = catalog.version_of(entry)
    row_hash = catalog.content_hash({
        "catalogId": catalog_id,
        "name": row["name"],
        "description": row["description"],
        "emoji": row["emoji"],
        "color": row["color"],
        "instructions": row["instructions"],
    })
    stale = (
        stored_hash != latest_hash
        or row_hash != latest_hash
        or (bool(latest_version) and stored_version != latest_version)
    )
    return {
        "catalogVersion": stored_version,
        "catalogHash": stored_hash,
        "catalogLatestVersion": latest_version,
        "catalogLatestHash": latest_hash,
        "upgradeAvailable": stale,
    }


def _view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "subagentId": str(row["subagent_id"]),
        "agentId": str(row["agent_id"]),
        "name": str(row["name"]),
        "description": str(row["description"] or ""),
        "emoji": str(row["emoji"] or ""),
        "color": str(row["color"] or ""),
        "instructions": str(row["instructions"] or ""),
        "model": row["model"],
        "capabilities": parse_profile(row["capabilities_json"]).to_dict(),
        "source": str(row["source"]),
        "catalogId": row["catalog_id"],
        **_catalog_state(row),
        "enabled": bool(row["enabled"]),
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
    }


def _row(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    subagent_id: str,
) -> sqlite3.Row:
    row = cast(sqlite3.Row | None, conn.execute(
        "SELECT * FROM subagents WHERE tenant_id = ? AND agent_id = ?"
        " AND subagent_id = ?",
        (tenant_id, agent_id, subagent_id),
    ).fetchone())
    if row is None:
        raise AppError(
            "NOT_FOUND",
            details={"agentId": agent_id, "subagentId": subagent_id},
        )
    return row


def list_subagents(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
) -> list[dict[str, Any]]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    rows = conn.execute(
        "SELECT * FROM subagents WHERE tenant_id = ? AND agent_id = ?"
        " ORDER BY name COLLATE NOCASE, id LIMIT 500",
        (tenant_id, agent_id),
    ).fetchall()
    return [_view(row) for row in rows]


def get_subagent(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    subagent_id: str,
) -> dict[str, Any]:
    return _view(_row(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        subagent_id=subagent_id,
    ))


def create_subagent(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    slug: str,
    name: str,
    description: str,
    instructions: str,
    emoji: str = "",
    color: str = "",
    model: str | None = None,
    capabilities: Mapping[str, object] | None = None,
    source: str = "created",
    catalog_id: str | None = None,
    catalog_version: str | None = None,
    content_hash: str | None = None,
    by: str = "system",
) -> dict[str, Any]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    subagent_id = _slug(slug)
    values = {
        "name": _name(name),
        "description": _description(description),
        "instructions": _instructions(instructions),
        "emoji": _emoji(emoji),
        "color": _color(color),
        "model": _model(model),
        "capabilities": (
            json.dumps(parse_profile(capabilities).to_dict(), ensure_ascii=False)
            if capabilities is not None else None
        ),
    }
    now = _now()
    try:
        conn.execute(
            """
            INSERT INTO subagents
              (tenant_id, agent_id, subagent_id, name, description, emoji,
               color, instructions, model, capabilities_json, source,
               catalog_id, catalog_version, content_hash, enabled,
               created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                tenant_id, agent_id, subagent_id, values["name"],
                values["description"], values["emoji"], values["color"],
                values["instructions"], values["model"],
                values["capabilities"], source, catalog_id,
                catalog_version, content_hash,
                now, now,
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise AppError(
            "CONFLICT",
            details={"field": "slug", "reason": "slug_taken",
                     "subagentId": subagent_id},
        ) from exc
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="subagent.create",
        result="ok", actor_id=by, resource_type="subagent",
        resource_id=subagent_id,
        detail={
            "agentId": agent_id,
            "source": source,
            "capabilitiesHash": audit.capability_digest(
                parse_profile(capabilities).to_dict(),
            ),
        },
    )
    return get_subagent(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        subagent_id=subagent_id,
    )


def update_subagent(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    subagent_id: str,
    name: str | None = None,
    description: str | None = None,
    instructions: str | None = None,
    emoji: str | None = None,
    color: str | None = None,
    model: str | None = None,
    capabilities: Mapping[str, object] | None = None,
    by: str = "system",
) -> dict[str, Any]:
    current = _row(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        subagent_id=subagent_id,
    )
    updates: dict[str, Any] = {}
    if name is not None:
        updates["name"] = _name(name)
    if description is not None:
        updates["description"] = _description(description)
    if instructions is not None:
        updates["instructions"] = _instructions(instructions)
    if emoji is not None:
        updates["emoji"] = _emoji(emoji)
    if color is not None:
        updates["color"] = _color(color)
    if model is not None:
        updates["model"] = _model(model)
    if capabilities is not None:
        updates["capabilities_json"] = json.dumps(
            parse_profile(capabilities).to_dict(), ensure_ascii=False,
        )
    if updates:
        updates["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        conn.execute(
            f"UPDATE subagents SET {assignments}"
            " WHERE tenant_id = ? AND agent_id = ? AND subagent_id = ?",
            (
                *updates.values(), tenant_id, agent_id, subagent_id,
            ),
        )
        conn.commit()
        detail: dict[str, Any] = {
            "agentId": agent_id, "fields": sorted(updates),
        }
        if capabilities is not None:
            detail["capabilitiesBeforeHash"] = audit.capability_digest(
                parse_profile(current["capabilities_json"]).to_dict(),
            )
            detail["capabilitiesAfterHash"] = audit.capability_digest(
                parse_profile(capabilities).to_dict(),
            )
        audit.record(
            conn, tenant_id=tenant_id, action="subagent.update",
            result="ok", actor_id=by, resource_type="subagent",
            resource_id=subagent_id, detail=detail,
        )
    return get_subagent(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        subagent_id=subagent_id,
    )


def delete_subagent(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    subagent_id: str,
    by: str = "system",
) -> None:
    current = _row(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        subagent_id=subagent_id,
    )
    conn.execute(
        "DELETE FROM subagents WHERE tenant_id = ? AND agent_id = ?"
        " AND subagent_id = ?",
        (tenant_id, agent_id, subagent_id),
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="subagent.delete",
        result="ok", actor_id=by, resource_type="subagent",
        resource_id=subagent_id,
        detail={
            "agentId": agent_id,
            "capabilitiesBeforeHash": audit.capability_digest(
                parse_profile(current["capabilities_json"]).to_dict(),
            ),
        },
    )


def install_catalog(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    catalog_id: str,
    by: str = "system",
) -> dict[str, Any]:
    entry = catalog.get_entry(catalog_id)
    if entry is None:
        raise AppError(
            "NOT_FOUND", details={"catalogId": catalog_id},
        )
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    existing = conn.execute(
        "SELECT * FROM subagents WHERE tenant_id = ? AND agent_id = ?"
        " AND catalog_id = ?",
        (tenant_id, agent_id, catalog_id),
    ).fetchone()
    if existing is not None:
        return _view(existing)
    return create_subagent(
        conn,
        tenant_id=tenant_id,
        agent_id=agent_id,
        slug=entry["slug"],
        name=entry["name"],
        description=entry["description"],
        instructions=entry["instructions"],
        emoji=entry["emoji"],
        color=entry["color"],
        source="catalog",
        catalog_id=catalog_id,
        catalog_version=catalog.version_of(entry),
        content_hash=catalog.content_hash(entry),
        by=by,
    )


def upgradable_subagents(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
) -> list[dict[str, Any]]:
    """Catalog-backed definitions whose stored copy differs from upstream."""
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    rows = conn.execute(
        "SELECT * FROM subagents WHERE tenant_id = ? AND agent_id = ?"
        " AND catalog_id IS NOT NULL ORDER BY name COLLATE NOCASE, id",
        (tenant_id, agent_id),
    ).fetchall()
    return [
        view for row in rows
        if (view := _view(row))["upgradeAvailable"]
    ]


def upgrade_catalog(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    subagent_id: str,
    by: str = "system",
) -> dict[str, Any]:
    """Explicitly replace a catalog-installed definition with upstream text."""
    current = _row(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        subagent_id=subagent_id,
    )
    catalog_id = str(current["catalog_id"] or "")
    entry = catalog.get_entry(catalog_id) if catalog_id else None
    if entry is None:
        raise AppError(
            "NOT_FOUND",
            details={"agentId": agent_id, "subagentId": subagent_id,
                     "catalogId": catalog_id},
        )
    latest_hash = catalog.content_hash(entry)
    latest_version = catalog.version_of(entry)
    row_hash = catalog.content_hash({
        "catalogId": catalog_id,
        "name": current["name"],
        "description": current["description"],
        "emoji": current["emoji"],
        "color": current["color"],
        "instructions": current["instructions"],
    })
    if (
        str(current["content_hash"] or "") == latest_hash
        and row_hash == latest_hash
        and str(current["catalog_version"] or "") == latest_version
    ):
        return _view(current)
    before = str(current["content_hash"] or "")
    now = _now()
    conn.execute(
        "UPDATE subagents SET name = ?, description = ?, instructions = ?,"
        " emoji = ?, color = ?, catalog_version = ?, content_hash = ?,"
        " source = 'catalog', updated_at = ?"
        " WHERE tenant_id = ? AND agent_id = ? AND subagent_id = ?",
        (
            str(entry["name"]), str(entry["description"]),
            str(entry["instructions"]), str(entry.get("emoji") or ""),
            str(entry.get("color") or ""), latest_version, latest_hash, now,
            tenant_id, agent_id, subagent_id,
        ),
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="subagent.catalog_upgrade",
        result="ok", actor_id=by, resource_type="subagent",
        resource_id=subagent_id,
        detail={
            "agentId": agent_id,
            "catalogId": catalog_id,
            "catalogVersion": latest_version,
            "contentHashBefore": before,
            "contentHashAfter": latest_hash,
        },
    )
    return get_subagent(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        subagent_id=subagent_id,
    )


def ensure_default_subagent(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    by: str = "system",
) -> None:
    """Create the built-in 通用子智能体 once; never resurrect a deleted one."""
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'subagents'",
    ).fetchone() is None:
        return  # pre-0046 schema (migration tests); 0047 backfills instead
    existing = conn.execute(
        "SELECT 1 FROM subagents WHERE tenant_id = ? AND agent_id = ?"
        " AND catalog_id = ?",
        (tenant_id, agent_id, catalog.DEFAULT_CATALOG_ID),
    ).fetchone()
    if existing is not None:
        return
    entry = catalog.get_entry(catalog.DEFAULT_CATALOG_ID)
    if entry is None:
        return
    try:
        create_subagent(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            slug=entry["slug"],
            name=entry["name"],
            description=entry["description"],
            instructions=entry["instructions"],
            emoji=entry["emoji"],
            color=entry["color"],
            source="catalog",
            catalog_id=catalog.DEFAULT_CATALOG_ID,
            catalog_version=catalog.version_of(entry),
            content_hash=catalog.content_hash(entry),
            by=by,
        )
    except AppError as exc:
        # A user-created definition already owns the slug: keep it.
        if exc.code != "CONFLICT":
            raise

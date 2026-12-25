"""Expert template library backed by ``expert_templates`` (G-EXP-01).

Built-in templates are code-defined but materialised into the table so the
library has one persisted source (and future imported templates can share it).
Creating an expert from a template goes through the server so the prompt,
description and model are copied from the template row, not from client data.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from polyopus.domains.agents import service as agents_service
from polyopus.platform.errors import AppError

BUILTIN_VERSION = "1.0.0"


def _builtin_manifest(template: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in template.items()
        if key not in {"id", "name"}
    }


def _upsert_builtin(conn: sqlite3.Connection, template: dict[str, Any]) -> None:
    now = int(time.time())
    conn.execute(
        "INSERT INTO expert_templates"
        " (template_id, name, version, manifest_json, source, installed_at)"
        " VALUES (?, ?, ?, ?, 'builtin', ?)"
        " ON CONFLICT(template_id) DO UPDATE SET"
        "   name = excluded.name,"
        "   version = excluded.version,"
        "   manifest_json = excluded.manifest_json"
        " WHERE expert_templates.source = 'builtin'",
        (
            str(template["id"]),
            str(template["name"]),
            str(template.get("version") or BUILTIN_VERSION),
            json.dumps(_builtin_manifest(template), ensure_ascii=False),
            now,
        ),
    )


def ensure_builtin_templates(conn: sqlite3.Connection) -> None:
    """Insert or refresh built-ins without touching imported/custom rows."""
    for template in agents_service.BUILTIN_TEMPLATES:
        _upsert_builtin(conn, template)
    conn.commit()


def _view(row: sqlite3.Row) -> dict[str, Any]:
    try:
        manifest = json.loads(str(row["manifest_json"] or "{}"))
    except ValueError:
        manifest = {}
    manifest = manifest if isinstance(manifest, dict) else {}
    return {
        "id": str(row["template_id"]),
        "name": str(row["name"]),
        "description": str(manifest.get("description") or ""),
        "systemPrompt": str(manifest.get("systemPrompt") or ""),
        "model": str(manifest.get("model") or ""),
        "emoji": str(manifest.get("emoji") or ""),
        "tags": list(manifest.get("tags") or []),
        "tier": str(manifest.get("tier") or ""),
        "quickPrompts": list(manifest.get("quickPrompts") or []),
        "requiredTools": list(manifest.get("requiredTools") or []),
        "version": str(row["version"] or ""),
        "source": str(row["source"] or ""),
        "installedAt": int(row["installed_at"]),
    }


def list_templates(
    conn: sqlite3.Connection, *, q: str = "", tag: str = "",
) -> list[dict[str, Any]]:
    ensure_builtin_templates(conn)
    rows = conn.execute(
        "SELECT template_id, name, version, manifest_json, source, installed_at"
        " FROM expert_templates ORDER BY installed_at, id",
    ).fetchall()
    views = [_view(row) for row in rows]
    needle = q.strip().lower()
    tag_needle = tag.strip()
    if needle:
        views = [
            item for item in views
            if needle in " ".join([
                str(item["id"]), str(item["name"]), str(item["description"]),
                " ".join(str(tag) for tag in item["tags"]),
            ]).lower()
        ]
    if tag_needle:
        views = [
            item for item in views if tag_needle in item["tags"]
        ]
    return views


def get_template(conn: sqlite3.Connection, template_id: str) -> dict[str, Any]:
    ensure_builtin_templates(conn)
    row = conn.execute(
        "SELECT template_id, name, version, manifest_json, source, installed_at"
        " FROM expert_templates WHERE template_id = ?",
        (template_id,),
    ).fetchone()
    if row is None:
        raise AppError(
            "EXPERT_TEMPLATE_NOT_FOUND",
            details={"templateId": template_id},
        )
    return _view(row)


def create_agent_from_template(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    created_by: str,
    template_id: str,
    name: str | None = None,
    description: str | None = None,
    model: str | None = None,
    storage_backend_id: str | None = None,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    template = get_template(conn, template_id)
    return agents_service.create_agent(
        conn,
        tenant_id=tenant_id,
        created_by=created_by,
        name=(name or str(template["name"])).strip(),
        description=(
            description if description is not None
            else str(template["description"] or "")
        ),
        model=model if model is not None else str(template["model"] or ""),
        system_prompt=str(template["systemPrompt"] or ""),
        storage_backend_id=storage_backend_id,
        workspace_root=workspace_root,
    )


__all__ = [
    "BUILTIN_VERSION",
    "create_agent_from_template",
    "ensure_builtin_templates",
    "get_template",
    "list_templates",
]

"""Expert template library backed by ``expert_templates`` (G-EXP-01).

Built-in templates are code-defined but materialised into the table so the
library has one persisted source (and future imported templates can share it).
Creating an expert from a template goes through the server so the prompt,
description and model are copied from the template row, not from client data.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from polyopus.domains.agents import service as agents_service
from polyopus.platform.errors import AppError

BUILTIN_VERSION = "1.0.0"
TEMPLATE_FORMAT = "polyopus.expert-template"
TEMPLATE_VERSION = 1
_SLUG = re.compile(r"[^a-z0-9_-]+")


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


def export_template(
    conn: sqlite3.Connection, template_id: str,
) -> dict[str, Any]:
    """Portable template envelope (JSON) for backup/exchange."""
    template = get_template(conn, template_id)
    return {
        "format": TEMPLATE_FORMAT,
        "version": TEMPLATE_VERSION,
        "template": {
            "id": template["id"],
            "name": template["name"],
            "description": template["description"],
            "systemPrompt": template["systemPrompt"],
            "model": template["model"],
            "emoji": template["emoji"],
            "tags": template["tags"],
            "tier": template["tier"],
            "quickPrompts": template["quickPrompts"],
            "requiredTools": template["requiredTools"],
            "version": template["version"],
        },
    }


def _template_payload(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "template", "reason": "object_required"},
        )
    if str(raw.get("format") or "") == TEMPLATE_FORMAT:
        raw = raw.get("template")
        if not isinstance(raw, dict):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "template", "reason": "object_required"},
            )
    name = str(raw.get("name") or "").strip()
    prompt = str(raw.get("systemPrompt") or "").strip()
    if not name:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "template.name", "reason": "required"},
        )
    if not prompt:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "template.systemPrompt", "reason": "required"},
        )
    tags = raw.get("tags")
    quick = raw.get("quickPrompts", raw.get("quick_prompts"))
    tools = raw.get("requiredTools", raw.get("required_tools"))
    return {
        "id": str(raw.get("id") or "").strip(),
        "name": name[:120],
        "description": str(raw.get("description") or "")[:1000],
        "systemPrompt": prompt[:20_000],
        "model": str(raw.get("model") or "")[:120],
        "emoji": str(raw.get("emoji") or "")[:16],
        "tags": [
            str(item)[:40] for item in tags
            if isinstance(tags, list) and str(item).strip()
        ][:20] if isinstance(tags, list) else [],
        "tier": str(raw.get("tier") or "standard")[:40],
        "quickPrompts": [
            str(item)[:200] for item in quick
            if isinstance(quick, list) and str(item).strip()
        ][:10] if isinstance(quick, list) else [],
        "requiredTools": [
            str(item)[:80] for item in tools
            if isinstance(tools, list) and str(item).strip()
        ][:20] if isinstance(tools, list) else [],
        "version": str(raw.get("version") or "1.0.0")[:40],
    }


def import_template(
    conn: sqlite3.Connection,
    *,
    payload: Any,
    template_id: str | None = None,
    name: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Import a template envelope/JSON; built-ins are never overwritten."""
    data = _template_payload(payload)
    ensure_builtin_templates(conn)
    requested = (template_id or data["id"] or "").strip()
    if requested:
        slug = _SLUG.sub("-", requested.lower()).strip("-_") or "template"
        base = slug
        existing = conn.execute(
            "SELECT source FROM expert_templates WHERE template_id = ?",
            (base,),
        ).fetchone()
        if existing is not None:
            if (
                str(existing["source"] or "") == "builtin"
                or not overwrite
            ):
                raise AppError(
                    "CONFLICT",
                    details={"reason": "template_id_taken", "templateId": base},
                )
        chosen = base
        if existing is not None and overwrite:
            conn.execute(
                "DELETE FROM expert_templates WHERE template_id = ?",
                (chosen,),
            )
    else:
        base = _SLUG.sub("-", data["name"].lower()).strip("-_") or "template"
        chosen = base
        index = 2
        while conn.execute(
            "SELECT 1 FROM expert_templates WHERE template_id = ?", (chosen,),
        ).fetchone() is not None:
            chosen = f"{base}-{index}"
            index += 1
    manifest = {
        key: value for key, value in data.items()
        if key not in {"id", "name", "version"}
    }
    conn.execute(
        "INSERT INTO expert_templates"
        " (template_id, name, version, manifest_json, source, installed_at)"
        " VALUES (?, ?, ?, ?, 'import', ?)",
        (
            chosen, name.strip()[:120] if name and name.strip() else data["name"],
            data["version"], json.dumps(manifest, ensure_ascii=False),
            int(time.time()),
        ),
    )
    conn.commit()
    return get_template(conn, chosen)


__all__ = [
    "BUILTIN_VERSION",
    "TEMPLATE_FORMAT",
    "TEMPLATE_VERSION",
    "create_agent_from_template",
    "ensure_builtin_templates",
    "export_template",
    "get_template",
    "import_template",
    "list_templates",
]

"""Per-expert skills stored as config/skills/<slug>/{SKILL.md,manifest.json}."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

from polyopus.domains.agents import workspace as agent_workspace
from polyopus.domains.agents.service import get_agent
from polyopus.domains.audit import service as audit
from polyopus.platform.errors import AppError

_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
BODY_FILE = "SKILL.md"
MANIFEST_FILE = "manifest.json"


def _now() -> int:
    return int(time.time())


def _slug(value: str) -> str:
    clean = value.strip().lower()
    if not _SLUG.match(clean):
        raise AppError("VALIDATION_FAILED", details={"field": "slug"})
    return clean


def _skill_dir(
    workspace_root: Path, *, tenant_id: str, agent_id: str, slug: str,
) -> Path:
    return (
        agent_workspace.draft_dir(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
        )
        / "skills"
        / _slug(slug)
    )


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content.encode("utf-8"))
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _read_manifest(directory: Path, slug: str) -> dict[str, Any]:
    try:
        raw = (directory / MANIFEST_FILE).read_text(encoding="utf-8")
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"name": slug, "description": "", "enabled": True}


def _write_manifest(directory: Path, payload: dict[str, Any]) -> None:
    _write(directory / MANIFEST_FILE, json.dumps(payload, ensure_ascii=False, indent=2))


def _view(directory: Path, slug: str, *, with_content: bool) -> dict[str, Any]:
    manifest = _read_manifest(directory, slug)
    try:
        updated_at = int((directory / BODY_FILE).stat().st_mtime)
    except OSError:
        updated_at = 0
    view: dict[str, Any] = {
        "slug": slug,
        "name": str(manifest.get("name") or slug),
        "description": str(manifest.get("description") or ""),
        "enabled": bool(manifest.get("enabled", True)),
        "updatedAt": updated_at,
    }
    if with_content:
        try:
            view["content"] = (directory / BODY_FILE).read_text(encoding="utf-8")
        except OSError:
            view["content"] = ""
    return view


def list_skills(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    workspace_root: Path | None,
) -> list[dict[str, Any]]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    if workspace_root is None:
        return []
    root = (
        agent_workspace.draft_dir(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
        )
        / "skills"
    )
    if not root.is_dir():
        return []
    items = []
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or not _SLUG.match(directory.name):
            continue
        items.append(_view(directory, directory.name, with_content=False))
    return items


def get_skill(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    slug: str, workspace_root: Path | None,
) -> dict[str, Any]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    clean = _slug(slug)
    if workspace_root is None:
        raise AppError("NOT_FOUND", details={"skill": clean})
    directory = _skill_dir(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id, slug=clean,
    )
    if not directory.is_dir():
        raise AppError("NOT_FOUND", details={"skill": clean})
    return _view(directory, clean, with_content=True)


def create_skill(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    slug: str, name: str, description: str, content: str, by: str,
    workspace_root: Path | None,
) -> dict[str, Any]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    clean = _slug(slug)
    if workspace_root is None:
        raise AppError("VALIDATION_FAILED", details={"field": "workspace"})
    directory = _skill_dir(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id, slug=clean,
    )
    if directory.exists():
        raise AppError("CONFLICT", details={"reason": "skill_exists", "slug": clean})
    directory.mkdir(parents=True)
    _write(directory / BODY_FILE, content)
    _write_manifest(directory, {
        "name": name.strip() or clean,
        "description": description.strip(),
        "enabled": True,
        "updatedAt": _now(),
    })
    _bump(conn, tenant_id=tenant_id, agent_id=agent_id)
    audit.record(
        conn, tenant_id=tenant_id, action="agent.skill.create", result="ok",
        actor_id=by, resource_type="agent", resource_id=agent_id,
        detail={"slug": clean},
    )
    conn.commit()
    return _view(directory, clean, with_content=True)


def update_skill(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    slug: str, name: str | None, description: str | None,
    content: str | None, by: str, workspace_root: Path | None,
) -> dict[str, Any]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    clean = _slug(slug)
    if workspace_root is None:
        raise AppError("NOT_FOUND", details={"skill": clean})
    directory = _skill_dir(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id, slug=clean,
    )
    if not directory.is_dir():
        raise AppError("NOT_FOUND", details={"skill": clean})
    manifest = _read_manifest(directory, clean)
    if name is not None:
        manifest["name"] = name.strip() or clean
    if description is not None:
        manifest["description"] = description.strip()
    manifest["updatedAt"] = _now()
    _write_manifest(directory, manifest)
    if content is not None:
        _write(directory / BODY_FILE, content)
    _bump(conn, tenant_id=tenant_id, agent_id=agent_id)
    audit.record(
        conn, tenant_id=tenant_id, action="agent.skill.update", result="ok",
        actor_id=by, resource_type="agent", resource_id=agent_id,
        detail={"slug": clean},
    )
    conn.commit()
    return _view(directory, clean, with_content=True)


def set_enabled(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    slug: str, enabled: bool, by: str, workspace_root: Path | None,
) -> dict[str, Any]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    clean = _slug(slug)
    if workspace_root is None:
        raise AppError("NOT_FOUND", details={"skill": clean})
    directory = _skill_dir(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id, slug=clean,
    )
    if not directory.is_dir():
        raise AppError("NOT_FOUND", details={"skill": clean})
    manifest = _read_manifest(directory, clean)
    manifest["enabled"] = bool(enabled)
    manifest["updatedAt"] = _now()
    _write_manifest(directory, manifest)
    _bump(conn, tenant_id=tenant_id, agent_id=agent_id)
    audit.record(
        conn, tenant_id=tenant_id, action="agent.skill.toggle", result="ok",
        actor_id=by, resource_type="agent", resource_id=agent_id,
        detail={"slug": clean, "enabled": bool(enabled)},
    )
    conn.commit()
    return _view(directory, clean, with_content=False)


def delete_skill(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    slug: str, by: str, workspace_root: Path | None,
) -> None:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    clean = _slug(slug)
    if workspace_root is None:
        raise AppError("NOT_FOUND", details={"skill": clean})
    directory = _skill_dir(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id, slug=clean,
    )
    if not directory.is_dir():
        raise AppError("NOT_FOUND", details={"skill": clean})
    shutil.rmtree(directory)
    _bump(conn, tenant_id=tenant_id, agent_id=agent_id)
    audit.record(
        conn, tenant_id=tenant_id, action="agent.skill.delete", result="ok",
        actor_id=by, resource_type="agent", resource_id=agent_id,
        detail={"slug": clean},
    )
    conn.commit()


def _bump(conn: sqlite3.Connection, *, tenant_id: str, agent_id: str) -> None:
    conn.execute(
        "UPDATE agents SET updated_at = ?, version = version + 1 WHERE agent_id = ?",
        (_now(), agent_id),
    )


def read_skill_files(
    workspace_root: Path, *, tenant_id: str, agent_id: str,
) -> dict[str, str]:
    """Relative files (skills/<slug>/...) used by publish snapshots."""
    root = (
        agent_workspace.draft_dir(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
        )
        / "skills"
    )
    files: dict[str, str] = {}
    if not root.is_dir():
        return files
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        try:
            files[path.relative_to(root.parent).as_posix()] = path.read_text(
                encoding="utf-8",
            )
        except OSError:
            continue
    return files


def catalog(
    conn: sqlite3.Connection, *, tenant_id: str, workspace_root: Path | None,
) -> list[dict[str, Any]]:
    """All expert skills in the tenant, annotated with the owning expert."""
    if workspace_root is None:
        return []
    rows = conn.execute(
        "SELECT agent_id, name FROM agents WHERE tenant_id = ?"
        " AND deleted_at IS NULL ORDER BY name",
        (tenant_id,),
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        agent_id = str(row["agent_id"])
        for skill in list_skills(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            workspace_root=workspace_root,
        ):
            items.append({**skill, "agentId": agent_id, "agentName": str(row["name"])})
    return items

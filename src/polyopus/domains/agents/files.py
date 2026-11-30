"""Agent config files + immutable version snapshots (EXP-004 / EXP-007)."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

from polyopus.domains.agents import workspace as agent_workspace
from polyopus.domains.agents.service import get_agent
from polyopus.domains.audit import service as audit
from polyopus.platform.errors import AppError

_check_file_name = agent_workspace.check_file_name
logger = logging.getLogger(__name__)


def _now() -> int:
    return int(time.time())


def _db_files(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
) -> dict[str, str]:
    rows = conn.execute(
        "SELECT name, content FROM agent_files WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    ).fetchall()
    return {str(row["name"]): str(row["content"]) for row in rows}


def _draft_files(
    workspace_root: Path | None, *, tenant_id: str, agent_id: str,
) -> dict[str, str] | None:
    """Draft directory is authoritative once it exists."""
    if workspace_root is None:
        return None
    return agent_workspace.read_draft_files(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id,
    )


def _replace_db_files(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    files: dict[str, str],
) -> None:
    conn.execute(
        "DELETE FROM agent_files WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    )
    now = _now()
    for name, content in files.items():
        if "/" in name:
            continue  # skills stay in config/skills + version snapshots
        conn.execute(
            "INSERT INTO agent_files (tenant_id, agent_id, name, content, updated_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (tenant_id, agent_id, name, content, now),
        )


def list_files(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    workspace_root: Path | None = None,
) -> list[dict[str, Any]]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    on_disk = _draft_files(workspace_root, tenant_id=tenant_id, agent_id=agent_id)
    if on_disk is not None:
        directory = agent_workspace.draft_dir(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,  # type: ignore[arg-type]
        )
        rows: list[dict[str, Any]] = []
        for name in sorted(on_disk):
            try:
                updated = int((directory / name).stat().st_mtime)
            except OSError:
                updated = 0
            rows.append({"name": name, "content": on_disk[name], "updatedAt": updated})
        return rows
    rows = conn.execute(
        "SELECT name, content, updated_at FROM agent_files "
        "WHERE tenant_id = ? AND agent_id = ? ORDER BY name",
        (tenant_id, agent_id),
    ).fetchall()
    return [
        {"name": row["name"], "content": row["content"],
         "updatedAt": int(row["updated_at"])}
        for row in rows
    ]


def get_file(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str, name: str,
    workspace_root: Path | None = None,
) -> dict[str, Any]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    clean = _check_file_name(name)
    on_disk = _draft_files(workspace_root, tenant_id=tenant_id, agent_id=agent_id)
    if on_disk is not None:
        if clean not in on_disk:
            raise AppError("NOT_FOUND", details={"file": clean})
        directory = agent_workspace.draft_dir(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,  # type: ignore[arg-type]
        )
        try:
            updated = int((directory / clean).stat().st_mtime)
        except OSError:
            updated = 0
        return {"name": clean, "content": on_disk[clean], "updatedAt": updated}
    row = conn.execute(
        "SELECT name, content, updated_at FROM agent_files "
        "WHERE tenant_id = ? AND agent_id = ? AND name = ?",
        (tenant_id, agent_id, clean),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"file": clean})
    return {"name": row["name"], "content": row["content"],
            "updatedAt": int(row["updated_at"])}


def put_file(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    name: str, content: str, by: str, workspace_root: Path | None = None,
) -> dict[str, Any]:
    """Draft dir is authoritative; the DB row is only the index.

    The disk write happens first so a failed write never leaves a DB row
    claiming content the workspace does not have."""
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    clean = _check_file_name(name)
    if workspace_root is not None:
        agent_workspace.ensure_draft_files(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
            db_files=_db_files(conn, tenant_id=tenant_id, agent_id=agent_id),
        )
        agent_workspace.write_file(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
            name=clean, content=content,
        )
    now = _now()
    conn.execute(
        """
        INSERT INTO agent_files (tenant_id, agent_id, name, content, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(agent_id, name) DO UPDATE SET
          content = excluded.content, updated_at = excluded.updated_at
        """,
        (tenant_id, agent_id, clean, content, now),
    )
    conn.execute(
        "UPDATE agents SET updated_at = ?, version = version + 1 WHERE agent_id = ?",
        (now, agent_id),
    )
    audit.record(
        conn, tenant_id=tenant_id, action="agent.file.save", result="ok",
        actor_id=by, resource_type="agent", resource_id=agent_id,
        detail={"name": clean},
    )
    conn.commit()
    return get_file(
        conn, tenant_id=tenant_id, agent_id=agent_id, name=clean,
        workspace_root=workspace_root,
    )


def delete_file(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str, name: str, by: str,
    workspace_root: Path | None = None,
) -> None:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    clean = _check_file_name(name)
    db_files = _db_files(conn, tenant_id=tenant_id, agent_id=agent_id)
    on_disk = _draft_files(workspace_root, tenant_id=tenant_id, agent_id=agent_id)
    if clean not in db_files and (on_disk is None or clean not in on_disk):
        raise AppError("NOT_FOUND", details={"file": clean})
    if workspace_root is not None:
        agent_workspace.ensure_draft_files(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
            db_files=db_files,
        )
        agent_workspace.delete_file(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id, name=clean,
        )
    now = _now()
    conn.execute(
        "DELETE FROM agent_files WHERE tenant_id = ? AND agent_id = ? AND name = ?",
        (tenant_id, agent_id, clean),
    )
    conn.execute(
        "UPDATE agents SET updated_at = ?, version = version + 1 WHERE agent_id = ?",
        (now, agent_id),
    )
    audit.record(
        conn, tenant_id=tenant_id, action="agent.file.delete", result="ok",
        actor_id=by, resource_type="agent", resource_id=agent_id,
        detail={"name": clean},
    )
    conn.commit()


def rename_file(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    name: str, new_name: str, by: str, workspace_root: Path | None = None,
) -> dict[str, Any]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    old = _check_file_name(name)
    new = _check_file_name(new_name)
    if old == new:
        return get_file(
            conn, tenant_id=tenant_id, agent_id=agent_id, name=old,
            workspace_root=workspace_root,
        )
    db_files = _db_files(conn, tenant_id=tenant_id, agent_id=agent_id)
    on_disk = _draft_files(workspace_root, tenant_id=tenant_id, agent_id=agent_id)
    source = on_disk if on_disk is not None else db_files
    if old not in source:
        raise AppError("NOT_FOUND", details={"file": old})
    if new in db_files or (on_disk is not None and new in on_disk):
        raise AppError("CONFLICT", details={"reason": "file_exists", "file": new})
    content = source[old]
    if workspace_root is not None:
        agent_workspace.ensure_draft_files(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
            db_files=db_files,
        )
        agent_workspace.rename_file(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
            old=old, new=new,
        )
    now = _now()
    index = dict(source)
    index.pop(old, None)
    index[new] = content
    _replace_db_files(
        conn, tenant_id=tenant_id, agent_id=agent_id, files=index,
    )
    conn.execute(
        "UPDATE agents SET updated_at = ?, version = version + 1 WHERE agent_id = ?",
        (now, agent_id),
    )
    audit.record(
        conn, tenant_id=tenant_id, action="agent.file.rename", result="ok",
        actor_id=by, resource_type="agent", resource_id=agent_id,
        detail={"from": old, "to": new},
    )
    conn.commit()
    return get_file(
        conn, tenant_id=tenant_id, agent_id=agent_id, name=new,
        workspace_root=workspace_root,
    )


def list_versions(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
) -> list[dict[str, Any]]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    rows = conn.execute(
        "SELECT version, published_by, published_at, is_current FROM agent_versions "
        "WHERE tenant_id = ? AND agent_id = ? AND version > 0 "
        "ORDER BY version DESC",
        (tenant_id, agent_id),
    ).fetchall()
    return [
        {
            "version": int(row["version"]),
            "publishedAt": int(row["published_at"]),
            "publishedBy": row["published_by"],
            "isCurrent": bool(row["is_current"]),
        }
        for row in rows
    ]


def get_version(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str, version: int,
) -> dict[str, Any]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    row = conn.execute(
        "SELECT version, config_json, files_json, published_by, published_at,"
        " is_current FROM agent_versions WHERE tenant_id = ? AND agent_id = ?"
        " AND version = ?",
        (tenant_id, agent_id, version),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"version": version})
    try:
        config = json.loads(str(row["config_json"] or "{}"))
    except ValueError:
        config = {}
    try:
        files = json.loads(str(row["files_json"] or "{}"))
    except ValueError:
        files = {}
    return {
        "version": int(row["version"]),
        "publishedAt": int(row["published_at"]),
        "publishedBy": row["published_by"],
        "isCurrent": bool(row["is_current"]),
        "config": config if isinstance(config, dict) else {},
        "files": files if isinstance(files, dict) else {},
    }


def rollback_agent(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    version: int, by: str, workspace_root: Path | None = None,
) -> dict[str, Any]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    snapshot = get_version(
        conn, tenant_id=tenant_id, agent_id=agent_id, version=version,
    )
    files = {str(name): str(content)
             for name, content in (snapshot.get("files") or {}).items()}
    if workspace_root is not None:
        on_disk = agent_workspace.read_version_files(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
            version=version,
        )
        if on_disk:
            files = on_disk

    now = _now()
    conn.execute(
        "UPDATE agent_versions SET config_json = ?, published_at = ?"
        " WHERE tenant_id = ? AND agent_id = ? AND version = 0",
        (json.dumps(snapshot["config"], ensure_ascii=False), now,
         tenant_id, agent_id),
    )
    _replace_db_files(
        conn, tenant_id=tenant_id, agent_id=agent_id, files=files,
    )
    conn.execute(
        "UPDATE agents SET updated_at = ?, version = version + 1 WHERE agent_id = ?",
        (now, agent_id),
    )
    audit.record(
        conn, tenant_id=tenant_id, action="agent.rollback", result="ok",
        actor_id=by, resource_type="agent", resource_id=agent_id,
        detail={"version": version, "draftOnly": True},
    )
    conn.commit()
    if workspace_root is not None:
        try:
            agent_workspace.replace_draft_files(
                workspace_root, tenant_id=tenant_id, agent_id=agent_id,
                files=files,
            )
        except (OSError, AppError):
            logger.warning(
                "agent rollback draft restore failed tenant=%s agent=%s",
                tenant_id, agent_id, exc_info=True,
            )
    return get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)

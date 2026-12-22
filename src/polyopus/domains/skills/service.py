"""Reusable skill packs + expert assembly (file-based, version-snapshotted).

Packs live outside an expert:

    tenants/<tenant>/skill-packs/<packId>/
      pack.json
      skills/<skillId>/{skill.json,SKILL.md}

Experts bind skill ids in `config/SKILLS.json`; publishing materialises the
bound skills into the version snapshot so pinned conversations keep working
even after the library changes.
"""

# ruff: noqa: F401 - compatibility facade re-exports storage helpers
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from polyopus.domains.agents import files as agent_files
from polyopus.domains.agents import workspace as agent_workspace
from polyopus.domains.agents.service import get_agent
from polyopus.domains.audit import service as audit
from polyopus.domains.skills import builtin
from polyopus.platform.errors import AppError

from .storage import (
    _ID,
    BINDINGS_FILE,
    MAX_IMPORT_BYTES,
    MAX_ZIP_ENTRIES,
    MAX_ZIP_UNCOMPRESSED,
    _check_id,
    _clean_display,
    _clean_metadata,
    _frontmatter_and_body,
    _library_root,
    _metadata_list,
    _metadata_value,
    _new_id,
    _now,
    _pack_dir,
    _pack_view,
    _read_json,
    _section_when_to_use,
    _skill_dir,
    _skill_dirs,
    _skill_view,
    _string_list,
    _write_json,
    _write_text,
    all_skills,
    content_hash,
    create_pack,
    create_skill,
    delete_pack,
    delete_skill,
    ensure_access,
    extract_when_to_use,
    get_pack,
    get_skill,
    list_packs,
    list_skills,
    skill_index_metadata,
    skill_meta_fields,
    update_pack,
    update_skill,
)


def _known_tool_state(
    conn: sqlite3.Connection | None,
) -> dict[str, bool]:
    from polyopus.kernel.tools import GATEWAY_SPECS

    state: dict[str, bool] = {key: True for key in GATEWAY_SPECS}
    if conn is not None:
        try:
            rows = conn.execute(
                "SELECT tool_key, enabled_global FROM tools",
            ).fetchall()
        except sqlite3.Error:
            rows = []
        for row in rows:
            state[str(row["tool_key"])] = bool(row["enabled_global"])
    return state


def _parse_dependency(token: str) -> tuple[str, str]:
    clean = token.strip()
    if ":" in clean:
        prefix, target = clean.split(":", 1)
        prefix = prefix.strip().lower()
        target = target.strip()
        if prefix == "skill":
            return "skill", target
        if prefix == "tool":
            return "tool", target
        return "unknown", clean
    return "skill", clean


def dependency_report(
    workspace_root: Path,
    *,
    tenant_id: str,
    skill_id: str,
    conn: sqlite3.Connection | None = None,
    library: dict[str, dict[str, Any]] | None = None,
    disabled: set[str] | None = None,
    bound_enabled: set[str] | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Return dependency status for one skill (incl. transitive checks)."""
    skills = library if library is not None else all_skills(
        workspace_root, tenant_id=tenant_id,
    )
    disabled_set = (
        disabled if disabled is not None else disabled_skills(workspace_root, tenant_id)
    )
    target = skills.get(skill_id)
    if target is None:
        return {
            "ok": True, "dependencies": [],
            "missingDependencies": [], "issues": [],
        }
    tool_state = _known_tool_state(conn)
    issues: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(raw: str, kind: str, dep_target: str, reason: str) -> None:
        key = (raw, reason)
        if key in seen:
            return
        seen.add(key)
        issues.append({
            "dependency": raw, "kind": kind,
            "target": dep_target, "reason": reason,
        })

    def visit(current_id: str, stack: set[str]) -> None:
        skill = skills.get(current_id)
        if skill is None:
            return
        for raw in _string_list(skill.get("dependencies")):
            kind, dep_target = _parse_dependency(raw)
            if kind == "skill":
                if not dep_target:
                    add(raw, kind, dep_target, "invalid")
                elif dep_target in stack:
                    add(raw, kind, dep_target, "cycle")
                elif dep_target not in skills:
                    add(raw, kind, dep_target, "not_found")
                elif dep_target in disabled_set:
                    add(raw, kind, dep_target, "disabled")
                elif bound_enabled is not None and dep_target not in bound_enabled:
                    add(raw, kind, dep_target, "not_bound")
                else:
                    visit(dep_target, stack | {current_id})
            elif kind == "tool":
                if not dep_target:
                    add(raw, kind, dep_target, "invalid")
                elif dep_target not in tool_state:
                    add(raw, kind, dep_target, "not_found")
                elif not tool_state[dep_target]:
                    add(raw, kind, dep_target, "disabled")
                elif agent_id and conn is not None:
                    row = conn.execute(
                        "SELECT s.enabled FROM tools t"
                        " LEFT JOIN tool_settings s ON s.tool_key = t.tool_key"
                        " AND s.tenant_id = ? AND s.agent_id = ?"
                        " WHERE t.tool_key = ?",
                        (tenant_id, agent_id, dep_target),
                    ).fetchone()
                    if row is None or not bool(row["enabled"]):
                        add(raw, kind, dep_target, "not_enabled")
            else:
                add(raw, kind, dep_target, "unsupported")

    visit(skill_id, {skill_id})
    missing: list[str] = []
    for issue in issues:
        dependency = issue["dependency"]
        if dependency not in missing:
            missing.append(dependency)
    return {
        "ok": not issues,
        "dependencies": _string_list(target.get("dependencies")),
        "missingDependencies": missing,
        "issues": issues,
    }


def require_dependencies(
    workspace_root: Path,
    *,
    tenant_id: str,
    skill_id: str,
    conn: sqlite3.Connection | None = None,
    library: dict[str, dict[str, Any]] | None = None,
    disabled: set[str] | None = None,
    bound_enabled: set[str] | None = None,
    agent_id: str | None = None,
) -> dict[str, Any]:
    report = dependency_report(
        workspace_root, tenant_id=tenant_id, skill_id=skill_id, conn=conn,
        library=library, disabled=disabled, bound_enabled=bound_enabled,
        agent_id=agent_id,
    )
    if not report["ok"]:
        raise AppError(
            "SKILL_DEPENDENCY_MISSING",
            details={
                "skillId": skill_id,
                "dependencies": report["dependencies"],
                "missingDependencies": report["missingDependencies"],
                "issues": report["issues"],
            },
        )
    return report


BUILTIN_DISABLED_KEY = "builtinSkillsDisabled"
SKILL_DISABLED_KEY = "skillsDisabled"


def _disabled_path(workspace_root: Path, tenant_id: str) -> Path:
    return agent_workspace.tenant_dir(
        workspace_root, tenant_id=tenant_id,
    ) / "skill-settings.json"


def disabled_skills(
    workspace_root: Path, tenant_id: str,
) -> set[str]:
    data = _read_json(_disabled_path(workspace_root, tenant_id))
    result: set[str] = set()
    for key in (SKILL_DISABLED_KEY, BUILTIN_DISABLED_KEY):
        values = data.get(key)
        if isinstance(values, list):
            result.update(str(value) for value in values)
    return result


def set_skill_enabled(
    workspace_root: Path, *, tenant_id: str, skill_id: str,
    enabled: bool, conn: sqlite3.Connection | None = None,
) -> bool:
    library = all_skills(workspace_root, tenant_id=tenant_id)
    if skill_id not in library:
        raise AppError("NOT_FOUND", details={"skillId": skill_id})
    path = _disabled_path(workspace_root, tenant_id)
    data = _read_json(path)
    disabled = disabled_skills(workspace_root, tenant_id)
    if enabled:
        require_dependencies(
            workspace_root, tenant_id=tenant_id, skill_id=skill_id,
            conn=conn, library=library, disabled=disabled,
        )
        disabled.discard(skill_id)
    else:
        disabled.add(skill_id)
    data[SKILL_DISABLED_KEY] = sorted(disabled)
    data.pop(BUILTIN_DISABLED_KEY, None)
    _write_json(path, data)
    return enabled


def get_any_skill(
    workspace_root: Path, *, tenant_id: str, skill_id: str,
    viewer_id: str | None = None,
    granted_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Read a catalog skill (pack or bundled builtin) with its content."""
    skill = all_skills(
        workspace_root, tenant_id=tenant_id, viewer_id=viewer_id,
        granted_ids=granted_ids,
    ).get(skill_id)
    if skill is None:
        raise AppError("NOT_FOUND", details={"skillId": skill_id})
    if skill.get("builtin"):
        loaded = builtin.read_builtin_skill(skill_id)
        if loaded is None:
            raise AppError("NOT_FOUND", details={"skillId": skill_id})
        content, _ = loaded
        meta_fields = skill_meta_fields(
            {}, skill.get("metadata") if isinstance(skill.get("metadata"), dict) else {},
            content,
        )
        return {**skill, **meta_fields, "content": content}
    return get_skill(
        workspace_root, tenant_id=tenant_id,
        pack_id=str(skill["packId"]), skill_id=skill_id,
    )


def _binding_entries(text: str) -> list[dict[str, Any]]:
    """Parse v2 `{skills:[{id,enabled}]}` and legacy `{skillIds:[...]}`."""
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    raw = data.get("skills")
    entries: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                skill_id, enabled = item, True
            elif isinstance(item, dict):
                skill_id = str(item.get("id") or item.get("skillId") or "")
                enabled = bool(item.get("enabled", True))
            else:
                continue
            if skill_id.strip():
                entries.append({
                    "skillId": skill_id.strip(), "enabled": enabled,
                })
    if not entries:
        ids = data.get("skillIds")
        if isinstance(ids, list):
            entries = [
                {"skillId": str(item), "enabled": True}
                for item in ids if isinstance(item, str)
            ]
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for entry in entries:
        skill_id = str(entry["skillId"])
        if skill_id in seen:
            continue
        seen.add(skill_id)
        unique.append(entry)
    return unique


def read_binding_entries(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    workspace_root: Path | None,
) -> list[dict[str, Any]]:
    text = ""
    if workspace_root is not None:
        on_disk = agent_workspace.read_draft_files(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
        )
        if on_disk is not None:
            text = on_disk.get(BINDINGS_FILE, "")
    if not text:
        row = conn.execute(
            "SELECT content FROM agent_files WHERE tenant_id = ? AND agent_id = ?"
            " AND name = ?", (tenant_id, agent_id, BINDINGS_FILE),
        ).fetchone()
        text = str(row["content"]) if row else ""
    return _binding_entries(text)


def read_bindings(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    workspace_root: Path | None,
) -> list[str]:
    """All bound ids, including per-expert disabled entries."""
    return [
        str(entry["skillId"])
        for entry in read_binding_entries(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            workspace_root=workspace_root,
        )
    ]


def enabled_skill_ids(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    workspace_root: Path | None,
) -> list[str]:
    disabled = (
        disabled_skills(workspace_root, tenant_id)
        if workspace_root is not None else set()
    )
    return [
        str(entry["skillId"])
        for entry in read_binding_entries(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            workspace_root=workspace_root,
        )
        if entry["enabled"] and str(entry["skillId"]) not in disabled
    ]


def agent_bindings(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    workspace_root: Path | None,
) -> list[dict[str, Any]]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    if workspace_root is None:
        return []
    library = all_skills(workspace_root, tenant_id=tenant_id)
    disabled = disabled_skills(workspace_root, tenant_id)
    items = []
    for entry in read_binding_entries(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        workspace_root=workspace_root,
    ):
        skill_id = str(entry["skillId"])
        skill = library.get(skill_id)
        if skill:
            items.append({
                **skill,
                "enabled": bool(entry["enabled"]) and skill_id not in disabled,
            })
    return items


def set_agent_bindings(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    skill_ids: list[str], by: str, workspace_root: Path | None,
    enabled: dict[str, bool] | None = None,
) -> list[dict[str, Any]]:
    get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
    if workspace_root is None:
        raise AppError("VALIDATION_FAILED", details={"field": "workspace"})
    before = read_binding_entries(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        workspace_root=workspace_root,
    )
    library = all_skills(workspace_root, tenant_id=tenant_id)
    clean: list[str] = []
    for raw in skill_ids:
        skill_id = str(raw)
        if skill_id not in library:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "skillIds", "unknown": skill_id},
            )
        if skill_id not in clean:
            clean.append(skill_id)
    flags = enabled or {}
    disabled = disabled_skills(workspace_root, tenant_id)
    flag_on = {
        skill_id for skill_id in clean if bool(flags.get(skill_id, True))
    }
    for skill_id in clean:
        if skill_id not in flag_on:
            continue
        require_dependencies(
            workspace_root, tenant_id=tenant_id, skill_id=skill_id,
            conn=conn, library=library, disabled=disabled,
            bound_enabled=flag_on, agent_id=agent_id,
        )
    payload = json.dumps({
        "version": 2,
        "skills": [
            {"id": skill_id, "enabled": bool(flags.get(skill_id, True))}
            for skill_id in clean
        ],
    }, ensure_ascii=False)
    agent_files.put_file(
        conn, tenant_id=tenant_id, agent_id=agent_id, name=BINDINGS_FILE,
        content=payload, by=by, workspace_root=workspace_root,
    )
    items = [
        {
            **library[skill_id],
            "enabled": (
                bool(flags.get(skill_id, True)) and skill_id not in disabled
            ),
        }
        for skill_id in clean
    ]
    audit.record_capability_change(
        conn,
        action="skill.bind_agent",
        tenant_id=tenant_id,
        actor_id=by,
        resource_type="agent",
        resource_id=agent_id,
        before=before,
        after=[
            {
                "skillId": item["skillId"],
                "enabled": bool(item["enabled"]),
            }
            for item in items
        ],
        extra={"skillIds": clean},
    )
    return items


def binding_files(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
    workspace_root: Path | None,
) -> dict[str, str]:
    """Materialise bound skills into publish / runtime prompt files."""
    if workspace_root is None:
        return {}
    library = all_skills(workspace_root, tenant_id=tenant_id)
    disabled = disabled_skills(workspace_root, tenant_id)
    files: dict[str, str] = {}
    for entry in read_binding_entries(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        workspace_root=workspace_root,
    ):
        skill_id = str(entry["skillId"])
        if not entry["enabled"]:
            continue
        skill = library.get(skill_id)
        if not skill:
            continue
        if skill_id in disabled:
            continue
        if skill.get("builtin"):
            loaded = builtin.read_builtin_skill(skill_id)
            if loaded is None:
                continue
            content, _ = loaded
        else:
            directory = None
            for pack in list_packs(workspace_root, tenant_id=tenant_id):
                candidate = _skill_dir(
                    workspace_root, tenant_id, pack["packId"], skill_id,
                )
                if candidate.is_dir():
                    directory = candidate
                    break
            if directory is None:
                continue
            try:
                content = (directory / "SKILL.md").read_text(encoding="utf-8")
            except OSError:
                continue
        index = skill_index_metadata(skill, content)
        files[f"skills/{skill_id}/SKILL.md"] = content
        files[f"skills/{skill_id}/manifest.json"] = json.dumps({
            "slug": skill_id,
            "name": skill["name"],
            "description": skill["description"],
            "when_to_use": index["when_to_use"],
            "content_hash": index["content_hash"],
            "version": str(skill.get("version") or "1.0.0"),
            "dependencies": list(skill.get("dependencies") or []),
            "allowed_tools": list(skill.get("allowedTools") or []),
            "emoji": skill["emoji"],
            "enabled": True,
        }, ensure_ascii=False)
    return files


def export_pack(
    workspace_root: Path, *, tenant_id: str, pack_id: str,
) -> tuple[str, bytes]:
    """Serialise one pack (metadata + skill files) as a ZIP archive."""
    pack = get_pack(workspace_root, tenant_id=tenant_id, pack_id=pack_id)
    directory = _pack_dir(workspace_root, tenant_id, pack["packId"])
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "pack.json",
            json.dumps(
                _read_json(directory / "pack.json"), ensure_ascii=False, indent=2,
            ),
        )
        for skill in list_skills(
            workspace_root, tenant_id=tenant_id, pack_id=pack["packId"],
        ):
            skill_dir = _skill_dir(
                workspace_root, tenant_id, pack["packId"], skill["skillId"],
            )
            archive.writestr(
                f"skills/{skill['skillId']}/skill.json",
                json.dumps(
                    _read_json(skill_dir / "skill.json"),
                    ensure_ascii=False, indent=2,
                ),
            )
            try:
                content = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
            except OSError:
                content = ""
            archive.writestr(f"skills/{skill['skillId']}/SKILL.md", content)
    base = re.sub(r"[^\w\u4e00-\u9fff.-]+", "-", pack["name"]).strip(".-")
    return f"{base or 'skill-pack'}.zip", buffer.getvalue()


def _safe_zip_name(name: str) -> str:
    normalized = name.replace("\\", "/")
    if (
        not normalized
        or normalized.startswith("/")
        or re.match(r"^[A-Za-z]:", normalized)
        or any(part in {"", ".."} for part in normalized.split("/"))
    ):
        raise AppError("VALIDATION_FAILED", details={"reason": "unsafe_zip_path"})
    return normalized


def _zip_error(reason: str) -> AppError:
    return AppError("VALIDATION_FAILED", details={"reason": reason})


def import_pack(
    workspace_root: Path, *, tenant_id: str, data: bytes, filename: str | None,
    owner_id: str, owner_name: str, name: str | None = None,
    source: str = "import",
) -> dict[str, Any]:
    """Create a new pack from a ZIP without ever extracting to disk."""
    if len(data) > MAX_IMPORT_BYTES:
        raise AppError(
            "PAYLOAD_TOO_LARGE", details={"limit": MAX_IMPORT_BYTES},
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise _zip_error("not_a_zip") from exc

    with archive:
        infos = [item for item in archive.infolist() if not item.is_dir()]
        if not infos or len(infos) > MAX_ZIP_ENTRIES:
            raise _zip_error("too_many_entries")
        total = sum(int(item.file_size) for item in infos)
        if total > MAX_ZIP_UNCOMPRESSED:
            raise _zip_error("archive_too_large")
        for item in infos:
            _safe_zip_name(item.filename)

        pack_names = [
            item.filename for item in infos
            if item.filename.endswith("pack.json")
        ]
        if not pack_names:
            raise _zip_error("missing_pack_json")
        pack_name = min(pack_names, key=lambda value: value.count("/"))
        root = pack_name[: -len("pack.json")]
        try:
            meta = json.loads(archive.read(pack_name))
        except (KeyError, ValueError, UnicodeDecodeError) as exc:
            raise _zip_error("invalid_pack_json") from exc
        if not isinstance(meta, dict):
            raise _zip_error("invalid_pack_json")

        skills: list[dict[str, Any]] = []
        for item in infos:
            if not item.filename.startswith(root):
                continue
            rel = item.filename[len(root):]
            parts = rel.split("/")
            if len(parts) != 3 or parts[0] != "skills" or parts[2] != "skill.json":
                continue
            skill_dir = f"{root}{parts[0]}/{parts[1]}/"
            try:
                skill_meta = json.loads(archive.read(item.filename))
                content = archive.read(f"{skill_dir}SKILL.md").decode("utf-8")
            except (KeyError, ValueError, UnicodeDecodeError) as exc:
                raise _zip_error("invalid_skill") from exc
            if not isinstance(skill_meta, dict) or not content.strip():
                raise _zip_error("invalid_skill")
            if len(content.encode("utf-8")) > 200_000:
                raise _zip_error("skill_too_large")
            imported_skill: dict[str, Any] = {
                "name": str(skill_meta.get("name") or parts[1]).strip()[:120],
                "description": str(skill_meta.get("description") or "")[:1000],
                "emoji": str(skill_meta.get("emoji") or "")[:16],
                "content": content,
                "display": skill_meta.get("display")
                if isinstance(skill_meta.get("display"), dict) else {},
                "metadata": skill_meta.get("metadata")
                if isinstance(skill_meta.get("metadata"), dict) else {},
            }
            if isinstance(skill_meta.get("version"), str):
                imported_skill["version"] = skill_meta["version"]
            if skill_meta.get("dependencies") is not None:
                imported_skill["dependencies"] = _string_list(
                    skill_meta.get("dependencies"),
                )
            allowed_raw = skill_meta.get("allowedTools")
            if allowed_raw is None:
                allowed_raw = skill_meta.get("allowed_tools")
            if allowed_raw is not None:
                imported_skill["allowed_tools"] = _string_list(allowed_raw)
            skills.append(imported_skill)

        pack_title = (
            (name or meta.get("name") or "").strip()
            or Path(filename or "导入技能包").stem
            or "导入技能包"
        )[:120]
        pack = create_pack(
            workspace_root, tenant_id=tenant_id, name=pack_title,
            description=str(meta.get("description") or "")[:1000],
            shared=False, owner_id=owner_id, owner_name=owner_name, source=source,
        )
        try:
            for skill in skills:
                create_skill(
                    workspace_root, tenant_id=tenant_id,
                    pack_id=pack["packId"], **skill,
                )
        except Exception:
            delete_pack(
                workspace_root, tenant_id=tenant_id, pack_id=pack["packId"],
            )
            raise
        return get_pack(
            workspace_root, tenant_id=tenant_id, pack_id=pack["packId"],
        )

__all__ = [
    "_ID",
    "BINDINGS_FILE",
    "MAX_IMPORT_BYTES",
    "MAX_ZIP_ENTRIES",
    "MAX_ZIP_UNCOMPRESSED",
    "_check_id",
    "_clean_display",
    "_clean_metadata",
    "_frontmatter_and_body",
    "_library_root",
    "_metadata_list",
    "_metadata_value",
    "_new_id",
    "_now",
    "_pack_dir",
    "_pack_view",
    "_read_json",
    "_section_when_to_use",
    "_skill_dir",
    "_skill_dirs",
    "_skill_view",
    "_string_list",
    "_write_json",
    "_write_text",
    "all_skills",
    "content_hash",
    "create_pack",
    "create_skill",
    "delete_pack",
    "delete_skill",
    "ensure_access",
    "extract_when_to_use",
    "get_pack",
    "get_skill",
    "list_packs",
    "list_skills",
    "skill_index_metadata",
    "skill_meta_fields",
    "update_pack",
    "update_skill",
]

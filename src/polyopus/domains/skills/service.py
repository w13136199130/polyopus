"""Reusable skill packs + expert assembly (file-based, version-snapshotted).

Packs live outside an expert:

    tenants/<tenant>/skill-packs/<packId>/
      pack.json
      skills/<skillId>/{skill.json,SKILL.md}

Experts bind skill ids in `config/SKILLS.json`; publishing materialises the
bound skills into the version snapshot so pinned conversations keep working
even after the library changes.
"""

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

_ID = re.compile(r"^[a-z]{2}_[a-z0-9]{8,32}$")
BINDINGS_FILE = "SKILLS.json"
MAX_IMPORT_BYTES = 20 * 1024 * 1024
MAX_ZIP_ENTRIES = 500
MAX_ZIP_UNCOMPRESSED = 50 * 1024 * 1024


def _now() -> int:
    return int(time.time())


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def _check_id(value: str, field: str) -> str:
    clean = value.strip()
    if not _ID.match(clean):
        raise AppError("VALIDATION_FAILED", details={"field": field})
    return clean


def _library_root(workspace_root: Path, tenant_id: str) -> Path:
    return agent_workspace.tenant_dir(
        workspace_root, tenant_id=tenant_id,
    ) / "skill-packs"


def _pack_dir(workspace_root: Path, tenant_id: str, pack_id: str) -> Path:
    return _library_root(workspace_root, tenant_id) / _check_id(pack_id, "packId")


def _skill_dir(
    workspace_root: Path, tenant_id: str, pack_id: str, skill_id: str,
) -> Path:
    return (
        _pack_dir(workspace_root, tenant_id, pack_id)
        / "skills"
        / _check_id(skill_id, "skillId")
    )


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content.encode("utf-8"))
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)



_WHEN_TO_USE_KEYS = {"when_to_use", "when-to-use", "whentouse", "use_when"}
_WHEN_TO_USE_MAX_CHARS = 300


def _frontmatter_and_body(content: str) -> tuple[dict[str, Any], str]:
    """Best-effort SKILL.md frontmatter parse for the progressive index."""
    if not content.startswith("---"):
        return {}, content
    lines = content.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, content
    closing = next(
        (index for index, line in enumerate(lines[1:], start=1)
         if line.strip() == "---"),
        None,
    )
    if closing is None:
        return {}, content
    try:
        parsed = yaml.safe_load("".join(lines[1:closing]))
    except yaml.YAMLError:
        return {}, content
    if not isinstance(parsed, dict):
        return {}, content
    return parsed, "".join(lines[closing + 1:]).lstrip("\n")


def _metadata_value(mapping: dict[str, Any], keys: set[str]) -> str:
    for key, raw in mapping.items():
        normalized = str(key).strip().lower().replace("-", "_")
        if normalized in keys:
            if isinstance(raw, (str, int, float)):
                return str(raw).strip()
            if isinstance(raw, list):
                return ", ".join(str(item).strip() for item in raw if str(item).strip())
    return ""


def _section_when_to_use(body: str) -> str:
    heading = re.compile(
        r"^#{1,3}\s*(?:什么时候用|适用场景|when\s+to\s+use)\s*$",
        re.IGNORECASE | re.MULTILINE,
    )
    match = heading.search(body)
    if match is None:
        return ""
    rest = body[match.end():]
    next_heading = re.search(r"^#{1,3}\s+", rest, re.MULTILINE)
    if next_heading is not None:
        rest = rest[:next_heading.start()]
    lines = [line.strip(" \t-*") for line in rest.splitlines() if line.strip()]
    return " ".join(lines)


_VERSION_KEYS = {"version"}
_DEPENDENCY_KEYS = {"dependencies", "depends_on", "requires"}
_ALLOWED_TOOLS_KEYS = {"allowed_tools", "allowedtools", "tools"}


def _string_list(value: object) -> list[str]:
    """Normalise a metadata list/string into stable dependency tokens."""
    if isinstance(value, str):
        raw_items: list[object] = re.split(r"[,，;；\n]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    elif isinstance(value, dict):
        raw_items = list(value.keys())
    else:
        return []
    out: list[str] = []
    for item in raw_items:
        token = str(item).strip()[:160]
        if token and token not in out:
            out.append(token)
    return out


def _metadata_list(mapping: object, keys: set[str]) -> list[str]:
    if not isinstance(mapping, dict):
        return []
    for key, raw in mapping.items():
        normalized = str(key).strip().lower().replace("-", "_")
        if normalized in keys:
            values = _string_list(raw)
            if values:
                return values
    return []


def extract_when_to_use(
    metadata: dict[str, Any] | None, content: str,
) -> str:
    """Read when_to_use from metadata/frontmatter, then a known heading."""
    if isinstance(metadata, dict):
        value = _metadata_value(metadata, _WHEN_TO_USE_KEYS)
        if value:
            return value[:_WHEN_TO_USE_MAX_CHARS]
    frontmatter, body = _frontmatter_and_body(content)
    value = _metadata_value(frontmatter, _WHEN_TO_USE_KEYS)
    if not value:
        nested = frontmatter.get("metadata")
        if isinstance(nested, dict):
            value = _metadata_value(nested, _WHEN_TO_USE_KEYS)
    if not value:
        value = _section_when_to_use(body)
    return " ".join(value.split())[:_WHEN_TO_USE_MAX_CHARS]


def skill_meta_fields(
    data: dict[str, Any] | None,
    metadata: dict[str, Any] | None,
    content: str,
) -> dict[str, Any]:
    """Extract version/dependencies/allowed-tools/when_to_use for a skill."""
    record = data if isinstance(data, dict) else {}
    meta = metadata if isinstance(metadata, dict) else {}
    frontmatter, _body = _frontmatter_and_body(content)
    version = str(record.get("version") or "").strip()
    if not version:
        version = _metadata_value(meta, _VERSION_KEYS)
    if not version:
        version = _metadata_value(frontmatter, _VERSION_KEYS)
    dependencies = _string_list(record.get("dependencies"))
    if not dependencies:
        dependencies = _metadata_list(meta, _DEPENDENCY_KEYS)
    if not dependencies:
        dependencies = _metadata_list(frontmatter, _DEPENDENCY_KEYS)
    allowed_tools = _string_list(
        record.get("allowedTools")
        if record.get("allowedTools") is not None
        else record.get("allowed_tools")
    )
    if not allowed_tools:
        allowed_tools = _metadata_list(meta, _ALLOWED_TOOLS_KEYS)
    if not allowed_tools:
        allowed_tools = _metadata_list(frontmatter, _ALLOWED_TOOLS_KEYS)
    return {
        "version": (version or "1.0.0")[:40],
        "dependencies": dependencies,
        "allowedTools": allowed_tools,
        "whenToUse": extract_when_to_use(meta, content),
    }


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def skill_index_metadata(skill: dict[str, Any], content: str) -> dict[str, str]:
    metadata = skill.get("metadata")
    return {
        "name": str(skill.get("name") or ""),
        "description": str(skill.get("description") or ""),
        "when_to_use": extract_when_to_use(
            metadata if isinstance(metadata, dict) else None, content,
        ),
        "content_hash": content_hash(content),
    }


def _clean_display(value: dict[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise AppError("VALIDATION_FAILED", details={"field": "display"})
    out: dict[str, Any] = {}
    for locale in ("zh", "en"):
        raw = value.get(locale)
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()[:120]
        description = str(raw.get("description") or "").strip()[:1000]
        if name or description:
            out[locale] = {"name": name, "description": description}
    return out


def _clean_metadata(value: dict[str, Any] | None) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 20:
        raise AppError("VALIDATION_FAILED", details={"field": "metadata"})
    out: dict[str, str] = {}
    for raw_key, raw_value in value.items():
        key = str(raw_key).strip()
        text = str(raw_value).strip()
        if not key or len(key) > 50 or len(text) > 500:
            raise AppError("VALIDATION_FAILED", details={"field": "metadata"})
        out[key] = text
    return out


def _skill_dirs(
    workspace_root: Path, tenant_id: str, pack_id: str,
) -> list[Path]:
    root = _pack_dir(workspace_root, tenant_id, pack_id) / "skills"
    if not root.is_dir():
        return []
    return [path for path in sorted(root.iterdir()) if path.is_dir()]


def _pack_view(
    workspace_root: Path, tenant_id: str, directory: Path,
) -> dict[str, Any]:
    data = _read_json(directory / "pack.json")
    skills = _skill_dirs(workspace_root, tenant_id, directory.name)
    return {
        "packId": directory.name,
        "name": str(data.get("name") or directory.name),
        "description": str(data.get("description") or ""),
        "shared": bool(data.get("shared", False)),
        "ownerId": str(data.get("ownerId") or ""),
        "ownerName": str(data.get("ownerName") or ""),
        "skillCount": len(skills),
        "source": str(data.get("source") or "manual"),
        "createdAt": int(data.get("createdAt") or 0),
        "updatedAt": int(data.get("updatedAt") or 0),
    }


def list_packs(
    workspace_root: Path, *, tenant_id: str, viewer_id: str | None = None,
    granted_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    root = _library_root(workspace_root, tenant_id)
    if not root.is_dir():
        return []
    packs = [
        _pack_view(workspace_root, tenant_id, path)
        for path in sorted(root.iterdir())
        if path.is_dir() and _ID.match(path.name)
    ]
    if viewer_id is None:
        return packs
    granted = granted_ids or set()
    return [
        pack for pack in packs
        if pack["ownerId"] == viewer_id or pack["shared"]
        or str(pack["packId"]) in granted
    ]


def ensure_access(
    workspace_root: Path, *, tenant_id: str, pack_id: str, user_id: str,
    write: bool = False, conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    pack = get_pack(workspace_root, tenant_id=tenant_id, pack_id=pack_id)
    owner = str(pack.get("ownerId") or "")
    allowed = owner == user_id or (not write and bool(pack.get("shared")))
    if not allowed and not write and conn is not None:
        from polyopus.domains.identity import grants as grant_service

        allowed = grant_service.has_view(
            conn, tenant_id=tenant_id, resource_type="skill_pack",
            resource_key=pack_id, user_id=user_id,
        )
    if not allowed:
        raise AppError("NOT_FOUND", details={"packId": pack_id})
    return pack


def get_pack(
    workspace_root: Path, *, tenant_id: str, pack_id: str,
) -> dict[str, Any]:
    clean = _check_id(pack_id, "packId")
    directory = _pack_dir(workspace_root, tenant_id, clean)
    if not (directory / "pack.json").is_file():
        raise AppError("NOT_FOUND", details={"packId": clean})
    return _pack_view(workspace_root, tenant_id, directory)


def create_pack(
    workspace_root: Path, *, tenant_id: str, name: str, description: str,
    shared: bool, owner_id: str, owner_name: str, source: str = "manual",
) -> dict[str, Any]:
    clean = name.strip()
    if not clean:
        raise AppError("VALIDATION_FAILED", details={"field": "name"})
    pack_id = _new_id("kp")
    directory = _pack_dir(workspace_root, tenant_id, pack_id)
    directory.mkdir(parents=True)
    (directory / "skills").mkdir()
    now = _now()
    _write_json(directory / "pack.json", {
        "packId": pack_id, "name": clean, "description": description.strip(),
        "shared": bool(shared), "ownerId": owner_id, "ownerName": owner_name,
        "source": source, "createdAt": now, "updatedAt": now,
    })
    return get_pack(workspace_root, tenant_id=tenant_id, pack_id=pack_id)


def update_pack(
    workspace_root: Path, *, tenant_id: str, pack_id: str,
    name: str | None, description: str | None, shared: bool | None,
) -> dict[str, Any]:
    pack = get_pack(workspace_root, tenant_id=tenant_id, pack_id=pack_id)
    directory = _pack_dir(workspace_root, tenant_id, pack["packId"])
    data = _read_json(directory / "pack.json")
    if name is not None:
        if not name.strip():
            raise AppError("VALIDATION_FAILED", details={"field": "name"})
        data["name"] = name.strip()
    if description is not None:
        data["description"] = description.strip()
    if shared is not None:
        data["shared"] = bool(shared)
    data["updatedAt"] = _now()
    _write_json(directory / "pack.json", data)
    return _pack_view(workspace_root, tenant_id, directory)


def delete_pack(
    workspace_root: Path, *, tenant_id: str, pack_id: str,
) -> None:
    clean = _check_id(pack_id, "packId")
    directory = _pack_dir(workspace_root, tenant_id, clean)
    if not (directory / "pack.json").is_file():
        raise AppError("NOT_FOUND", details={"packId": clean})
    shutil.rmtree(directory)


def _skill_view(directory: Path, *, with_content: bool) -> dict[str, Any]:
    data = _read_json(directory / "skill.json")
    pack_data = _read_json(directory.parent.parent / "pack.json")
    try:
        content = (directory / "SKILL.md").read_text(encoding="utf-8")
    except OSError:
        content = ""
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    meta_fields = skill_meta_fields(data, metadata, content)
    name = str(data.get("name") or directory.name)
    view: dict[str, Any] = {
        "skillId": directory.name,
        "packId": str(data.get("packId") or ""),
        "packName": str(pack_data.get("name") or ""),
        "name": name,
        "description": str(data.get("description") or ""),
        "emoji": str(data.get("emoji") or ""),
        "display": data.get("display") if isinstance(data.get("display"), dict) else {},
        "metadata": metadata,
        "version": meta_fields["version"],
        "dependencies": meta_fields["dependencies"],
        "allowedTools": meta_fields["allowedTools"],
        "whenToUse": meta_fields["whenToUse"],
        "updatedAt": int(data.get("updatedAt") or 0),
        "path": f"/skills/{name}/SKILL.md",
        "builtin": False,
        "source": str(pack_data.get("source") or "manual"),
    }
    if with_content:
        view["content"] = content
    return view


def list_skills(
    workspace_root: Path, *, tenant_id: str, pack_id: str,
) -> list[dict[str, Any]]:
    get_pack(workspace_root, tenant_id=tenant_id, pack_id=pack_id)
    return [
        _skill_view(path, with_content=False)
        for path in _skill_dirs(workspace_root, tenant_id, pack_id)[:500]
        if (path / "skill.json").is_file()
    ]


def get_skill(
    workspace_root: Path, *, tenant_id: str, pack_id: str, skill_id: str,
) -> dict[str, Any]:
    get_pack(workspace_root, tenant_id=tenant_id, pack_id=pack_id)
    directory = _skill_dir(workspace_root, tenant_id, pack_id, skill_id)
    if not directory.is_dir():
        raise AppError("NOT_FOUND", details={"skillId": skill_id})
    return _skill_view(directory, with_content=True)


def create_skill(
    workspace_root: Path, *, tenant_id: str, pack_id: str, name: str,
    description: str, emoji: str, content: str,
    display: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    version: str | None = None,
    dependencies: list[str] | None = None,
    allowed_tools: list[str] | None = None,
) -> dict[str, Any]:
    get_pack(workspace_root, tenant_id=tenant_id, pack_id=pack_id)
    clean = name.strip()
    if not clean:
        raise AppError("VALIDATION_FAILED", details={"field": "name"})
    if not content.strip():
        raise AppError("VALIDATION_FAILED", details={"field": "content"})
    skill_id = _new_id("sk")
    directory = _skill_dir(workspace_root, tenant_id, pack_id, skill_id)
    directory.mkdir(parents=True)
    now = _now()
    record: dict[str, Any] = {
        "skillId": skill_id, "packId": pack_id, "name": clean,
        "description": description.strip(), "emoji": emoji.strip(),
        "display": _clean_display(display),
        "metadata": _clean_metadata(metadata),
        "createdAt": now, "updatedAt": now,
    }
    if version is not None:
        record["version"] = str(version).strip()[:40]
    if dependencies is not None:
        record["dependencies"] = _string_list(dependencies)
    if allowed_tools is not None:
        record["allowedTools"] = _string_list(allowed_tools)
    _write_json(directory / "skill.json", record)
    _write_text(directory / "SKILL.md", content)
    return _skill_view(directory, with_content=True)


def update_skill(
    workspace_root: Path, *, tenant_id: str, pack_id: str, skill_id: str,
    name: str | None, description: str | None, emoji: str | None,
    content: str | None, display: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    version: str | None = None,
    dependencies: list[str] | None = None,
    allowed_tools: list[str] | None = None,
) -> dict[str, Any]:
    get_pack(workspace_root, tenant_id=tenant_id, pack_id=pack_id)
    directory = _skill_dir(workspace_root, tenant_id, pack_id, skill_id)
    if not directory.is_dir():
        raise AppError("NOT_FOUND", details={"skillId": skill_id})
    data = _read_json(directory / "skill.json")
    if name is not None:
        if not name.strip():
            raise AppError("VALIDATION_FAILED", details={"field": "name"})
        data["name"] = name.strip()
    if description is not None:
        data["description"] = description.strip()
    if emoji is not None:
        data["emoji"] = emoji.strip()
    if display is not None:
        data["display"] = _clean_display(display)
    if metadata is not None:
        data["metadata"] = _clean_metadata(metadata)
    if version is not None:
        data["version"] = str(version).strip()[:40]
    if dependencies is not None:
        data["dependencies"] = _string_list(dependencies)
    if allowed_tools is not None:
        data["allowedTools"] = _string_list(allowed_tools)
    data["updatedAt"] = _now()
    _write_json(directory / "skill.json", data)
    if content is not None:
        _write_text(directory / "SKILL.md", content)
    return _skill_view(directory, with_content=True)


def delete_skill(
    workspace_root: Path, *, tenant_id: str, pack_id: str, skill_id: str,
) -> None:
    get_pack(workspace_root, tenant_id=tenant_id, pack_id=pack_id)
    directory = _skill_dir(workspace_root, tenant_id, pack_id, skill_id)
    if not directory.is_dir():
        raise AppError("NOT_FOUND", details={"skillId": skill_id})
    pack_data = _read_json(_pack_dir(workspace_root, tenant_id, pack_id) / "pack.json")
    shutil.rmtree(directory)
    if (
        str(pack_data.get("source") or "") == "market"
        and not _skill_dirs(workspace_root, tenant_id, pack_id)
    ):
        shutil.rmtree(
            _pack_dir(workspace_root, tenant_id, pack_id), ignore_errors=True,
        )


def all_skills(
    workspace_root: Path, *, tenant_id: str, viewer_id: str | None = None,
    granted_ids: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for pack in list_packs(
        workspace_root, tenant_id=tenant_id, viewer_id=viewer_id,
        granted_ids=granted_ids,
    ):
        for skill in list_skills(
            workspace_root, tenant_id=tenant_id, pack_id=pack["packId"],
        ):
            result[skill["skillId"]] = {
                **skill,
                "packName": pack["name"],
            }
    for skill in builtin.list_builtin_skills():
        result[skill["skillId"]] = {
            "version": "1.0.0",
            "dependencies": [],
            "allowedTools": [],
            "whenToUse": "",
            **skill,
        }
    return result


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

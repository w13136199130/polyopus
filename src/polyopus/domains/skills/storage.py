"""Skill pack filesystem storage, metadata parsing and CRUD (LV3-02 split)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from polyopus.domains.agents import workspace as agent_workspace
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
        if (
            path.is_dir()
            and _ID.match(path.name)
            and (path / "pack.json").is_file()
        )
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



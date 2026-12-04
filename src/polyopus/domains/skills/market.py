"""Local skill-market catalog (index.json + entries/<id>/...).

No remote registry: operators can point `POLY_SKILL_MARKET_DIR` at their own
catalog, otherwise the catalog bundled with the package is used. Installing an
entry reuses the normal ZIP import pipeline (validation + regenerated ids).
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from polyopus.domains.skills import service
from polyopus.platform.errors import AppError

_ENTRY_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
BUNDLED = Path(__file__).resolve().parent / "market"


def catalog_root(override: Path | str | None = None) -> Path:
    return Path(override).resolve() if override else BUNDLED


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _entry_dir(root: Path, raw: dict[str, Any], entry_id: str) -> Path:
    relative = str(raw.get("path") or f"entries/{entry_id}").replace("\\", "/")
    target = (root / relative).resolve()
    if target != root and not target.is_relative_to(root):
        raise AppError("VALIDATION_FAILED", details={"field": "path"})
    return target


def _skill_names(directory: Path) -> list[str]:
    skills = directory / "skills"
    if not skills.is_dir():
        return []
    names: list[str] = []
    for path in sorted(skills.iterdir()):
        if (
            path.is_dir()
            and (path / "skill.json").is_file()
            and (path / "SKILL.md").is_file()
        ):
            names.append(str(_read_json(path / "skill.json").get("name") or path.name))
    return names


def _filter_entries(
    entries: list[dict[str, Any]], *, category: str, query: str,
) -> list[dict[str, Any]]:
    needle = query.strip().lower()
    if needle:
        entries = [
            entry for entry in entries
            if needle in " ".join([
                str(entry.get("name") or ""),
                str(entry.get("description") or ""),
                " ".join(str(tag) for tag in entry.get("tags") or []),
            ]).lower()
        ]
    if category == "trending":
        return [entry for entry in entries if entry.get("trending")]
    if category == "downloads":
        return sorted(
            (entry for entry in entries if int(entry.get("downloads") or 0) > 0),
            key=lambda entry: int(entry.get("downloads") or 0), reverse=True,
        )
    if category == "newest":
        return sorted(
            entries, key=lambda entry: str(entry.get("publishedAt") or ""),
            reverse=True,
        )
    if category == "recommended":
        return [entry for entry in entries if entry.get("featured")]
    return entries


def list_entries(
    root: Path, *, category: str = "", query: str = "",
) -> list[dict[str, Any]]:
    index = _read_json(root / "index.json")
    rows = index.get("entries")
    if not isinstance(rows, list):
        return []
    entries: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        entry_id = str(raw.get("id") or "").strip()
        if not _ENTRY_ID.match(entry_id):
            continue
        directory = _entry_dir(root, raw, entry_id)
        if not (directory / "pack.json").is_file():
            continue
        pack = _read_json(directory / "pack.json")
        tags = raw.get("tags")
        skills = _skill_names(directory)
        entries.append({
            "entryId": entry_id,
            "name": str(raw.get("name") or pack.get("name") or entry_id),
            "description": str(
                raw.get("description") or pack.get("description") or "",
            ),
            "emoji": str(raw.get("emoji") or pack.get("emoji") or "📦")[:16],
            "author": str(raw.get("author") or "PolyOpus"),
            "version": str(raw.get("version") or "1.0.0"),
            "tags": [
                str(tag)[:32] for tag in tags if isinstance(tag, str)
            ][:8] if isinstance(tags, list) else [],
            "featured": bool(raw.get("featured", True)),
            "trending": bool(raw.get("trending", False)),
            "downloads": max(0, int(raw.get("downloads") or 0)),
            "publishedAt": str(raw.get("publishedAt") or ""),
            "skills": skills,
            "skillCount": len(skills),
            "source": "local",
        })
    return _filter_entries(entries, category=category, query=query)


def _entry_zip(directory: Path) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "pack.json",
            json.dumps(_read_json(directory / "pack.json"), ensure_ascii=False),
        )
        skills = directory / "skills"
        if skills.is_dir():
            for skill_dir in sorted(path for path in skills.iterdir() if path.is_dir()):
                skill_json = skill_dir / "skill.json"
                skill_md = skill_dir / "SKILL.md"
                if not skill_json.is_file() or not skill_md.is_file():
                    continue
                archive.writestr(
                    f"skills/{skill_dir.name}/skill.json",
                    json.dumps(_read_json(skill_json), ensure_ascii=False),
                )
                archive.writestr(
                    f"skills/{skill_dir.name}/SKILL.md",
                    skill_md.read_text(encoding="utf-8"),
                )
    return buffer.getvalue()


def install_entry(
    root: Path, workspace_root: Path, *, tenant_id: str, entry_id: str,
    owner_id: str, owner_name: str,
) -> dict[str, Any]:
    index = _read_json(root / "index.json")
    rows = index.get("entries")
    match = None
    if isinstance(rows, list):
        match = next(
            (row for row in rows
             if isinstance(row, dict) and row.get("id") == entry_id),
            None,
        )
    if match is None:
        raise AppError("NOT_FOUND", details={"entryId": entry_id})
    directory = _entry_dir(root, match, entry_id)
    if not (directory / "pack.json").is_file():
        raise AppError("NOT_FOUND", details={"entryId": entry_id})
    return service.import_pack(
        workspace_root, tenant_id=tenant_id, data=_entry_zip(directory),
        filename=f"{entry_id}.zip", owner_id=owner_id, owner_name=owner_name,
        name=str(match.get("name") or "") or None, source="market",
    )

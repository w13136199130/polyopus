"""Read-only skills shipped with the runtime.

Built-ins are not tenant packs: experts can assemble their ids, publishing
materialises them into the version snapshot, and the UI can only read them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_ID = re.compile(r"^[a-z]{2}_[a-z0-9]{8,32}$")
ROOT = Path(__file__).resolve().parent / "builtin"
PACK_NAME = "内置技能"


def _index() -> list[dict[str, Any]]:
    try:
        data = json.loads((ROOT / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("skills") if isinstance(data, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _entry_path(entry_id: str) -> Path:
    return ROOT / entry_id / "SKILL.md"


def list_builtin_skills(*, with_content: bool = False) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in _index():
        skill_id = str(row.get("id") or "")
        if not _ID.match(skill_id) or not _entry_path(skill_id).is_file():
            continue
        name = str(row.get("name") or skill_id)
        view: dict[str, Any] = {
            "skillId": skill_id,
            "packId": "builtin",
            "packName": PACK_NAME,
            "name": name,
            "description": str(row.get("description") or ""),
            "emoji": str(row.get("emoji") or ""),
            "updatedAt": 0,
            "path": f"/builtin/{skill_id}/SKILL.md",
            "builtin": True,
            "source": "builtin",
        }
        if with_content:
            try:
                view["content"] = _entry_path(skill_id).read_text(encoding="utf-8")
            except OSError:
                view["content"] = ""
        out.append(view)
    return out


def read_builtin_skill(skill_id: str) -> tuple[str, dict[str, Any]] | None:
    for skill in list_builtin_skills(with_content=True):
        if skill["skillId"] == skill_id:
            return str(skill.get("content") or ""), skill
    return None

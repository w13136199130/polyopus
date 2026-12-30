"""Versioned flood-impact report extraction template loading."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from polyopus.platform.errors import AppError

TEMPLATE_ID = "flood_impact_v1"
_TEMPLATES_DIR = Path(__file__).resolve().with_name("templates")


@lru_cache(maxsize=8)
def load_template(template_id: str = TEMPLATE_ID) -> dict[str, Any]:
    safe = "".join(ch for ch in str(template_id or "") if ch.isalnum() or ch in ("_", "-"))
    if not safe or safe != str(template_id):
        raise AppError("VALIDATION_FAILED", details={"field": "template"})
    path = _TEMPLATES_DIR / f"{safe}.json"
    if not path.is_file():
        raise AppError("NOT_FOUND", details={"reason": "template_not_found", "template": safe})
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise AppError("VALIDATION_FAILED", details={"field": "template"}) from exc
    if not isinstance(data, dict):
        raise AppError("VALIDATION_FAILED", details={"field": "template"})
    return data


def list_templates() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in sorted(_TEMPLATES_DIR.glob("*.json")):
        tid = path.stem
        try:
            data = load_template(tid)
        except AppError:
            continue
        out.append({
            "id": tid,
            "name": str(data.get("name") or tid),
            "description": str(data.get("description") or ""),
            "categories": [
                {"code": str(cat.get("code") or ""), "name": str(cat.get("name") or "")}
                for cat in data.get("categories") or []
                if isinstance(cat, dict)
            ],
        })
    return out


def category_by_code(template: dict[str, Any], code: str) -> dict[str, Any] | None:
    for cat in template.get("categories") or []:
        if isinstance(cat, dict) and str(cat.get("code") or "") == code:
            return cat
    return None


__all__ = ["TEMPLATE_ID", "category_by_code", "list_templates", "load_template"]

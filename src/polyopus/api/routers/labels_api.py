"""Localized tool/skill labels (N-05).

Both endpoints return the contract ``LabelMap`` shape: ``{locale, entries}`.
Tool labels come from the server catalog; skill labels are tenant-visible skill
display names with locale fallback.
"""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends, Query, Request

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity import grants as grant_service
from polyopus.domains.identity.service import User
from polyopus.domains.skills import service as skills_service
from polyopus.platform.i18n import labels as label_catalog
from polyopus.platform.i18n import normalize_locale

router = APIRouter(tags=["i18n"])


@router.get("/tool-labels")
def get_tool_labels(
    locale: str | None = Query(default=None),
    _user: User = Depends(require_permission("agent:read")),
) -> dict[str, object]:
    return label_catalog.tool_label_map(locale)


@router.get("/skill-labels")
def get_skill_labels(
    request: Request,
    locale: str | None = Query(default=None),
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    loc = normalize_locale(locale)
    workspace = request.app.state.settings.workspace_dir
    skills = skills_service.all_skills(
        workspace, tenant_id=user.tenant_id, viewer_id=user.user_id,
        granted_ids=grant_service.viewable_keys(
            conn, tenant_id=user.tenant_id, resource_type="skill_pack",
            user_id=user.user_id,
        ),
    )
    entries: list[dict[str, str]] = []
    for skill_id, skill in sorted(
        skills.items(), key=lambda item: (
            str(item[1].get("name") or item[0]), str(item[0]),
        ),
    ):
        display = skill.get("display")
        display = display if isinstance(display, dict) else {}
        display_key = "zh" if loc == "zh-CN" else loc
        localized = display.get(display_key) or display.get(loc)
        localized = localized if isinstance(localized, dict) else {}
        label = str(localized.get("name") or skill.get("name") or skill_id)
        entry: dict[str, str] = {"key": str(skill_id), "label": label}
        emoji = str(skill.get("emoji") or "").strip()
        if emoji:
            entry["icon"] = emoji[:16]
        entries.append(entry)
    return {"locale": loc, "entries": entries}

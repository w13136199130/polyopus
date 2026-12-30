"""Progressive skill disclosure runtime: ``skill.read(slug)``.

Only the currently pinned expert snapshot (or live draft binding) is visible.
Disabled skills, unbound/out-of-allowlist skills, path-traversal slugs and
oversized bodies are rejected. Responses carry ``content_hash`` and are cached
by ``(tenant, thread, slug, content_hash)`` so repeated reads stay cheap while
content changes invalidate automatically.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from polyopus.domains.skills import service as skill_service
from polyopus.platform.errors import AppError

MAX_SKILL_READ_BYTES = 32 * 1024
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_CACHE_LIMIT = 128
_READ_CACHE: OrderedDict[tuple[str, str, str, str], dict[str, Any]] = OrderedDict()


def clear_read_cache() -> None:
    """Test helper: drop cached skill bodies."""
    _READ_CACHE.clear()


def _validate_slug(slug: object) -> str:
    if not isinstance(slug, str):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "slug", "reason": "invalid_skill_slug"},
        )
    if (
        not slug
        or "/" in slug
        or "\\" in slug
        or ".." in slug
        or slug.startswith(".")
        or not _SLUG_RE.match(slug)
    ):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "slug", "reason": "invalid_skill_slug"},
        )
    return slug


def _manifest_of(raw: object) -> dict[str, Any]:
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _record_usage(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    slug: str,
    result: dict[str, Any],
    turn_id: str | None,
    run_id: str | None,
    reason: str,
) -> None:
    if not turn_id:
        return
    from polyopus.domains.skills import usage

    usage.record(
        conn, tenant_id=tenant_id, skill_id=slug,
        skill_name=str(result.get("name") or slug),
        skill_version=str(result.get("version") or ""),
        content_hash=str(result.get("content_hash") or ""),
        thread_id=thread_id, turn_id=turn_id, run_id=run_id or "",
        reason=reason,
    )


def read_skill(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    slug: str,
    allowed_skills: Iterable[str] | None = None,
    workspace_root: Path | None = None,
    turn_id: str | None = None,
    run_id: str | None = None,
    reason: str = "skill.read",
) -> dict[str, Any]:
    """Return one allowed skill body with its content hash.

    ``allowed_skills`` is the turn/session allowlist (e.g. decision-filtered
    ``AgentContext.skills``); None means "all skills bound to this expert".
    The pinned snapshot is always the outer boundary, so a turn can narrow the
    set but never widen it beyond the expert binding."""
    clean = _validate_slug(slug)
    if workspace_root is None:
        from polyopus.config import load_settings

        workspace_root = load_settings().workspace_dir

    disabled = skill_service.disabled_skills(workspace_root, tenant_id)
    if clean in disabled:
        raise AppError("SKILL_DISABLED", details={"skillId": clean})

    from polyopus.domains.conversations import context as context_svc

    skill_version_id: str | None = None
    if turn_id:
        version_row = conn.execute(
            "SELECT agent_version_id FROM turns WHERE turn_id = ?", (turn_id,),
        ).fetchone()
        if version_row is not None and version_row[0]:
            skill_version_id = str(version_row[0])
    files = context_svc.thread_skill_files(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        workspace_root=workspace_root, version_id=skill_version_id,
    )
    bound = {
        parts[1]
        for key in files
        if key.startswith("skills/")
        and (parts := key.split("/"))
        and len(parts) >= 3
    }
    allow = None if allowed_skills is None else {str(item) for item in allowed_skills}
    if clean not in bound or (allow is not None and clean not in allow):
        raise AppError("NOT_FOUND", details={"skillId": clean})

    manifest = _manifest_of(files.get(f"skills/{clean}/manifest.json"))
    if manifest.get("enabled") is False:
        raise AppError("SKILL_DISABLED", details={"skillId": clean})

    content = files.get(f"skills/{clean}/SKILL.md")
    if content is None or not content.strip():
        raise AppError("NOT_FOUND", details={"skillId": clean})
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_SKILL_READ_BYTES:
        raise AppError(
            "PAYLOAD_TOO_LARGE",
            details={
                "skillId": clean,
                "limit": MAX_SKILL_READ_BYTES,
                "size": len(encoded),
            },
        )
    digest = skill_service.content_hash(content)
    cache_key = (tenant_id, thread_id, clean, digest)
    cached = _READ_CACHE.get(cache_key)
    if cached is not None:
        _READ_CACHE.move_to_end(cache_key)
        cached_result = dict(cached)
        _record_usage(
            conn, tenant_id=tenant_id, thread_id=thread_id, slug=clean,
            result=cached_result, turn_id=turn_id, run_id=run_id, reason=reason,
        )
        return cached_result

    name = str(manifest.get("name") or clean)
    description = str(manifest.get("description") or "")
    when_to_use = str(manifest.get("when_to_use") or "").strip()
    if not when_to_use:
        when_to_use = skill_service.extract_when_to_use({}, content)
    result: dict[str, Any] = {
        "slug": clean,
        "skillId": clean,
        "name": name,
        "description": description,
        "when_to_use": when_to_use,
        "version": str(manifest.get("version") or "1.0.0"),
        "dependencies": list(manifest.get("dependencies") or []),
        "allowed_tools": list(manifest.get("allowed_tools") or []),
        "content": content,
        "content_hash": digest,
        "size": len(encoded),
    }
    _READ_CACHE[cache_key] = result
    while len(_READ_CACHE) > _CACHE_LIMIT:
        _READ_CACHE.popitem(last=False)
    _record_usage(
        conn, tenant_id=tenant_id, thread_id=thread_id, slug=clean,
        result=result, turn_id=turn_id, run_id=run_id, reason=reason,
    )
    return dict(result)


__all__ = [
    "MAX_SKILL_READ_BYTES",
    "clear_read_cache",
    "read_skill",
]

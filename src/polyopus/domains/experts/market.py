"""Expert package catalog (Octop-compatible portal market).

Only the catalog is read here. Importing a package downloads each declared
skill from SkillHub and creates a normal tenant skill pack.
"""

from __future__ import annotations

import json
import socket
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from polyopus.domains.agents import service as agents_service
from polyopus.domains.skills import hub, service
from polyopus.platform.errors import AppError

DEFAULT_ORIGIN = "https://octop.cloud"
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_EXPERT_SKILLS = 50


def _failed(reason: str) -> AppError:
    return AppError("EXPERT_MARKET_FAILED", details={"reason": reason})


def _timeout(reason: str) -> AppError:
    return AppError("EXPERT_MARKET_TIMEOUT", details={"reason": reason})


def resolve_origin(raw: str) -> str:
    value = (raw or DEFAULT_ORIGIN).strip()
    if "://" not in value:
        value = f"https://{value}"
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "expert_market_origin"},
        )
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    origin = f"{parsed.scheme}://{host}"
    if parsed.port is not None:
        origin = f"{origin}:{parsed.port}"
    return origin


def _get_json(
    origin: str, path: str, params: dict[str, object], timeout: float,
) -> dict[str, Any]:
    query = urllib.parse.urlencode(params)
    url = f"{origin}{path}{f'?{query}' if query else ''}"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "polyopus-expert-market/1.0",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_JSON_BYTES:
                    raise _failed("too_large")
                chunks.append(chunk)
            payload = b"".join(chunks)
    except AppError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code in {408, 504}:
            raise _timeout(f"http_{exc.code}") from exc
        raise _failed(f"http_{exc.code}") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError | socket.timeout):
            raise _timeout("timeout") from exc
        raise _failed("unreachable") from exc
    except TimeoutError as exc:
        raise _timeout("timeout") from exc
    except OSError as exc:
        raise _failed("unreachable") from exc
    try:
        data = json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _failed("invalid_json") from exc
    if not isinstance(data, dict):
        raise _failed("invalid_json")
    return data


def _localized(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for locale in ("zh", "en"):
            text = value.get(locale)
            if isinstance(text, str) and text.strip():
                return text.strip()
    return ""


def entry_from_raw(raw: dict[str, Any]) -> dict[str, Any] | None:
    slug = str(raw.get("slug") or raw.get("id") or "").strip()
    if not slug:
        return None
    raw_slugs = raw.get("skill_slugs")
    skill_slugs: list[str] = []
    if isinstance(raw_slugs, list):
        for item in raw_slugs:
            value = str(item).strip()
            if value and value not in skill_slugs:
                skill_slugs.append(value)
    name = _localized(raw.get("label")) or slug
    description = _localized(raw.get("description"))
    content = _localized(raw.get("content"))
    return {
        "slug": slug,
        "name": name[:120],
        "description": description[:1000],
        "scene": str(raw.get("scene") or "")[:60],
        "emoji": "🧩",
        "skillSlugs": skill_slugs[:MAX_EXPERT_SKILLS],
        "skillCount": len(skill_slugs),
        "content": content[:20_000],
    }


def list_experts(
    origin: str, *, query: str = "", scene: str = "", timeout: float = 8.0,
) -> list[dict[str, Any]]:
    resolved = resolve_origin(origin)
    data = _get_json(
        resolved,
        "/api/market/experts",
        {"q": query.strip(), "scene": scene.strip()},
        timeout,
    )
    if data.get("success") is not True:
        raise _failed("invalid_catalog")
    payload = data.get("data")
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise _failed("invalid_catalog")
    entries = [entry_from_raw(item) for item in items if isinstance(item, dict)]
    return [entry for entry in entries if entry is not None]


def find_expert(
    origin: str, slug: str, *, timeout: float = 8.0,
) -> dict[str, Any]:
    for entry in list_experts(origin, timeout=timeout):
        if entry["slug"] == slug:
            return entry
    raise AppError("NOT_FOUND", details={"slug": slug})


def import_pack(
    workspace_root: Path, *, tenant_id: str, entry: dict[str, Any],
    market_origin: str, owner_id: str, owner_name: str,
    download_timeout: float = 30.0, source: str = "expert",
) -> dict[str, Any]:
    slugs = [str(slug) for slug in entry.get("skillSlugs") or [] if str(slug).strip()]
    if not slugs:
        raise _failed("no_skills")
    if len(slugs) > MAX_EXPERT_SKILLS:
        raise _failed("too_many_skills")
    name = str(entry.get("name") or entry.get("slug") or "专家包")[:120]
    description = str(entry.get("description") or "")[:1000]
    pack = service.create_pack(
        workspace_root, tenant_id=tenant_id, name=name,
        description=description, shared=False, owner_id=owner_id,
        owner_name=owner_name, source=source,
    )
    try:
        for slug in slugs:
            skill = hub.fetch_skill(
                market_origin, slug, timeout=download_timeout,
            )
            service.create_skill(
                workspace_root, tenant_id=tenant_id, pack_id=pack["packId"],
                name=skill["name"], description=skill["description"],
                emoji=skill["emoji"], content=skill["content"],
                display=skill["display"], metadata=skill["metadata"],
            )
    except Exception:
        service.delete_pack(
            workspace_root, tenant_id=tenant_id, pack_id=pack["packId"],
        )
        raise
    return service.get_pack(
        workspace_root, tenant_id=tenant_id, pack_id=pack["packId"],
    )


def install_agent(
    conn: sqlite3.Connection,
    workspace_root: Path,
    *,
    tenant_id: str,
    entry: dict[str, Any],
    market_origin: str,
    created_by: str,
    owner_name: str,
    download_timeout: float = 30.0,
) -> dict[str, Any]:
    """Import the package, create an expert, bind its skills, and publish."""
    pack = import_pack(
        workspace_root,
        tenant_id=tenant_id,
        entry=entry,
        market_origin=market_origin,
        owner_id=created_by,
        owner_name=owner_name,
        download_timeout=download_timeout,
        source="expert-install",
    )
    agent_id: str | None = None
    try:
        prompt = str(entry.get("content") or entry.get("description") or "").strip()
        agent = agents_service.create_agent(
            conn,
            tenant_id=tenant_id,
            created_by=created_by,
            name=str(entry.get("name") or entry.get("slug") or "专家")[:120],
            description=str(entry.get("description") or "")[:1000],
            system_prompt=prompt,
            workspace_root=workspace_root,
        )
        agent_id = str(agent["agentId"])
        agents_service.set_agent_market(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            market={
                "source": "expert-market",
                "slug": str(entry.get("slug") or ""),
                "packId": str(pack["packId"]),
                "name": str(entry.get("name") or ""),
            },
        )
        skills = service.list_skills(
            workspace_root, tenant_id=tenant_id, pack_id=str(pack["packId"]),
        )
        service.set_agent_bindings(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            skill_ids=[str(skill["skillId"]) for skill in skills],
            by=created_by,
            workspace_root=workspace_root,
        )
        agents_service.publish_agent(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            by=created_by,
            workspace_root=workspace_root,
        )
    except Exception:
        if agent_id is not None:
            agents_service.delete_agent(
                conn, tenant_id=tenant_id, agent_id=agent_id,
                workspace_root=workspace_root,
            )
        service.delete_pack(
            workspace_root, tenant_id=tenant_id, pack_id=str(pack["packId"]),
        )
        raise
    return {
        "agentId": agent_id,
        "packId": str(pack["packId"]),
        "name": str(entry.get("name") or ""),
    }


def uninstall_agent(
    conn: sqlite3.Connection,
    workspace_root: Path,
    *,
    tenant_id: str,
    agent_id: str,
    user_id: str = "",
    admin: bool = False,
) -> None:
    if not admin:
        agents_service.ensure_access(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            user_id=user_id, write=True,
        )
    agent = agents_service.get_agent(
        conn, tenant_id=tenant_id, agent_id=agent_id,
    )
    market = agent.get("market")
    if not isinstance(market, dict) or market.get("source") != "expert-market":
        raise AppError(
            "VALIDATION_FAILED", details={"field": "agentId", "reason": "not_market"},
        )
    pack_id = str(market.get("packId") or "")
    agents_service.delete_agent(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        workspace_root=workspace_root,
    )
    if pack_id:
        try:
            service.delete_pack(
                workspace_root, tenant_id=tenant_id, pack_id=pack_id,
            )
        except AppError as exc:
            if exc.code != "NOT_FOUND":
                raise

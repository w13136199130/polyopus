"""Direct SkillHub client and package importer.

Remote failures are surfaced as AppError; callers must not fall back to the
bundled local catalog.
"""

from __future__ import annotations

import io
import json
import socket
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from polyopus.domains.skills import service
from polyopus.platform.errors import AppError

DEFAULT_ORIGIN = "https://api.skillhub.cn"
USER_AGENT = "polyopus-skillhub-market/1.0"
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_ZIP_ENTRIES = 500
MAX_ZIP_UNCOMPRESSED = 50 * 1024 * 1024
MAX_COMPRESSION_RATIO = 100.0
CATEGORY_SHOWCASE = {
    "recommended": "recommended",
    "trending": "trending",
    "downloads": "hot",
    "newest": "newest",
}


def resolve_origin(raw: str) -> str:
    value = (raw or DEFAULT_ORIGIN).strip()
    if "://" not in value:
        value = f"https://{value}"
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "skill_market_origin"},
        )
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    origin = f"{parsed.scheme}://{host}"
    if parsed.port is not None:
        origin = f"{origin}:{parsed.port}"
    return origin


def _timeout_error(reason: str) -> AppError:
    return AppError("SKILL_HUB_TIMEOUT", details={"reason": reason})


def _upstream_error(reason: str) -> AppError:
    return AppError("SKILL_HUB_UPSTREAM_FAILED", details={"reason": reason})


def _package_error(reason: str) -> AppError:
    return AppError("SKILL_HUB_PACKAGE_INVALID", details={"reason": reason})


def _http(
    url: str,
    *,
    accept: str,
    timeout: float,
    max_bytes: int,
    too_large: str,
    not_found: str,
) -> bytes:
    request = urllib.request.Request(
        url,
        headers={"Accept": accept, "User-Agent": USER_AGENT},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            declared = response.headers.get("Content-Length")
            if declared:
                try:
                    if int(declared) > max_bytes:
                        raise AppError(too_large, details={"reason": "too_large"})
                except ValueError:
                    pass
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise AppError(too_large, details={"reason": "too_large"})
                chunks.append(chunk)
            return b"".join(chunks)
    except AppError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise AppError(not_found, details={"reason": "not_found"}) from exc
        if exc.code in {408, 504}:
            raise _timeout_error(f"http_{exc.code}") from exc
        raise _upstream_error(f"http_{exc.code}") from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError | socket.timeout):
            raise _timeout_error("timeout") from exc
        raise _upstream_error("unreachable") from exc
    except TimeoutError as exc:
        raise _timeout_error("timeout") from exc
    except (OSError, ValueError) as exc:
        raise _upstream_error("unreachable") from exc


def _json(
    origin: str, path: str, params: dict[str, object] | None, timeout: float,
) -> dict[str, Any]:
    query = f"?{urllib.parse.urlencode(params)}" if params else ""
    payload = _http(
        f"{origin}{path}{query}",
        accept="application/json",
        timeout=timeout,
        max_bytes=MAX_JSON_BYTES,
        too_large="SKILL_HUB_UPSTREAM_FAILED",
        not_found="SKILL_HUB_UPSTREAM_FAILED",
    )
    try:
        data = json.loads(payload.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _upstream_error("invalid_json") from exc
    if not isinstance(data, dict):
        raise _upstream_error("invalid_json")
    return data


def _int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        return max(0, int(value))
    if isinstance(value, str):
        try:
            return max(0, int(value))
        except ValueError:
            return default
    return default


def _string_list(value: object, *, limit: int = 8) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item)[:32] for item in value if isinstance(item, str)][:limit]


def _published(value: object) -> str:
    if isinstance(value, str):
        return value[:40]
    return str(value or "")[:40]


def entry_from_raw(
    raw: dict[str, Any], *, category: str = "", source: str = "hub",
) -> dict[str, Any] | None:
    slug = str(raw.get("slug") or "").strip()
    if not slug:
        return None
    name = str(raw.get("displayName") or raw.get("name") or slug).strip()[:120] or slug
    description = str(
        raw.get("summary") or raw.get("description") or "",
    ).strip()[:1000]
    trending = category == "trending" or bool(raw.get("trending"))
    featured = category in {"recommended", "featured"} or bool(raw.get("featured"))
    downloads = _int(
        raw.get("downloads") if raw.get("downloads") is not None
        else raw.get("installs") if raw.get("installs") is not None
        else raw.get("downloadCount"),
    )
    return {
        "entryId": f"hub:{slug}",
        "name": name,
        "description": description,
        "emoji": str(raw.get("emoji") or "📦")[:16],
        "author": str(raw.get("author") or raw.get("publisher") or "SkillHub")[:80],
        "version": str(raw.get("version") or "1.0.0")[:40],
        "tags": _string_list(raw.get("tags") or raw.get("categories")),
        "featured": featured,
        "trending": trending,
        "downloads": downloads,
        "statsSource": "hub",
        "publishedAt": _published(
            raw.get("publishedAt") or raw.get("updatedAt") or raw.get("createdAt"),
        ),
        "skills": [],
        "skillCount": 1,
        "source": source,
    }


def list_entries(
    origin: str, *, category: str = "", query: str = "", timeout: float = 10.0,
) -> list[dict[str, Any]]:
    resolved = resolve_origin(origin)
    needle = query.strip()
    if needle:
        data = _json(
            resolved, "/api/v1/search", {"q": needle or "a", "limit": 50}, timeout,
        )
        rows = data.get("results")
        source_category = ""
    else:
        kind = CATEGORY_SHOWCASE.get(category or "recommended", "recommended")
        data = _json(resolved, f"/api/v1/showcase/{kind}", None, timeout)
        rows = data.get("skills") or data.get("items")
        source_category = category or kind
    if not isinstance(rows, list):
        raise _upstream_error("invalid_catalog")
    entries = [
        entry_from_raw(row, category=source_category)
        for row in rows
        if isinstance(row, dict)
    ]
    return [entry for entry in entries if entry is not None]


def _safe_zip_name(filename: str) -> str:
    normalized = filename.replace("\\", "/")
    path = Path(normalized)
    if (
        not normalized
        or chr(0) in normalized
        or path.is_absolute()
        or ".." in path.parts
        or (path.parts and path.parts[0].endswith(":"))
    ):
        raise _package_error("unsafe_path")
    return path.as_posix().rstrip("/")


def _read_zip(payload: bytes) -> dict[str, bytes]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except (zipfile.BadZipFile, OSError) as exc:
        raise _package_error("not_a_zip") from exc
    files: dict[str, bytes] = {}
    total = 0
    with archive:
        infos = [item for item in archive.infolist() if not item.is_dir()]
        if not infos or len(infos) > MAX_ZIP_ENTRIES:
            raise _package_error("entry_limit")
        for item in infos:
            name = _safe_zip_name(item.filename)
            if name in files:
                raise _package_error("duplicate_path")
            total += max(0, int(item.file_size))
            if total > MAX_ZIP_UNCOMPRESSED:
                raise _package_error("too_large")
            compressed = int(item.compress_size or 0)
            if (
                compressed > 0
                and item.file_size > 1024 * 1024
                and item.file_size / compressed > MAX_COMPRESSION_RATIO
            ):
                raise _package_error("compression_ratio")
            files[name] = archive.read(item)
    return files


def _strip_wrapper(files: dict[str, bytes]) -> dict[str, bytes]:
    if "SKILL.md" in files:
        return files
    tops = {name.split("/", 1)[0] for name in files if "/" in name}
    if len(tops) != 1:
        return files
    prefix = f"{next(iter(tops))}/"
    if f"{prefix}SKILL.md" in files:
        return {
            name[len(prefix):]: content
            for name, content in files.items()
            if name.startswith(prefix)
        }
    return files


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, text
    closing = next(
        (index for index, line in enumerate(lines[1:], start=1)
         if line.strip() == "---"),
        None,
    )
    if closing is None:
        return {}, text
    try:
        meta = yaml.safe_load("".join(lines[1:closing]))
    except yaml.YAMLError as exc:
        raise _package_error("invalid_frontmatter") from exc
    if not isinstance(meta, dict):
        raise _package_error("invalid_frontmatter")
    return meta, "".join(lines[closing + 1:]).lstrip("\n")


def _nested(meta: dict[str, Any], *keys: str) -> Any:
    current: Any = meta
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _flatten_metadata(value: Any, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(value, dict):
        return out
    for key, raw in value.items():
        name = f"{prefix}.{key}" if prefix else str(key)
        if len(name) > 50 or len(out) >= 20:
            continue
        if isinstance(raw, dict):
            out.update(_flatten_metadata(raw, name))
        elif isinstance(raw, list):
            text = ", ".join(str(item) for item in raw)
            if text:
                out[name] = text[:500]
        elif raw is not None:
            out[name] = str(raw)[:500]
    return out


def parse_skill_package(slug: str, payload: bytes) -> dict[str, Any]:
    files = _strip_wrapper(_read_zip(payload))
    content_bytes = files.get("SKILL.md")
    if content_bytes is None:
        raise _package_error("missing_skill_md")
    try:
        raw_content = content_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _package_error("invalid_utf8") from exc
    meta, body = _split_frontmatter(raw_content)
    name = str(meta.get("name") or slug).strip()[:120] or slug
    description = str(meta.get("description") or "").strip()[:1000]
    raw_metadata = meta.get("metadata")
    metadata = _flatten_metadata(raw_metadata)
    emoji = str(
        _nested(raw_metadata or {}, "octop", "emoji")
        or meta.get("emoji")
        or "📦"
    )[:16]
    display: dict[str, Any] = {}
    for locale in ("zh", "en"):
        label = _nested(raw_metadata or {}, "octop", "label", locale)
        summary = _nested(raw_metadata or {}, "octop", "summary", locale)
        if label or summary:
            display[locale] = {
                "name": str(label or "")[:120],
                "description": str(summary or "")[:1000],
            }
    if not body.strip():
        raise _package_error("empty_skill_md")
    metadata = {
        key: value
        for key, value in list(metadata.items())[:18]
        if key not in {"source", "slug"}
    }
    metadata["source"] = "SkillHub"
    metadata["slug"] = slug[:50]
    return {
        "name": name,
        "description": description,
        "emoji": emoji,
        "content": body,
        "display": display,
        "metadata": metadata,
    }


def fetch_skill(
    origin: str, slug: str, *, timeout: float = 30.0,
) -> dict[str, Any]:
    resolved = resolve_origin(origin)
    payload = _http(
        f"{resolved}/api/v1/download?{urllib.parse.urlencode({'slug': slug})}",
        accept="application/zip,application/octet-stream,*/*",
        timeout=timeout,
        max_bytes=service.MAX_IMPORT_BYTES,
        too_large="SKILL_HUB_PACKAGE_INVALID",
        not_found="NOT_FOUND",
    )
    return parse_skill_package(slug, payload)


def install_skill(
    workspace_root: Path, *, tenant_id: str, entry_id: str, origin: str,
    owner_id: str, owner_name: str, download_timeout: float = 30.0,
    display_name: str = "",
) -> dict[str, Any]:
    slug = entry_id.removeprefix("hub:").strip()
    if not slug:
        raise AppError("NOT_FOUND", details={"entryId": entry_id})
    skill = fetch_skill(origin, slug, timeout=download_timeout)
    name = display_name.strip()[:120] or skill["name"]
    pack = service.create_pack(
        workspace_root, tenant_id=tenant_id, name=name,
        description=skill["description"], shared=False,
        owner_id=owner_id, owner_name=owner_name, source="market",
    )
    try:
        service.create_skill(
            workspace_root, tenant_id=tenant_id, pack_id=pack["packId"],
            name=name, description=skill["description"],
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

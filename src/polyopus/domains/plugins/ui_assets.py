"""Plugin UI asset distribution (FE-2).

A plugin manifest may declare ``ui`` as a package-relative entry file (or
``{"entry": "..."}``). Installed ZIP packages keep their files under the
plugin's package directory; these helpers validate the entry at install time
and serve bounded, content-type-checked files from that directory so the
frontend can load the renderer without ever reading outside the package.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from polyopus.platform.errors import AppError

MAX_UI_ASSET_BYTES = 2_000_000
UI_MIME_TYPES: dict[str, str] = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
}
_DRIVE = re.compile(r"^[A-Za-z]:")


def _clean_rel(raw: str) -> str:
    value = raw.strip().replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    parts = value.split("/")
    if (
        not value
        or value.startswith("/")
        or _DRIVE.match(value)
        or any(part in ("", ".", "..") for part in parts)
    ):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "ui", "reason": "unsafe_ui_path", "path": raw[:120]},
        )
    return "/".join(parts)


def ui_entry(manifest: dict[str, Any]) -> str | None:
    """Return the normalized manifest UI entry path, or None when absent."""
    raw = manifest.get("ui")
    if isinstance(raw, dict):
        raw = raw.get("entry")
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "ui", "reason": "ui_entry_string_required"},
        )
    return _clean_rel(raw)


def _content_type(rel: str, *, install: bool = False) -> str:
    suffix = Path(rel).suffix.lower()
    media = UI_MIME_TYPES.get(suffix)
    if media is None:
        if install:
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={
                    "field": "ui", "reason": "unsupported_ui_asset",
                    "path": rel[:120],
                },
            )
        raise AppError(
            "NOT_FOUND",
            details={"reason": "unsupported_ui_asset", "path": rel[:120]},
        )
    return media


def validate_ui_manifest(
    manifest: dict[str, Any],
    *,
    available_files: Iterable[str] | None = None,
    package_root: Path | None = None,
) -> str | None:
    """Validate a manifest UI entry (syntax, extension, archive/package file)."""
    entry = ui_entry(manifest)
    if entry is None:
        return None
    _content_type(entry, install=True)
    if available_files is not None and entry not in set(available_files):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "ui", "reason": "ui_entry_missing", "path": entry},
        )
    if package_root is not None:
        root = package_root.resolve()
        target = (root / entry).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"field": "ui", "reason": "ui_entry_missing", "path": entry},
            )
    return entry


def read_ui_asset(
    manifest: dict[str, Any],
    package_root: Path,
    *,
    asset_path: str | None = None,
) -> tuple[bytes, str]:
    """Read the entry (no asset_path) or a sibling-relative asset."""
    entry = ui_entry(manifest)
    if entry is None:
        raise AppError("NOT_FOUND", details={"reason": "ui_not_declared"})
    if asset_path:
        # Assets resolve relative to the entry directory so an HTML/JS entry
        # can reference "./card.js" via the same endpoint.
        base = Path(entry).parent
        rel = _clean_rel(asset_path)
        candidate = (base / rel).as_posix() if base != Path(".") else rel
        normalized = _clean_rel(candidate)
    else:
        normalized = entry
    media = _content_type(normalized, install=False)
    root = package_root.resolve()
    target = (root / normalized).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise AppError(
            "NOT_FOUND",
            details={"reason": "ui_asset_missing", "path": normalized},
        )
    size = target.stat().st_size
    if size > MAX_UI_ASSET_BYTES:
        raise AppError(
            "PAYLOAD_TOO_LARGE",
            details={"reason": "ui_asset_too_large", "size": size,
                     "limit": MAX_UI_ASSET_BYTES},
        )
    return target.read_bytes(), media


__all__ = [
    "MAX_UI_ASSET_BYTES",
    "UI_MIME_TYPES",
    "read_ui_asset",
    "ui_entry",
    "validate_ui_manifest",
]

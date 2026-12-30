"""P1-10: signed plugin package content digests.

Manifest signatures cover the canonical manifest JSON.  ZIP packages must
also declare ``contentSha256``, a digest over every package file except the
server-managed ``manifest.json``.  Verification runs at install time and
again before load/call so editing, adding or deleting any packaged file
fails closed.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from polyopus.platform.errors import AppError

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_MANIFEST_NAME = "manifest.json"
_UNSIGNED_METADATA = frozenset({"source", "packagePath"})


def digest_files(files: Mapping[str, bytes]) -> str:
    """Deterministic digest of relative-path -> bytes package contents."""
    entries: list[list[object]] = []
    for raw_path in sorted(files):
        rel = str(raw_path).replace("\\", "/")
        if rel == _MANIFEST_NAME:
            continue
        data = bytes(files[raw_path])
        entries.append([
            rel,
            hashlib.sha256(data).hexdigest(),
            len(data),
        ])
    payload = json.dumps(entries, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def directory_files(root: Path) -> dict[str, bytes]:
    base = root.expanduser().resolve()
    out: dict[str, bytes] = {}
    for path in sorted(base.rglob("*")):
        if path.is_symlink():
            _invalid("package_symlink", path=path.relative_to(base).as_posix())
        if not path.is_file():
            continue
        rel = path.relative_to(base).as_posix()
        if rel == _MANIFEST_NAME:
            continue
        out[rel] = path.read_bytes()
    return out


def declared_digest(manifest: Mapping[str, Any]) -> str:
    return str(manifest.get("contentSha256") or "").strip().lower()


def requires_digest(manifest: Mapping[str, Any]) -> bool:
    """ZIP packages must carry a digest; others only if they declare one."""
    return bool(declared_digest(manifest)) or (
        str(manifest.get("source") or "") == "zip"
    )


def _invalid(reason: str, **extra: Any) -> AppError:
    return AppError(
        "PLUGIN_SIGNATURE_INVALID",
        details={"reason": reason, **extra},
    )


def verify_digest(manifest: Mapping[str, Any], actual: str) -> None:
    declared = declared_digest(manifest)
    if not _HEX64.match(declared):
        raise _invalid(
            "content_digest_required" if not declared
            else "content_digest_malformed",
        )
    if declared != actual:
        raise _invalid(
            "content_digest_mismatch",
            expected=declared, actual=actual,
        )


def verify_manifest_file(
    manifest: Mapping[str, Any], root: Path,
) -> None:
    """The on-disk manifest must match the signed DB manifest."""
    path = root / _MANIFEST_NAME
    if not path.is_file():
        return
    try:
        local = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _invalid("package_manifest_invalid") from exc
    if not isinstance(local, dict):
        raise _invalid("package_manifest_invalid")
    def canonical(value: Mapping[str, Any]) -> str:
        body = {
            str(key): item for key, item in value.items()
            if str(key) not in _UNSIGNED_METADATA
        }
        return json.dumps(
            body, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
    if canonical(local) != canonical(manifest):
        raise _invalid("package_manifest_mismatch")


def verify_package_directory(
    manifest: Mapping[str, Any],
    root: Path,
    *,
    required: bool = False,
) -> dict[str, Any]:
    """Verify a materialized package; returns digest metadata."""
    base = Path(root).expanduser().resolve()
    if not base.is_dir():
        if required:
            raise _invalid("package_missing")
        return {"verified": False, "reason": "package_missing"}
    verify_manifest_file(manifest, base)
    actual = digest_files(directory_files(base))
    declared = declared_digest(manifest)
    if not declared:
        if required:
            raise _invalid("content_digest_required")
        return {"verified": False, "reason": "content_digest_absent"}
    verify_digest(manifest, actual)
    return {"verified": True, "contentSha256": actual}


def apply_digest_to_manifest(
    manifest: dict[str, Any], files: Mapping[str, bytes],
) -> dict[str, Any]:
    """Publisher/helper: return a manifest carrying the content digest."""
    updated = dict(manifest)
    updated["contentSha256"] = digest_files(files)
    return updated


__all__ = [
    "apply_digest_to_manifest",
    "declared_digest",
    "digest_files",
    "directory_files",
    "requires_digest",
    "verify_digest",
    "verify_manifest_file",
    "verify_package_directory",
]

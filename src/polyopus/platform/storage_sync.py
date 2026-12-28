"""Incremental file sync / verification between BlobStorage backends.

Used for local -> S3 migration and S3 -> local rollback. Keys are preserved
1:1; only changed/missing files are transferred. Deletion propagation is
explicit via ``delete=True`` so a migration cannot accidentally wipe a target.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from polyopus.platform.errors import AppError
from polyopus.platform.storage import BlobStorage, sha256_bytes


@dataclass(frozen=True)
class FileEntry:
    key: str
    size: int
    sha256: str | None = None


@dataclass
class SyncItem:
    key: str
    action: str  # copy | skip | delete | error
    source_size: int = 0
    target_size: int = 0
    source_sha256: str | None = None
    error: str = ""


@dataclass
class SyncProgress:
    index: int
    total: int
    key: str
    action: str
    bytes_done: int = 0
    bytes_total: int = 0


@dataclass
class SyncResult:
    total: int = 0
    copied: int = 0
    skipped: int = 0
    deleted: int = 0
    failed: int = 0
    bytes_copied: int = 0
    items: list[SyncItem] = field(default_factory=list)
    tombstones: list[str] = field(default_factory=list)
    trash_ids: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.failed == 0


@dataclass
class VerifyResult:
    source_files: int
    target_files: int
    missing: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing and not self.extra and not self.changed


def _entry_of(store: BlobStorage, key: str, *, with_hash: bool) -> FileEntry:
    if with_hash:
        data = store.get(key)
        return FileEntry(key=key, size=len(data), sha256=sha256_bytes(data))
    stat = store.stat(key)
    return FileEntry(
        key=key,
        size=int(stat.get("size") or 0),
        sha256=stat.get("sha256"),
    )


def build_manifest(
    store: BlobStorage,
    *,
    prefix: str = "",
    with_hash: bool = True,
) -> dict[str, FileEntry]:
    """Snapshot a store's keys, sizes and (optionally) SHA256 hashes."""
    entries: dict[str, FileEntry] = {}
    for key in store.list(prefix):
        try:
            entries[key] = _entry_of(store, key, with_hash=with_hash)
        except AppError:
            continue
    return entries


def _target_matches(
    target: BlobStorage, entry: FileEntry, *, verify_hash: bool,
) -> bool:
    try:
        stat = target.stat(entry.key)
    except AppError:
        return False
    if int(stat.get("size") or 0) != entry.size:
        return False
    if not verify_hash or not entry.sha256:
        return True
    try:
        return sha256_bytes(target.get(entry.key)) == entry.sha256
    except AppError:
        return False


def plan_sync(
    source: BlobStorage,
    target: BlobStorage,
    *,
    prefix: str = "",
    delete: bool = False,
    verify_hash: bool = True,
) -> tuple[list[SyncItem], dict[str, FileEntry]]:
    """Compute copy/skip/delete actions without mutating either store."""
    source_entries = build_manifest(
        source, prefix=prefix, with_hash=verify_hash,
    )
    target_keys = set(target.list(prefix))
    items: list[SyncItem] = []
    for key in sorted(source_entries):
        entry = source_entries[key]
        if key in target_keys and _target_matches(
            target, entry, verify_hash=verify_hash,
        ):
            items.append(SyncItem(
                key=key, action="skip", source_size=entry.size,
                target_size=entry.size, source_sha256=entry.sha256,
            ))
            continue
        items.append(SyncItem(
            key=key, action="copy", source_size=entry.size,
            source_sha256=entry.sha256,
        ))
    if delete:
        for key in sorted(target_keys - set(source_entries)):
            items.append(SyncItem(key=key, action="delete"))
    return items, source_entries


def sync_files(
    source: BlobStorage,
    target: BlobStorage,
    *,
    prefix: str = "",
    delete: bool = False,
    verify_hash: bool = True,
    dry_run: bool = False,
    fail_fast: bool = False,
    progress: Callable[[SyncProgress], None] | None = None,
    on_delete: Callable[[str], str | None] | None = None,
) -> SyncResult:
    """Copy changed/missing keys and optionally propagate deletions.

    ``on_delete`` can move a target object to a recycle area instead of
    deleting it physically; its optional return value is recorded in
    ``SyncResult.trash_ids``.
    """
    items, _entries = plan_sync(
        source, target, prefix=prefix, delete=delete, verify_hash=verify_hash,
    )
    result = SyncResult(total=len(items))
    bytes_total = sum(max(0, item.source_size) for item in items)
    bytes_done = 0
    for index, item in enumerate(items, start=1):
        bytes_done += max(0, item.source_size) if item.action == "copy" else 0
        try:
            if item.action == "skip":
                result.skipped += 1
            elif item.action == "delete":
                if not dry_run:
                    if on_delete is not None:
                        trash_id = on_delete(item.key)
                        if trash_id:
                            result.trash_ids.append(trash_id)
                        else:
                            target.delete(item.key)
                    else:
                        target.delete(item.key)
                result.deleted += 1
                result.tombstones.append(item.key)
            elif item.action == "copy":
                data = source.get(item.key)
                if verify_hash and item.source_sha256:
                    actual = sha256_bytes(data)
                    if actual != item.source_sha256:
                        raise AppError(
                            "STORAGE_IO_FAILED",
                            details={
                                "reason": "source_changed_during_copy",
                                "key": item.key,
                            },
                        )
                if not dry_run:
                    stored = target.put(item.key, data)
                    if verify_hash and stored.sha256 != sha256_bytes(data):
                        raise AppError(
                            "STORAGE_IO_FAILED",
                            details={
                                "reason": "checksum_mismatch",
                                "key": item.key,
                            },
                        )
                result.copied += 1
                result.bytes_copied += len(data)
        except Exception as exc:  # noqa: BLE001 - per-file failure collected
            item.action = "error"
            item.error = str(exc)[:300]
            result.failed += 1
            if fail_fast:
                raise
        result.items.append(item)
        if progress is not None:
            progress(SyncProgress(
                index=index, total=len(items), key=item.key,
                action=item.action, bytes_done=bytes_done,
                bytes_total=bytes_total,
            ))
    # Recompute counts from items so dry_run/errors are represented clearly.
    result.copied = sum(1 for item in result.items if item.action == "copy")
    result.skipped = sum(1 for item in result.items if item.action == "skip")
    result.deleted = sum(1 for item in result.items if item.action == "delete")
    result.failed = sum(1 for item in result.items if item.action == "error")
    return result


def verify_sync(
    source: BlobStorage,
    target: BlobStorage,
    *,
    prefix: str = "",
) -> VerifyResult:
    """Compare manifests using SHA256 (and size) on both sides."""
    source_entries = build_manifest(source, prefix=prefix, with_hash=True)
    target_entries = build_manifest(target, prefix=prefix, with_hash=True)
    missing = sorted(set(source_entries) - set(target_entries))
    extra = sorted(set(target_entries) - set(source_entries))
    changed = sorted(
        key for key in set(source_entries) & set(target_entries)
        if (
            source_entries[key].size != target_entries[key].size
            or source_entries[key].sha256 != target_entries[key].sha256
        )
    )
    return VerifyResult(
        source_files=len(source_entries),
        target_files=len(target_entries),
        missing=missing,
        extra=extra,
        changed=changed,
    )


def manifest_json(manifest: dict[str, FileEntry]) -> str:
    payload: list[dict[str, Any]] = [
        {"key": entry.key, "size": entry.size, "sha256": entry.sha256}
        for entry in sorted(manifest.values(), key=lambda item: item.key)
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2)


__all__ = [
    "FileEntry",
    "SyncItem",
    "SyncProgress",
    "SyncResult",
    "VerifyResult",
    "build_manifest",
    "manifest_json",
    "plan_sync",
    "sync_files",
    "verify_sync",
]

"""Publish and materialize plugin packages through the default shared storage.

Local installs keep the historical ``<data_dir>/plugins/<plugin_id>`` layout.
When the tenant's default storage backend is S3, the installed package files
are mirrored to ``<prefix>/plugins/<plugin_id>/...`` and any other instance can
materialize them into its own local plugin cache on demand.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from polyopus.domains.storage import barrier, outbox
from polyopus.platform.errors import AppError
from polyopus.platform.storage import S3BlobStorage

PLUGINS_PREFIX = "plugins"


def _s3_storage(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plugins_dir: Path | str,
    settings: Any | None = None,
) -> S3BlobStorage | None:
    try:
        row = conn.execute(
            "SELECT * FROM storage_backends WHERE tenant_id = ? AND is_default = 1",
            (tenant_id,),
        ).fetchone()
    except sqlite3.Error:
        row = None
    if row is None or str(row["kind"]) != "s3" or str(row["status"]) != "active":
        return None
    from polyopus.domains.storage import objects
    from polyopus.domains.storage import service as storage_service

    config = storage_service.config_of(row)
    bucket = str(config.get("bucket") or "").strip()
    if not bucket:
        return None
    secret_key = getattr(settings, "secret_key", None)
    if not secret_key:
        from polyopus.config import load_settings

        secret_key = load_settings().secret_key
    client = objects.build_client(
        config, storage_service.secret_of(row, str(secret_key)),
    )
    prefix = str(config.get("prefix") or "").strip("/")
    remote_prefix = f"{prefix}/{PLUGINS_PREFIX}" if prefix else PLUGINS_PREFIX
    return S3BlobStorage(
        client=client,
        bucket=bucket,
        prefix=remote_prefix,
        cache_root=Path(plugins_dir),
        backend_id=str(row["backend_id"]),
    )


def _package_files(root: Path) -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    if not root.is_dir():
        return files
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if any(part.startswith(".tmp-") for part in rel.split("/")):
            continue
        files.append((rel, path))
    return files


def publish_plugin_package(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plugin_id: str,
    plugins_dir: Path | str,
    settings: Any | None = None,
) -> int:
    """Mirror a local plugin package to S3 (when active) and record changes."""
    barrier.assert_writes_allowed(conn, tenant_id=tenant_id)
    root = Path(plugins_dir).expanduser().resolve() / plugin_id
    files = _package_files(root)
    if not files:
        return 0
    store = _s3_storage(
        conn, tenant_id=tenant_id, plugins_dir=plugins_dir, settings=settings,
    )
    uploaded: set[str] = set()
    for rel, path in files:
        key = f"{plugin_id}/{rel}"
        data = path.read_bytes()
        if store is not None:
            store.put(key, data)
        outbox.record_change(
            conn,
            tenant_id=tenant_id,
            category="plugins",
            key=key,
            action="upsert",
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            source="plugin.publish",
        )
        uploaded.add(key)
    if store is not None:
        # Overwrite semantics: old files from a previous version are removed.
        for key in store.list(f"{plugin_id}/"):
            if key not in uploaded:
                store.delete(key)
                outbox.record_change(
                    conn,
                    tenant_id=tenant_id,
                    category="plugins",
                    key=key,
                    action="delete",
                    source="plugin.publish",
                )
    return len(files)


def delete_plugin_package(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plugin_id: str,
    plugins_dir: Path | str,
    settings: Any | None = None,
) -> int:
    barrier.assert_writes_allowed(conn, tenant_id=tenant_id)
    store = _s3_storage(
        conn, tenant_id=tenant_id, plugins_dir=plugins_dir, settings=settings,
    )
    root = Path(plugins_dir).expanduser().resolve() / plugin_id
    keys = {key for _rel, path in _package_files(root)
            for key in [f"{plugin_id}/{_rel}"]}
    if store is not None:
        keys.update(store.list(f"{plugin_id}/"))
    for key in sorted(keys):
        if store is not None:
            store.delete(key)
        outbox.record_change(
            conn,
            tenant_id=tenant_id,
            category="plugins",
            key=key,
            action="delete",
            source="plugin.delete",
        )
    return len(keys)


def _local_ready(root: Path, manifest: dict[str, Any]) -> bool:
    if not root.is_dir():
        return False
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file():
        return False
    try:
        local_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(local_manifest, dict):
        return False
    if str(local_manifest.get("version") or "") != str(manifest.get("version") or ""):
        return False
    raw_ui = manifest.get("ui")
    if isinstance(raw_ui, dict):
        raw_ui = raw_ui.get("entry")
    if isinstance(raw_ui, str) and raw_ui:
        entry = root / raw_ui.replace("\\", "/")
        if not entry.is_file():
            return False
    return True


def ensure_plugin_package(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plugin_id: str,
    manifest: dict[str, Any],
    package_root: Path | None,
    plugins_dir: Path | str,
    settings: Any | None = None,
) -> Path:
    """Return a usable local package root, materializing from S3 if needed."""
    local_root = Path(plugins_dir).expanduser().resolve() / plugin_id
    if package_root is not None and _local_ready(package_root, manifest):
        return package_root
    if _local_ready(local_root, manifest):
        return local_root
    store = _s3_storage(
        conn, tenant_id=tenant_id, plugins_dir=plugins_dir, settings=settings,
    )
    if store is not None:
        keys = store.list(f"{plugin_id}/")
        if keys:
            for key in keys:
                store.materialize(key)
            if _local_ready(local_root, manifest):
                return local_root
    if package_root is not None and package_root.is_dir():
        return package_root
    if local_root.is_dir():
        return local_root
    raise AppError(
        "NOT_FOUND",
        details={"reason": "plugin_package_missing", "pluginId": plugin_id},
    )


__all__ = [
    "delete_plugin_package",
    "ensure_plugin_package",
    "publish_plugin_package",
]

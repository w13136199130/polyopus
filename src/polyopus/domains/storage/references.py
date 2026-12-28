"""Database file-reference integrity validation for migration cutover.

Checks that every persistent file reference in the database resolves to an
object in the authoritative target storage for its category (attachments,
exports, plugins, workspace artifacts).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from polyopus.config import Settings
from polyopus.domains.storage import layout, migrate
from polyopus.platform.storage import S3BlobStorage

_MAX_MISSING_DETAILS = 500


def _export_key_from_ref(
    ref: str, *, data_dir: Path, store: Any,
) -> tuple[str | None, str]:
    """Return (relative key, error reason) for a data_jobs storage_ref."""
    if ref.startswith("s3://"):
        raw = ref[len("s3://"):]
        bucket, _, object_key = raw.partition("/")
        if not object_key:
            return None, "malformed_s3_ref"
        if isinstance(store, S3BlobStorage) and bucket != store.bucket:
            return None, "bucket_mismatch"
        if isinstance(store, S3BlobStorage) and store.prefix:
            prefix = store.prefix.strip("/")
            if object_key.startswith(prefix + "/"):
                return object_key[len(prefix) + 1:], ""
        marker = "/exports/"
        index = object_key.rfind(marker)
        if index >= 0:
            return object_key[index + len(marker):], ""
        if object_key.startswith("exports/"):
            return object_key[len("exports/"):], ""
        return object_key, ""
    path = Path(ref)
    root = (data_dir / "exports").resolve()
    try:
        return path.resolve().relative_to(root).as_posix(), ""
    except (OSError, ValueError):
        return None, "path_outside_exports"


def validate_file_references(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    settings: Settings,
    direction: str | None = None,
    client: Any | None = None,
) -> dict[str, Any]:
    """Validate attachments/exports/plugins/workspace artifact references."""
    clean_direction = (
        migrate.normalize_direction(direction) if direction else None
    )
    data_dir = Path(settings.data_dir).expanduser().resolve()
    stores = {
        category: migrate.target_store_for_direction(
            conn,
            tenant_id=tenant_id,
            settings=settings,
            category=category,
            direction=clean_direction,
            client=client,
        )
        for category in layout.CATEGORIES
    }
    report: dict[str, Any] = {
        "ok": True,
        "direction": clean_direction,
        "checked": 0,
        "missingCount": 0,
        "missing": [],
        "categories": {
            category: {"checked": 0, "missing": 0}
            for category in layout.CATEGORIES
        },
        "errors": [],
    }

    def check(
        category: str, *, table: str, entity_id: str, key: str,
    ) -> None:
        clean = str(key or "").strip().strip("/")
        if not clean:
            return
        report["checked"] += 1
        report["categories"][category]["checked"] += 1
        try:
            exists = bool(stores[category].exists(clean))
        except Exception as exc:  # noqa: BLE001 - storage error is not "exists"
            exists = False
            if len(report["errors"]) < 100:
                report["errors"].append({
                    "category": category,
                    "table": table,
                    "id": entity_id,
                    "key": clean,
                    "error": str(exc)[:300],
                })
        if exists:
            return
        report["missingCount"] += 1
        report["categories"][category]["missing"] += 1
        if len(report["missing"]) < _MAX_MISSING_DETAILS:
            report["missing"].append({
                "category": category,
                "table": table,
                "id": entity_id,
                "key": clean,
            })

    # Attachments CAS rows (original + image display derivative).
    for row in conn.execute(
        "SELECT * FROM attachments"
        " WHERE tenant_id = ? AND status != 'deleted'",
        (tenant_id,),
    ).fetchall():
        keys = row.keys()
        attachment_id = str(row["attachment_id"])
        check(
            "attachments", table="attachments", entity_id=attachment_id,
            key=str(row["storage_key"] or ""),
        )
        if "display_storage_key" in keys:
            display_key = str(row["display_storage_key"] or "")
            if display_key and display_key != str(row["storage_key"] or ""):
                check(
                    "attachments", table="attachments",
                    entity_id=attachment_id, key=display_key,
                )

    # Ready personal exports.
    for row in conn.execute(
        "SELECT job_id, storage_ref FROM data_jobs"
        " WHERE tenant_id = ? AND kind = 'export' AND status = 'ready'"
        " AND storage_ref IS NOT NULL AND storage_ref != ''",
        (tenant_id,),
    ).fetchall():
        ref = str(row["storage_ref"] or "")
        key, error = _export_key_from_ref(
            ref, data_dir=data_dir, store=stores["exports"],
        )
        if key is None:
            report["missingCount"] += 1
            report["categories"]["exports"]["missing"] += 1
            report["checked"] += 1
            report["categories"]["exports"]["checked"] += 1
            if len(report["missing"]) < _MAX_MISSING_DETAILS:
                report["missing"].append({
                    "category": "exports",
                    "table": "data_jobs",
                    "id": str(row["job_id"]),
                    "key": ref,
                    "reason": error,
                })
            continue
        check(
            "exports", table="data_jobs", entity_id=str(row["job_id"]),
            key=key,
        )

    # Plugin packages: manifest plus optional UI entry.
    for row in conn.execute(
        "SELECT plugin_id, manifest_json FROM plugins WHERE tenant_id = ?",
        (tenant_id,),
    ).fetchall():
        plugin_id = str(row["plugin_id"])
        try:
            manifest = json.loads(str(row["manifest_json"] or "{}"))
        except (TypeError, ValueError):
            manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}
        check(
            "plugins", table="plugins", entity_id=plugin_id,
            key=f"{plugin_id}/manifest.json",
        )
        ui = manifest.get("ui")
        entry = ui.get("entry") if isinstance(ui, dict) else ui
        if isinstance(entry, str) and entry.strip():
            check(
                "plugins", table="plugins", entity_id=plugin_id,
                key=f"{plugin_id}/{entry.strip().strip('/')}",
            )

    # Workspace file artifacts (relative refs resolved through thread scope).
    for row in conn.execute(
        "SELECT a.artifact_id, a.ref, t.owner_id, t.agent_id"
        " FROM artifacts a"
        " JOIN threads t ON t.thread_id = a.thread_id"
        "  AND t.tenant_id = a.tenant_id"
        " WHERE a.tenant_id = ? AND a.kind = 'file'"
        "   AND a.ref NOT LIKE ?"
        "   AND a.ref NOT LIKE ?"
        "   AND a.ref NOT LIKE ?"
        "   AND a.ref NOT LIKE ?",
        (
            tenant_id, "attachment://%", "http://%", "https://%", "s3://%",
        ),
    ).fetchall():
        ref = str(row["ref"] or "").replace("\\", "/").strip().strip("/")
        if not ref:
            continue
        if ref.startswith("tenants/"):
            key = ref
        else:
            key = layout.workspace_key(
                tenant_id=tenant_id,
                user_id=str(row["owner_id"] or "unknown"),
                agent_id=str(row["agent_id"]) if row["agent_id"] else None,
                rel=ref,
            )
        check(
            "workspace", table="artifacts",
            entity_id=str(row["artifact_id"]), key=key,
        )

    report["ok"] = (
        report["missingCount"] == 0 and not report["errors"]
    )
    return report


__all__ = ["validate_file_references"]

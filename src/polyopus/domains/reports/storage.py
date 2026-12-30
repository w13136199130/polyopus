"""Shared storage resolution for report source files and generated outputs."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from polyopus.platform.storage import BlobStorage, LocalBlobStorage, S3BlobStorage

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_segment(value: str, fallback: str = "item") -> str:
    clean = _SAFE.sub("_", str(value or "").strip()).strip("._-")
    return clean[:80] or fallback


def report_storage(
    conn: Any,
    *,
    tenant_id: str,
    data_dir: Path | str,
    settings: Any | None = None,
) -> BlobStorage:
    """Resolve shared storage for report artifacts.

    Report files live under the existing ``exports`` category so the current
    file migration, backup and S3/MinIO flows already cover them.
    """
    try:
        row = conn.execute(
            "SELECT * FROM storage_backends WHERE tenant_id = ? AND is_default = 1",
            (tenant_id,),
        ).fetchone()
    except Exception:  # noqa: BLE001 - fallback local storage
        row = None
    if row is not None and str(row["kind"]) == "s3" and str(row["status"]) == "active":
        from polyopus.domains.storage import objects
        from polyopus.domains.storage import service as storage_service

        config = storage_service.config_of(row)
        bucket = str(config.get("bucket") or "").strip()
        if bucket:
            secret_key = getattr(settings, "secret_key", None)
            if not secret_key:
                from polyopus.config import load_settings

                secret_key = load_settings().secret_key
            client = objects.build_client(
                config,
                storage_service.secret_of(row, str(secret_key)),
            )
            prefix = str(config.get("prefix") or "").strip("/")
            remote_prefix = f"{prefix}/exports" if prefix else "exports"
            return S3BlobStorage(
                client=client,
                bucket=bucket,
                prefix=remote_prefix,
                cache_root=Path(data_dir) / "exports",
                backend_id=str(row["backend_id"]),
            )
    return LocalBlobStorage(Path(data_dir) / "exports")


def report_key(tenant_id: str, report_id: str, filename: str) -> str:
    return (
        f"reports/{safe_segment(tenant_id, 'default')}/"
        f"{safe_segment(report_id, 'report')}/{filename}"
    )


__all__ = ["report_key", "report_storage", "safe_segment"]

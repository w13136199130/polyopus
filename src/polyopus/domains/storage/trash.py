"""Recycle area for files deleted during migration / outbox catch-up.

Deleted target objects are copied into a dedicated trash prefix (bucket-root
``_storage-trash`` for S3, ``<data_dir>/storage-trash`` for local) and recorded
in ``storage_trash``. Nothing is physically removed until an explicit purge.
"""

from __future__ import annotations

import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from polyopus.config import Settings
from polyopus.domains.storage import layout, objects
from polyopus.domains.storage import service as storage_service
from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.storage import (
    BlobStorage,
    LocalBlobStorage,
    S3BlobStorage,
    sha256_bytes,
)

TRASH_PREFIX = "_storage-trash"


def _now() -> int:
    return int(time.time())


def _view(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "trashId": str(row["trash_id"]),
        "tenantId": str(row["tenant_id"]),
        "category": str(row["category"]),
        "key": str(row["key"]),
        "trashKey": str(row["trash_key"]),
        "storeKind": str(row["store_kind"]),
        "backendId": str(row["backend_id"] or ""),
        "size": int(row["size"] or 0),
        "sha256": row["sha256"],
        "reason": str(row["reason"] or ""),
        "createdAt": int(row["created_at"]),
        "restoredAt": row["restored_at"],
        "purgedAt": row["purged_at"],
    }


def _trash_store(
    target: BlobStorage, *, settings: Settings,
) -> tuple[BlobStorage, str, str]:
    if isinstance(target, S3BlobStorage):
        return (
            S3BlobStorage(
                client=target.client,
                bucket=target.bucket,
                prefix=TRASH_PREFIX,
                cache_root=None,
                backend_id=target.backend_id,
            ),
            "s3",
            target.backend_id,
        )
    root = Path(settings.data_dir).expanduser().resolve() / "storage-trash"
    return LocalBlobStorage(root), "local", ""


def move_key_to_trash(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    category: str,
    key: str,
    target: BlobStorage,
    settings: Settings,
    reason: str = "",
) -> dict[str, Any] | None:
    """Move one target object into the recycle area; no-op if it is missing."""
    from polyopus.platform.storage import clean_key

    clean = clean_key(key)
    if category not in layout.CATEGORIES:
        raise AppError("VALIDATION_FAILED", details={"field": "category"})
    if not target.exists(clean):
        return None
    data = target.get(clean)
    sha = sha256_bytes(data)
    trash_store, store_kind, backend_id = _trash_store(target, settings=settings)
    trash_id = "tr_" + secrets.token_hex(8)
    trash_key = f"{tenant_id}/{category}/{trash_id}/{clean}"
    trash_store.put(trash_key, data)
    now = _now()
    conn.execute(
        "INSERT INTO storage_trash"
        " (trash_id, tenant_id, category, key, trash_key, store_kind,"
        "  backend_id, size, sha256, reason, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            trash_id, tenant_id, category, clean, trash_key, store_kind,
            backend_id, len(data), sha, str(reason or "")[:200], now,
        ),
    )
    if getattr(conn, "in_transaction", False):
        conn.commit()
    target.delete(clean)
    row = conn.execute(
        "SELECT * FROM storage_trash WHERE trash_id = ?", (trash_id,),
    ).fetchone()
    if row is None:
        raise AppError("INTERNAL_ERROR", details={"reason": "trash_missing"})
    return _view(row)


def _backend_row(
    conn: sqlite3.Connection, *, tenant_id: str, backend_id: str,
) -> Any:
    if not backend_id:
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"reason": "missing_backend", "tenantId": tenant_id},
        )
    row = conn.execute(
        "SELECT * FROM storage_backends WHERE tenant_id = ? AND backend_id = ?",
        (tenant_id, backend_id),
    ).fetchone()
    if row is None:
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"backendId": backend_id, "reason": "missing"},
        )
    return row


def _s3_from_backend(
    row: Any, *, settings: Settings, category: str | None,
    client: Any | None, trash: bool,
) -> S3BlobStorage:
    config = storage_service.config_of(row)
    bucket = str(config.get("bucket") or "").strip()
    if not bucket:
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"backendId": str(row["backend_id"]), "reason": "bucket"},
        )
    s3_client = client or objects.build_client(
        config, storage_service.secret_of(row, str(settings.secret_key)),
    )
    if trash:
        prefix = TRASH_PREFIX
        cache: Path | None = None
    else:
        assert category in layout.CATEGORIES
        prefix = layout.s3_prefix(category, str(config.get("prefix") or ""))
        cache = layout.cache_root(
            category,
            data_dir=Path(settings.data_dir).expanduser().resolve(),
            backend_id=str(row["backend_id"]),
        )
    return S3BlobStorage(
        client=s3_client,
        bucket=bucket,
        prefix=prefix,
        cache_root=cache,
        backend_id=str(row["backend_id"]),
    )


def _stores_for_row(
    conn: sqlite3.Connection, row: Any, *, settings: Settings,
    client: Any | None = None,
) -> tuple[BlobStorage, BlobStorage]:
    """(trash_store, original-target-store) for one storage_trash row."""
    data_dir = Path(settings.data_dir).expanduser().resolve()
    workspace_dir = Path(settings.workspace_dir).expanduser().resolve()
    if str(row["store_kind"]) == "s3":
        backend = _backend_row(
            conn, tenant_id=str(row["tenant_id"]),
            backend_id=str(row["backend_id"] or ""),
        )
        trash_store: BlobStorage = _s3_from_backend(
            backend, settings=settings, category=None,
            client=client, trash=True,
        )
        target: BlobStorage = _s3_from_backend(
            backend, settings=settings, category=str(row["category"]),
            client=client, trash=False,
        )
        return trash_store, target
    trash_store = LocalBlobStorage(data_dir / "storage-trash")
    target = LocalBlobStorage(layout.local_root(
        str(row["category"]), data_dir=data_dir, workspace_dir=workspace_dir,
    ))
    return trash_store, target


def list_trash(
    conn: sqlite3.Connection, *,
    tenant_id: str, include_closed: bool = False, limit: int = 10_000,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM storage_trash WHERE tenant_id = ?"
    if not include_closed:
        sql += " AND restored_at IS NULL AND purged_at IS NULL"
    sql += " ORDER BY id DESC LIMIT ?"
    rows = conn.execute(
        sql, (tenant_id, max(1, min(int(limit), 10_000))),
    ).fetchall()
    return [_view(row) for row in rows]


def _row_for(
    conn: sqlite3.Connection, *, tenant_id: str, trash_id: str,
) -> Any:
    row = conn.execute(
        "SELECT * FROM storage_trash WHERE tenant_id = ? AND trash_id = ?",
        (tenant_id, trash_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"trashId": trash_id})
    return row


def restore_trash(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    trash_id: str,
    settings: Settings,
    client: Any | None = None,
) -> dict[str, Any]:
    row = _row_for(conn, tenant_id=tenant_id, trash_id=trash_id)
    if row["restored_at"] is not None or row["purged_at"] is not None:
        raise AppError(
            "CONFLICT",
            details={"reason": "trash_closed", "trashId": trash_id},
        )
    trash_store, target = _stores_for_row(
        conn, row, settings=settings, client=client,
    )
    data = trash_store.get(str(row["trash_key"]))
    target.put(str(row["key"]), data)
    trash_store.delete(str(row["trash_key"]))
    now = _now()
    conn.execute(
        "UPDATE storage_trash SET restored_at = ? WHERE trash_id = ?",
        (now, trash_id),
    )
    if getattr(conn, "in_transaction", False):
        conn.commit()
    updated = _row_for(conn, tenant_id=tenant_id, trash_id=trash_id)
    return _view(updated)


def purge_trash(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    trash_id: str,
    settings: Settings,
    client: Any | None = None,
) -> dict[str, Any]:
    row = _row_for(conn, tenant_id=tenant_id, trash_id=trash_id)
    if row["purged_at"] is not None:
        return _view(row)
    trash_store, _target = _stores_for_row(
        conn, row, settings=settings, client=client,
    )
    trash_store.delete(str(row["trash_key"]))
    conn.execute(
        "UPDATE storage_trash SET purged_at = ? WHERE trash_id = ?",
        (_now(), trash_id),
    )
    if getattr(conn, "in_transaction", False):
        conn.commit()
    updated = _row_for(conn, tenant_id=tenant_id, trash_id=trash_id)
    return _view(updated)


def purge_trash_bulk(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    settings: Settings,
    category: str | None = None,
    search: str = "",
    client: Any | None = None,
) -> dict[str, Any]:
    """Permanently purge all active trash rows matching the filter."""
    if category and category not in layout.CATEGORIES:
        raise AppError("VALIDATION_FAILED", details={"field": "category"})
    sql = (
        "SELECT * FROM storage_trash WHERE tenant_id = ?"
        " AND restored_at IS NULL AND purged_at IS NULL"
    )
    params: list[Any] = [tenant_id]
    if category:
        sql += " AND category = ?"
        params.append(category)
    query = search.strip().lower()
    if query:
        like = f"%{query}%"
        sql += (
            " AND (LOWER(key) LIKE ? OR LOWER(trash_id) LIKE ?"
            " OR LOWER(reason) LIKE ?)"
        )
        params.extend([like, like, like])
    rows = conn.execute(sql, tuple(params)).fetchall()
    data_dir = Path(settings.data_dir).expanduser().resolve()
    stores: dict[tuple[str, str], BlobStorage] = {}
    purged_ids: list[str] = []
    errors: list[dict[str, str]] = []
    for row in rows:
        item = _view(row)
        store_kind = item["storeKind"]
        backend_id = item["backendId"] if store_kind == "s3" else ""
        cache_key = (store_kind, backend_id)
        try:
            store = stores.get(cache_key)
            if store is None:
                if store_kind == "s3":
                    backend = _backend_row(
                        conn, tenant_id=tenant_id, backend_id=backend_id,
                    )
                    store = _s3_from_backend(
                        backend, settings=settings, category=None,
                        client=client, trash=True,
                    )
                else:
                    store = LocalBlobStorage(data_dir / "storage-trash")
                stores[cache_key] = store
            store.delete(str(row["trash_key"]))
            purged_ids.append(str(row["trash_id"]))
        except Exception as exc:  # noqa: BLE001 - continue per object
            errors.append({
                "trashId": item["trashId"],
                "key": item["key"],
                "error": str(exc)[:200],
            })
    if purged_ids:
        now = _now()
        with transaction(conn):
            for offset in range(0, len(purged_ids), 400):
                chunk = purged_ids[offset:offset + 400]
                placeholders = ", ".join("?" for _ in chunk)
                conn.execute(
                    "UPDATE storage_trash SET purged_at = ?"
                    f" WHERE tenant_id = ? AND trash_id IN ({placeholders})",
                    (now, tenant_id, *chunk),
                )
    return {
        "purged": len(purged_ids),
        "failed": len(errors),
        "errors": errors[:10],
    }


__all__ = [
    "TRASH_PREFIX",
    "list_trash",
    "move_key_to_trash",
    "purge_trash",
    "purge_trash_bulk",
    "restore_trash",
]

"""Durable file-change outbox used by hot migration catch-up.

Every persistent file mutation appends an event. The migration coordinator
drains pending rows during the short final write barrier instead of relying on
a full rescan; a full incremental sync still runs as a correctness backstop.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterable
from typing import Any

from polyopus.platform.errors import AppError
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.storage.outbox")

ACTIONS = ("upsert", "delete")
CATEGORIES = ("attachments", "exports", "plugins", "workspace")


def _now() -> int:
    return int(time.time())


def _clean_key(key: str) -> str:
    value = str(key or "").replace("\\", "/").strip().strip("/")
    if not value or any(part in {"", ".", ".."} for part in value.split("/")):
        raise AppError("VALIDATION_FAILED", details={"field": "storageKey"})
    return value


def record_change(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    category: str,
    key: str,
    action: str = "upsert",
    size: int = 0,
    sha256: str | None = None,
    actor_id: str | None = None,
    source: str = "",
) -> bool:
    """Append one durable change event.

    The insert participates in the caller's transaction when one is active.
    Older schemas / partial test databases without the outbox table are
    tolerated so upgrade rehearsals keep working; the normal schema always
    records the event.
    """
    if category not in CATEGORIES:
        raise AppError("VALIDATION_FAILED", details={"field": "category"})
    if action not in ACTIONS:
        raise AppError("VALIDATION_FAILED", details={"field": "action"})
    try:
        clean = _clean_key(key)
    except AppError:
        raise
    try:
        conn.execute(
            "INSERT INTO storage_file_outbox"
            " (tenant_id, category, key, action, size, sha256, actor_id,"
            "    source, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tenant_id, category, clean, action, max(0, int(size)),
                sha256, actor_id, str(source or "")[:80], _now(),
            ),
        )
    except Exception as exc:  # noqa: BLE001 - missing table on old schema only
        logger.warning("storage outbox record skipped: %s", exc)
        return False
    return True


def _row(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "tenantId": str(row["tenant_id"]),
        "category": str(row["category"]),
        "key": str(row["key"]),
        "action": str(row["action"]),
        "size": int(row["size"] or 0),
        "sha256": row["sha256"],
        "actorId": row["actor_id"],
        "source": str(row["source"] or ""),
        "createdAt": int(row["created_at"]),
        "processedAt": row["processed_at"],
        "processedBy": row["processed_by"],
    }


def list_pending(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    categories: Iterable[str] | None = None,
    after_id: int = 0,
    limit: int = 500,
) -> list[dict[str, Any]]:
    chosen = tuple(categories or CATEGORIES)
    for category in chosen:
        if category not in CATEGORIES:
            raise AppError("VALIDATION_FAILED", details={"field": "category"})
    if not chosen:
        return []
    placeholders = ",".join("?" for _ in chosen)
    sql = (
        "SELECT * FROM storage_file_outbox"
        " WHERE tenant_id = ? AND processed_at IS NULL AND id > ?"
        f" AND category IN ({placeholders})"
        " ORDER BY id LIMIT ?"
    )
    params: list[Any] = [tenant_id, int(after_id), *chosen, max(1, int(limit))]
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
    except Exception as exc:  # noqa: BLE001 - old schema fallback
        logger.warning("storage outbox list skipped: %s", exc)
        return []
    return [_row(row) for row in rows]


def pending_count(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    categories: Iterable[str] | None = None,
) -> int:
    chosen = tuple(categories or CATEGORIES)
    if not chosen:
        return 0
    placeholders = ",".join("?" for _ in chosen)
    sql = (
        "SELECT COUNT(*) FROM storage_file_outbox"
        " WHERE tenant_id = ? AND processed_at IS NULL"
        f" AND category IN ({placeholders})"
    )
    try:
        row = conn.execute(sql, tuple([tenant_id, *chosen])).fetchone()
    except Exception:  # noqa: BLE001 - old schema fallback
        return 0
    return int(row[0] or 0) if row is not None else 0


def mark_processed(
    conn: sqlite3.Connection,
    event_ids: Iterable[int],
    *,
    by: str = "",
    now: int | None = None,
) -> int:
    ids = [int(item) for item in event_ids]
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    cur = conn.execute(
        "UPDATE storage_file_outbox SET processed_at = ?, processed_by = ?"
        f" WHERE processed_at IS NULL AND id IN ({placeholders})",
        (_now() if now is None else int(now), by[:120], *ids),
    )
    updated = int(cur.rowcount or 0)
    if updated and getattr(conn, "in_transaction", False):
        conn.commit()
    return updated


__all__ = [
    "ACTIONS",
    "CATEGORIES",
    "list_pending",
    "mark_processed",
    "pending_count",
    "record_change",
]

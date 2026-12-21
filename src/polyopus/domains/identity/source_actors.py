"""External identity mapping (source_actors) for IM/webhook actors (D-01).

`source_actors` is the authoritative mapping between an external identity
(source kind + external id) and an optional local user. Inbound channel and
webhook/trigger paths ensure an actor row exists; admins can link/unlink rows
to local users, and quota admission resolves linked users via
`domains/usage/quota.py::subject_for_actor`.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from typing import Any, cast

from polyopus.domains.audit import service as audit
from polyopus.platform.errors import AppError

KINDS = ("human", "bot", "system")
STATUSES = ("active", "merged", "deleted")
_SOURCE_KIND_RE = re.compile(r"^[a-z0-9_.-]{1,64}$")
_SAFE_ACTOR_ID_RE = re.compile(r"^[A-Za-z0-9_.:@-]{1,128}$")
_KIND_ALIASES = {
    "user": "human",
    "human": "human",
    "bot": "bot",
    "system": "system",
}
UNSET = object()

_SELECT = (
    "SELECT a.actor_id, a.tenant_id, a.source_kind, a.external_id,"
    " a.display_name, a.kind, a.linked_user_id, a.status, a.metadata_json,"
    " a.created_at, a.updated_at,"
    " u.username AS linked_username,"
    " u.display_name AS linked_display_name"
    " FROM source_actors a"
    " LEFT JOIN users u ON u.tenant_id = a.tenant_id"
    "   AND u.user_id = a.linked_user_id"
)


def _now() -> int:
    return int(time.time())


def _clean_source_kind(value: str) -> str:
    text = str(value or "").strip().lower()
    if not _SOURCE_KIND_RE.match(text):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "sourceKind", "reason": "invalid"},
        )
    return text


def _clean_external_id(value: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 256 or "\x00" in text:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "externalId", "reason": "invalid"},
        )
    return text


def _clean_display_name(value: str | None) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > 128 or "\x00" in text:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "displayName", "reason": "too_long"},
        )
    return text


def _clean_kind(value: str | None, *, strict: bool = False) -> str:
    raw = str(value or "human").strip().lower()
    normalized = _KIND_ALIASES.get(raw)
    if normalized is None:
        if strict:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "kind", "reason": "human|bot|system"},
            )
        return "human"
    return normalized


def _clean_status(value: str) -> str:
    text = str(value or "").strip().lower()
    if text not in STATUSES:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "status", "reason": "active|merged|deleted"},
        )
    return text


def _clean_metadata(value: dict[str, Any] | None) -> str:
    if not value:
        return "{}"
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "metadata", "reason": "json"},
        ) from exc
    if len(encoded.encode("utf-8")) > 16_000:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "metadata", "reason": "too_large"},
        )
    return encoded


def _validate_linked_user(
    conn: sqlite3.Connection, tenant_id: str, user_id: str | None,
) -> str | None:
    if user_id is None:
        return None
    clean = str(user_id).strip()
    if not clean:
        return None
    row = conn.execute(
        "SELECT user_id FROM users WHERE tenant_id = ? AND user_id = ?"
        " AND deleted_at IS NULL",
        (tenant_id, clean),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"userId": clean})
    return clean


def _view(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    try:
        metadata = json.loads(str(row["metadata_json"] or "{}"))
    except (TypeError, ValueError):
        metadata = {}
    return {
        "id": str(row["actor_id"]),
        "actorId": str(row["actor_id"]),
        "sourceKind": str(row["source_kind"]),
        "externalId": str(row["external_id"]),
        "displayName": row["display_name"],
        "kind": str(row["kind"]),
        "linkedUserId": row["linked_user_id"],
        "linkedUsername": (
            row["linked_username"] if "linked_username" in keys else None
        ),
        "linkedDisplayName": (
            row["linked_display_name"] if "linked_display_name" in keys else None
        ),
        "status": str(row["status"]),
        "metadata": metadata if isinstance(metadata, dict) else {},
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
    }


def _row_by_actor_id(
    conn: sqlite3.Connection, tenant_id: str, actor_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        _SELECT + " WHERE a.tenant_id = ? AND a.actor_id = ?",
        (tenant_id, actor_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"actorId": actor_id})
    return cast(sqlite3.Row, row)


def _row_by_source(
    conn: sqlite3.Connection,
    tenant_id: str,
    source_kind: str,
    external_id: str,
) -> sqlite3.Row | None:
    row = conn.execute(
        _SELECT + " WHERE a.tenant_id = ? AND a.source_kind = ?"
        " AND a.external_id = ?",
        (tenant_id, source_kind, external_id),
    ).fetchone()
    return cast(sqlite3.Row, row) if row is not None else None


def _next_actor_id(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    source_kind: str,
    external_id: str,
) -> str:
    if _SAFE_ACTOR_ID_RE.match(external_id):
        taken = conn.execute(
            "SELECT 1 FROM source_actors WHERE actor_id = ?", (external_id,),
        ).fetchone()
        if taken is None:
            return external_id
    digest = hashlib.sha256(
        f"{tenant_id}:{source_kind}:{external_id}".encode()
    ).hexdigest()[:16]
    base = f"sa_{digest}"
    candidate = base
    suffix = 1
    while conn.execute(
        "SELECT 1 FROM source_actors WHERE actor_id = ?", (candidate,),
    ).fetchone() is not None:
        suffix += 1
        candidate = f"{base}_{suffix}"
    return candidate


def list_actors(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    q: str | None = None,
    source_kind: str | None = None,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    where = ["a.tenant_id = ?"]
    params: list[Any] = [tenant_id]
    if source_kind:
        where.append("a.source_kind = ?")
        params.append(source_kind.strip().lower())
    if status:
        where.append("a.status = ?")
        params.append(status.strip().lower())
    if q and q.strip():
        needle = f"%{q.strip()}%"
        where.append(
            "(a.actor_id LIKE ? OR a.external_id LIKE ? OR"
            " COALESCE(a.display_name, '') LIKE ? OR"
            " COALESCE(u.username, '') LIKE ? OR"
            " COALESCE(u.display_name, '') LIKE ?)"
        )
        params.extend([needle] * 5)
    rows = conn.execute(
        _SELECT + " WHERE " + " AND ".join(where)
        + " ORDER BY a.updated_at DESC, a.id DESC LIMIT ? OFFSET ?",
        (*params, max(1, min(limit, 200)), max(0, offset)),
    ).fetchall()
    return [_view(row) for row in rows]


def get_actor(
    conn: sqlite3.Connection, tenant_id: str, actor_id: str,
) -> dict[str, Any]:
    return _view(_row_by_actor_id(conn, tenant_id, actor_id))


def ensure_actor(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    source_kind: str,
    external_id: str,
    display_name: str | None = None,
    kind: str | None = "human",
    commit: bool = True,
) -> dict[str, Any]:
    """Return the actor row for an inbound identity, creating it if needed."""
    clean_kind = _clean_source_kind(source_kind)
    clean_external = _clean_external_id(external_id)
    existing = _row_by_source(conn, tenant_id, clean_kind, clean_external)
    if existing is not None:
        return _view(existing)
    actor_id = _next_actor_id(
        conn, tenant_id=tenant_id, source_kind=clean_kind,
        external_id=clean_external,
    )
    now = _now()
    display = _clean_display_name(display_name)
    try:
        conn.execute(
            "INSERT INTO source_actors"
            " (actor_id, tenant_id, source_kind, external_id, display_name,"
            "  kind, linked_user_id, status, metadata_json, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, NULL, 'active', '{}', ?, ?)",
            (
                actor_id, tenant_id, clean_kind, clean_external, display,
                _clean_kind(kind), now, now,
            ),
        )
    except sqlite3.IntegrityError:
        # A concurrent ingestion/creation won the unique race: reuse that row.
        conn.rollback()
        existing = _row_by_source(conn, tenant_id, clean_kind, clean_external)
        if existing is not None:
            return _view(existing)
        raise AppError(
            "CONFLICT",
            details={"reason": "source_identity_conflict"},
        ) from None
    if commit:
        conn.commit()
    row = _row_by_source(conn, tenant_id, clean_kind, clean_external)
    assert row is not None
    return _view(row)


def create_actor(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    source_kind: str,
    external_id: str,
    display_name: str | None = None,
    kind: str = "human",
    linked_user_id: str | None = None,
    status: str = "active",
    metadata: dict[str, Any] | None = None,
    actor_id: str | None = None,
    by: str = "system",
) -> dict[str, Any]:
    clean_kind = _clean_source_kind(source_kind)
    clean_external = _clean_external_id(external_id)
    clean_actor_kind = _clean_kind(kind, strict=True)
    clean_status = _clean_status(status)
    linked = _validate_linked_user(conn, tenant_id, linked_user_id)
    if _row_by_source(conn, tenant_id, clean_kind, clean_external) is not None:
        raise AppError(
            "CONFLICT",
            details={"field": "externalId", "reason": "source_identity_taken"},
        )
    if actor_id is not None and str(actor_id).strip():
        requested = str(actor_id).strip()
        if not _SAFE_ACTOR_ID_RE.match(requested):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "actorId", "reason": "invalid"},
            )
        if conn.execute(
            "SELECT 1 FROM source_actors WHERE actor_id = ?", (requested,),
        ).fetchone() is not None:
            raise AppError(
                "CONFLICT",
                details={"field": "actorId", "reason": "actor_id_taken"},
            )
        new_actor_id = requested
    else:
        new_actor_id = _next_actor_id(
            conn, tenant_id=tenant_id, source_kind=clean_kind,
            external_id=clean_external,
        )
    now = _now()
    try:
        conn.execute(
            "INSERT INTO source_actors"
            " (actor_id, tenant_id, source_kind, external_id, display_name,"
            "  kind, linked_user_id, status, metadata_json, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                new_actor_id, tenant_id, clean_kind, clean_external,
                _clean_display_name(display_name), clean_actor_kind, linked,
                clean_status, _clean_metadata(metadata), now, now,
            ),
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise AppError(
            "CONFLICT",
            details={"reason": "source_identity_taken"},
        ) from exc
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="source_actor.create", result="ok",
        actor_id=by, resource_type="source_actor", resource_id=new_actor_id,
        detail={
            "sourceKind": clean_kind,
            "externalId": clean_external,
            "linkedUserId": linked,
        },
    )
    return get_actor(conn, tenant_id, new_actor_id)


def update_actor(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    actor_id: str,
    display_name: Any = UNSET,
    linked_user_id: Any = UNSET,
    kind: str | None = None,
    status: str | None = None,
    metadata: Any = UNSET,
    by: str = "system",
) -> dict[str, Any]:
    _row_by_actor_id(conn, tenant_id, actor_id)
    updates: list[str] = []
    params: list[Any] = []
    detail: dict[str, Any] = {"actorId": actor_id}
    if display_name is not UNSET:
        clean_display = _clean_display_name(display_name)
        updates.append("display_name = ?")
        params.append(clean_display)
        detail["displayName"] = clean_display
    if linked_user_id is not UNSET:
        clean_linked = _validate_linked_user(
            conn, tenant_id,
            None if linked_user_id is None else str(linked_user_id),
        )
        updates.append("linked_user_id = ?")
        params.append(clean_linked)
        detail["linkedUserId"] = clean_linked
    if kind is not None:
        clean_kind = _clean_kind(kind, strict=True)
        updates.append("kind = ?")
        params.append(clean_kind)
        detail["kind"] = clean_kind
    if status is not None:
        clean_status = _clean_status(status)
        updates.append("status = ?")
        params.append(clean_status)
        detail["status"] = clean_status
    if metadata is not UNSET:
        if metadata is not None and not isinstance(metadata, dict):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "metadata", "reason": "object"},
            )
        updates.append("metadata_json = ?")
        params.append(_clean_metadata(metadata))
        detail["metadataChanged"] = True
    if updates:
        updates.append("updated_at = ?")
        params.append(_now())
        conn.execute(
            f"UPDATE source_actors SET {', '.join(updates)} WHERE tenant_id = ?"
            " AND actor_id = ?",
            (*params, tenant_id, actor_id),
        )
        conn.commit()
        audit.record(
            conn, tenant_id=tenant_id, action="source_actor.update",
            result="ok", actor_id=by, resource_type="source_actor",
            resource_id=actor_id, detail=detail,
        )
    return _view(_row_by_actor_id(conn, tenant_id, actor_id))


def delete_actor(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    actor_id: str,
    by: str = "system",
) -> bool:
    row = _row_by_actor_id(conn, tenant_id, actor_id)
    if not row["status"] == "deleted":
        conn.execute(
            "UPDATE source_actors SET status = 'deleted', updated_at = ?"
            " WHERE tenant_id = ? AND actor_id = ?",
            (_now(), tenant_id, actor_id),
        )
        conn.commit()
        audit.record(
            conn, tenant_id=tenant_id, action="source_actor.delete",
            result="ok", actor_id=by, resource_type="source_actor",
            resource_id=actor_id, detail={"sourceKind": row["source_kind"]},
        )
    return True


__all__ = [
    "KINDS",
    "STATUSES",
    "UNSET",
    "create_actor",
    "delete_actor",
    "ensure_actor",
    "get_actor",
    "list_actors",
    "update_actor",
]

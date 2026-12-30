"""P1-11: unified logical Document identity and per-view references.

A Document is content-addressed per tenant (sha256).  Attachments, workspace
mirrors, knowledge documents and report sources attach references to the same
Document row; each view keeps its own ids and metadata in ``document_refs``.
Removing one reference never deletes the Document or its canonical blob.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from collections.abc import Iterable, Mapping
from typing import Any

from polyopus.platform.errors import AppError

KINDS = ("attachment", "workspace", "knowledge", "report", "artifact", "export")


def _now() -> int:
    return int(time.time())


def document_view(row: Any) -> dict[str, Any]:
    return {
        "documentId": str(row["document_id"]),
        "sha256": str(row["sha256"]),
        "size": int(row["size"] or 0),
        "mime": str(row["mime"] or ""),
        "filename": str(row["filename"] or ""),
        "blobKind": str(row["blob_kind"] or ""),
        "blobKey": str(row["blob_key"] or ""),
        "createdBy": str(row["created_by"] or ""),
        "createdAt": int(row["created_at"] or 0),
        "updatedAt": int(row["updated_at"] or 0),
    }


def ensure_document(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    sha256: str,
    size: int = 0,
    mime: str = "",
    filename: str = "",
    blob_kind: str = "",
    blob_key: str = "",
    created_by: str = "",
) -> dict[str, Any]:
    """Return the tenant's logical Document for this content hash."""
    clean_sha = str(sha256 or "").strip().lower()
    if not clean_sha:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "sha256"},
        )
    now = _now()
    conn.execute(
        "INSERT INTO documents"
        " (tenant_id, document_id, sha256, size, mime, filename, blob_kind,"
        "  blob_key, created_by, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(tenant_id, sha256) DO NOTHING",
        (
            tenant_id, "doc_" + secrets.token_hex(8), clean_sha,
            int(size or 0), str(mime or ""), str(filename or ""),
            str(blob_kind or ""), str(blob_key or ""),
            str(created_by or ""), now, now,
        ),
    )
    row = conn.execute(
        "SELECT * FROM documents WHERE tenant_id = ? AND sha256 = ?",
        (tenant_id, clean_sha),
    ).fetchone()
    if row is None:
        raise AppError("INTERNAL_ERROR", details={"reason": "document_insert"})
    if blob_kind or blob_key:
        conn.execute(
            "UPDATE documents SET"
            " blob_kind = CASE WHEN blob_kind = '' THEN ? ELSE blob_kind END,"
            " blob_key = CASE WHEN blob_key = '' THEN ? ELSE blob_key END,"
            " updated_at = ? WHERE tenant_id = ? AND document_id = ?",
            (
                str(blob_kind or ""), str(blob_key or ""), now,
                tenant_id, str(row["document_id"]),
            ),
        )
        row = conn.execute(
            "SELECT * FROM documents WHERE tenant_id = ? AND document_id = ?",
            (tenant_id, str(row["document_id"])),
        ).fetchone()
    return document_view(row)


def link_reference(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    document_id: str,
    kind: str,
    view_id: str,
    path: str = "",
    filename: str = "",
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    clean_kind = str(kind or "")
    clean_view = str(view_id or "")
    if clean_kind not in KINDS or not clean_view:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "documentRef", "kind": clean_kind},
        )
    now = _now()
    payload = json.dumps(dict(metadata or {}), ensure_ascii=False)
    conn.execute(
        "INSERT INTO document_refs"
        " (tenant_id, document_id, kind, view_id, path, filename,"
        "  metadata_json, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(tenant_id, kind, view_id) DO UPDATE SET"
        " document_id = excluded.document_id, path = excluded.path,"
        " filename = excluded.filename, metadata_json = excluded.metadata_json,"
        " updated_at = excluded.updated_at",
        (
            tenant_id, document_id, clean_kind, clean_view,
            str(path or ""), str(filename or ""), payload, now, now,
        ),
    )
    return {
        "documentId": document_id,
        "kind": clean_kind,
        "viewId": clean_view,
        "path": str(path or ""),
        "filename": str(filename or ""),
    }


def link_workspace_file(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    scope_key: str,
    rel: str,
    filename: str,
    sha256: str,
    size: int,
    mime: str = "",
    created_by: str = "",
    metadata: Mapping[str, Any] | None = None,
) -> str:
    """P1-11: attach a workspace path to the logical Document for its bytes."""
    clean_rel = str(rel or "").replace("\\", "/").strip("/")
    clean_scope = str(scope_key or "").strip()
    if not clean_scope or not clean_rel:
        return ""
    document = ensure_document(
        conn, tenant_id=tenant_id, sha256=sha256, size=size,
        mime=mime, filename=filename, blob_kind="workspace",
        blob_key=f"{clean_scope}/{clean_rel}", created_by=created_by,
    )
    link_reference(
        conn, tenant_id=tenant_id,
        document_id=str(document["documentId"]),
        kind="workspace", view_id=f"{clean_scope}/{clean_rel}",
        path=clean_rel, filename=filename,
        metadata={
            "scopeKey": clean_scope,
            "mime": mime,
            "size": size,
            "sha256": sha256,
            **dict(metadata or {}),
        },
    )
    return str(document["documentId"])


def document_id_for_view(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    kind: str,
    view_id: str,
) -> str:
    row = conn.execute(
        "SELECT document_id FROM document_refs"
        " WHERE tenant_id = ? AND kind = ? AND view_id = ?",
        (tenant_id, str(kind), str(view_id)),
    ).fetchone()
    return str(row["document_id"]) if row is not None else ""


def document_ids_for_views(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    kind: str,
    view_ids: Iterable[str],
) -> dict[str, str]:
    ids = sorted({str(item) for item in view_ids if str(item)})
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        "SELECT view_id, document_id FROM document_refs"
        f" WHERE tenant_id = ? AND kind = ? AND view_id IN ({placeholders})",
        (tenant_id, str(kind), *ids),
    ).fetchall()
    return {
        str(row["view_id"]): str(row["document_id"]) for row in rows
    }


def get_document(
    conn: sqlite3.Connection, *, tenant_id: str, document_id: str,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM documents WHERE tenant_id = ? AND document_id = ?",
        (tenant_id, str(document_id)),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"documentId": document_id})
    return document_view(row)


def references_for_document(
    conn: sqlite3.Connection, *, tenant_id: str, document_id: str,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM document_refs WHERE tenant_id = ? AND document_id = ?"
        " ORDER BY kind, view_id",
        (tenant_id, str(document_id)),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            metadata = json.loads(str(row["metadata_json"] or "{}"))
        except ValueError:
            metadata = {}
        out.append({
            "kind": str(row["kind"]),
            "viewId": str(row["view_id"]),
            "path": str(row["path"] or ""),
            "filename": str(row["filename"] or ""),
            "metadata": metadata if isinstance(metadata, dict) else {},
        })
    return out


def unlink_reference(
    conn: sqlite3.Connection, *, tenant_id: str, kind: str, view_id: str,
) -> str:
    row = conn.execute(
        "SELECT document_id FROM document_refs"
        " WHERE tenant_id = ? AND kind = ? AND view_id = ?",
        (tenant_id, str(kind), str(view_id)),
    ).fetchone()
    if row is None:
        return ""
    document_id = str(row["document_id"])
    conn.execute(
        "DELETE FROM document_refs"
        " WHERE tenant_id = ? AND kind = ? AND view_id = ?",
        (tenant_id, str(kind), str(view_id)),
    )
    return document_id


def unlink_workspace_prefix(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    scope_key: str,
    rel: str,
) -> int:
    """Remove workspace references for a deleted file/directory tree."""
    prefix = f"{str(scope_key or '').strip()}/{str(rel or '').strip('/')}"
    if prefix == "/":
        return 0
    cur = conn.execute(
        "DELETE FROM document_refs WHERE tenant_id = ? AND kind = 'workspace'"
        " AND (view_id = ? OR view_id LIKE ?)",
        (tenant_id, prefix, prefix + "/%"),
    )
    return int(cur.rowcount or 0)


def rename_workspace_path(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    scope_key: str,
    old_rel: str,
    new_rel: str,
) -> int:
    """Keep workspace references attached after a file/directory rename."""
    scope = str(scope_key or "").strip()
    old_prefix = f"{scope}/{str(old_rel or '').strip('/')}"
    new_prefix = f"{scope}/{str(new_rel or '').strip('/')}"
    rows = conn.execute(
        "SELECT id, view_id FROM document_refs"
        " WHERE tenant_id = ? AND kind = 'workspace'"
        " AND (view_id = ? OR view_id LIKE ?)",
        (tenant_id, old_prefix, old_prefix + "/%"),
    ).fetchall()
    now = _now()
    for row in rows:
        suffix = str(row["view_id"])[len(old_prefix):]
        rel_suffix = suffix
        conn.execute(
            "UPDATE document_refs SET view_id = ?, path = ?, updated_at = ?"
            " WHERE id = ?",
            (
                new_prefix + suffix,
                str(new_rel).strip("/") + rel_suffix, now,
                int(row["id"]),
            ),
        )
    return len(rows)


def references_for_document_ids(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    document_ids: Iterable[str],
) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for document_id in sorted({str(item) for item in document_ids if str(item)}):
        out[document_id] = references_for_document(
            conn, tenant_id=tenant_id, document_id=document_id,
        )
    return out


def backfill_existing(
    conn: sqlite3.Connection, *, limit: int = 20_000,
) -> dict[str, int]:
    """P1-11: link legacy attachment/report/knowledge rows to Documents."""
    counts = {"attachments": 0, "reports": 0, "knowledge": 0}
    from polyopus.domains.conversations import attachments as attachments_module

    attachment_rows = conn.execute(
        "SELECT a.* FROM attachments a WHERE a.status = 'ready'"
        " AND NOT EXISTS (SELECT 1 FROM document_refs r"
        "  WHERE r.tenant_id = a.tenant_id AND r.kind = 'attachment'"
        "  AND r.view_id = a.attachment_id)"
        " ORDER BY a.id LIMIT ?",
        (max(1, int(limit)),),
    ).fetchall()
    for row in attachment_rows:
        attachments_module._link_attachment_document(conn, row)
        counts["attachments"] += 1

    report_rows = conn.execute(
        "SELECT * FROM report_documents d WHERE NOT EXISTS"
        " (SELECT 1 FROM document_refs r WHERE r.tenant_id = d.tenant_id"
        "  AND r.kind = 'report' AND r.view_id = d.report_id)"
        " ORDER BY d.id LIMIT ?",
        (max(1, int(limit)),),
    ).fetchall()
    for row in report_rows:
        if not str(row["sha256"] or "").strip():
            continue
        document = ensure_document(
            conn, tenant_id=str(row["tenant_id"]),
            sha256=str(row["sha256"] or ""),
            size=int(row["size"] or 0), mime=str(row["mime"] or ""),
            filename=str(row["filename"] or ""),
            blob_kind="exports" if row["storage_key"] else "",
            blob_key=str(row["storage_key"] or ""),
            created_by=str(row["created_by"] or ""),
        )
        link_reference(
            conn, tenant_id=str(row["tenant_id"]),
            document_id=str(document["documentId"]),
            kind="report", view_id=str(row["report_id"]),
            filename=str(row["filename"] or ""),
            metadata={
                "mime": str(row["mime"] or ""),
                "size": int(row["size"] or 0),
                "attachmentId": str(row["attachment_id"] or ""),
            },
        )
        counts["reports"] += 1

    knowledge_rows = conn.execute(
        "SELECT d.* FROM knowledge_docs d WHERE d.deleted_at IS NULL"
        " AND NOT EXISTS (SELECT 1 FROM document_refs r"
        "  WHERE r.tenant_id = d.tenant_id AND r.kind = 'knowledge'"
        "  AND r.view_id = d.doc_id)"
        " ORDER BY d.id LIMIT ?",
        (max(1, int(limit)),),
    ).fetchall()
    for row in knowledge_rows:
        if not str(row["sha256"] or "").strip():
            continue
        document = ensure_document(
            conn, tenant_id=str(row["tenant_id"]),
            sha256=str(row["sha256"] or ""),
            size=int(row["size"] or 0), mime=str(row["mime"] or ""),
            filename=str(row["filename"] or ""),
        )
        link_reference(
            conn, tenant_id=str(row["tenant_id"]),
            document_id=str(document["documentId"]),
            kind="knowledge", view_id=str(row["doc_id"]),
            path=f"kb/{row['kb_id']}", filename=str(row["filename"] or ""),
            metadata={
                "kbId": str(row["kb_id"]),
                "status": str(row["status"] or ""),
            },
        )
        counts["knowledge"] += 1
    if any(counts.values()):
        conn.commit()
    return counts


__all__ = [
    "KINDS",
    "backfill_existing",
    "document_id_for_view",
    "document_ids_for_views",
    "document_view",
    "ensure_document",
    "get_document",
    "link_reference",
    "link_workspace_file",
    "references_for_document",
    "references_for_document_ids",
    "rename_workspace_path",
    "unlink_reference",
    "unlink_workspace_prefix",
]

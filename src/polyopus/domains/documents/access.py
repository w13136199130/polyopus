"""P1-11: document-level ACL over the existing view permissions.

A logical Document is visible only through references the caller may read.
The helper delegates to each view's authoritative ACL (thread access,
attachment owner, report owner, KB visibility/grants, workspace scope) so a
shared Document never widens access beyond a single view.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from polyopus.domains.documents import service as document_service
from polyopus.platform.errors import AppError


def _attachment_visible(
    conn: sqlite3.Connection, tenant_id: str, user_id: str, view_id: str,
) -> bool:
    from polyopus.domains.conversations import attachments

    row = conn.execute(
        "SELECT * FROM attachments WHERE tenant_id = ? AND attachment_id = ?",
        (tenant_id, view_id),
    ).fetchone()
    if row is None or str(row["status"]) != "ready":
        return False
    try:
        attachments.ensure_download_access(
            conn, row, tenant_id=tenant_id,
            thread_id=str(row["thread_id"] or "") or None,
            viewer_id=user_id,
        )
    except AppError:
        return False
    return True


def _reference_visible(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str,
    ref: dict[str, Any],
    document_creator: str,
) -> bool:
    kind = str(ref.get("kind") or "")
    view_id = str(ref.get("viewId") or "")
    if kind == "attachment":
        return _attachment_visible(conn, tenant_id, user_id, view_id)
    if kind == "report":
        row = conn.execute(
            "SELECT created_by FROM report_documents"
            " WHERE tenant_id = ? AND report_id = ?",
            (tenant_id, view_id),
        ).fetchone()
        return row is not None and str(row["created_by"] or "") == user_id
    if kind == "knowledge":
        from polyopus.domains.knowledge import catalog

        row = conn.execute(
            "SELECT kb_id FROM knowledge_docs"
            " WHERE tenant_id = ? AND doc_id = ? AND deleted_at IS NULL",
            (tenant_id, view_id),
        ).fetchone()
        if row is None:
            return False
        try:
            catalog.ensure_access(
                conn, str(row["kb_id"]), tenant_id=tenant_id,
                user_id=user_id, write=False,
            )
        except AppError:
            return False
        return True
    if kind == "workspace":
        metadata = ref.get("metadata") or {}
        scope_key = str(metadata.get("scopeKey") or "")
        return (
            f"/tenants/{tenant_id}/users/{user_id}/" in f"/{scope_key}/"
        )
    if kind == "artifact":
        target = str((ref.get("metadata") or {}).get("ref") or "")
        if target.startswith("attachment://"):
            return _attachment_visible(
                conn, tenant_id, user_id, target[len("attachment://"):],
            )
        return bool(document_creator) and document_creator == user_id
    if kind == "export":
        return bool(document_creator) and document_creator == user_id
    return False


def visible_references(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str,
    document: dict[str, Any],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for ref in document_service.references_for_document(
        conn, tenant_id=tenant_id,
        document_id=str(document["documentId"]),
    ):
        if _reference_visible(
            conn, tenant_id=tenant_id, user_id=user_id, ref=ref,
            document_creator=str(document.get("createdBy") or ""),
        ):
            out.append(ref)
    return out


def get_visible_document(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str,
    document_id: str,
) -> dict[str, Any]:
    """Return the Document with only references this user may read."""
    try:
        document = document_service.get_document(
            conn, tenant_id=tenant_id, document_id=document_id,
        )
    except AppError:
        raise AppError(
            "NOT_FOUND", details={"documentId": document_id},
        ) from None
    references = visible_references(
        conn, tenant_id=tenant_id, user_id=user_id, document=document,
    )
    if not references:
        raise AppError("NOT_FOUND", details={"documentId": document_id})
    return {**document, "refs": references}


def ensure_view_read(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str,
    kind: str,
    view_id: str,
) -> bool:
    """P1-11: gate a view download through the unified Document ACL.

    Returns False when the view predates the Document refs (caller keeps its
    legacy view ACL), True when the Document ACL allowed it, and raises
    NOT_FOUND when a linked Document denies this specific view.
    """
    document_id = document_service.document_id_for_view(
        conn, tenant_id=tenant_id, kind=kind, view_id=view_id,
    )
    if not document_id:
        return False
    document = document_service.get_document(
        conn, tenant_id=tenant_id, document_id=document_id,
    )
    refs = visible_references(
        conn, tenant_id=tenant_id, user_id=user_id, document=document,
    )
    if not any(
        ref["kind"] == kind and ref["viewId"] == view_id for ref in refs
    ):
        raise AppError("NOT_FOUND", details={"documentId": document_id})
    return True


__all__ = ["ensure_view_read", "get_visible_document", "visible_references"]

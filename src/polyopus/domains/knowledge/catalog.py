"""Knowledge base/document lifecycle and ingestion (LV3-02 split)."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from polyopus.config import Settings
from polyopus.domains.knowledge import extract, vector_index
from polyopus.domains.knowledge.chunking import (
    OVERLAP_RATIO,
    TARGET_MAX_TOKENS,
    TARGET_MIN_TOKENS,
    chunk_markdown,
    drop_index,
    estimate_tokens,
)
from polyopus.domains.knowledge.embedding import (
    _reindex_kb,
    _schedule_embedding_job,
)
from polyopus.platform.errors import AppError

TENANT = "default"

def create_kb(
    conn: sqlite3.Connection, name: str, *,
    tenant_id: str = TENANT,
    description: str | None = None,
    chunker_version: str = "md-headings-v1",
    created_by: str | None = None,
    visibility: str = "private",
) -> str:
    if visibility not in ("private", "team", "tenant", "public"):
        raise AppError(
            "VALIDATION_FAILED", details={"visibility": visibility},
        )
    kb_id = "kb_" + secrets.token_hex(8)
    now = int(time.time())
    try:
        conn.execute(
            """
            INSERT INTO knowledge_bases
              (tenant_id, kb_id, name, description, chunk_config_json,
               chunker_version, visibility, created_by, status, created_at,
               updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)
            """,
            (tenant_id, kb_id, name, description,
             json.dumps({"min_tokens": TARGET_MIN_TOKENS, "max_tokens": TARGET_MAX_TOKENS,
                         "overlap": OVERLAP_RATIO}, ensure_ascii=False),
             chunker_version, visibility, created_by, now, now),
        )
    except sqlite3.IntegrityError as exc:
        raise AppError("CONFLICT", details={"reason": "kb_name_taken"}) from exc
    conn.commit()
    return kb_id


def _kb(conn: sqlite3.Connection, kb_id: str, tenant_id: str = TENANT) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM knowledge_bases WHERE tenant_id = ? AND kb_id = ? "
        "AND deleted_at IS NULL",
        (tenant_id, kb_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND")
    return row  # type: ignore[no-any-return]


def _kb_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["kb_id"],
        "kbId": row["kb_id"],
        "name": row["name"],
        "description": row["description"],
        "status": row["status"],
        "visibility": str(row["visibility"] or "private"),
        "ownerId": row["created_by"],
        "docCount": int(row["doc_count"]),
        "chunkCount": int(row["chunk_count"]),
        "embeddingModel": row["embedding_model"],
        "embeddingDim": row["embedding_dim"],
        "embeddingVersion": row["embedding_version"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def ensure_access(
    conn: sqlite3.Connection, kb_id: str, *,
    tenant_id: str = TENANT, user_id: str, write: bool = False,
) -> sqlite3.Row:
    row = _kb(conn, kb_id, tenant_id)
    owner = str(row["created_by"] or "")
    visibility = str(row["visibility"] or "private")
    if write:
        allowed = owner == user_id
    else:
        allowed = owner == user_id or visibility in ("tenant", "public")
        if not allowed:
            from polyopus.domains.identity import grants as grant_service

            allowed = grant_service.has_view(
                conn, tenant_id=tenant_id, resource_type="knowledge_base",
                resource_key=kb_id, user_id=user_id,
            )
    if not allowed:
        raise AppError("NOT_FOUND", details={"kbId": kb_id})
    return row


def doc_kb_id(
    conn: sqlite3.Connection, doc_id: str, *, tenant_id: str = TENANT,
) -> str:
    return str(_doc(conn, doc_id, tenant_id)["kb_id"])


def list_kbs(
    conn: sqlite3.Connection, *, tenant_id: str = TENANT,
    viewer_id: str | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM knowledge_bases WHERE tenant_id = ? AND deleted_at IS NULL"
    params: list[object] = [tenant_id]
    if viewer_id is not None:
        sql += (
            " AND (created_by = ? OR visibility IN ('tenant', 'public') OR EXISTS ("
            " SELECT 1 FROM resource_grants g"
            " WHERE g.tenant_id = knowledge_bases.tenant_id"
            "   AND g.resource_type = 'knowledge_base'"
            "   AND g.resource_key = knowledge_bases.kb_id"
            "   AND g.permission = 'view' AND g.effect = 'allow'"
            "   AND (g.expires_at IS NULL OR g.expires_at > ?)"
            "   AND ((g.principal_type = 'user' AND g.principal_id = ?)"
            "     OR (g.principal_type = 'group' AND EXISTS ("
            "       SELECT 1 FROM group_members gm"
            "        WHERE gm.group_id = g.principal_id"
            "          AND gm.user_id = ?)))))"
        )
        params.extend([
            viewer_id, int(time.time()), viewer_id, viewer_id,
        ])
    sql += " ORDER BY updated_at DESC LIMIT 500"
    rows = conn.execute(sql, params).fetchall()
    return [_kb_view(row) for row in rows]


def get_kb(
    conn: sqlite3.Connection, kb_id: str, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    return _kb_view(_kb(conn, kb_id, tenant_id))


def update_kb(
    conn: sqlite3.Connection, kb_id: str, *,
    tenant_id: str = TENANT,
    name: str | None = None,
    description: str | None = None,
    visibility: str | None = None,
) -> dict[str, Any]:
    _kb(conn, kb_id, tenant_id)
    updates: list[str] = []
    params: list[object] = []
    if name is not None:
        updates.append("name = ?")
        params.append(name.strip())
    if description is not None:
        updates.append("description = ?")
        params.append(description)
    if visibility is not None:
        if visibility not in ("private", "team", "tenant", "public"):
            raise AppError(
                "VALIDATION_FAILED", details={"visibility": visibility},
            )
        updates.append("visibility = ?")
        params.append(visibility)
    if updates:
        updates.append("updated_at = ?")
        params.append(int(time.time()))
        params.extend([tenant_id, kb_id])
        try:
            conn.execute(
                f"UPDATE knowledge_bases SET {', '.join(updates)}"
                " WHERE tenant_id = ? AND kb_id = ?", params,
            )
        except sqlite3.IntegrityError as exc:
            raise AppError("CONFLICT", details={"reason": "kb_name_taken"}) from exc
    conn.commit()
    return get_kb(conn, kb_id, tenant_id=tenant_id)


def delete_kb(
    conn: sqlite3.Connection, kb_id: str, *, tenant_id: str = TENANT,
) -> None:
    _kb(conn, kb_id, tenant_id)
    now = int(time.time())
    conn.execute(
        "UPDATE knowledge_bases SET deleted_at = ?, updated_at = ?"
        " WHERE tenant_id = ? AND kb_id = ?", (now, now, tenant_id, kb_id),
    )
    conn.execute(
        "UPDATE knowledge_docs SET deleted_at = ?, updated_at = ?"
        " WHERE tenant_id = ? AND kb_id = ?", (now, now, tenant_id, kb_id),
    )
    conn.commit()
    drop_index(conn, kb_id)
    conn.execute(
        "DELETE FROM knowledge_embedding_jobs WHERE tenant_id = ? AND kb_id = ?",
        (tenant_id, kb_id),
    )
    conn.commit()
    vector_index.drop_index(conn, kb_id)


def _ingest_text(
    conn: sqlite3.Connection, kb_id: str, filename: str, text: str, *,
    mime: str, raw_size: int, sha: str, tenant_id: str = TENANT,
) -> str:
    _kb(conn, kb_id, tenant_id)
    doc_id = "kd_" + secrets.token_hex(8)
    now = int(time.time())
    try:
        conn.execute(
            """
            INSERT INTO knowledge_docs
              (tenant_id, doc_id, kb_id, filename, mime, size, sha256, status,
               storage_key, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?, ?)
            """,
            (tenant_id, doc_id, kb_id, filename, mime, raw_size, sha,
             f"kb/{kb_id}/{doc_id}", now, now),
        )
    except sqlite3.IntegrityError as exc:
        existing = conn.execute(
            "SELECT doc_id, filename FROM knowledge_docs WHERE kb_id = ? AND sha256 = ?",
            (kb_id, sha),
        ).fetchone()
        raise AppError(
            "CONFLICT",
            details={"reason": "duplicate document", "sha256": sha[:12],
                     "existingDocId": existing[0] if existing else None},
        ) from exc
    chunks = chunk_markdown(text)
    for chunk in chunks:
        conn.execute(
            """
            INSERT INTO knowledge_chunks
              (tenant_id, chunk_id, doc_id, kb_id, idx, content, token_count,
               heading_path, char_start, char_end)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (tenant_id, "kc_" + secrets.token_hex(8), doc_id, kb_id, chunk.idx,
             chunk.content, estimate_tokens(chunk.content), chunk.heading_path,
             chunk.char_start, chunk.char_end),
        )
    conn.execute(
        "UPDATE knowledge_docs SET chunk_count = ? WHERE doc_id = ?",
        (len(chunks), doc_id),
    )
    from polyopus.domains.documents import service as document_service

    document = document_service.ensure_document(
        conn, tenant_id=tenant_id, sha256=sha, size=raw_size,
        mime=mime, filename=filename,
    )
    document_service.link_reference(
        conn, tenant_id=tenant_id,
        document_id=str(document["documentId"]),
        kind="knowledge", view_id=doc_id,
        path=f"kb/{kb_id}", filename=filename,
        metadata={"kbId": kb_id, "status": "ready", "mime": mime},
    )
    conn.execute(
        "UPDATE knowledge_bases SET doc_count = doc_count + 1,"
        " chunk_count = chunk_count + ?, updated_at = ? WHERE kb_id = ?",
        (len(chunks), now, kb_id),
    )
    conn.commit()
    _reindex_kb(conn, kb_id)
    _schedule_embedding_job(
        conn, tenant_id=tenant_id, kb_id=kb_id, doc_id=doc_id, kind="embed",
    )
    return doc_id


def ingest_markdown(
    conn: sqlite3.Connection, kb_id: str, filename: str, markdown: str,
    *, tenant_id: str = TENANT,
) -> str:
    """Deterministic md pipeline: chunk -> rows -> reindex per KB."""
    raw = markdown.encode("utf-8")
    return _ingest_text(
        conn, kb_id, filename, markdown, mime="text/markdown",
        raw_size=len(raw), sha=hashlib.sha256(raw).hexdigest(),
        tenant_id=tenant_id,
    )


def ingest_document(
    conn: sqlite3.Connection, kb_id: str, filename: str, *,
    content: str | None = None,
    content_base64: str | None = None,
    tenant_id: str = TENANT,
    settings: Settings | None = None,
) -> str:
    """Extract text from md/txt/pdf/docx and ingest it as knowledge chunks."""
    try:
        parsed = extract.parse_document(
            filename, content=content, content_base64=content_base64,
            settings=settings,
        )
    except AppError as exc:
        details = exc.details if isinstance(exc.details, dict) else {}
        if details.get("errorCode") == "RESOURCE":
            _record_failed_doc(
                conn, kb_id, filename,
                content=content, content_base64=content_base64,
                tenant_id=tenant_id,
            )
        raise
    return _ingest_text(
        conn, kb_id, filename, parsed.text, mime=parsed.mime,
        raw_size=parsed.size, sha=parsed.sha256, tenant_id=tenant_id,
    )


def _record_failed_doc(
    conn: sqlite3.Connection,
    kb_id: str,
    filename: str,
    *,
    content: str | None,
    content_base64: str | None,
    tenant_id: str,
) -> None:
    """Persist failed(RESOURCE) so the document is visible and never half-ingested."""
    _kb(conn, kb_id, tenant_id)
    if content is not None:
        raw = content.encode("utf-8")
    elif content_base64:
        try:
            raw = base64.b64decode(content_base64, validate=True)
        except Exception:  # noqa: BLE001
            raw = b""
    else:
        raw = b""
    suffix = Path(filename).suffix.lower()
    mime = {
        ".md": "text/markdown", ".markdown": "text/markdown",
        ".txt": "text/plain", ".pdf": "application/pdf",
        ".docx": (
            "application/vnd.openxmlformats-officedocument"
            ".wordprocessingml.document"
        ),
    }.get(suffix, "application/octet-stream")
    now = int(time.time())
    sha = hashlib.sha256(raw).hexdigest()
    doc_id = "kd_" + secrets.token_hex(8)
    try:
        conn.execute(
            "INSERT INTO knowledge_docs"
            " (tenant_id, doc_id, kb_id, filename, mime, size, sha256, status,"
            "  error_code, storage_key, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'failed', 'RESOURCE', ?, ?, ?)",
            (
                tenant_id, doc_id, kb_id, filename, mime, len(raw), sha,
                f"kb/{kb_id}/{doc_id}", now, now,
            ),
        )
    except sqlite3.IntegrityError:
        conn.rollback()
        return
    from polyopus.domains.documents import service as document_service

    document = document_service.ensure_document(
        conn, tenant_id=tenant_id, sha256=sha, size=len(raw),
        mime=mime, filename=filename,
    )
    document_service.link_reference(
        conn, tenant_id=tenant_id,
        document_id=str(document["documentId"]),
        kind="knowledge", view_id=doc_id,
        path=f"kb/{kb_id}", filename=filename,
        metadata={"kbId": kb_id, "status": "failed", "mime": mime},
    )
    conn.commit()


# ---- documents ---------------------------------------------------------------


def _doc_view(
    row: sqlite3.Row, *, document_id: str = "",
) -> dict[str, Any]:
    out = {
        "id": row["doc_id"],
        "docId": row["doc_id"],
        "kbId": row["kb_id"],
        "filename": row["filename"],
        "mime": row["mime"],
        "size": int(row["size"]),
        "sha256": row["sha256"],
        "status": row["status"],
        "errorCode": row["error_code"],
        "chunkCount": int(row["chunk_count"]),
        "createdAt": row["created_at"],
    }
    if document_id:
        out["documentId"] = document_id
    return out


def _document_id(
    conn: sqlite3.Connection, tenant_id: str, doc_id: str,
) -> str:
    from polyopus.domains.documents import service as document_service

    return document_service.document_id_for_view(
        conn, tenant_id=tenant_id, kind="knowledge", view_id=doc_id,
    )


def _doc(
    conn: sqlite3.Connection, doc_id: str, tenant_id: str = TENANT,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM knowledge_docs WHERE tenant_id = ? AND doc_id = ?"
        " AND deleted_at IS NULL", (tenant_id, doc_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"docId": doc_id})
    return row  # type: ignore[no-any-return]


def list_docs(
    conn: sqlite3.Connection, kb_id: str, *,
    tenant_id: str = TENANT,
    q: str | None = None,
    folder: str | None = None,
) -> list[dict[str, Any]]:
    _kb(conn, kb_id, tenant_id)
    sql = ("SELECT * FROM knowledge_docs WHERE tenant_id = ? AND kb_id = ?"
           " AND deleted_at IS NULL")
    params: list[object] = [tenant_id, kb_id]
    if q:
        sql += " AND filename LIKE ?"
        params.append(f"%{q}%")
    if folder:
        sql += " AND folder = ?"
        params.append(folder)
    sql += " ORDER BY created_at DESC LIMIT 500"
    return [
        _doc_view(
            row,
            document_id=_document_id(
                conn, tenant_id, str(row["doc_id"]),
            ),
        )
        for row in conn.execute(sql, params).fetchall()
    ]


def get_doc(
    conn: sqlite3.Connection, doc_id: str, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    return _doc_view(
        _doc(conn, doc_id, tenant_id),
        document_id=_document_id(conn, tenant_id, doc_id),
    )


def preview_doc(
    conn: sqlite3.Connection, doc_id: str, *,
    tenant_id: str = TENANT, limit: int = 5, chunk_id: str | None = None,
) -> dict[str, Any]:
    """First chunks of a document, or — when ``chunk_id`` is given — the
    window starting at that chunk, with ``anchorChunkId``/``anchorIdx``
    naming it so a citation can be highlighted. A chunk that no longer
    exists (the document was reindexed) falls back to the top of the
    document rather than failing."""
    row = _doc(conn, doc_id, tenant_id)
    cap = max(1, min(limit, 50))
    offset = 0
    anchor_idx: int | None = None
    if chunk_id:
        target = conn.execute(
            "SELECT idx FROM knowledge_chunks WHERE tenant_id = ?"
            " AND doc_id = ? AND chunk_id = ?",
            (tenant_id, doc_id, chunk_id),
        ).fetchone()
        if target is not None:
            anchor_idx = int(target["idx"])
            offset = anchor_idx
    chunks = conn.execute(
        "SELECT chunk_id, idx, heading_path, content, char_start, char_end"
        " FROM knowledge_chunks WHERE tenant_id = ? AND doc_id = ? AND idx >= ?"
        " ORDER BY idx LIMIT ?",
        (tenant_id, doc_id, offset, cap),
    ).fetchall()
    return {
        "doc": _doc_view(
            row, document_id=_document_id(conn, tenant_id, doc_id),
        ),
        "anchorChunkId": chunk_id if anchor_idx is not None else None,
        "anchorIdx": anchor_idx,
        "chunks": [
            {
                "chunkId": chunk["chunk_id"],
                "idx": int(chunk["idx"]),
                "heading": chunk["heading_path"],
                "content": chunk["content"],
                "span": [chunk["char_start"], chunk["char_end"]],
            }
            for chunk in chunks
        ],
    }


def delete_doc(
    conn: sqlite3.Connection, doc_id: str, *, tenant_id: str = TENANT,
) -> None:
    row = _doc(conn, doc_id, tenant_id)
    now = int(time.time())
    conn.execute(
        "UPDATE knowledge_docs SET deleted_at = ?, updated_at = ?"
        " WHERE tenant_id = ? AND doc_id = ?", (now, now, tenant_id, doc_id),
    )
    conn.execute(
        "UPDATE knowledge_bases SET doc_count = ("
        " SELECT count(*) FROM knowledge_docs WHERE kb_id = ?"
        " AND deleted_at IS NULL AND status = 'ready'),"
        " chunk_count = (SELECT COALESCE(SUM(chunk_count), 0) FROM knowledge_docs"
        " WHERE kb_id = ? AND deleted_at IS NULL AND status = 'ready'),"
        " updated_at = ? WHERE tenant_id = ? AND kb_id = ?",
        (str(row["kb_id"]), str(row["kb_id"]), now, tenant_id, str(row["kb_id"])),
    )
    from polyopus.domains.documents import service as document_service

    document_service.unlink_reference(
        conn, tenant_id=tenant_id, kind="knowledge", view_id=doc_id,
    )
    conn.commit()
    _reindex_kb(conn, str(row["kb_id"]))


def reindex_doc(
    conn: sqlite3.Connection, doc_id: str, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    row = _doc(conn, doc_id, tenant_id)
    kb_id = str(row["kb_id"])
    _reindex_kb(conn, kb_id)
    _schedule_embedding_job(
        conn, tenant_id=tenant_id, kb_id=kb_id, doc_id=doc_id, kind="embed",
    )
    return _doc_view(
        row, document_id=_document_id(conn, tenant_id, doc_id),
    )


def reindex_all(
    conn: sqlite3.Connection, kb_id: str, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    _kb(conn, kb_id, tenant_id)
    _reindex_kb(conn, kb_id)
    _schedule_embedding_job(
        conn, tenant_id=tenant_id, kb_id=kb_id, doc_id="", kind="rebuild",
    )
    return get_kb(conn, kb_id, tenant_id=tenant_id)


# ---- retrieval ----------------------------------------------------------------

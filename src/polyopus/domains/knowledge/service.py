"""Knowledge: ingest -> structure-aware chunks -> FTS5 retrieval (W11 batch 2).

docs/03 §7 SQLite path: chunk by heading hierarchy (400-800 tokens CJK-aware,
10-15% overlap), BM25 via a runtime FTS5 index (a derived index, not schema
truth, so it never enters docs/31), citations carry doc/heading/char span,
low confidence abstains instead of inventing, and a KB without ready docs
fails KB_NOT_READY instead of searching an empty index.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from polyopus.domains.knowledge import extract
from polyopus.platform.errors import AppError

TENANT = "default"

# docs/13 §3.2.1 CJK estimation: ~1.6 chars per token for Chinese
CHARS_PER_TOKEN = 1.6
TARGET_MIN_TOKENS = 400
TARGET_MAX_TOKENS = 800
OVERLAP_RATIO = 0.12  # spec: 10-15%
ABSTAIN_BM25 = -7.0  # measured: relevant hits -1..-5, irrelevant -> zero rows
TOP_K = 8

FTS_PREFIX = "kb_chunks_fts"


def fts_table(kb_id: str) -> str:
    """One FTS5 table PER KB: BM25's IDF is computed over the whole virtual
    table, so a shared index lets other KBs' chunks dilute this KB's scores
    (seen as false abstains once several KBs exist). kb ids are hex, safe
    as an identifier suffix."""
    return f"{FTS_PREFIX}_{kb_id}"


def _bigram_tokens(text: str) -> str:
    """CJK-aware lexical tokens: bigrams (plus singles) space-joined for FTS5.

    unicode61 does not segment CJK, so we tokenize ourselves. Runs are pulled
    by regex — whitespace splitting would keep "备份，保留" glued as one token.
    Punctuation is dropped, not treated as a word boundary.
    """
    tokens: list[str] = []
    for run in re.findall(r"[一-鿿]+|[A-Za-z0-9_.\-/]+", text):
        if re.match(r"[一-鿿]", run):
            if len(run) == 1:
                tokens.append(run)
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
        else:
            tokens.append(run.lower())
    return " ".join(tokens)


def _match_expression(query: str) -> str:
    """OR-joined quoted terms: recall over AND (FTS5 default is implicit AND)."""
    terms = _bigram_tokens(query).split()
    return " OR ".join(f'"{t}"' for t in terms[:16])


# ---- token estimation (docs/13 §3.2.1) ---------------------------------------


def estimate_tokens(text: str) -> int:
    """CJK ~1.6 chars/token; Latin/JSON ~3 chars/token."""
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    return int(cjk / CHARS_PER_TOKEN + (len(text) - cjk) / 3.0)


# ---- chunking: heading-aware, token-budgeted, overlapping --------------------


@dataclass(frozen=True)
class Chunk:
    idx: int
    content: str
    heading_path: str
    char_start: int
    char_end: int


def _split_sections(markdown: str) -> list[tuple[str, str, int]]:
    """Yield (heading_path, body, start_offset) honoring #-### levels."""
    sections: list[tuple[str, str, int]] = []
    heading_stack: list[str] = []
    current_heading = ""
    current_start = 0
    body_lines: list[str] = []

    def flush(next_start: int) -> None:
        if body_lines:
            sections.append((current_heading, "".join(body_lines), current_start))
        body_lines.clear()

    offset = 0
    for line in markdown.splitlines(keepends=True):
        match = re.match(r"^(#{1,3})\s+(.*)$", line.rstrip("\n"))
        if match:
            level = len(match.group(1))
            heading_stack = heading_stack[: level - 1]
            heading_stack.append(match.group(2).strip())
            flush(offset)
            current_heading = " / ".join(heading_stack)
            current_start = offset
        body_lines.append(line)
        offset += len(line)
    flush(offset)
    return sections


def chunk_markdown(markdown: str) -> list[Chunk]:
    """Split per section; oversized sections become overlapping windows."""
    max_chars = int(TARGET_MAX_TOKENS * CHARS_PER_TOKEN)
    overlap = int(max_chars * OVERLAP_RATIO)
    chunks: list[Chunk] = []

    for heading_path, body, start in _split_sections(markdown):
        text = body.strip()
        if not text:
            continue
        if len(text) <= max_chars:
            chunks.append(Chunk(len(chunks), text, heading_path,
                                start, start + len(text)))
            continue
        sentences = [s for s in re.split(r"(?<=[。！？!?.])\s*", text) if s]
        window: list[str] = []
        window_start = 0
        pos = 0
        for sentence in sentences:
            if window and sum(len(s) for s in window) + len(sentence) > max_chars:
                content = "".join(window)
                chunks.append(Chunk(len(chunks), content, heading_path,
                                    start + window_start,
                                    start + window_start + len(content)))
                tail = content[-overlap:]
                window = [tail] if tail else []
                window_start = pos - len(tail)
            window.append(sentence)
            pos += len(sentence)
        if window and "".join(window).strip():
            content = "".join(window)
            chunks.append(Chunk(len(chunks), content, heading_path,
                                start + window_start,
                                start + window_start + len(content)))
    return chunks


# ---- derived FTS index (runtime; rebuilds per KB on ingest) -------------------


def ensure_index(conn: sqlite3.Connection, kb_id: str) -> str:
    table = fts_table(kb_id)
    conn.execute(
        f"""
        CREATE VIRTUAL TABLE IF NOT EXISTS "{table}"
        USING fts5(content, kb_id UNINDEXED)
        """
    )
    conn.commit()
    return table


def _embedding_rows(
    conn: sqlite3.Connection, kb_id: str, tenant_id: str,
) -> int:
    """Refresh chunk vectors when an embedding service is configured."""
    from polyopus.domains.models import runtime

    rows = conn.execute(
        "SELECT id, content FROM knowledge_chunks WHERE kb_id = ?", (kb_id,)
    ).fetchall()
    if not rows:
        return 0
    try:
        embedded = runtime.embed_texts(
            conn, tenant_id, [str(row["content"]) for row in rows],
        )
    except Exception:  # noqa: BLE001 - lexical path remains available
        return 0
    if embedded is None:
        return 0
    vectors, _service = embedded
    for row, vector in zip(rows, vectors, strict=False):
        conn.execute(
            "UPDATE knowledge_chunks SET embedding_json = ? WHERE id = ?",
            (json.dumps(vector), int(row["id"])),
        )
    conn.commit()
    return len(rows)


def _reindex_kb(conn: sqlite3.Connection, kb_id: str) -> None:
    table = ensure_index(conn, kb_id)
    conn.execute(f'DELETE FROM "{table}" WHERE kb_id = ?', (kb_id,))
    for row in conn.execute(
        "SELECT id, content FROM knowledge_chunks WHERE kb_id = ?", (kb_id,)
    ).fetchall():
        # explicit rowid = knowledge_chunks.id: the search JOINs on f.rowid,
        # so auto-assigned rowids would silently point at the wrong chunk
        conn.execute(
            f'INSERT INTO "{table}"(rowid, content, kb_id) VALUES (?, ?, ?)',
            (int(row["id"]), _bigram_tokens(str(row["content"])), kb_id),
        )
    conn.commit()
    kb_row = conn.execute(
        "SELECT tenant_id FROM knowledge_bases WHERE kb_id = ?", (kb_id,),
    ).fetchone()
    tenant_id = str(kb_row["tenant_id"]) if kb_row is not None else TENANT
    _embedding_rows(conn, kb_id, tenant_id)


def resume_pending_jobs(conn: sqlite3.Connection) -> int:
    """Startup rule (docs/03 §7): processing docs are re-queued, never stuck."""
    cursor = conn.execute(
        "UPDATE knowledge_docs SET status = 'ready', error_code = NULL "
        "WHERE status = 'processing' AND deleted_at IS NULL"
    )
    conn.commit()
    return cursor.rowcount or 0


# ---- lifecycle ----------------------------------------------------------------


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
    table = ensure_index(conn, kb_id)
    conn.execute(f'DROP TABLE IF EXISTS "{table}"')
    conn.commit()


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
    conn.execute(
        "UPDATE knowledge_bases SET doc_count = doc_count + 1,"
        " chunk_count = chunk_count + ?, updated_at = ? WHERE kb_id = ?",
        (len(chunks), now, kb_id),
    )
    conn.commit()
    _reindex_kb(conn, kb_id)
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
) -> str:
    """Extract text from md/txt/pdf/docx and ingest it as knowledge chunks."""
    parsed = extract.parse_document(
        filename, content=content, content_base64=content_base64,
    )
    return _ingest_text(
        conn, kb_id, filename, parsed.text, mime=parsed.mime,
        raw_size=parsed.size, sha=parsed.sha256, tenant_id=tenant_id,
    )


# ---- documents ---------------------------------------------------------------


def _doc_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["doc_id"],
        "docId": row["doc_id"],
        "kbId": row["kb_id"],
        "filename": row["filename"],
        "mime": row["mime"],
        "size": int(row["size"]),
        "sha256": row["sha256"],
        "status": row["status"],
        "chunkCount": int(row["chunk_count"]),
        "createdAt": row["created_at"],
    }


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
    return [_doc_view(row) for row in conn.execute(sql, params).fetchall()]


def get_doc(
    conn: sqlite3.Connection, doc_id: str, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    return _doc_view(_doc(conn, doc_id, tenant_id))


def preview_doc(
    conn: sqlite3.Connection, doc_id: str, *,
    tenant_id: str = TENANT, limit: int = 5,
) -> dict[str, Any]:
    row = _doc(conn, doc_id, tenant_id)
    chunks = conn.execute(
        "SELECT idx, heading_path, content, char_start, char_end"
        " FROM knowledge_chunks WHERE tenant_id = ? AND doc_id = ?"
        " ORDER BY idx LIMIT ?", (tenant_id, doc_id, max(1, min(limit, 50))),
    ).fetchall()
    return {
        "doc": _doc_view(row),
        "chunks": [
            {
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
    conn.commit()
    _reindex_kb(conn, str(row["kb_id"]))


def reindex_doc(
    conn: sqlite3.Connection, doc_id: str, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    row = _doc(conn, doc_id, tenant_id)
    _reindex_kb(conn, str(row["kb_id"]))
    return _doc_view(row)


def reindex_all(
    conn: sqlite3.Connection, kb_id: str, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    _kb(conn, kb_id, tenant_id)
    _reindex_kb(conn, kb_id)
    return get_kb(conn, kb_id, tenant_id=tenant_id)


# ---- retrieval ----------------------------------------------------------------


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = sum(a * a for a in left) ** 0.5
    right_norm = sum(b * b for b in right) ** 0.5
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return float(dot / (left_norm * right_norm))


def _embedding_available(conn: sqlite3.Connection, tenant_id: str) -> bool:
    from polyopus.domains.models import runtime

    try:
        return runtime.embed_texts(conn, tenant_id, []) is not None
    except AppError:
        return False


def _vector_info(service: Any) -> dict[str, Any]:
    return {
        "provider": service.name,
        "serviceId": service.service_id,
        "model": service.model,
    }


def _vector_search(
    conn: sqlite3.Connection, kb_id: str, query: str, *,
    tenant_id: str, top_k: int,
) -> dict[str, Any] | None:
    """Embedding ranking; None when embeddings are unavailable/failed."""
    from polyopus.domains.models import runtime

    try:
        result = runtime.embed_texts(conn, tenant_id, [query])
    except AppError:
        return None
    if result is None:
        return None
    vectors, service = result
    query_vector = vectors[0]
    rows = conn.execute(
        """
        SELECT c.id, c.chunk_id, c.doc_id, c.idx, c.content, c.heading_path,
               c.char_start, c.char_end, c.embedding_json, d.filename
        FROM knowledge_chunks c
        JOIN knowledge_docs d ON d.doc_id = c.doc_id AND d.deleted_at IS NULL
        WHERE c.kb_id = ? AND c.tenant_id = ? AND d.status = 'ready'
        ORDER BY c.id
        """,
        (kb_id, tenant_id),
    ).fetchall()
    info = _vector_info(service)
    if not rows:
        return {
            "status": "abstain", "mode": "embedding", "embedding": info,
            "hits": [], "reason": "知识库中没有可检索的文档切片",
        }
    missing = [row for row in rows if not row["embedding_json"]]
    if missing:
        try:
            embedded = runtime.embed_texts(
                conn, tenant_id, [str(row["content"]) for row in missing],
            )
        except AppError:
            embedded = None
        if embedded is not None:
            for row, vector in zip(missing, embedded[0], strict=False):
                conn.execute(
                    "UPDATE knowledge_chunks SET embedding_json = ? WHERE id = ?",
                    (json.dumps(vector), int(row["id"])),
                )
            conn.commit()
    scored: list[tuple[float, Any]] = []
    for row in rows:
        if not row["embedding_json"]:
            continue
        try:
            chunk_vector = json.loads(str(row["embedding_json"]))
        except ValueError:
            continue
        if not isinstance(chunk_vector, list):
            continue
        score = _cosine(query_vector, [float(value) for value in chunk_vector])
        if score >= 0.15:
            scored.append((score, row))
    scored.sort(key=lambda item: item[0], reverse=True)
    if not scored:
        return {
            "status": "abstain", "mode": "embedding", "embedding": info,
            "hits": [], "reason": "向量检索没有命中高于阈值的片段",
        }
    return {
        "status": "ok",
        "mode": "embedding",
        "embedding": info,
        "hits": [
            {
                "chunkId": row["chunk_id"],
                "doc": row["filename"],
                "heading": row["heading_path"],
                "span": [row["char_start"], row["char_end"]],
                "score": round(score, 3),
                "content": str(row["content"])[:500],
            }
            for score, row in scored[:top_k]
        ],
    }


def _lexical_search(
    conn: sqlite3.Connection, kb: sqlite3.Row, kb_id: str, query: str,
    *, top_k: int,
) -> dict[str, Any]:
    kb_info = {"kbId": kb_id, "name": str(kb["name"])}
    table = ensure_index(conn, kb_id)
    rows = conn.execute(
        f"""
        SELECT c.chunk_id, c.doc_id, c.idx, c.content, c.heading_path,
               c.char_start, c.char_end, d.filename,
               bm25("{table}") AS score
        FROM "{table}" f
        JOIN knowledge_chunks c ON c.id = f.rowid
        JOIN knowledge_docs d ON d.doc_id = c.doc_id AND d.deleted_at IS NULL
        WHERE "{table}" MATCH ?
        ORDER BY score LIMIT ?
        """,
        (_match_expression(query), top_k),
    ).fetchall()

    if not rows or float(rows[0]["score"]) < ABSTAIN_BM25:
        return {
            "status": "abstain", "mode": "lexical", "kb": kb_info,
            "hits": [], "reason": "知识库中没有找到依据",
        }

    return {
        "status": "ok",
        "mode": "lexical",
        "kb": kb_info,
        "hits": [
            {
                "chunkId": r["chunk_id"],
                "doc": r["filename"],
                "heading": r["heading_path"],
                "span": [r["char_start"], r["char_end"]],
                "score": round(float(r["score"]), 3),
                "content": str(r["content"])[:500],
            }
            for r in rows
        ],
    }


def _fuse_rrf(
    lexical_hits: list[dict[str, Any]], vector_hits: list[dict[str, Any]],
    *, top_k: int, rank_constant: int = 60,
) -> list[dict[str, Any]]:
    """Reciprocal-rank fusion of lexical and embedding hit lists."""
    merged: dict[str, dict[str, Any]] = {}
    scores: dict[str, float] = {}
    for hits in (lexical_hits, vector_hits):
        for rank, hit in enumerate(hits, start=1):
            key = str(hit["chunkId"])
            merged.setdefault(key, dict(hit))
            scores[key] = scores.get(key, 0.0) + 1.0 / (rank_constant + rank)
    ordered = sorted(scores.items(), key=lambda item: item[1], reverse=True)[:top_k]
    if not ordered:
        return []
    best = ordered[0][1]
    fused: list[dict[str, Any]] = []
    for key, score in ordered:
        hit = dict(merged[key])
        hit["score"] = round(score / best, 3) if best else 0.0
        fused.append(hit)
    return fused


def retrieval_capabilities(
    conn: sqlite3.Connection, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    """Which retrieval modes this tenant can actually execute right now."""
    configured = _embedding_available(conn, tenant_id)
    return {
        "embeddingConfigured": configured,
        "modes": ["lexical", "dense", "hybrid"] if configured else ["lexical"],
        "defaultMode": "lexical",
        "notes": {
            "lexical": "FTS5 / BM25 关键词检索",
            "dense": "embedding 向量检索" if configured else "需要先在模型配置中启用 embedding 服务",
            "hybrid": "BM25 + 向量 RRF 融合" if configured else "需要先在模型配置中启用 embedding 服务",
        },
    }


def search(
    conn: sqlite3.Connection, kb_id: str, query: str, *,
    tenant_id: str = TENANT,
    top_k: int = TOP_K,
    mode: str = "auto",
) -> dict[str, Any]:
    """Lexical / dense / hybrid retrieval with citations; abstains below floor."""
    if mode not in ("auto", "lexical", "dense", "hybrid"):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "mode", "allowed": ["auto", "lexical", "dense", "hybrid"]},
        )
    kb = _kb(conn, kb_id, tenant_id)
    ready = conn.execute(
        "SELECT count(*) FROM knowledge_docs WHERE kb_id = ? AND status = 'ready' "
        "AND deleted_at IS NULL",
        (kb_id,),
    ).fetchone()[0]
    if not int(ready):
        raise AppError(
            "KB_NOT_READY", details={"kbId": kb_id, "reason": "no processed documents"}
        )
    kb_info = {"kbId": kb_id, "name": str(kb["name"])}

    if mode == "lexical":
        return _lexical_search(conn, kb, kb_id, query, top_k=top_k)

    if mode == "dense":
        if not _embedding_available(conn, tenant_id):
            raise AppError(
                "KB_PREREQUISITES_FAILED",
                details={"reason": "embedding_not_configured", "mode": "dense"},
            )
        vector_result = _vector_search(
            conn, kb_id, query, tenant_id=tenant_id, top_k=top_k,
        )
        if vector_result is None:
            raise AppError(
                "KB_SEARCH_FAILED",
                details={"reason": "embedding_failed", "mode": "dense"},
            )
        vector_result["kb"] = kb_info
        return vector_result

    if mode == "hybrid":
        lexical = _lexical_search(conn, kb, kb_id, query, top_k=top_k)
        if not _embedding_available(conn, tenant_id):
            lexical["fallback"] = "embedding_not_configured"
            return lexical
        vector_result = _vector_search(
            conn, kb_id, query, tenant_id=tenant_id, top_k=top_k,
        )
        if vector_result is None:
            lexical["fallback"] = "embedding_failed"
            return lexical
        lexical_hits = list(lexical.get("hits") or [])
        vector_hits = list(vector_result.get("hits") or [])
        fused = _fuse_rrf(lexical_hits, vector_hits, top_k=top_k)
        if not fused:
            return {
                "status": "abstain", "mode": "hybrid", "kb": kb_info,
                "hits": [], "reason": "知识库中没有找到依据",
                "components": {
                    "lexical": len(lexical_hits),
                    "embedding": len(vector_hits),
                },
            }
        return {
            "status": "ok",
            "mode": "hybrid",
            "kb": kb_info,
            "embedding": vector_result.get("embedding"),
            "components": {
                "lexical": len(lexical_hits),
                "embedding": len(vector_hits),
            },
            "hits": fused,
        }

    # auto: prefer embedding when it is configured and has hits, else BM25.
    vector_result = _vector_search(
        conn, kb_id, query, tenant_id=tenant_id, top_k=top_k,
    )
    if vector_result is not None and vector_result.get("status") == "ok":
        vector_result["kb"] = kb_info
        return vector_result
    lexical = _lexical_search(conn, kb, kb_id, query, top_k=top_k)
    if lexical.get("status") == "ok" or vector_result is None:
        return lexical
    vector_result["kb"] = kb_info
    return vector_result

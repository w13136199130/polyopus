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

from polyopus.config import Settings
from polyopus.domains.knowledge import extract, jobs, ocr, vector_index
from polyopus.domains.knowledge import rerank as rerank_module
from polyopus.platform.errors import AppError

TENANT = "default"

# docs/13 §3.2.1 CJK estimation: ~1.6 chars per token for Chinese
CHARS_PER_TOKEN = 1.6
TARGET_MIN_TOKENS = 400
TARGET_MAX_TOKENS = 800
OVERLAP_RATIO = 0.12  # spec: 10-15%
# FTS5 bm25() is negative: more negative = stronger match. Abstain only when
# the best hit is barely above zero (weak single-token overlap); zero rows also
# abstain. (The old `< -7` comparison rejected strong multi-term matches.)
ABSTAIN_BM25 = -0.75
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


def _reindex_lexical(conn: sqlite3.Connection, kb_id: str) -> None:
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


def _parse_vector(raw: object) -> list[float] | None:
    if not raw:
        return None
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError):
        return None
    if not isinstance(value, list) or not value:
        return None
    try:
        return [float(item) for item in value]
    except (TypeError, ValueError):
        return None


def _sync_vector_index(
    conn: sqlite3.Connection, kb_id: str, tenant_id: str,
) -> int:
    """Rebuild the derived sqlite-vec table from stored chunk vectors."""
    if not vector_index.available(conn):
        return 0
    kb_row = conn.execute(
        "SELECT embedding_dim FROM knowledge_bases"
        " WHERE tenant_id = ? AND kb_id = ? AND deleted_at IS NULL",
        (tenant_id, kb_id),
    ).fetchone()
    if kb_row is None:
        return 0
    rows = conn.execute(
        "SELECT c.id, c.embedding_json FROM knowledge_chunks c"
        " JOIN knowledge_docs d ON d.doc_id = c.doc_id"
        "   AND d.deleted_at IS NULL AND d.status = 'ready'"
        " WHERE c.tenant_id = ? AND c.kb_id = ?"
        "   AND c.embedding_json IS NOT NULL AND c.embedding_json != ''",
        (tenant_id, kb_id),
    ).fetchall()
    parsed: list[tuple[int, list[float]]] = []
    for row in rows:
        vector = _parse_vector(row["embedding_json"])
        if vector is not None:
            parsed.append((int(row["id"]), vector))
    dimension = int(kb_row["embedding_dim"]) if kb_row["embedding_dim"] else None
    if dimension is None:
        if not parsed:
            vector_index.drop_index(conn, kb_id)
            return 0
        dimension = len(parsed[0][1])
        conn.execute(
            "UPDATE knowledge_bases SET embedding_dim = ? WHERE tenant_id = ?"
            " AND kb_id = ?",
            (dimension, tenant_id, kb_id),
        )
        conn.commit()
    for chunk_rowid, vector in parsed:
        if len(vector) != dimension:
            raise AppError(
                "KB_PREREQUISITES_FAILED",
                details={
                    "reason": "embedding_dimension_mismatch",
                    "expected": dimension,
                    "actual": len(vector),
                    "chunkRowId": chunk_rowid,
                },
            )
    return vector_index.rebuild(
        conn, kb_id, dimension=dimension, vectors=parsed,
    )


def _reindex_kb(conn: sqlite3.Connection, kb_id: str) -> None:
    _reindex_lexical(conn, kb_id)
    kb_row = conn.execute(
        "SELECT tenant_id FROM knowledge_bases WHERE kb_id = ?", (kb_id,),
    ).fetchone()
    if kb_row is not None:
        _sync_vector_index(conn, kb_id, str(kb_row["tenant_id"]))


def _embedding_version(service: Any) -> str:
    from polyopus.domains.models import runtime

    strategy = runtime.embedding_strategy(service)
    return f"{strategy}:{service.service_id}:{service.model}"


def _apply_embedding_metadata(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    kb_id: str,
    service: Any,
    dimension: int,
    allow_dimension_change: bool,
) -> None:
    row = conn.execute(
        "SELECT embedding_model, embedding_dim, embedding_version"
        " FROM knowledge_bases WHERE tenant_id = ? AND kb_id = ?"
        " AND deleted_at IS NULL",
        (tenant_id, kb_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"kbId": kb_id})
    expected_dim = row["embedding_dim"]
    expected_model = str(row["embedding_model"] or "")
    version = _embedding_version(service)
    if expected_dim is not None and int(expected_dim) != dimension:
        if not allow_dimension_change:
            raise AppError(
                "KB_PREREQUISITES_FAILED",
                details={
                    "reason": "embedding_dimension_mismatch",
                    "expected": int(expected_dim),
                    "actual": dimension,
                },
            )
    if (
        expected_model
        and service.model
        and expected_model != service.model
        and not allow_dimension_change
    ):
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={
                "reason": "embedding_model_mismatch",
                "expected": expected_model,
                "actual": service.model,
            },
        )
    if (
        expected_dim is None
        or int(expected_dim) != dimension
        or expected_model != service.model
        or str(row["embedding_version"] or "") != version
    ):
        conn.execute(
            "UPDATE knowledge_bases SET embedding_model = ?,"
            " embedding_dim = ?, embedding_version = ?, updated_at = ?"
            " WHERE tenant_id = ? AND kb_id = ?",
            (service.model, dimension, version, int(time.time()),
             tenant_id, kb_id),
        )


def _embed_and_store_rows(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    kb_id: str,
    rows: list[sqlite3.Row],
    allow_dimension_change: bool = False,
) -> int:
    if not rows:
        return 0
    from polyopus.domains.models import runtime

    result = runtime.embed_texts(
        conn, tenant_id, [str(row["content"]) for row in rows],
    )
    if result is None:
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={"reason": "embedding_not_configured"},
        )
    vectors, service = result
    if not vectors:
        return 0
    dimensions = {len(vector) for vector in vectors}
    if len(dimensions) != 1 or 0 in dimensions:
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={
                "reason": "embedding_dimension_mismatch",
                "dimensions": sorted(dimensions),
            },
        )
    dimension = next(iter(dimensions))
    _apply_embedding_metadata(
        conn, tenant_id=tenant_id, kb_id=kb_id, service=service,
        dimension=dimension, allow_dimension_change=allow_dimension_change,
    )
    for row, vector in zip(rows, vectors, strict=True):
        conn.execute(
            "UPDATE knowledge_chunks SET embedding_json = ? WHERE id = ?",
            (json.dumps(vector), int(row["id"])),
        )
    conn.execute(
        "UPDATE knowledge_bases SET updated_at = ? WHERE tenant_id = ? AND kb_id = ?",
        (int(time.time()), tenant_id, kb_id),
    )
    conn.commit()
    return len(rows)


def _process_embedding_job(
    conn: sqlite3.Connection, job: dict[str, Any],
) -> None:
    kb_id = str(job["kbId"])
    row = conn.execute(
        "SELECT tenant_id FROM knowledge_bases"
        " WHERE kb_id = ? AND deleted_at IS NULL",
        (kb_id,),
    ).fetchone()
    if row is None:
        return
    tenant_id = str(row["tenant_id"])
    if str(job.get("kind")) == "rebuild":
        rows = conn.execute(
            "SELECT c.id, c.content FROM knowledge_chunks c"
            " JOIN knowledge_docs d ON d.doc_id = c.doc_id"
            "   AND d.deleted_at IS NULL AND d.status = 'ready'"
            " WHERE c.tenant_id = ? AND c.kb_id = ? ORDER BY c.id",
            (tenant_id, kb_id),
        ).fetchall()
        _embed_and_store_rows(
            conn, tenant_id=tenant_id, kb_id=kb_id, rows=list(rows),
            allow_dimension_change=True,
        )
    else:
        doc_id = str(job.get("docId") or "")
        doc = conn.execute(
            "SELECT 1 FROM knowledge_docs WHERE tenant_id = ? AND doc_id = ?"
            " AND deleted_at IS NULL AND status = 'ready'",
            (tenant_id, doc_id),
        ).fetchone()
        if doc is None:
            return
        rows = conn.execute(
            "SELECT id, content FROM knowledge_chunks"
            " WHERE tenant_id = ? AND kb_id = ? AND doc_id = ? ORDER BY id",
            (tenant_id, kb_id, doc_id),
        ).fetchall()
        _embed_and_store_rows(
            conn, tenant_id=tenant_id, kb_id=kb_id, rows=list(rows),
            allow_dimension_change=False,
        )
    _sync_vector_index(conn, kb_id, tenant_id)


def process_pending_jobs(
    conn: sqlite3.Connection, *,
    tenant_id: str | None = None,
    max_attempts_total: int = 100,
) -> dict[str, int]:
    return jobs.process_pending(
        conn, tenant_id=tenant_id, max_attempts_total=max_attempts_total,
        handler=_process_embedding_job,
    )


def _schedule_embedding_job(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    kb_id: str,
    doc_id: str = "",
    kind: str = "embed",
) -> str | None:
    if _embedding_service(conn, tenant_id) is None:
        return None
    job_id = jobs.enqueue(
        conn, tenant_id=tenant_id, kb_id=kb_id, doc_id=doc_id, kind=kind,
    )
    process_pending_jobs(conn, tenant_id=tenant_id)
    return job_id


def list_embedding_jobs(
    conn: sqlite3.Connection, tenant_id: str, kb_id: str,
) -> dict[str, Any]:
    return {
        "items": jobs.list_jobs(conn, tenant_id, kb_id=kb_id),
        "stats": jobs.queue_stats(conn, tenant_id, kb_id=kb_id),
    }


def retry_embedding_job(
    conn: sqlite3.Connection,
    tenant_id: str,
    kb_id: str,
    job_id: str,
) -> dict[str, Any]:
    job = jobs.get_job(conn, tenant_id, job_id)
    if str(job["kbId"]) != kb_id:
        raise AppError("NOT_FOUND", details={"jobId": job_id})
    jobs.retry_job(conn, tenant_id, job_id)
    if _embedding_service(conn, tenant_id) is not None:
        process_pending_jobs(conn, tenant_id=tenant_id)
    return jobs.get_job(conn, tenant_id, job_id)


def resume_pending_jobs(conn: sqlite3.Connection) -> int:
    """Startup rule (docs/03 §7): stuck docs/jobs are re-queued, never stuck."""
    cursor = conn.execute(
        "UPDATE knowledge_docs SET status = 'ready', error_code = NULL "
        "WHERE status = 'processing' AND deleted_at IS NULL"
    )
    resumed_jobs = jobs.resume_running(conn)
    conn.commit()
    return int(cursor.rowcount or 0) + resumed_jobs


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
    table = ensure_index(conn, kb_id)
    conn.execute(f'DROP TABLE IF EXISTS "{table}"')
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
    parsed = extract.parse_document(
        filename, content=content, content_base64=content_base64,
        settings=settings,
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
    kb_id = str(row["kb_id"])
    _reindex_kb(conn, kb_id)
    _schedule_embedding_job(
        conn, tenant_id=tenant_id, kb_id=kb_id, doc_id=doc_id, kind="embed",
    )
    return _doc_view(row)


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


def _embedding_service(
    conn: sqlite3.Connection, tenant_id: str,
) -> Any | None:
    from polyopus.domains.models import runtime

    return runtime.embedding_feature_state(conn, tenant_id)["service"]


def _embedding_available(conn: sqlite3.Connection, tenant_id: str) -> bool:
    return _embedding_service(conn, tenant_id) is not None


def _vector_info(service: Any) -> dict[str, Any]:
    from polyopus.domains.models import runtime

    strategy = runtime.embedding_strategy(service)
    return {
        "provider": service.name,
        "serviceId": service.service_id,
        "model": service.model,
        "strategy": strategy,
        "semantic": runtime.embedding_semantic(service),
    }


def _vector_search(
    conn: sqlite3.Connection, kb_id: str, query: str, *,
    tenant_id: str, top_k: int,
) -> dict[str, Any] | None:
    """Semantic KNN via sqlite-vec MATCH; None on provider failure."""
    from polyopus.domains.models import runtime

    try:
        result = runtime.embed_texts(conn, tenant_id, [query])
    except AppError:
        return None
    if result is None:
        return None
    vectors, service = result
    if not vectors:
        return None
    query_vector = vectors[0]
    info = _vector_info(service)
    info["dimension"] = len(query_vector)

    kb_row = conn.execute(
        "SELECT embedding_model, embedding_dim FROM knowledge_bases"
        " WHERE tenant_id = ? AND kb_id = ? AND deleted_at IS NULL",
        (tenant_id, kb_id),
    ).fetchone()
    if kb_row is None:
        raise AppError("NOT_FOUND", details={"kbId": kb_id})
    expected_dim = kb_row["embedding_dim"]
    if expected_dim is not None:
        if int(expected_dim) != len(query_vector):
            raise AppError(
                "KB_PREREQUISITES_FAILED",
                details={
                    "reason": "embedding_dimension_mismatch",
                    "expected": int(expected_dim),
                    "actual": len(query_vector),
                },
            )
        expected_model = str(kb_row["embedding_model"] or "")
        if expected_model and service.model and expected_model != service.model:
            raise AppError(
                "KB_PREREQUISITES_FAILED",
                details={
                    "reason": "embedding_model_mismatch",
                    "expected": expected_model,
                    "actual": service.model,
                },
            )

    chunk_count = int(conn.execute(
        "SELECT count(*) FROM knowledge_chunks c"
        " JOIN knowledge_docs d ON d.doc_id = c.doc_id"
        "   AND d.deleted_at IS NULL AND d.status = 'ready'"
        " WHERE c.tenant_id = ? AND c.kb_id = ?",
        (tenant_id, kb_id),
    ).fetchone()[0])
    if chunk_count == 0:
        return {
            "status": "abstain", "mode": "embedding", "embedding": info,
            "vectorBackend": "sqlite-vec",
            "hits": [], "reason": "知识库中没有可检索的文档切片",
        }

    missing = conn.execute(
        "SELECT c.id, c.content FROM knowledge_chunks c"
        " JOIN knowledge_docs d ON d.doc_id = c.doc_id"
        "   AND d.deleted_at IS NULL AND d.status = 'ready'"
        " WHERE c.tenant_id = ? AND c.kb_id = ?"
        "   AND (c.embedding_json IS NULL OR c.embedding_json = '')"
        " ORDER BY c.id",
        (tenant_id, kb_id),
    ).fetchall()
    if missing:
        try:
            _embed_and_store_rows(
                conn, tenant_id=tenant_id, kb_id=kb_id,
                rows=list(missing),
                allow_dimension_change=expected_dim is None,
            )
        except AppError as exc:
            reason = str((exc.details or {}).get("reason", ""))
            if reason in (
                "embedding_dimension_mismatch", "embedding_model_mismatch",
            ):
                raise
            return None
        kb_row = conn.execute(
            "SELECT embedding_dim FROM knowledge_bases"
            " WHERE tenant_id = ? AND kb_id = ?",
            (tenant_id, kb_id),
        ).fetchone()
        expected_dim = kb_row["embedding_dim"] if kb_row is not None else None
        if expected_dim is not None and int(expected_dim) != len(query_vector):
            raise AppError(
                "KB_PREREQUISITES_FAILED",
                details={
                    "reason": "embedding_dimension_mismatch",
                    "expected": int(expected_dim),
                    "actual": len(query_vector),
                },
            )

    backend = vector_index.backend_info(conn)
    if not backend.get("available"):
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={
                "reason": "vector_backend_unavailable",
                "detail": backend.get("detail", ""),
            },
        )
    if not vector_index.index_exists(conn, kb_id):
        _sync_vector_index(conn, kb_id, tenant_id)
    kb_row = conn.execute(
        "SELECT embedding_dim FROM knowledge_bases"
        " WHERE tenant_id = ? AND kb_id = ?",
        (tenant_id, kb_id),
    ).fetchone()
    expected_dim = kb_row["embedding_dim"] if kb_row is not None else None
    if expected_dim is not None and int(expected_dim) != len(query_vector):
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={
                "reason": "embedding_dimension_mismatch",
                "expected": int(expected_dim),
                "actual": len(query_vector),
            },
        )
    rows = vector_index.search(
        conn, kb_id, tenant_id, query_vector, top_k=top_k,
    )
    scored: list[tuple[float, Any]] = []
    for row in rows:
        score = 1.0 - float(row["distance"])
        if score >= 0.15:
            scored.append((score, row))
    scored.sort(key=lambda item: item[0], reverse=True)
    if not scored:
        return {
            "status": "abstain", "mode": "embedding", "embedding": info,
            "vectorBackend": "sqlite-vec",
            "hits": [], "reason": "向量检索没有命中高于阈值的片段",
        }
    return {
        "status": "ok",
        "mode": "embedding",
        "embedding": info,
        "vectorBackend": "sqlite-vec",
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

    if not rows:
        return {
            "status": "abstain", "mode": "lexical", "kb": kb_info,
            "hits": [], "reason": "知识库中没有找到依据",
        }
    if float(rows[0]["score"]) > ABSTAIN_BM25:
        # Tiny corpora can produce near-zero BM25 magnitudes even when most
        # query terms match, so a weak score only abstains when term coverage
        # in the top chunk is also low.
        query_chars = set(
            re.findall(r"[a-zA-Z0-9一-鿿]", query.lower())
        )
        content = str(rows[0]["content"]).lower()
        matched = sum(1 for char in query_chars if char in content)
        coverage = matched / max(1, len(query_chars))
        if coverage < 0.5:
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
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Which retrieval modes this tenant can actually execute right now."""
    from polyopus.domains.models import runtime

    state = runtime.embedding_feature_state(conn, tenant_id)
    service = state["service"]
    configured = service is not None
    strategy = runtime.embedding_strategy(service) if service is not None else None
    semantic = bool(service is not None and runtime.embedding_semantic(service))
    backend = vector_index.backend_info(conn)
    checks: list[dict[str, Any]] = [
        {
            "id": "feature_enabled",
            "ok": bool(state["featureEnabled"]),
            "detail": (
                "embedding 功能已开启" if state["featureEnabled"]
                else "模型配置中未开启 embedding 功能"
            ),
        },
        {
            "id": "embedding_service",
            "ok": configured,
            "detail": (
                f"{service.name} / {service.model}" if service is not None
                else str(state.get("reason") or "embedding 服务未就绪")
            ),
        },
    ]
    if service is not None:
        checks.extend(runtime.embedding_prerequisites(service))
    checks.append({
        "id": "vector_backend",
        "ok": bool(backend.get("available")),
        "detail": backend.get("detail") or "sqlite-vec",
    })
    prerequisites_ok = all(bool(check["ok"]) for check in checks)
    failed = [str(check["id"]) for check in checks if not check["ok"]]
    reason = (
        "embedding_not_configured" if not configured
        else (failed[0] if failed else None)
    )
    non_semantic = configured and strategy == "local-hash"
    dense_note = (
        "本地 token 哈希向量（local-hash，非语义）· sqlite-vec"
        if non_semantic else
        "embedding 向量检索（语义）· sqlite-vec" if configured else
        "需要先在模型配置中启用 embedding 服务"
    )
    hybrid_note = (
        "BM25 + 本地哈希向量 RRF（local-hash，非语义）· sqlite-vec"
        if non_semantic else
        "BM25 + 语义向量 RRF 融合 · sqlite-vec" if configured else
        "需要先在模型配置中启用 embedding 服务"
    )
    modes = (
        ["lexical", "dense", "hybrid"]
        if configured and prerequisites_ok else ["lexical"]
    )
    return {
        "featureEnabled": bool(state["featureEnabled"]),
        "prerequisitesOk": prerequisites_ok,
        "checks": checks,
        "reason": reason,
        "embeddingConfigured": configured,
        "embeddingStrategy": strategy,
        "embeddingSemantic": semantic,
        "embeddingProvider": service.name if service is not None else None,
        "embeddingModel": service.model if service is not None else None,
        "vectorBackend": {
            "engine": backend.get("engine", "sqlite-vec"),
            "available": bool(backend.get("available")),
            "version": backend.get("version"),
            "detail": backend.get("detail"),
        },
        "modes": modes,
        "defaultMode": "lexical",
        "notes": {
            "lexical": "FTS5 / BM25 关键词检索",
            "dense": dense_note,
            "hybrid": hybrid_note,
        },
        "ocr": ocr.backend_status(settings),
        "rerank": rerank_module.rerank_status(settings),
    }


def _apply_rerank(
    result: dict[str, Any], query: str, *, top_k: int, enabled: bool,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Apply optional rerank after the retrieval gate; lexical stays fallback."""
    if not enabled:
        return result
    hits = list(result.get("hits") or [])
    if not hits:
        result["rerank"] = {
            "enabled": True,
            "applied": False,
            "reason": "no_candidates",
            "fallback": "original",
        }
        return result
    reordered, info = rerank_module.rerank_hits(
        query, hits, top_k=top_k, settings=settings,
    )
    result["hits"] = reordered
    result["rerank"] = info
    if info.get("applied"):
        result["reranked"] = True
    elif result.get("status") == "ok":
        result["fallback"] = info.get("reason") or "rerank_failed"
    return result


def search(
    conn: sqlite3.Connection, kb_id: str, query: str, *,
    tenant_id: str = TENANT,
    top_k: int = TOP_K,
    mode: str = "auto",
    rerank_enabled: bool | None = None,
    rerank: bool | None = None,
    settings: Settings | None = None,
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
    requested = rerank if rerank is not None else rerank_enabled
    use_rerank = (
        rerank_module.is_configured(settings)
        if requested is None else requested
    )
    candidate_k = min(50, max(top_k, top_k * 3)) if use_rerank else top_k

    if mode == "lexical":
        result = _lexical_search(conn, kb, kb_id, query, top_k=candidate_k)
        return _apply_rerank(result, query, top_k=top_k, enabled=use_rerank, settings=settings)

    if mode == "dense":
        caps = retrieval_capabilities(conn, tenant_id=tenant_id)
        if not caps["embeddingConfigured"]:
            raise AppError(
                "KB_PREREQUISITES_FAILED",
                details={"reason": "embedding_not_configured", "mode": "dense"},
            )
        if not caps["prerequisitesOk"]:
            raise AppError(
                "KB_PREREQUISITES_FAILED",
                details={
                    "reason": caps.get("reason") or "prerequisites_failed",
                    "mode": "dense",
                    "checks": caps.get("checks", []),
                },
            )
        vector_result = _vector_search(
            conn, kb_id, query, tenant_id=tenant_id, top_k=candidate_k,
        )
        if vector_result is None:
            raise AppError(
                "KB_SEARCH_FAILED",
                details={"reason": "embedding_failed", "mode": "dense"},
            )
        vector_result["kb"] = kb_info
        return _apply_rerank(vector_result, query, top_k=top_k, enabled=use_rerank, settings=settings)

    if mode == "hybrid":
        lexical = _lexical_search(conn, kb, kb_id, query, top_k=candidate_k)
        caps = retrieval_capabilities(conn, tenant_id=tenant_id)
        if not caps["embeddingConfigured"]:
            lexical["fallback"] = "embedding_not_configured"
            return _apply_rerank(lexical, query, top_k=top_k, enabled=use_rerank, settings=settings)
        if not caps["prerequisitesOk"]:
            lexical["fallback"] = str(caps.get("reason") or "prerequisites_failed")
            return _apply_rerank(lexical, query, top_k=top_k, enabled=use_rerank, settings=settings)
        vector_result = _vector_search(
            conn, kb_id, query, tenant_id=tenant_id, top_k=candidate_k,
        )
        if vector_result is None:
            lexical["fallback"] = "embedding_failed"
            return _apply_rerank(lexical, query, top_k=top_k, enabled=use_rerank, settings=settings)
        lexical_hits = list(lexical.get("hits") or [])
        vector_hits = list(vector_result.get("hits") or [])
        fused = _fuse_rrf(lexical_hits, vector_hits, top_k=candidate_k)
        if not fused:
            return {
                "status": "abstain", "mode": "hybrid", "kb": kb_info,
                "hits": [], "reason": "知识库中没有找到依据",
                "components": {
                    "lexical": len(lexical_hits),
                    "embedding": len(vector_hits),
                },
            }
        merged = {
            "status": "ok",
            "mode": "hybrid",
            "kb": kb_info,
            "embedding": vector_result.get("embedding"),
            "vectorBackend": vector_result.get("vectorBackend"),
            "components": {
                "lexical": len(lexical_hits),
                "embedding": len(vector_hits),
            },
            "hits": fused,
        }
        return _apply_rerank(merged, query, top_k=top_k, enabled=use_rerank, settings=settings)

    # auto: prefer a semantic embedding only. local-hash is a lexical-ish
    # test aid, so auto keeps BM25; explicit dense/hybrid remain available
    # and carry their non-semantic marker in the response.
    from polyopus.domains.models import runtime

    service = _embedding_service(conn, tenant_id)
    auto_vector: dict[str, Any] | None = None
    if service is not None and runtime.embedding_semantic(service):
        auto_vector = _vector_search(
            conn, kb_id, query, tenant_id=tenant_id, top_k=candidate_k,
        )
        if auto_vector is not None and auto_vector.get("status") == "ok":
            auto_vector["kb"] = kb_info
            return _apply_rerank(
                auto_vector, query, top_k=top_k, enabled=use_rerank,
                settings=settings,
            )
    lexical = _lexical_search(conn, kb, kb_id, query, top_k=candidate_k)
    if lexical.get("status") == "ok" or auto_vector is None:
        return _apply_rerank(lexical, query, top_k=top_k, enabled=use_rerank, settings=settings)
    auto_vector["kb"] = kb_info
    return _apply_rerank(auto_vector, query, top_k=top_k, enabled=use_rerank, settings=settings)

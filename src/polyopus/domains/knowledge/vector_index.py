"""Derived sqlite-vec vector index for knowledge chunks (D-04).

Vectors are stored in per-KB ``vec0`` virtual tables and queried with
``embedding MATCH ? AND k = ?`` — retrieval never scans all chunk vectors in
Python. ``knowledge_chunks.embedding_json`` remains the portable truth for
backup/export and tenant data jobs; the vec0 table is rebuildable.
"""

from __future__ import annotations

import json
import math
import sqlite3
import struct
import threading
from typing import Any

from polyopus.platform.db.dialect import POSTGRESQL, dialect_of_connection
from polyopus.platform.errors import AppError

VEC_PREFIX = "kb_vec"
_CACHE_LOCK = threading.Lock()
_BACKEND_CACHE: dict[str, Any] | None = None


def table_name(kb_id: str) -> str:
    return f"{VEC_PREFIX}_{kb_id}"


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _load_extension(conn: sqlite3.Connection) -> tuple[bool, str]:
    """Load sqlite-vec on this connection; returns (ok, detail)."""
    try:
        conn.execute("SELECT vec_version()").fetchone()
        return True, ""
    except sqlite3.Error:
        pass
    try:
        import sqlite_vec  # type: ignore[import-untyped]
    except ImportError:
        return False, "sqlite-vec 未安装"
    enabled = False
    try:
        conn.enable_load_extension(True)
        enabled = True
        sqlite_vec.load(conn)
        return True, ""
    except (sqlite3.Error, OSError, AttributeError) as exc:
        return False, str(exc)[:240]
    finally:
        if enabled:
            try:
                conn.enable_load_extension(False)
            except sqlite3.Error:
                pass


def backend_info(conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    """Report whether the vector backend can actually execute KNN queries."""
    if conn is not None and dialect_of_connection(conn) == POSTGRESQL:
        return _pg_backend_info(conn)
    global _BACKEND_CACHE
    with _CACHE_LOCK:
        cached = _BACKEND_CACHE
    if cached is not None and cached.get("available"):
        if conn is None:
            return dict(cached)
        ok, detail = _load_extension(conn)
        info = dict(cached)
        if not ok:
            info["available"] = False
            info["detail"] = detail or "sqlite-vec 加载失败"
        return info
    probe = conn
    own = False
    if probe is None:
        probe = sqlite3.connect(":memory:")
        own = True
    try:
        ok, detail = _load_extension(probe)
        version = None
        if ok:
            row = probe.execute("SELECT vec_version()").fetchone()
            version = str(row[0]) if row is not None else None
        info = {
            "engine": "sqlite-vec",
            "available": ok,
            "version": version,
            "detail": detail or (f"sqlite-vec {version}" if version else "sqlite-vec 就绪"),
        }
        with _CACHE_LOCK:
            _BACKEND_CACHE = dict(info)
        return info
    finally:
        if own:
            probe.close()


def _pg_backend_info(conn: Any) -> dict[str, Any]:
    """PostgreSQL uses pgvector when installed; otherwise bounded exact scan."""
    try:
        row = conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname = 'vector'",
        ).fetchone()
    except Exception as exc:  # noqa: BLE001 - metadata probe must not break recall
        return {
            "engine": "pg-exact",
            "available": True,
            "version": None,
            "detail": f"pgvector 探测失败，回退精确扫描: {exc}"[:240],
        }
    if row is not None:
        version = str(row[0]) if row[0] else None
        return {
            "engine": "pgvector",
            "available": True,
            "version": version,
            "detail": f"pgvector {version or 'ready'}",
        }
    return {
        "engine": "pg-exact",
        "available": True,
        "version": None,
        "detail": "pgvector 未安装，使用精确向量扫描（适合小规模/测试）",
    }


def _pg_vector_literal(vector: list[float]) -> str:
    _validate_vector(vector)
    return json.dumps([float(value) for value in vector], separators=(",", ":"))


def available(conn: sqlite3.Connection | None = None) -> bool:
    return bool(backend_info(conn).get("available"))


def _require_backend(conn: sqlite3.Connection) -> None:
    info = backend_info(conn)
    if not info.get("available"):
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={
                "reason": "vector_backend_unavailable",
                "backend": info.get("engine", "sqlite-vec"),
                "detail": info.get("detail", ""),
            },
        )


def _validate_vector(vector: list[float]) -> None:
    if not vector:
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={"reason": "embedding_empty"},
        )
    if any(not isinstance(value, (int, float)) or not math.isfinite(float(value))
           for value in vector):
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={"reason": "embedding_invalid_number"},
        )


def serialize(vector: list[float]) -> bytes:
    _validate_vector(vector)
    return struct.pack(f"<{len(vector)}f", *(float(value) for value in vector))


def drop_index(conn: sqlite3.Connection, kb_id: str) -> None:
    """Remove the derived vec table if the backend is available."""
    if dialect_of_connection(conn) == POSTGRESQL:
        if backend_info(conn).get("engine") == "pgvector":
            conn.execute(f"DROP TABLE IF EXISTS {_quote(table_name(kb_id))}")
            conn.commit()
        return
    ok, _detail = _load_extension(conn)
    if not ok:
        # If the virtual table module is not loaded SQLite cannot DROP it.
        return
    conn.execute(f"DROP TABLE IF EXISTS {_quote(table_name(kb_id))}")
    conn.commit()


def index_exists(conn: sqlite3.Connection, kb_id: str) -> bool:
    if dialect_of_connection(conn) == POSTGRESQL:
        if backend_info(conn).get("engine") != "pgvector":
            # Exact scan reads knowledge_chunks.embedding_json directly.
            return True
        row = conn.execute(
            "SELECT 1 FROM information_schema.tables"
            " WHERE table_schema = current_schema() AND table_name = ?",
            (table_name(kb_id),),
        ).fetchone()
        return row is not None
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name(kb_id),),
    ).fetchone()
    return row is not None


def rebuild(
    conn: sqlite3.Connection,
    kb_id: str,
    *,
    dimension: int,
    vectors: list[tuple[int, list[float]]],
) -> int:
    """Replace one KB's vec0 table atomically with the provided chunk rows."""
    if dimension <= 0:
        raise AppError(
            "KB_PREREQUISITES_FAILED",
            details={"reason": "embedding_dimension_invalid", "dimension": dimension},
        )
    _require_backend(conn)
    if dialect_of_connection(conn) == POSTGRESQL:
        validated: list[tuple[int, str]] = []
        for chunk_rowid, vector in vectors:
            if len(vector) != dimension:
                raise AppError(
                    "KB_PREREQUISITES_FAILED",
                    details={
                        "reason": "embedding_dimension_mismatch",
                        "expected": dimension,
                        "actual": len(vector),
                    },
                )
            validated.append((int(chunk_rowid), _pg_vector_literal(vector)))
        if backend_info(conn).get("engine") != "pgvector":
            # Exact-scan fallback keeps the portable embedding_json truth.
            return len(validated)
        name = _quote(table_name(kb_id))
        conn.execute(f"DROP TABLE IF EXISTS {name}")
        conn.execute(
            f"CREATE TABLE {name} ("
            f"chunk_id BIGINT PRIMARY KEY, embedding vector({int(dimension)}))"
        )
        if validated:
            conn.executemany(
                f"INSERT INTO {name}(chunk_id, embedding) VALUES (?, ?::vector)",
                validated,
            )
            try:
                conn.execute(
                    f"CREATE INDEX {_quote(table_name(kb_id) + '_hnsw')}"
                    f" ON {name} USING hnsw (embedding vector_cosine_ops)"
                )
            except Exception:  # noqa: BLE001 - optional index; exact table remains usable
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
        conn.commit()
        return len(validated)
    serialized: list[tuple[int, bytes]] = []
    for chunk_rowid, vector in vectors:
        if len(vector) != dimension:
            raise AppError(
                "KB_PREREQUISITES_FAILED",
                details={
                    "reason": "embedding_dimension_mismatch",
                    "expected": dimension,
                    "actual": len(vector),
                },
            )
        serialized.append((int(chunk_rowid), serialize(vector)))
    name = _quote(table_name(kb_id))
    conn.execute(f"DROP TABLE IF EXISTS {name}")
    conn.execute(
        f"CREATE VIRTUAL TABLE {name} USING vec0("
        f"embedding float[{int(dimension)}] distance_metric=cosine)"
    )
    if serialized:
        conn.executemany(
            f"INSERT INTO {name}(rowid, embedding) VALUES (?, ?)",
            serialized,
        )
    conn.commit()
    return len(serialized)


def _pg_exact_search(
    conn: Any,
    kb_id: str,
    tenant_id: str,
    query_vector: list[float],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    """Exact cosine scan over portable embedding_json when pgvector is absent."""
    rows = conn.execute(
        "SELECT c.id AS chunk_rowid, c.embedding_json, c.chunk_id, c.doc_id,"
        " c.idx, c.content, c.heading_path, c.char_start, c.char_end, d.filename"
        " FROM knowledge_chunks c"
        " JOIN knowledge_docs d ON d.doc_id = c.doc_id"
        "   AND d.deleted_at IS NULL AND d.status = 'ready'"
        " WHERE c.tenant_id = ? AND c.kb_id = ?"
        "   AND c.embedding_json IS NOT NULL AND c.embedding_json != ''",
        (tenant_id, kb_id),
    ).fetchall()
    q_norm = math.sqrt(sum(value * value for value in query_vector))
    scored: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        try:
            vector = [float(value) for value in json.loads(str(row["embedding_json"]))]
        except (TypeError, ValueError):
            continue
        if len(vector) != len(query_vector):
            continue
        dot = sum(a * b for a, b in zip(query_vector, vector, strict=True))
        norm = math.sqrt(sum(value * value for value in vector))
        if q_norm <= 0 or norm <= 0:
            continue
        distance = 1.0 - dot / (q_norm * norm)
        scored.append((distance, {
            "chunk_rowid": int(row["chunk_rowid"]),
            "distance": distance,
            "chunk_id": row["chunk_id"],
            "doc_id": row["doc_id"],
            "idx": row["idx"],
            "content": row["content"],
            "heading_path": row["heading_path"],
            "char_start": row["char_start"],
            "char_end": row["char_end"],
            "filename": row["filename"],
        }))
    scored.sort(key=lambda item: item[0])
    return [item[1] for item in scored[: max(1, int(limit))]]


def search(
    conn: sqlite3.Connection,
    kb_id: str,
    tenant_id: str,
    query_vector: list[float],
    *,
    top_k: int,
    candidate_k: int | None = None,
) -> list[sqlite3.Row] | list[dict[str, Any]]:
    """KNN query through vec0 MATCH or PostgreSQL pgvector/exact scan."""
    _require_backend(conn)
    _validate_vector(query_vector)
    k = max(1, int(candidate_k or max(20, min(50, int(top_k) * 4))))
    if dialect_of_connection(conn) == POSTGRESQL:
        engine = backend_info(conn).get("engine")
        if engine != "pgvector":
            return _pg_exact_search(
                conn, kb_id, tenant_id, query_vector, limit=k,
            )
        if not index_exists(conn, kb_id):
            raise AppError(
                "KB_SEARCH_FAILED",
                details={"reason": "vector_index_missing"},
            )
        name = _quote(table_name(kb_id))
        return conn.execute(
            "SELECT v.chunk_id AS chunk_rowid,"
            " (v.embedding <=> ?::vector) AS distance,"
            " c.chunk_id, c.doc_id, c.idx, c.content, c.heading_path,"
            " c.char_start, c.char_end, d.filename"
            f" FROM {name} v"
            " JOIN knowledge_chunks c ON c.id = v.chunk_id"
            " JOIN knowledge_docs d ON d.doc_id = c.doc_id AND d.deleted_at IS NULL"
            " WHERE d.tenant_id = ? AND c.kb_id = ?"
            " ORDER BY distance LIMIT ?",
            (_pg_vector_literal(query_vector), tenant_id, kb_id, k),
        ).fetchall()
    if not index_exists(conn, kb_id):
        raise AppError(
            "KB_SEARCH_FAILED",
            details={"reason": "vector_index_missing"},
        )
    name = _quote(table_name(kb_id))
    return conn.execute(
        "SELECT v.rowid AS chunk_rowid, v.distance AS distance,"
        " c.chunk_id, c.doc_id, c.idx, c.content, c.heading_path,"
        " c.char_start, c.char_end, d.filename"
        f" FROM {name} v"
        " JOIN knowledge_chunks c ON c.id = v.rowid"
        " JOIN knowledge_docs d ON d.doc_id = c.doc_id AND d.deleted_at IS NULL"
        " WHERE v.embedding MATCH ? AND k = ?"
        "   AND d.tenant_id = ? AND c.kb_id = ?"
        " ORDER BY v.distance LIMIT ?",
        (serialize(query_vector), k, tenant_id, kb_id, max(1, int(top_k))),
    ).fetchall()


__all__ = [
    "VEC_PREFIX",
    "available",
    "backend_info",
    "drop_index",
    "index_exists",
    "rebuild",
    "search",
    "serialize",
    "table_name",
]

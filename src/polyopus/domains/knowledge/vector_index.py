"""Derived sqlite-vec vector index for knowledge chunks (D-04).

Vectors are stored in per-KB ``vec0`` virtual tables and queried with
``embedding MATCH ? AND k = ?`` — retrieval never scans all chunk vectors in
Python. ``knowledge_chunks.embedding_json`` remains the portable truth for
backup/export and tenant data jobs; the vec0 table is rebuildable.
"""

from __future__ import annotations

import math
import sqlite3
import struct
import threading
from typing import Any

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
    """Report whether the vector backend can actually execute MATCH queries."""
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
    ok, _detail = _load_extension(conn)
    if not ok:
        # If the virtual table module is not loaded SQLite cannot DROP it.
        return
    conn.execute(f"DROP TABLE IF EXISTS {_quote(table_name(kb_id))}")
    conn.commit()


def index_exists(conn: sqlite3.Connection, kb_id: str) -> bool:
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


def search(
    conn: sqlite3.Connection,
    kb_id: str,
    tenant_id: str,
    query_vector: list[float],
    *,
    top_k: int,
    candidate_k: int | None = None,
) -> list[sqlite3.Row]:
    """KNN query through vec0 MATCH (no Python full-table cosine scan)."""
    _require_backend(conn)
    _validate_vector(query_vector)
    if not index_exists(conn, kb_id):
        raise AppError(
            "KB_SEARCH_FAILED",
            details={"reason": "vector_index_missing"},
        )
    k = max(1, int(candidate_k or max(20, min(50, int(top_k) * 4))))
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

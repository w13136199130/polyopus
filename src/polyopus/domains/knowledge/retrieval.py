"""Knowledge retrieval: lexical/vector/hybrid search, rerank gate, dense index (LV3-02 split)."""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from collections import OrderedDict
from typing import Any

from polyopus.config import Settings
from polyopus.domains.knowledge import ocr, vector_index
from polyopus.domains.knowledge import rerank as rerank_module
from polyopus.domains.knowledge.catalog import TENANT, _kb
from polyopus.domains.knowledge.chunking import (
    ABSTAIN_BM25,
    TOP_K,
    _match_expression,
    ensure_index,
    pg_match_expression,
)
from polyopus.domains.knowledge.embedding import (
    _embed_and_store_rows,
    _embedding_service,
    _sync_vector_index,
)
from polyopus.platform.db.dialect import POSTGRESQL, dialect_of_connection
from polyopus.platform.errors import AppError

QUERY_EMBED_CACHE_SIZE = 128
QUERY_EMBED_CACHE_TTL_SECONDS = 300.0
_QUERY_CACHE: OrderedDict[
    tuple[str, str, str, str], tuple[float, list[float]]
] = OrderedDict()
_QUERY_CACHE_LOCK = threading.Lock()


def clear_query_embedding_cache() -> None:
    with _QUERY_CACHE_LOCK:
        _QUERY_CACHE.clear()


def query_embedding_cache_info() -> dict[str, int]:
    with _QUERY_CACHE_LOCK:
        return {"size": len(_QUERY_CACHE), "maxSize": QUERY_EMBED_CACHE_SIZE}


def _cache_get(key: tuple[str, str, str, str]) -> list[float] | None:
    now = time.monotonic()
    with _QUERY_CACHE_LOCK:
        cached = _QUERY_CACHE.get(key)
        if cached is None:
            return None
        stamp, vector = cached
        if now - stamp > QUERY_EMBED_CACHE_TTL_SECONDS:
            _QUERY_CACHE.pop(key, None)
            return None
        _QUERY_CACHE.move_to_end(key)
        return list(vector)


def _cache_put(key: tuple[str, str, str, str], vector: list[float]) -> None:
    with _QUERY_CACHE_LOCK:
        _QUERY_CACHE[key] = (time.monotonic(), list(vector))
        _QUERY_CACHE.move_to_end(key)
        while len(_QUERY_CACHE) > QUERY_EMBED_CACHE_SIZE:
            _QUERY_CACHE.popitem(last=False)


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

    service = _embedding_service(conn, tenant_id)
    if service is None:
        return None
    kb_row = conn.execute(
        "SELECT embedding_model, embedding_dim FROM knowledge_bases"
        " WHERE tenant_id = ? AND kb_id = ? AND deleted_at IS NULL",
        (tenant_id, kb_id),
    ).fetchone()
    if kb_row is None:
        raise AppError("NOT_FOUND", details={"kbId": kb_id})
    expected_dim = kb_row["embedding_dim"]
    backend = vector_index.backend_info(conn)
    backend_engine = str(backend.get("engine") or "sqlite-vec")

    def _key(active: Any) -> tuple[str, str, str, str]:
        return (
            f"{tenant_id}|dim={expected_dim if expected_dim is not None else ''}"
            f"|url={getattr(active, 'base_url', '') or ''}",
            str(getattr(active, "service_id", "") or ""),
            str(getattr(active, "model", "") or ""),
            query,
        )

    query_vector = _cache_get(_key(service))
    if query_vector is None:
        try:
            result = runtime.embed_texts(conn, tenant_id, [query])
        except AppError:
            return None
        if result is None:
            return None
        vectors, actual_service = result
        if not vectors:
            return None
        service = actual_service
        query_vector = vectors[0]
        _cache_put(_key(service), query_vector)
    info = _vector_info(service)
    info["dimension"] = len(query_vector)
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
            "vectorBackend": backend_engine,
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
            "vectorBackend": backend_engine,
            "hits": [], "reason": "向量检索没有命中高于阈值的片段",
        }
    return {
        "status": "ok",
        "mode": "embedding",
        "embedding": info,
        "vectorBackend": backend_engine,
        "hits": [
            {
                "chunkId": row["chunk_id"],
                "docId": row["doc_id"],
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
    is_pg = dialect_of_connection(conn) == POSTGRESQL
    if is_pg:
        match_query = pg_match_expression(query)
        if not match_query:
            rows = []
        else:
            rows = conn.execute(
                """
                SELECT c.chunk_id, c.doc_id, c.idx, c.content, c.heading_path,
                       c.char_start, c.char_end, d.filename,
                       -ts_rank(to_tsvector('simple', COALESCE(c.tsv, '')), q) AS score
                FROM knowledge_chunks c
                JOIN knowledge_docs d ON d.doc_id = c.doc_id AND d.deleted_at IS NULL
                CROSS JOIN to_tsquery('simple', ?) q
                WHERE c.tenant_id = ? AND c.kb_id = ?
                  AND to_tsvector('simple', COALESCE(c.tsv, '')) @@ q
                ORDER BY score LIMIT ?
                """,
                (match_query, str(kb["tenant_id"]), kb_id, top_k),
            ).fetchall()
    else:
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
    if not is_pg and float(rows[0]["score"]) > ABSTAIN_BM25:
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
                "docId": r["doc_id"],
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
    backend_engine = str(backend.get("engine") or "sqlite-vec")
    is_pg = dialect_of_connection(conn) == POSTGRESQL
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
        "detail": backend.get("detail") or backend_engine,
    })
    prerequisites_ok = all(bool(check["ok"]) for check in checks)
    failed = [str(check["id"]) for check in checks if not check["ok"]]
    reason = (
        "embedding_not_configured" if not configured
        else (failed[0] if failed else None)
    )
    non_semantic = configured and strategy == "local-hash"
    dense_note = (
        f"本地 token 哈希向量（local-hash，非语义）· {backend_engine}"
        if non_semantic else
        f"embedding 向量检索（语义）· {backend_engine}" if configured else
        "需要先在模型配置中启用 embedding 服务"
    )
    hybrid_note = (
        f"BM25 + 本地哈希向量 RRF（local-hash，非语义）· {backend_engine}"
        if non_semantic else
        f"BM25 + 语义向量 RRF 融合 · {backend_engine}" if configured else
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
            "engine": backend_engine,
            "available": bool(backend.get("available")),
            "version": backend.get("version"),
            "detail": backend.get("detail"),
        },
        "modes": modes,
        "defaultMode": "lexical",
        "notes": {
            "lexical": (
                "PostgreSQL tsvector / GIN 关键词检索"
                if is_pg else "FTS5 / BM25 关键词检索"
            ),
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

from pathlib import Path


def replace(path: str, old: str, new: str) -> None:
    p = Path(path)
    s = p.read_text(encoding="utf-8")
    if old not in s:
        raise AssertionError((path, old[:80]))
    p.write_text(s.replace(old, new), encoding="utf-8")


# ---- atoms: scale budget constant ----
replace(
    "src/polyopus/domains/memory/atoms.py",
    '''MEMORY_EMBED_BACKFILL_LIMIT = 64
QUERY_EMBED_CACHE_SIZE = 128''',
    '''MEMORY_EMBED_BACKFILL_LIMIT = 64
MEMORY_RECALL_P95_BUDGET_MS = 250.0
QUERY_EMBED_CACHE_SIZE = 128''',
)

# ---- memory service: FTS5 trigram prefilter at scale + rerank + metadata ----
replace(
    "src/polyopus/domains/memory/service.py",
    '''from .atoms import (
    MEMORY_EMBED_BACKFILL_LIMIT as MEMORY_EMBED_BACKFILL_LIMIT,
)''',
    '''from .atoms import (
    MEMORY_EMBED_BACKFILL_LIMIT as MEMORY_EMBED_BACKFILL_LIMIT,
)
from .atoms import (
    MEMORY_RECALL_P95_BUDGET_MS as MEMORY_RECALL_P95_BUDGET_MS,
)''',
)
replace(
    "src/polyopus/domains/memory/service.py",
    '''        "queryEmbeddingCacheSize": QUERY_EMBED_CACHE_SIZE,
        "queryEmbeddingCacheTtlSeconds": QUERY_EMBED_CACHE_TTL_SECONDS,
    }''',
    '''        "queryEmbeddingCacheSize": QUERY_EMBED_CACHE_SIZE,
        "queryEmbeddingCacheTtlSeconds": QUERY_EMBED_CACHE_TTL_SECONDS,
        "recallP95BudgetMs": MEMORY_RECALL_P95_BUDGET_MS,
        "vectorIndex": "fts5-trigram+bounded-scan",
    }''',
)
replace(
    "src/polyopus/domains/memory/service.py",
    '''def retrieval_capabilities(
    conn: sqlite3.Connection, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    """Return the actual memory retrieval mode/weights for this tenant."""
    _service, _mode, info = _memory_retrieval_state(conn, tenant_id)
    return info''',
    '''def retrieval_capabilities(
    conn: sqlite3.Connection, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    """Return the actual memory retrieval mode/weights for this tenant."""
    from polyopus.domains.knowledge import rerank as rerank_module

    _service, _mode, info = _memory_retrieval_state(conn, tenant_id)
    info["rerank"] = rerank_module.rerank_status()
    return info''',
)

# insert FTS helpers before _recall_candidates
replace(
    "src/polyopus/domains/memory/service.py",
    '''def _recall_candidates(
    conn: sqlite3.Connection,
    tenant_id: str,
    agent_id: str,
    query: str,
    *,
    owner_id: str | None = None,
) -> list[sqlite3.Row]:
    """Load active recall candidates, bounding work for large atom stores.

    Below the threshold the exact legacy candidate set is used. Above it we
    apply stronger SQL filtering: keyword mode narrows by query LIKE terms;
    hybrid mode keeps lexical matches first and fills the bounded window with
    recent/high-confidence atoms so Python never scans an unbounded table.
    """
    base = (
        "SELECT * FROM memory_atoms WHERE tenant_id = ? "
        "AND agent_id IN (?, '*') "
        "AND status = 'active' AND (valid_to IS NULL OR valid_to > ?)"
    )
    params: list[object] = [tenant_id, agent_id, _now()]
    if owner_id:
        base += " AND owner_id = ?"
        params.append(owner_id)
    count = int(conn.execute(
        "SELECT count(*) FROM (" + base + ")", tuple(params),
    ).fetchone()[0])
    if count <= MEMORY_CANDIDATE_THRESHOLD:
        return list(conn.execute(
            base + " ORDER BY updated_at DESC, id DESC", tuple(params),
        ).fetchall())

    limit = MEMORY_CANDIDATE_LIMIT
    terms = _query_like_terms(query)
    rows_by_id: dict[str, sqlite3.Row] = {}

    def add_rows(statement: str, values: list[object]) -> None:
        for row in conn.execute(statement, tuple(values)).fetchall():
            key = str(row["atom_id"])
            if key not in rows_by_id and len(rows_by_id) < limit:
                rows_by_id[key] = row

    if terms:
        clauses = " OR ".join("text LIKE ?" for _ in terms)
        like_values = [f"%{term}%" for term in terms]
        add_rows(
            base + " AND (" + clauses + ")"
            " ORDER BY updated_at DESC, id DESC LIMIT ?",
            [*params, *like_values, limit],
        )
    _service, mode, _info = _memory_retrieval_state(conn, tenant_id)
    if mode == "hybrid" or not rows_by_id:
        remaining = max(1, limit - len(rows_by_id))
        add_rows(
            base + " ORDER BY updated_at DESC, confidence DESC, id DESC LIMIT ?",
            [*params, remaining],
        )
    return list(rows_by_id.values())''',
    '''MEMORY_FTS_TABLE = "memory_atoms_fts"


def _trigram_terms(query: str, limit: int = 16) -> list[str]:
    """3-char terms for SQLite FTS5 trigram MATCH (CJK-aware substrings)."""
    terms: list[str] = []
    for run in re.findall(r"[一-鿿A-Za-z0-9]+", _normalize(query)):
        if len(run) < 3:
            continue
        for index in range(len(run) - 2):
            term = run[index : index + 3]
            if term not in terms:
                terms.append(term)
            if len(terms) >= limit:
                return terms
    return terms


def _ensure_memory_fts(conn: sqlite3.Connection) -> bool:
    """Create the derived FTS5 trigram index + sync triggers once (SQLite)."""
    from polyopus.platform.db.dialect import SQLITE, dialect_of_connection

    if dialect_of_connection(conn) != SQLITE:
        return False
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (MEMORY_FTS_TABLE,),
        ).fetchone()
        created = exists is None
        if created:
            conn.execute(
                f"CREATE VIRTUAL TABLE {MEMORY_FTS_TABLE} USING fts5("
                "text, content='memory_atoms', content_rowid='id',"
                " tokenize='trigram')"
            )
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS memory_atoms_fts_ai"
            " AFTER INSERT ON memory_atoms BEGIN"
            f" INSERT INTO {MEMORY_FTS_TABLE}(rowid, text)"
            " VALUES (new.id, new.text); END"
        )
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS memory_atoms_fts_ad"
            " AFTER DELETE ON memory_atoms BEGIN"
            f" INSERT INTO {MEMORY_FTS_TABLE}({MEMORY_FTS_TABLE}, rowid, text)"
            " VALUES ('delete', old.id, old.text); END"
        )
        conn.execute(
            "CREATE TRIGGER IF NOT EXISTS memory_atoms_fts_au"
            " AFTER UPDATE OF text ON memory_atoms BEGIN"
            f" INSERT INTO {MEMORY_FTS_TABLE}({MEMORY_FTS_TABLE}, rowid, text)"
            " VALUES ('delete', old.id, old.text);"
            f" INSERT INTO {MEMORY_FTS_TABLE}(rowid, text)"
            " VALUES (new.id, new.text); END"
        )
        if created:
            conn.execute(
                f"INSERT INTO {MEMORY_FTS_TABLE}({MEMORY_FTS_TABLE})"
                " VALUES ('rebuild')"
            )
        conn.commit()
        return True
    except Exception:  # noqa: BLE001 - derived index must never break recall
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        return False


def _fts_candidates(
    conn: sqlite3.Connection,
    where: str,
    params: list[object],
    query: str,
    *,
    limit: int,
) -> list[sqlite3.Row] | None:
    terms = _trigram_terms(query)
    if not terms or not _ensure_memory_fts(conn):
        return None
    expression = " OR ".join(
        '"' + term.replace('"', '""') + '"' for term in terms
    )
    try:
        return list(conn.execute(
            f"SELECT m.* FROM {MEMORY_FTS_TABLE} f"
            " CROSS JOIN memory_atoms m ON m.id = f.rowid"
            f" WHERE {MEMORY_FTS_TABLE} MATCH ? AND " + where
            + " ORDER BY m.updated_at DESC, m.id DESC LIMIT ?",
            (expression, *params, limit),
        ).fetchall())
    except Exception:  # noqa: BLE001 - fallback to LIKE below
        return None


def _recall_candidates(
    conn: sqlite3.Connection,
    tenant_id: str,
    agent_id: str,
    query: str,
    *,
    owner_id: str | None = None,
) -> list[sqlite3.Row]:
    """Load active recall candidates, bounding work for large atom stores.

    Below the threshold the exact legacy candidate set is used. Above it we
    prefilter in SQL: FTS5 trigram MATCH when available (or LIKE fallback),
    then bounded recent/high-confidence fill so Python never scans an
    unbounded table.
    """
    where = (
        "m.tenant_id = ? AND m.agent_id IN (?, '*')"
        " AND m.status = 'active' AND (m.valid_to IS NULL OR m.valid_to > ?)"
    )
    params: list[object] = [tenant_id, agent_id, _now()]
    if owner_id:
        where += " AND m.owner_id = ?"
        params.append(owner_id)
    count = int(conn.execute(
        "SELECT count(*) FROM memory_atoms m WHERE " + where, tuple(params),
    ).fetchone()[0])
    if count <= MEMORY_CANDIDATE_THRESHOLD:
        return list(conn.execute(
            "SELECT m.* FROM memory_atoms m WHERE " + where
            + " ORDER BY m.updated_at DESC, m.id DESC",
            tuple(params),
        ).fetchall())

    limit = MEMORY_CANDIDATE_LIMIT
    terms = _query_like_terms(query)
    rows_by_id: dict[str, sqlite3.Row] = {}

    def add(rows: list[sqlite3.Row]) -> None:
        for row in rows:
            key = str(row["atom_id"])
            if key not in rows_by_id and len(rows_by_id) < limit:
                rows_by_id[key] = row

    fts_rows = _fts_candidates(conn, where, params, query, limit=limit)
    if fts_rows is not None:
        add(fts_rows)
    elif terms:
        clauses = " OR ".join("m.text LIKE ?" for _ in terms)
        like_values = [f"%{term}%" for term in terms]
        add(list(conn.execute(
            "SELECT m.* FROM memory_atoms m WHERE " + where
            + " AND (" + clauses + ")"
            + " ORDER BY m.updated_at DESC, m.id DESC LIMIT ?",
            (*params, *like_values, limit),
        ).fetchall()))
    _service, mode, _info = _memory_retrieval_state(conn, tenant_id)
    if mode == "hybrid" or not rows_by_id:
        remaining = max(1, limit - len(rows_by_id))
        add(list(conn.execute(
            "SELECT m.* FROM memory_atoms m WHERE " + where
            + " ORDER BY m.updated_at DESC, m.confidence DESC, m.id DESC"
            + " LIMIT ?",
            (*params, remaining),
        ).fetchall()))
    return list(rows_by_id.values())


def rerank_ranked(
    conn: sqlite3.Connection,
    tenant_id: str,
    query: str,
    ranked: list[dict[str, Any]],
    *,
    top_k: int,
    settings: Any = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Optional remote rerank over the top hybrid/keyword candidates."""
    from polyopus.domains.knowledge import rerank as rerank_module

    if not ranked:
        return [], {
            "enabled": rerank_module.is_configured(settings),
            "applied": False,
            "reason": "no_candidates",
            "fallback": "original",
        }
    pool_size = min(50, max(int(top_k) * 3, int(top_k)))
    pool = ranked[:pool_size]
    hits = [
        {"content": str(item["row"]["text"])[:2000], "idx": index}
        for index, item in enumerate(pool)
    ]
    reordered, info = rerank_module.rerank_hits(
        query, hits, top_k=max(1, min(int(top_k), len(pool))),
        settings=settings,
    )
    if not info.get("applied"):
        return ranked, info
    out: list[dict[str, Any]] = []
    chosen: set[int] = set()
    for hit in reordered:
        index = int(hit.get("idx", -1))
        if index < 0 or index >= len(pool) or index in chosen:
            continue
        chosen.add(index)
        item = dict(pool[index])
        score = round(float(hit.get("score") or 0.0), 4)
        item["score"] = score
        explanation = dict(item.get("explanation") or {})
        explanation["rerank"] = {"score": score, "model": info.get("model")}
        explanation["total"] = score
        item["explanation"] = explanation
        item["reranked"] = True
        out.append(item)
    remaining = [
        item for index, item in enumerate(pool) if index not in chosen
    ]
    return out + remaining + list(ranked[pool_size:]), info''',
)

# recall: optional rerank
replace(
    "src/polyopus/domains/memory/service.py",
    '''    max_chars: int | None = None,
    max_tokens: int | None = None,
) -> list[dict[str, Any]]:
    """Budgeted top-N active atoms; keyword or hybrid with explainable scores."""''',
    '''    max_chars: int | None = None,
    max_tokens: int | None = None,
    rerank: bool | None = None,
) -> list[dict[str, Any]]:
    """Budgeted top-N active atoms; keyword or hybrid with explainable scores."""''',
)
replace(
    "src/polyopus/domains/memory/service.py",
    '''    rows = _recall_candidates(
        conn, tenant_id, agent_id, query, owner_id=owner_id,
    )
    ranked = _rank_atoms(conn, tenant_id, query, rows, deadline=deadline)
    out: list[dict[str, Any]] = []''',
    '''    rows = _recall_candidates(
        conn, tenant_id, agent_id, query, owner_id=owner_id,
    )
    ranked = _rank_atoms(conn, tenant_id, query, rows, deadline=deadline)
    if rerank is None:
        from polyopus.domains.knowledge import rerank as rerank_module

        use_rerank = rerank_module.is_configured()
    else:
        use_rerank = bool(rerank)
    if use_rerank and ranked and (
        deadline is None or time.monotonic() < deadline
    ):
        ranked, _rerank_info = rerank_ranked(
            conn, tenant_id, query, ranked, top_k=top_n,
        )
    out: list[dict[str, Any]] = []''',
)

# ---- memory api: search_atoms_with_meta (+ rerank info) ----
replace(
    "src/polyopus/domains/memory/api.py",
    '''def search_atoms(
    conn: sqlite3.Connection, tenant_id: str, query: str, *,
    agent_id: str | None = None, owner_id: str | None = None, limit: int = 20,
) -> list[dict[str, Any]]:
    """Hybrid/keyword recall search with real, explainable scores (D-05)."""
    from polyopus.domains.memory import service as memory_service

    if not query.strip():
        return []
    retrieval = memory_service.retrieval_capabilities(
        conn, tenant_id=tenant_id,
    )''',
    '''def search_atoms_with_meta(
    conn: sqlite3.Connection, tenant_id: str, query: str, *,
    agent_id: str | None = None, owner_id: str | None = None, limit: int = 20,
    rerank: bool | None = None, settings: Any = None,
) -> dict[str, Any]:
    """Hybrid/keyword recall search plus optional rerank metadata."""
    from polyopus.domains.knowledge import rerank as rerank_module
    from polyopus.domains.memory import service as memory_service

    if not query.strip():
        return {
            "items": [],
            "rerank": {
                "enabled": rerank_module.is_configured(settings),
                "applied": False,
                "reason": "empty_query",
                "fallback": "original",
            },
        }
    retrieval = memory_service.retrieval_capabilities(
        conn, tenant_id=tenant_id,
    )''',
)
replace(
    "src/polyopus/domains/memory/api.py",
    '''    ranked = memory_service.hybrid_rank(
        conn, tenant_id, query, list(rows),
    )
    limit_n = max(1, min(limit, 50))
    out: list[dict[str, Any]] = []
    for item in ranked[:limit_n]:
        atom = _row_to_atom(item["row"])
        out.append({
            "atom": atom,
            "score": round(float(item["score"]), 4),
            "retrievalMode": item["retrievalMode"],
            "explanation": item["explanation"],
            "source": atom["source"],
            "evidence": atom["evidence"],
        })
    return out''',
    '''    ranked = memory_service.hybrid_rank(
        conn, tenant_id, query, list(rows),
    )
    limit_n = max(1, min(limit, 50))
    use_rerank = (
        rerank_module.is_configured(settings) if rerank is None
        else bool(rerank)
    )
    if use_rerank and ranked:
        ranked, rerank_info = memory_service.rerank_ranked(
            conn, tenant_id, query, ranked, top_k=limit_n,
            settings=settings,
        )
    else:
        rerank_info = {
            "enabled": bool(use_rerank),
            "applied": False,
            "reason": (
                "no_candidates" if use_rerank else "rerank_not_configured"
            ),
            "fallback": "original",
        }
    out: list[dict[str, Any]] = []
    for item in ranked[:limit_n]:
        atom = _row_to_atom(item["row"])
        entry: dict[str, Any] = {
            "atom": atom,
            "score": round(float(item["score"]), 4),
            "retrievalMode": item["retrievalMode"],
            "explanation": item["explanation"],
            "source": atom["source"],
            "evidence": atom["evidence"],
        }
        if item.get("reranked"):
            entry["reranked"] = True
        out.append(entry)
    return {"items": out, "rerank": rerank_info}


def search_atoms(
    conn: sqlite3.Connection, tenant_id: str, query: str, *,
    agent_id: str | None = None, owner_id: str | None = None, limit: int = 20,
) -> list[dict[str, Any]]:
    """Hybrid/keyword recall search with real, explainable scores (D-05)."""
    return search_atoms_with_meta(
        conn, tenant_id, query, agent_id=agent_id, owner_id=owner_id,
        limit=limit, rerank=False,
    )["items"]''',
)

# ---- memory router: rerank query + metadata ----
replace(
    "src/polyopus/api/routers/memory_api.py",
    '''def search_memories(
    q: str = Query(min_length=1),
    agent_id: str | None = Query(default=None, alias="agentId"),
    limit: int = Query(default=20, ge=1, le=50),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "query": q,
        "retrieval": memory_service.retrieval_capabilities(
            conn, tenant_id=user.tenant_id,
        ),
        "items": service.search_atoms(
            conn, user.tenant_id, q, agent_id=agent_id,
            owner_id=user.user_id, limit=limit,
        ),
    }''',
    '''def search_memories(
    q: str = Query(min_length=1),
    agent_id: str | None = Query(default=None, alias="agentId"),
    limit: int = Query(default=20, ge=1, le=50),
    rerank: bool | None = Query(default=None),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    result = service.search_atoms_with_meta(
        conn, user.tenant_id, q, agent_id=agent_id,
        owner_id=user.user_id, limit=limit, rerank=rerank,
    )
    return {
        "query": q,
        "retrieval": memory_service.retrieval_capabilities(
            conn, tenant_id=user.tenant_id,
        ),
        "rerank": result["rerank"],
        "items": result["items"],
    }''',
)

# ---- knowledge query embedding cache ----
replace(
    "src/polyopus/domains/knowledge/retrieval.py",
    '''import re
import sqlite3
from typing import Any''',
    '''import re
import sqlite3
import threading
import time
from collections import OrderedDict
from typing import Any''',
)
replace(
    "src/polyopus/domains/knowledge/retrieval.py",
    '''def _vector_info(service: Any) -> dict[str, Any]:''',
    '''QUERY_EMBED_CACHE_SIZE = 128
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


def _vector_info(service: Any) -> dict[str, Any]:''',
)
replace(
    "src/polyopus/domains/knowledge/retrieval.py",
    '''    from polyopus.domains.models import runtime

    try:
        result = runtime.embed_texts(conn, tenant_id, [query])
    except AppError:
        return None
    if result is None:
        return None
    vectors, service = result
    if not vectors:
        return None
    query_vector = vectors[0]''',
    '''    from polyopus.domains.models import runtime

    service = _embedding_service(conn, tenant_id)
    if service is None:
        return None
    cache_key = (
        tenant_id,
        str(getattr(service, "service_id", "") or ""),
        str(getattr(service, "model", "") or ""),
        query,
    )
    query_vector = _cache_get(cache_key)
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
        actual_key = (
            tenant_id,
            str(getattr(service, "service_id", "") or ""),
            str(getattr(service, "model", "") or ""),
            query,
        )
        _cache_put(actual_key, query_vector)''',
)

# ---- metrics / DLQ observability ----
replace(
    "src/polyopus/platform/observability/metrics.py",
    '''    "poly_jobs_dead_total", "poly_rate_limited_total",
    "poly_http_requests_total",
)''',
    '''    "poly_jobs_dead_total", "poly_rate_limited_total",
    "poly_http_requests_total", "poly_memory_extraction_failures_total",
)''',
)
replace(
    "src/polyopus/platform/observability/metrics.py",
    '''    "poly_sse_streams_active",
    "poly_process_info", "poly_process_start_time_seconds",
)''',
    '''    "poly_sse_streams_active",
    "poly_memory_extraction_jobs",
    "poly_memory_extraction_oldest_failed_seconds",
    "poly_process_info", "poly_process_start_time_seconds",
)''',
)
replace(
    "src/polyopus/platform/observability/metrics.py",
    '''def http_request(result: str) -> None:''',
    '''_MEMORY_EXTRACTION_REASONS = frozenset({
    "model_not_configured", "model_unavailable", "fake_model_unsupported",
    "provider_error", "invalid_json", "empty_output", "validation_failed",
})


def memory_extraction_failure(reason: str) -> None:
    safe = reason if reason in _MEMORY_EXTRACTION_REASONS else "other"
    counter("poly_memory_extraction_failures_total", reason=safe)


def http_request(result: str) -> None:''',
)
replace(
    "src/polyopus/domains/memory/extraction_jobs.py",
    '''from typing import Any, cast

STATUSES = ("failed", "running", "done")''',
    '''from typing import Any, cast

from polyopus.platform.observability import metrics

STATUSES = ("failed", "running", "done")''',
)
replace(
    "src/polyopus/domains/memory/extraction_jobs.py",
    '''            conn.commit()
            row = conn.execute(
                "SELECT * FROM memory_extraction_jobs WHERE id = ?",
                (int(existing["id"]),),
            ).fetchone()
            return _view(row) if row is not None else None''',
    '''            conn.commit()
            metrics.memory_extraction_failure(error_code)
            row = conn.execute(
                "SELECT * FROM memory_extraction_jobs WHERE id = ?",
                (int(existing["id"]),),
            ).fetchone()
            return _view(row) if row is not None else None''',
)
replace(
    "src/polyopus/domains/memory/extraction_jobs.py",
    '''        conn.commit()
        row = _row(conn, tenant_id, job_id)
        return _view(row) if row is not None else None''',
    '''        conn.commit()
        metrics.memory_extraction_failure(error_code)
        row = _row(conn, tenant_id, job_id)
        return _view(row) if row is not None else None''',
)
replace(
    "src/polyopus/domains/memory/extraction_jobs.py",
    '''    conn.execute(
        "UPDATE memory_extraction_jobs SET status = 'failed',"
        " attempts = attempts + 1, error_code = ?, error_detail = ?"
        " updated_at = ? WHERE tenant_id = ? AND job_id = ?",
        (error_code[:80], error_detail[:500], _now(), tenant_id, job_id),
    )
    conn.commit()
    return get_job(conn, tenant_id, job_id)''',
    '''    conn.execute(
        "UPDATE memory_extraction_jobs SET status = 'failed',"
        " attempts = attempts + 1, error_code = ?, error_detail = ?"
        " updated_at = ? WHERE tenant_id = ? AND job_id = ?",
        (error_code[:80], error_detail[:500], _now(), tenant_id, job_id),
    )
    conn.commit()
    metrics.memory_extraction_failure(error_code)
    return get_job(conn, tenant_id, job_id)''',
)

# slo stats + gauge sync
replace(
    "src/polyopus/platform/observability/slo.py",
    '''def _rate_limit_stats() -> dict[str, Any]:''',
    '''def _memory_extraction_stats(
    conn: sqlite3.Connection, now: int,
) -> dict[str, Any]:
    rows = _rows(
        conn,
        "SELECT status, updated_at FROM memory_extraction_jobs",
    )
    counts = {"failed": 0, "running": 0, "done": 0}
    oldest_failed = 0.0
    for row in rows:
        status = str(row["status"])
        if status in counts:
            counts[status] += 1
        if status == "failed" and row["updated_at"]:
            oldest_failed = max(
                oldest_failed,
                max(0.0, float(now - int(row["updated_at"]))),
            )
    return {
        **counts,
        "total": sum(counts.values()),
        "oldestFailedSeconds": round(oldest_failed, 4),
    }


def _rate_limit_stats() -> dict[str, Any]:''',
)
replace(
    "src/polyopus/platform/observability/slo.py",
    '''    leases = _lease_stats()
    rate_limit = _rate_limit_stats()''',
    '''    leases = _lease_stats()
    memory_extraction = _memory_extraction_stats(conn, ts)
    rate_limit = _rate_limit_stats()''',
)
replace(
    "src/polyopus/platform/observability/slo.py",
    '''        "leases": leases,
        "rateLimit": rate_limit,''',
    '''        "leases": leases,
        "memoryExtraction": memory_extraction,
        "rateLimit": rate_limit,''',
)
replace(
    "src/polyopus/platform/observability/slo.py",
    '''    if "backup_rto" in slos:
        metrics.gauge(
            "poly_backup_rto_seconds",
            float(slos["backup_rto"].get("rtoSeconds", 0.0)),
        )''',
    '''    if "backup_rto" in slos:
        metrics.gauge(
            "poly_backup_rto_seconds",
            float(slos["backup_rto"].get("rtoSeconds", 0.0)),
        )
    extraction = (report or {}).get("memoryExtraction") or {}
    if isinstance(extraction, dict):
        for status in ("failed", "running", "done"):
            metrics.gauge(
                "poly_memory_extraction_jobs",
                float(extraction.get(status, 0.0)), status=status,
            )
        metrics.gauge(
            "poly_memory_extraction_oldest_failed_seconds",
            float(extraction.get("oldestFailedSeconds", 0.0)),
        )''',
)
print("o27 patched")

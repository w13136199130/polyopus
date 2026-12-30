"""Memory: raw capture -> candidate -> atom, rule-first (W11 batch 1).

docs/13 §4: three logical tiers over two physical tables —
raw = memory_events(kind=raw), candidate = memory_atoms(status=candidate),
atom = memory_atoms(status=active). Promotion is rule-first (value →
evidence → duplicate → conflict); the LLM judge is a later tier, not a
dependency. No embeddings yet: dedupe uses normalized assertions plus a
deterministic similarity ratio.
"""

# ruff: noqa: F401 - compatibility facade re-exports write-path helpers
from __future__ import annotations

import difflib
import json
import math
import re
import secrets
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from polyopus.platform.db.dialect import POSTGRESQL, dialect_of_connection
from polyopus.platform.errors import AppError

from .atoms import (
    _QUERY_EMBED_CACHE as _QUERY_EMBED_CACHE,
)
from .atoms import (
    _QUERY_EMBED_CACHE_LOCK as _QUERY_EMBED_CACHE_LOCK,
)
from .atoms import (
    DEDUPE_RATIO as DEDUPE_RATIO,
)
from .atoms import (
    DEFAULT_AGENT as DEFAULT_AGENT,
)
from .atoms import (
    EPHEMERAL_PATTERNS as EPHEMERAL_PATTERNS,
)
from .atoms import (
    KIND_HINTS as KIND_HINTS,
)
from .atoms import (
    MEMORY_CANDIDATE_LIMIT as MEMORY_CANDIDATE_LIMIT,
)
from .atoms import (
    MEMORY_CANDIDATE_THRESHOLD as MEMORY_CANDIDATE_THRESHOLD,
)
from .atoms import (
    MEMORY_EMBED_BACKFILL_LIMIT as MEMORY_EMBED_BACKFILL_LIMIT,
)
from .atoms import (
    MEMORY_RECALL_P95_BUDGET_MS as MEMORY_RECALL_P95_BUDGET_MS,
)
from .atoms import (
    PROMOTE_CONFIDENCE as PROMOTE_CONFIDENCE,
)
from .atoms import (
    QUERY_EMBED_CACHE_SIZE as QUERY_EMBED_CACHE_SIZE,
)
from .atoms import (
    QUERY_EMBED_CACHE_TTL_SECONDS as QUERY_EMBED_CACHE_TTL_SECONDS,
)
from .atoms import (
    RAW_MIN_CHARS as RAW_MIN_CHARS,
)
from .atoms import (
    RECALL_BUDGET_CHARS as RECALL_BUDGET_CHARS,
)
from .atoms import (
    RECALL_BUDGET_TOKENS as RECALL_BUDGET_TOKENS,
)
from .atoms import (
    RECALL_TIME_BUDGET_MS as RECALL_TIME_BUDGET_MS,
)
from .atoms import (
    RECALL_TOP_N as RECALL_TOP_N,
)
from .atoms import (
    SENSITIVE_PATTERNS as SENSITIVE_PATTERNS,
)
from .atoms import (
    TENANT as TENANT,
)
from .atoms import (
    Candidate as Candidate,
)
from .atoms import (
    _active_atoms as _active_atoms,
)
from .atoms import (
    _agent_of_thread as _agent_of_thread,
)
from .atoms import (
    _find_conflict as _find_conflict,
)
from .atoms import (
    _find_duplicate as _find_duplicate,
)
from .atoms import (
    _normalize as _normalize,
)
from .atoms import (
    _now as _now,
)
from .atoms import (
    capture_raw as capture_raw,
)
from .atoms import (
    expire_candidates as expire_candidates,
)
from .atoms import (
    extract_candidates as extract_candidates,
)
from .atoms import (
    load_raw as load_raw,
)
from .atoms import (
    mark_raw_processed as mark_raw_processed,
)
from .atoms import (
    owner_of_thread as owner_of_thread,
)
from .atoms import (
    pending_raw as pending_raw,
)
from .atoms import (
    promote as promote,
)
from .atoms import (
    screen_ephemeral as screen_ephemeral,
)
from .atoms import (
    screen_sensitive as screen_sensitive,
)
from .atoms import (
    stage_candidates as stage_candidates,
)
from .scope import (
    MemoryAccess as MemoryAccess,
)
from .scope import (
    memory_access as memory_access,
)
from .scope import (
    memory_enabled_for as memory_enabled_for,
)
from .scope import (
    thread_memory_scopes as thread_memory_scopes,
)

# ---- read path: explainable hybrid recall (D-05) -----------------------------

RETRIEVAL_MODE = "keyword"
LEXICAL_WEIGHT = 0.45
VECTOR_WEIGHT = 0.35
RECENCY_WEIGHT = 0.10
CONFIDENCE_WEIGHT = 0.10
FALLBACK_LEXICAL_WEIGHT = 0.70
FALLBACK_RECENCY_WEIGHT = 0.15
FALLBACK_CONFIDENCE_WEIGHT = 0.15
VECTOR_MIN_SIMILARITY = 0.15
RECENCY_DECAY_DAYS = 30.0


def _recall_budget_info() -> dict[str, Any]:
    return {
        "maxChars": RECALL_BUDGET_CHARS,
        "maxTokens": RECALL_BUDGET_TOKENS,
        "timeBudgetMs": RECALL_TIME_BUDGET_MS,
        "candidateThreshold": MEMORY_CANDIDATE_THRESHOLD,
        "candidateLimit": MEMORY_CANDIDATE_LIMIT,
        "embeddingBackfillLimit": MEMORY_EMBED_BACKFILL_LIMIT,
        "queryEmbeddingCacheSize": QUERY_EMBED_CACHE_SIZE,
        "queryEmbeddingCacheTtlSeconds": QUERY_EMBED_CACHE_TTL_SECONDS,
        "recallP95BudgetMs": MEMORY_RECALL_P95_BUDGET_MS,
        "vectorIndex": "fts5-trigram+bounded-scan",
    }


def retrieval_info() -> dict[str, Any]:
    """Keyword fallback description (kept for callers without embeddings)."""
    return {
        "mode": RETRIEVAL_MODE,
        "label": "关键词召回",
        "semantic": False,
        "vector": False,
        "bm25": False,
        "hybrid": False,
        "description": (
            "关键词召回：字符/二元组重合度 + 记忆类型提示 + 置信度加权，"
            "不是语义向量检索（BM25/向量混合尚未接入）"
        ),
        "scoring": (
            "相关性 = max(字符重合度, 二元组重合度)；命中类型提示 +0.3；"
            "仅类型命中保底 0.1；最终分 = 相关性 + 置信度×0.2"
        ),
        "budgets": _recall_budget_info(),
    }


def _hybrid_info(service: Any) -> dict[str, Any]:
    from polyopus.domains.models import runtime

    return {
        "mode": "hybrid",
        "label": "混合召回",
        "semantic": True,
        "vector": True,
        "bm25": True,
        "hybrid": True,
        "description": "混合召回：BM25 词面相关 + 语义向量 + 时间新鲜度 + 置信度加权",
        "scoring": (
            "score = 0.45*lexical（字符/二元组 0.6 + BM25 0.4 + 类型提示）"
            " + 0.35*cosine + 0.10*recency(30 天衰减) + 0.10*confidence；"
            "向量不可用时降级为关键词 + 新鲜度 + 置信度（0.70/0.15/0.15）"
        ),
        "weights": {
            "lexical": LEXICAL_WEIGHT,
            "vector": VECTOR_WEIGHT,
            "recency": RECENCY_WEIGHT,
            "confidence": CONFIDENCE_WEIGHT,
        },
        "embedding": {
            "provider": service.name,
            "serviceId": service.service_id,
            "model": service.model,
            "strategy": runtime.embedding_strategy(service),
            "semantic": runtime.embedding_semantic(service),
        },
        "budgets": _recall_budget_info(),
    }


def _memory_retrieval_state(
    conn: sqlite3.Connection, tenant_id: str,
) -> tuple[Any | None, str, dict[str, Any]]:
    from polyopus.domains.models import runtime

    state = runtime.embedding_feature_state(conn, tenant_id)
    service = state["service"]
    if service is None:
        info = retrieval_info()
        info["fallbackReason"] = state.get("reason") or "embedding_not_configured"
        return None, "keyword", info
    if not runtime.embedding_semantic(service):
        info = retrieval_info()
        info["fallbackReason"] = "non_semantic_embedding"
        return service, "keyword", info
    checks = runtime.embedding_prerequisites(service)
    if not all(bool(check.get("ok")) for check in checks):
        info = retrieval_info()
        info["fallbackReason"] = "prerequisites_failed"
        return service, "keyword", info
    return service, "hybrid", _hybrid_info(service)


def retrieval_capabilities(
    conn: sqlite3.Connection, *, tenant_id: str = TENANT,
) -> dict[str, Any]:
    """Return the actual memory retrieval mode/weights for this tenant."""
    from polyopus.domains.knowledge import rerank as rerank_module

    _service, _mode, info = _memory_retrieval_state(conn, tenant_id)
    info["rerank"] = rerank_module.rerank_status()
    return info


# queries that name a concept map to the atom kinds that hold it
KIND_QUERY_HINTS = (
    (re.compile(r"(偏好|喜欢|风格|以后|尽量|习惯)"), "preference"),
    (re.compile(r"(位置|在哪|部署|技术栈|框架|约定|窗口|节奏)"), "fact"),
)


def _bigrams(text: str) -> set[str]:
    normalized = _normalize(text)
    return {normalized[i : i + 2] for i in range(len(normalized) - 1)}


def keyword_score(
    query: str, text: str, *, confidence: float = 1.0,
) -> float:
    """Lexical overlap score (0 when no overlap); includes confidence bonus."""
    query_chars = set(_normalize(query))
    if not query_chars:
        return 0.0
    query_bigrams = _bigrams(query)
    chars = set(_normalize(text))
    char_overlap = len(query_chars & chars) / len(query_chars)
    bigram_overlap = (
        len(query_bigrams & _bigrams(text)) / len(query_bigrams)
        if query_bigrams else 0.0
    )
    relevance = max(char_overlap, bigram_overlap)
    if relevance <= 0:
        return 0.0
    return round(relevance + float(confidence) * 0.2, 4)


def _memory_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for run in re.findall(r"[一-鿿]+|[A-Za-z0-9_.\-/]+", text):
        if re.match(r"[一-鿿]", run):
            if len(run) == 1:
                tokens.append(run)
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
        else:
            tokens.append(run.lower())
    return tokens


def _bm25_scores(
    query: str, rows: list[sqlite3.Row],
) -> dict[str, float]:
    docs: list[tuple[str, list[str]]] = [
        (str(row["atom_id"]), _memory_tokens(str(row["text"]))) for row in rows
    ]
    query_tokens = _memory_tokens(query)
    if not docs or not query_tokens:
        return {}
    total = len(docs)
    avgdl = sum(len(tokens) for _, tokens in docs) / max(1, total)
    df: dict[str, int] = {}
    for _row_id, tokens in docs:
        for token in set(tokens):
            df[token] = df.get(token, 0) + 1
    idf: dict[str, float] = {}
    for token in set(query_tokens):
        freq = df.get(token, 0)
        idf[token] = math.log(1.0 + (total - freq + 0.5) / (freq + 0.5))
    k1 = 1.5
    b = 0.75
    raw: dict[str, float] = {}
    for row_id, tokens in docs:
        if not tokens:
            continue
        dl = len(tokens)
        tf: dict[str, int] = {}
        for token in tokens:
            tf[token] = tf.get(token, 0) + 1
        score = 0.0
        for token in query_tokens:
            freq = tf.get(token, 0)
            if not freq:
                continue
            denom = freq + k1 * (1 - b + b * dl / max(avgdl, 1e-9))
            score += idf[token] * (freq * (k1 + 1)) / denom
        if score > 0:
            raw[row_id] = score
    best = max(raw.values(), default=0.0)
    if best <= 0:
        return {}
    return {row_id: round(score / best, 4) for row_id, score in raw.items()}


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = sum(a * a for a in left) ** 0.5
    right_norm = sum(b * b for b in right) ** 0.5
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return float(dot / (left_norm * right_norm))


def _decode_embedding(raw: object) -> list[float] | None:
    if raw is None:
        return None
    try:
        if isinstance(raw, memoryview):
            raw = raw.tobytes()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        value = json.loads(str(raw))
    except (TypeError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(value, list) or not value:
        return None
    try:
        return [float(item) for item in value]
    except (TypeError, ValueError):
        return None


def clear_query_embedding_cache() -> None:
    """Drop cached query vectors (tests/admin maintenance)."""
    with _QUERY_EMBED_CACHE_LOCK:
        _QUERY_EMBED_CACHE.clear()


def query_embedding_cache_info() -> dict[str, int]:
    with _QUERY_EMBED_CACHE_LOCK:
        return {"size": len(_QUERY_EMBED_CACHE), "maxSize": QUERY_EMBED_CACHE_SIZE}


def _query_cache_key(
    tenant_id: str, service: Any, query: str,
) -> tuple[str, str, str, str]:
    return (
        tenant_id,
        str(getattr(service, "service_id", "") or ""),
        str(getattr(service, "model", "") or ""),
        query,
    )


def _cache_get_query_vector(key: tuple[str, str, str, str]) -> list[float] | None:
    now = time.monotonic()
    with _QUERY_EMBED_CACHE_LOCK:
        cached = _QUERY_EMBED_CACHE.get(key)
        if cached is None:
            return None
        stamp, vector = cached
        if now - stamp > QUERY_EMBED_CACHE_TTL_SECONDS:
            _QUERY_EMBED_CACHE.pop(key, None)
            return None
        _QUERY_EMBED_CACHE.move_to_end(key)
        return list(vector)


def _cache_put_query_vector(
    key: tuple[str, str, str, str], vector: list[float],
) -> None:
    with _QUERY_EMBED_CACHE_LOCK:
        _QUERY_EMBED_CACHE[key] = (time.monotonic(), list(vector))
        _QUERY_EMBED_CACHE.move_to_end(key)
        while len(_QUERY_EMBED_CACHE) > QUERY_EMBED_CACHE_SIZE:
            _QUERY_EMBED_CACHE.popitem(last=False)


def _atom_vector_scores(
    conn: sqlite3.Connection,
    tenant_id: str,
    query: str,
    rows: list[sqlite3.Row],
    *,
    service: Any | None = None,
) -> tuple[dict[str, float], Any | None, str | None]:
    from polyopus.domains.models import runtime

    if not rows:
        return {}, service, None
    query_vector: list[float] | None = None
    cache_key = (
        _query_cache_key(tenant_id, service, query)
        if service is not None else None
    )
    if cache_key is not None:
        query_vector = _cache_get_query_vector(cache_key)
    if query_vector is None:
        try:
            result = runtime.embed_texts(conn, tenant_id, [query])
        except AppError:
            return {}, service, "embedding_failed"
        if result is None:
            return {}, service, "embedding_not_configured"
        vectors, actual_service = result
        if not vectors:
            return {}, actual_service, "embedding_failed"
        service = actual_service
        query_vector = vectors[0]
        actual_key = _query_cache_key(tenant_id, service, query)
        _cache_put_query_vector(actual_key, query_vector)
    dimension = len(query_vector)
    scores: dict[str, float] = {}
    missing: list[sqlite3.Row] = []
    for row in rows:
        vector = _decode_embedding(row["embedding"])
        if vector is None or len(vector) != dimension:
            missing.append(row)
            continue
        scores[str(row["atom_id"])] = _cosine_similarity(query_vector, vector)
    if not missing:
        return scores, service, None
    # Bound backfill work per recall; remaining atoms keep scoring lexically
    # until future recalls or a rebuild fill their embeddings.
    batch = missing[:MEMORY_EMBED_BACKFILL_LIMIT]
    try:
        embedded = runtime.embed_texts(
            conn, tenant_id, [str(row["text"]) for row in batch],
        )
    except AppError:
        embedded = None
    if embedded is None or not embedded[0] or len(embedded[0]) != len(batch):
        return scores, service, "embedding_failed"
    for row, vector in zip(batch, embedded[0], strict=True):
        if len(vector) != dimension:
            continue
        conn.execute(
            "UPDATE memory_atoms SET embedding = ? WHERE atom_id = ?",
            (json.dumps(vector).encode("utf-8"), str(row["atom_id"])),
        )
        scores[str(row["atom_id"])] = _cosine_similarity(query_vector, vector)
    conn.commit()
    return scores, service, None


def _recency_score(row: sqlite3.Row, now: int) -> tuple[float, float]:
    stamp = int(row["updated_at"] or row["created_at"] or now)
    age_days = max(0.0, (now - stamp) / 86400.0)
    return round(math.exp(-age_days / RECENCY_DECAY_DAYS), 4), round(age_days, 2)


def _rank_atoms(
    conn: sqlite3.Connection,
    tenant_id: str,
    query: str,
    rows: list[sqlite3.Row],
    *,
    now: int | None = None,
    deadline: float | None = None,
) -> list[dict[str, Any]]:
    if not query.strip() or not rows:
        return []
    query_chars = set(_normalize(query))
    if not query_chars:
        return []
    wanted_kinds = {
        kind for pattern, kind in KIND_QUERY_HINTS if pattern.search(query)
    }
    bm25 = _bm25_scores(query, rows)
    service, planned_mode, info = _memory_retrieval_state(conn, tenant_id)
    vector_scores: dict[str, float] = {}
    vector_error: str | None = None
    vector_active = False
    if planned_mode == "hybrid" and service is not None:
        vector_scores, actual_service, vector_error = _atom_vector_scores(
            conn, tenant_id, query, rows, service=service,
        )
        if actual_service is not None:
            service = actual_service
        vector_active = bool(vector_scores)
        if not vector_active:
            planned_mode = "keyword"
    ts = now or _now()
    ranked: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        if (
            deadline is not None and index > 0 and index % 32 == 0
            and time.monotonic() >= deadline
        ):
            break
        row_id = str(row["atom_id"])
        text = str(row["text"])
        kind = str(row["kind"])
        old_overlap = keyword_score(query, text, confidence=0.0)
        bm25_score = bm25.get(row_id, 0.0)
        kind_match = kind in wanted_kinds
        lexical = min(
            1.0,
            old_overlap * 0.6 + bm25_score * 0.4
            + (0.3 if kind_match else 0.0),
        )
        if old_overlap <= 0 and bm25_score <= 0 and not kind_match:
            lexical = 0.0
        raw_vector = vector_scores.get(row_id) if vector_active else None
        vector_ok = raw_vector is not None and raw_vector >= VECTOR_MIN_SIMILARITY
        if lexical <= 0 and not vector_ok:
            continue
        confidence = max(0.0, min(1.0, float(row["confidence"])))
        recency, age_days = _recency_score(row, ts)
        if vector_active:
            weights = {
                "lexical": LEXICAL_WEIGHT,
                "vector": VECTOR_WEIGHT,
                "recency": RECENCY_WEIGHT,
                "confidence": CONFIDENCE_WEIGHT,
            }
            vector_component = max(0.0, float(raw_vector or 0.0))
            total = (
                weights["lexical"] * lexical
                + weights["vector"] * vector_component
                + weights["recency"] * recency
                + weights["confidence"] * confidence
            )
            mode = "hybrid"
        else:
            weights = {
                "lexical": FALLBACK_LEXICAL_WEIGHT,
                "vector": 0.0,
                "recency": FALLBACK_RECENCY_WEIGHT,
                "confidence": FALLBACK_CONFIDENCE_WEIGHT,
            }
            vector_component = 0.0
            total = (
                weights["lexical"] * lexical
                + weights["recency"] * recency
                + weights["confidence"] * confidence
            )
            mode = "keyword"
        explanation: dict[str, Any] = {
            "mode": mode,
            "weights": weights,
            "components": {
                "lexical": {
                    "score": round(lexical, 4),
                    "overlap": round(old_overlap, 4),
                    "bm25": round(bm25_score, 4),
                    "kindMatch": kind_match,
                    "weight": weights["lexical"],
                },
                "vector": {
                    "score": round(vector_component, 4),
                    "raw": round(raw_vector, 4) if raw_vector is not None else None,
                    "weight": weights["vector"],
                    "available": vector_active,
                    "model": service.model if service is not None else None,
                    "error": vector_error if not vector_active else None,
                },
                "recency": {
                    "score": recency,
                    "ageDays": age_days,
                    "weight": weights["recency"],
                },
                "confidence": {
                    "score": round(confidence, 4),
                    "weight": weights["confidence"],
                },
            },
            "total": round(total, 4),
        }
        ranked.append({
            "row": row,
            "score": round(total, 4),
            "explanation": explanation,
            "retrievalMode": mode,
        })
    ranked.sort(
        key=lambda item: (
            -float(item["score"]),
            -int(item["row"]["updated_at"] or item["row"]["created_at"] or 0),
            str(item["row"]["atom_id"]),
        ),
    )
    return ranked


def hybrid_rank(
    conn: sqlite3.Connection,
    tenant_id: str,
    query: str,
    rows: list[sqlite3.Row],
) -> list[dict[str, Any]]:
    """Public wrapper used by the memory search API (returns rows + scores)."""
    return _rank_atoms(conn, tenant_id, query, rows)


def _estimate_tokens(text: str) -> int:
    """Same CJK-aware estimate as knowledge/token_budget (1.6 / 3.0)."""
    cjk = len(re.findall(r"[一-鿿]", text))
    return max(1, int(cjk / 1.6 + (len(text) - cjk) / 3.0))


def _query_like_terms(query: str, limit: int = 8) -> list[str]:
    terms: list[str] = []
    for token in _memory_tokens(query):
        clean = token.strip()
        if len(clean) < 2 or clean in terms:
            continue
        terms.append(clean)
        if len(terms) >= limit:
            break
    return terms


MEMORY_FTS_TABLE = "memory_atoms_fts"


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
    """Create the derived lexical index (FTS5 on SQLite, pg_trgm on PG)."""
    from polyopus.platform.db.dialect import SQLITE

    dialect = dialect_of_connection(conn)
    if dialect == POSTGRESQL:
        if getattr(conn, "in_transaction", False):
            return False
        try:
            conn.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memory_atoms_text_trgm"
                " ON memory_atoms USING GIN (text gin_trgm_ops)"
            )
            conn.commit()
        except Exception:  # noqa: BLE001 - optional accelerator; LIKE still works
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
        return False
    if dialect != SQLITE:
        return False
    triggers = (
        "memory_atoms_fts_ai", "memory_atoms_fts_ad", "memory_atoms_fts_au",
    )
    required = {MEMORY_FTS_TABLE, *triggers}
    try:
        names = {
            str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE name IN (?, ?, ?, ?)",
                (MEMORY_FTS_TABLE, *triggers),
            ).fetchall()
        }
        if names == required:
            return True
        created = MEMORY_FTS_TABLE not in names
        if created:
            conn.execute(
                f"CREATE VIRTUAL TABLE {MEMORY_FTS_TABLE} USING fts5("
                "text, content='memory_atoms', content_rowid='id',"
                " tokenize='trigram')"
            )
        if "memory_atoms_fts_ai" not in names:
            conn.execute(
                "CREATE TRIGGER IF NOT EXISTS memory_atoms_fts_ai"
                + " AFTER INSERT ON memory_atoms BEGIN "
                + f"INSERT INTO {MEMORY_FTS_TABLE}(rowid, text) "
                + "VALUES (new.id, new.text); END"
            )
        if "memory_atoms_fts_ad" not in names:
            conn.execute(
                "CREATE TRIGGER IF NOT EXISTS memory_atoms_fts_ad"
                + " AFTER DELETE ON memory_atoms BEGIN "
                + f"INSERT INTO {MEMORY_FTS_TABLE}({MEMORY_FTS_TABLE}, rowid, text) "
                + "VALUES ('delete', old.id, old.text); END"
            )
        if "memory_atoms_fts_au" not in names:
            conn.execute(
                "CREATE TRIGGER IF NOT EXISTS memory_atoms_fts_au"
                + " AFTER UPDATE ON memory_atoms"
                + " WHEN old.text IS NOT new.text BEGIN "
                + f"INSERT INTO {MEMORY_FTS_TABLE}({MEMORY_FTS_TABLE}, rowid, text) "
                + "VALUES ('delete', old.id, old.text); "
                + f"INSERT INTO {MEMORY_FTS_TABLE}(rowid, text) "
                + "VALUES (new.id, new.text); END"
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
    owner_ids: Sequence[str] | None = None,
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
    if owner_ids is not None:
        owners = tuple(dict.fromkeys(
            str(item) for item in owner_ids if str(item)
        ))
        if not owners:
            return []
        placeholders = ",".join("?" for _ in owners)
        where += f" AND m.owner_id IN ({placeholders})"
        params.extend(owners)
    elif owner_id:
        where += " AND m.owner_id = ?"
        params.append(owner_id)
    # Bounded probe instead of count(*): on 100k atoms count(*) scans the
    # whole scope (~60ms) while LIMIT stops as soon as the threshold is hit.
    sample = conn.execute(
        "SELECT 1 FROM memory_atoms m WHERE " + where + " LIMIT ?",
        (*params, MEMORY_CANDIDATE_THRESHOLD + 1),
    ).fetchall()
    if len(sample) <= MEMORY_CANDIDATE_THRESHOLD:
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
        like_op = "ILIKE" if dialect_of_connection(conn) == POSTGRESQL else "LIKE"
        clauses = " OR ".join(f"m.text {like_op} ?" for _ in terms)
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
    return out + remaining + list(ranked[pool_size:]), info


def recall(
    conn: sqlite3.Connection, tenant_id: str, agent_id: str, query: str,
    *, owner_id: str | None = None, owner_ids: Sequence[str] | None = None,
    top_n: int = RECALL_TOP_N,
    budget_chars: int = RECALL_BUDGET_CHARS,
    budget_tokens: int = RECALL_BUDGET_TOKENS,
    time_budget_ms: float = RECALL_TIME_BUDGET_MS,
    max_chars: int | None = None,
    max_tokens: int | None = None,
    rerank: bool | None = None,
) -> list[dict[str, Any]]:
    """Budgeted top-N active atoms; keyword or hybrid with explainable scores."""
    if not query.strip():
        return []
    if max_chars is not None:
        budget_chars = max_chars
    if max_tokens is not None:
        budget_tokens = max_tokens
    started = time.monotonic()
    deadline = (
        started + max(0.0, float(time_budget_ms)) / 1000.0
        if time_budget_ms and time_budget_ms > 0 else None
    )
    rows = _recall_candidates(
        conn, tenant_id, agent_id, query,
        owner_id=owner_id, owner_ids=owner_ids,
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
    out: list[dict[str, Any]] = []
    used_chars = 0
    used_tokens = 0
    for item in ranked[:top_n]:
        if deadline is not None and out and time.monotonic() >= deadline:
            break
        row = item["row"]
        text = str(row["text"])
        token_cost = _estimate_tokens(text)
        if (
            used_chars + len(text) > budget_chars
            or used_tokens + token_cost > budget_tokens
        ):
            break
        out.append({
            "atomId": str(row["atom_id"]),
            "kind": str(row["kind"]),
            "text": text,
            "source": str(row["source"]),
            "score": round(float(item["score"]), 4),
            "retrievalMode": item["retrievalMode"],
            "explanation": item["explanation"],
        })
        used_chars += len(text)
        used_tokens += token_cost
    return out


def quality_metrics(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    owner_id: str | None = None,
    agent_id: str | None = None,
    probes: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """D-05 probe metrics: hit rate, conflict rate, stale rate, pollution rate."""
    where = ["tenant_id = ?", "status != 'candidate'"]
    params: list[object] = [tenant_id]
    if owner_id:
        where.append("owner_id = ?")
        params.append(owner_id)
    if agent_id:
        where.append("(agent_id = ? OR agent_id = '*')")
        params.append(agent_id)
    rows = list(conn.execute(
        "SELECT * FROM memory_atoms WHERE " + " AND ".join(where),
        tuple(params),
    ).fetchall())
    active = [row for row in rows if str(row["status"]) == "active"]
    pending = [row for row in rows if str(row["status"]) == "pending_review"]
    now = _now()
    stale = [
        row for row in active
        if (
            row["valid_to"] is not None and int(row["valid_to"]) <= now
        ) or int(row["updated_at"] or row["created_at"] or 0) < now - 90 * 86400
    ]
    polluted = [
        row for row in active
        if screen_sensitive(str(row["text"])) is not None
    ]
    total = len(rows)
    result: dict[str, Any] = {
        "total": total,
        "active": len(active),
        "conflictCount": len(pending),
        "conflictRate": round(len(pending) / max(1, total), 4),
        "staleCount": len(stale),
        "staleRate": round(len(stale) / max(1, len(active)), 4),
        "pollutionCount": len(polluted),
        "pollutionRate": round(len(polluted) / max(1, len(active)), 4),
        "retrieval": retrieval_capabilities(conn, tenant_id=tenant_id),
    }
    from polyopus.domains.memory import probes as probe_catalog

    custom_probes = probes is not None
    selected = probes if probes is not None else probe_catalog.default_probes()
    if selected:
        hits = 0
        for query, expected in selected:
            found = recall(
                conn, tenant_id, agent_id or DEFAULT_AGENT, query,
                owner_id=owner_id, top_n=5,
            )
            if any(expected in item["text"] for item in found):
                hits += 1
        result["probe"] = {
            "total": len(selected),
            "hits": hits,
            "hitRate": round(hits / len(selected), 4),
        }
        result["probeVersion"] = (
            "custom" if custom_probes else probe_catalog.PROBE_VERSION
        )
    return result

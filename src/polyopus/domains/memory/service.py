"""Memory: raw capture -> candidate -> atom, rule-first (W11 batch 1).

docs/13 §4: three logical tiers over two physical tables —
raw = memory_events(kind=raw), candidate = memory_atoms(status=candidate),
atom = memory_atoms(status=active). Promotion is rule-first (value →
evidence → duplicate → conflict); the LLM judge is a later tier, not a
dependency. No embeddings yet: dedupe uses normalized assertions plus a
deterministic similarity ratio.
"""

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
from dataclasses import dataclass
from typing import Any

from polyopus.platform.errors import AppError

RAW_MIN_CHARS = 12
DEDUPE_RATIO = 0.92
PROMOTE_CONFIDENCE = 0.8
RECALL_BUDGET_CHARS = 1500
RECALL_BUDGET_TOKENS = 900
RECALL_TIME_BUDGET_MS = 250.0
RECALL_TOP_N = 8
# LV2-06 scale controls: beyond this candidate count we prefilter in SQL and
# bound the rows scored in Python (stronger filtering before vector scoring),
# and only backfill a bounded number of missing atom embeddings per recall.
MEMORY_CANDIDATE_THRESHOLD = 500
MEMORY_CANDIDATE_LIMIT = 500
MEMORY_EMBED_BACKFILL_LIMIT = 64
QUERY_EMBED_CACHE_SIZE = 128
QUERY_EMBED_CACHE_TTL_SECONDS = 300.0
_QUERY_EMBED_CACHE: OrderedDict[tuple[str, str, str, str], tuple[float, list[float]]] = OrderedDict()
_QUERY_EMBED_CACHE_LOCK = threading.Lock()

DEFAULT_AGENT = "agent:default"
TENANT = "default"

SENSITIVE_PATTERNS = (
    (re.compile(r"(sk-[A-Za-z0-9]{16,}|Bearer\s+[A-Za-z0-9._-]{16,})"), "api_key"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b"), "email"),
    (re.compile(r"\b\d{17}[\dXx]\b"), "id_card"),
    (re.compile(r"(?i)(密码|口令|password|secret|token)\s*[:=]\s*\S+"), "credential"),
)
EPHEMERAL_PATTERNS = (
    re.compile(r"(?i)(今天|现在|当前)?(天气|temperature)\s"),
    re.compile(r"(?i)临时"),
)

KIND_HINTS = (
    (re.compile(r"(?i)(喜欢|偏好|希望|用中文|简洁|记住我喜欢|以后)"), "preference"),
    (re.compile(r"(?i)(在|位于|是|位于)\s*.+(区|区域|机房|库|集群)"), "fact"),
)


@dataclass(frozen=True)
class Candidate:
    kind: str
    text: str
    confidence: float
    source: str  # explicit_user_request | assistant_inferred
    evidence: dict[str, Any]


def _now() -> int:
    return int(time.time())


def _agent_of_thread(conn: sqlite3.Connection, thread_id: str) -> str:
    row = conn.execute(
        "SELECT COALESCE(agent_id, ?) FROM threads WHERE thread_id = ?",
        (DEFAULT_AGENT, thread_id),
    ).fetchone()
    return str(row[0]) if row else DEFAULT_AGENT


def owner_of_thread(
    conn: sqlite3.Connection, thread_id: str,
) -> str | None:
    row = conn.execute(
        "SELECT owner_id FROM threads WHERE thread_id = ?", (thread_id,),
    ).fetchone()
    if row is None or not row[0]:
        return None
    owner = str(row[0])
    return None if owner == "system" else owner


# ---- tier 1: raw capture -----------------------------------------------------


def capture_raw(
    conn: sqlite3.Connection, tenant_id: str, thread_id: str, turn_id: str
) -> int:
    """After a finished turn: keep user/assistant text (>=12 chars) as raw events."""
    rows = conn.execute(
        "SELECT role, content FROM messages WHERE thread_id = ? AND turn_id = ? "
        "AND role IN ('user', 'assistant') AND deleted_at IS NULL",
        (thread_id, turn_id),
    ).fetchall()
    written = 0
    for row in rows:
        text = str(row["content"] or "").strip()
        if len(text) < RAW_MIN_CHARS:
            continue
        conn.execute(
            """
            INSERT INTO memory_events
              (event_id, tenant_id, atom_id, kind, payload_json, created_at)
            VALUES (?, ?, ?, 'raw', ?, ?)
            """,
            (
                "me_" + secrets.token_hex(8),
                tenant_id,
                f"raw:{turn_id}:{row['role']}",
                json.dumps(
                    {"thread_id": thread_id, "turn_id": turn_id,
                     "role": row["role"], "text": text,
                     "owner_id": owner_of_thread(conn, thread_id)},
                    ensure_ascii=False,
                ),
                _now(),
            ),
        )
        written += 1
    conn.commit()
    return written


def load_raw(conn: sqlite3.Connection, tenant_id: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in conn.execute(
        "SELECT payload_json FROM memory_events WHERE tenant_id = ? AND kind = 'raw' "
        "ORDER BY id",
        (tenant_id,),
    ).fetchall():
        out.append(json.loads(row[0]))
    return out


def pending_raw(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    thread_id: str | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Raw events not yet consumed by the extractor (optionally one thread)."""
    out: list[tuple[str, dict[str, Any]]] = []
    for row in conn.execute(
        "SELECT event_id, payload_json FROM memory_events"
        " WHERE tenant_id = ? AND kind = 'raw' ORDER BY id",
        (tenant_id,),
    ).fetchall():
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict) or payload.get("processed_at"):
            continue
        if thread_id is not None and str(payload.get("thread_id")) != thread_id:
            continue
        out.append((str(row["event_id"]), payload))
    return out


def mark_raw_processed(
    conn: sqlite3.Connection,
    tenant_id: str,
    event_ids: list[str],
    *,
    now: int | None = None,
) -> int:
    """Stamp processed raw events so the next extractor run skips them."""
    if not event_ids:
        return 0
    stamp = now or _now()
    marked = 0
    for event_id in event_ids:
        row = conn.execute(
            "SELECT payload_json FROM memory_events"
            " WHERE tenant_id = ? AND event_id = ? AND kind = 'raw'",
            (tenant_id, event_id),
        ).fetchone()
        if row is None:
            continue
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        payload["processed_at"] = stamp
        conn.execute(
            "UPDATE memory_events SET payload_json = ? WHERE event_id = ?",
            (json.dumps(payload, ensure_ascii=False), event_id),
        )
        marked += 1
    conn.commit()
    return marked


# ---- tier 2: extraction (rule-based v1; LLM extractor is a later tier) -------


def screen_sensitive(text: str) -> str | None:
    for pattern, label in SENSITIVE_PATTERNS:
        if pattern.search(text):
            return label
    return None


def screen_ephemeral(text: str) -> bool:
    return any(p.search(text) for p in EPHEMERAL_PATTERNS)


def extract_candidates(raw_items: list[dict[str, Any]]) -> list[Candidate]:
    """Deterministic extraction: explicit user asks rank above inference."""
    out: list[Candidate] = []
    for item in raw_items:
        text = str(item.get("text", "")).strip()
        if not text or screen_ephemeral(text):
            continue
        if item.get("role") != "user":
            continue  # v1: only explicit user statements promote
        explicit = bool(
            re.search(r"(记住|以后|我喜欢|我希望|请用|偏好)", text)
        )
        kind = next(
            (k for pattern, k in KIND_HINTS if pattern.search(text)),
            "fact",
        )
        out.append(
            Candidate(
                kind=kind,
                text=text,
                confidence=0.95 if explicit else 0.6,
                source="explicit_user_request" if explicit else "assistant_inferred",
                evidence={
                    "thread_id": item.get("thread_id"),
                    "turn_id": item.get("turn_id"),
                    "rule": "explicit_marker" if explicit else "plain_statement",
                },
            )
        )
    return out


def stage_candidates(
    conn: sqlite3.Connection, tenant_id: str, agent_id: str,
    candidates: list[Candidate],
    *, owner_id: str | None = None,
) -> list[str]:
    atom_ids: list[str] = []
    now = _now()
    scope = "user" if owner_id else "expert"
    for cand in candidates:
        atom_id = "ma_" + secrets.token_hex(8)
        conn.execute(
            """
            INSERT INTO memory_atoms
              (atom_id, tenant_id, agent_id, owner_id, scope, kind, text,
               confidence, status, valid_from, source, evidence_json,
               created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'candidate', ?, ?, ?, ?, ?)
            """,
            (atom_id, tenant_id, agent_id, owner_id or "", scope,
             cand.kind, cand.text, cand.confidence, now, cand.source,
             json.dumps(cand.evidence, ensure_ascii=False), now, now),
        )
        atom_ids.append(atom_id)
    conn.commit()
    return atom_ids


# ---- tier 3: rule-first promotion --------------------------------------------


def _normalize(text: str) -> str:
    return re.sub(r"[\s，。,.!！？?：:；;、]+", "", text).lower()


def promote(
    conn: sqlite3.Connection, tenant_id: str, agent_id: str,
    *, owner_id: str | None = None, now: int | None = None,
) -> dict[str, int]:
    """Apply the rule ladder to every candidate. Returns counters."""
    ts = now or _now()
    stats = {"promoted": 0, "merged": 0, "skipped_low_confidence": 0,
             "conflict_review": 0, "rejected_sensitive": 0}
    rows = conn.execute(
        "SELECT * FROM memory_atoms WHERE tenant_id = ? AND agent_id = ? "
        "AND COALESCE(owner_id, '') = ? "
        "AND status = 'candidate' ORDER BY id",
        (tenant_id, agent_id, owner_id or ""),
    ).fetchall()
    for row in rows:
        text = str(row["text"])
        sensitive = screen_sensitive(text)
        if sensitive:
            # docs/13 4.1: reject AND audit (never silently dropped)
            conn.execute(
                "UPDATE memory_atoms SET status = 'retired', valid_to = ? "
                "WHERE atom_id = ?",
                (ts, row["atom_id"]),
            )
            conn.execute(
                """
                INSERT INTO memory_events
                  (event_id, tenant_id, atom_id, kind, payload_json, created_at)
                VALUES (?, ?, ?, 'deleted', ?, ?)
                """,
                ("me_" + secrets.token_hex(8), tenant_id, row["atom_id"],
                 json.dumps({"reason": f"sensitive:{sensitive}"}, ensure_ascii=False), ts),
            )
            stats["rejected_sensitive"] += 1
            continue
        if float(row["confidence"]) < PROMOTE_CONFIDENCE:
            # write whitelist: inferred memory needs confidence >= 0.8
            conn.execute(
                "UPDATE memory_atoms SET status = 'retired', valid_to = ? "
                "WHERE atom_id = ?",
                (ts, row["atom_id"]),
            )
            stats["skipped_low_confidence"] += 1
            continue

        duplicate = _find_duplicate(
            conn, tenant_id, agent_id, text, owner_id=owner_id,
        )
        if duplicate is not None:
            conn.execute(
                """
                UPDATE memory_atoms SET status = 'retired', valid_to = ?,
                       supersedes = ? WHERE atom_id = ?
                """,
                (ts, duplicate["atom_id"], row["atom_id"]),
            )
            conn.execute(
                """
                INSERT INTO memory_events
                  (event_id, tenant_id, atom_id, kind, payload_json, created_at)
                VALUES (?, ?, ?, 'merged', ?, ?)
                """,
                ("me_" + secrets.token_hex(8), tenant_id, row["atom_id"],
                 json.dumps({"into": duplicate["atom_id"]}, ensure_ascii=False), ts),
            )
            stats["merged"] += 1
            continue

        conflicting = _find_conflict(
            conn, tenant_id, agent_id, text, owner_id=owner_id,
        )
        if conflicting is not None:
            # docs/13 §4.4: keep both, close the old window, flag for review
            conn.execute(
                "UPDATE memory_atoms SET valid_to = ?, status = 'pending_review' "
                "WHERE atom_id = ?",
                (ts, conflicting["atom_id"]),
            )
            conn.execute(
                """
                UPDATE memory_atoms SET status = 'pending_review', supersedes = ?
                WHERE atom_id = ?
                """,
                (conflicting["atom_id"], row["atom_id"]),
            )
            stats["conflict_review"] += 1
            continue

        conn.execute(
            "UPDATE memory_atoms SET status = 'active' WHERE atom_id = ?",
            (row["atom_id"],),
        )
        conn.execute(
            """
            INSERT INTO memory_events
              (event_id, tenant_id, atom_id, kind, payload_json, created_at)
            VALUES (?, ?, ?, 'promoted', ?, ?)
            """,
            ("me_" + secrets.token_hex(8), tenant_id, row["atom_id"],
             json.dumps({"text": text}, ensure_ascii=False), ts),
        )
        stats["promoted"] += 1
    conn.commit()
    return stats


def _active_atoms(
    conn: sqlite3.Connection, tenant_id: str, agent_id: str,
    owner_id: str | None = None,
) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM memory_atoms WHERE tenant_id = ? AND agent_id = ? "
            "AND COALESCE(owner_id, '') = ? "
            "AND status IN ('active', 'pending_review')",
            (tenant_id, agent_id, owner_id or ""),
        ).fetchall()
    )


def _find_duplicate(
    conn: sqlite3.Connection, tenant_id: str, agent_id: str, text: str,
    *, owner_id: str | None = None,
) -> sqlite3.Row | None:
    target = _normalize(text)
    for row in _active_atoms(conn, tenant_id, agent_id, owner_id):
        if _normalize(str(row["text"])) == target:
            return row
        ratio = difflib.SequenceMatcher(
            None, target, _normalize(str(row["text"]))
        ).ratio()
        if ratio > DEDUPE_RATIO:
            return row
    return None


def _find_conflict(
    conn: sqlite3.Connection, tenant_id: str, agent_id: str, text: str,
    *, owner_id: str | None = None,
) -> sqlite3.Row | None:
    """Same subject, different assertion: 'X 是 A' vs 'X 是 B'."""
    match = re.match(r"^(.{2,12}?)(是|在|为|改为)\s*(.+)$", text.strip())
    if not match:
        return None
    subject = _normalize(match.group(1))
    for row in _active_atoms(conn, tenant_id, agent_id, owner_id):
        other = re.match(r"^(.{2,12}?)(是|在|为|改为)\s*(.+)$", str(row["text"]).strip())
        if not other:
            continue
        if _normalize(other.group(1)) == subject and _normalize(
            other.group(3)
        ) != _normalize(match.group(3)):
            return row
    return None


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
    _service, _mode, info = _memory_retrieval_state(conn, tenant_id)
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
    return list(rows_by_id.values())


def recall(
    conn: sqlite3.Connection, tenant_id: str, agent_id: str, query: str,
    *, owner_id: str | None = None, top_n: int = RECALL_TOP_N,
    budget_chars: int = RECALL_BUDGET_CHARS,
    budget_tokens: int = RECALL_BUDGET_TOKENS,
    time_budget_ms: float = RECALL_TIME_BUDGET_MS,
    max_chars: int | None = None,
    max_tokens: int | None = None,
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
        conn, tenant_id, agent_id, query, owner_id=owner_id,
    )
    ranked = _rank_atoms(conn, tenant_id, query, rows, deadline=deadline)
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

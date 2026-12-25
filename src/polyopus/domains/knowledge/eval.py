"""Golden-set retrieval evaluation for one knowledge base (KB-010).

The evaluator runs the same retrieval path as the debug/search endpoint and
reports recall@k, MRR and a deterministic citation-faithfulness proxy:

- ``recallAtK``: fraction of golden questions with the expected snippet in
  any of the top-k hits;
- ``mrr``: mean reciprocal rank of the first matching hit;
- ``faithfulness``: fraction of returned top-k hits whose content contains
  the expected snippet (citation precision, not an LLM judge).

This is a reproducible retrieval check; it never calls a model.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from polyopus.config import Settings
from polyopus.domains.knowledge import retrieval
from polyopus.platform.errors import AppError

DEFAULT_TOP_K = 5
MAX_CASES = 100
MAX_QUERY_CHARS = 1_000
MAX_EXPECTED_CHARS = 1_000
RECALL_THRESHOLD = 0.8
MRR_THRESHOLD = 0.6


def _normalized_cases(raw: list[dict[str, Any]]) -> list[tuple[str, str]]:
    if not raw:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "cases", "reason": "required"},
        )
    if len(raw) > MAX_CASES:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "cases", "maxItems": MAX_CASES},
        )
    cleaned: list[tuple[str, str]] = []
    for index, item in enumerate(raw):
        query = str(item.get("query") or "").strip()
        expected = str(item.get("expected") or "").strip()
        if not query or not expected:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": f"cases[{index}]", "reason": "query_and_expected_required"},
            )
        if len(query) > MAX_QUERY_CHARS or len(expected) > MAX_EXPECTED_CHARS:
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": f"cases[{index}]",
                    "maxQueryChars": MAX_QUERY_CHARS,
                    "maxExpectedChars": MAX_EXPECTED_CHARS,
                },
            )
        cleaned.append((query, expected))
    return cleaned


def evaluate_kb(
    conn: sqlite3.Connection,
    kb_id: str,
    *,
    tenant_id: str,
    cases: list[dict[str, Any]],
    top_k: int = DEFAULT_TOP_K,
    mode: str = "lexical",
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Run all golden cases and aggregate retrieval metrics."""
    if top_k < 1 or top_k > 50:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "topK", "range": "1..50"},
        )
    if mode not in ("auto", "lexical", "dense", "hybrid"):
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "field": "mode",
                "allowed": ["auto", "lexical", "dense", "hybrid"],
            },
        )
    normalized = _normalized_cases(cases)
    started = time.perf_counter()
    case_results: list[dict[str, Any]] = []
    recall_hits = 0
    reciprocal_total = 0.0
    faithfulness_total = 0.0
    for query, expected in normalized:
        case_started = time.perf_counter()
        result = retrieval.search(
            conn, kb_id, query, tenant_id=tenant_id, top_k=top_k,
            mode=mode, settings=settings,
        )
        hits = list(result.get("hits") or [])
        needle = expected.lower()
        rank = next(
            (
                index for index, hit in enumerate(hits, start=1)
                if needle in str(hit.get("content") or "").lower()
            ),
            None,
        )
        grounded = sum(
            1 for hit in hits
            if needle in str(hit.get("content") or "").lower()
        )
        case_faithfulness = grounded / len(hits) if hits else 0.0
        duration_ms = max(
            1, round((time.perf_counter() - case_started) * 1000),
        )
        if rank is not None:
            recall_hits += 1
            reciprocal_total += 1.0 / rank
        faithfulness_total += case_faithfulness
        case_results.append({
            "query": query,
            "expected": expected,
            "rank": rank,
            "recall": rank is not None,
            "reciprocalRank": round(1.0 / rank, 4) if rank else 0.0,
            "faithfulness": round(case_faithfulness, 4),
            "durationMs": duration_ms,
            "hits": hits,
        })
    total = len(normalized)
    recall = recall_hits / total
    mrr = reciprocal_total / total
    faithfulness = faithfulness_total / total
    latency_ms = max(1, round((time.perf_counter() - started) * 1000))
    return {
        "kbId": kb_id,
        "mode": mode,
        "k": top_k,
        "total": total,
        "recallAtK": round(recall, 4),
        "mrr": round(mrr, 4),
        "faithfulness": round(faithfulness, 4),
        "latencyMs": latency_ms,
        "thresholds": {
            "recallAtK": RECALL_THRESHOLD,
            "mrr": MRR_THRESHOLD,
        },
        "passed": recall >= RECALL_THRESHOLD and mrr >= MRR_THRESHOLD,
        "cases": case_results,
    }


__all__ = [
    "DEFAULT_TOP_K",
    "MAX_CASES",
    "MRR_THRESHOLD",
    "RECALL_THRESHOLD",
    "evaluate_kb",
]

"""Optional remote rerank gate for knowledge retrieval (LV2-06).

Rerank is opt-in via ``POLY_RERANK_URL`` (plus optional model/API key). It runs
only after the existing retrieval prerequisites pass (KB ready, embedding gate
for dense/hybrid, lexical fallback preserved) and never turns a successful
retrieval into an error: transport/HTTP/parse failures keep the pre-rerank
order and surface ``applied=false`` with a stable fallback reason.
"""

from __future__ import annotations

import json
from typing import Any

from polyopus import config as app_config
from polyopus.config import Settings
from polyopus.platform.errors import AppError
from polyopus.platform.security import egress


def load_settings() -> Settings:
    """Resolve settings via config (kept as a patchable seam for tests)."""
    return app_config.load_settings()


def rerank_status(settings: Settings | None = None) -> dict[str, Any]:
    cfg = settings or load_settings()
    url = (cfg.rerank_url or "").strip()
    configured = bool(url)
    return {
        "configured": configured,
        "available": configured,
        "model": (cfg.rerank_model or "remote-rerank").strip(),
        "urlConfigured": configured,
        "reason": None if configured else "rerank_not_configured",
        "fallback": "lexical",
    }


def is_configured(settings: Settings | None = None) -> bool:
    return bool(((settings or load_settings()).rerank_url or "").strip())


def _parse_results(payload: Any, count: int) -> list[tuple[int, float]]:
    """Parse common rerank response shapes into ``(index, score)`` pairs."""
    raw: Any = None
    if isinstance(payload, dict):
        for key in ("results", "data", "scores", "output"):
            if key in payload:
                raw = payload[key]
                if isinstance(raw, dict):
                    raw = raw.get("results", raw.get("data", raw))
                break
    elif isinstance(payload, list):
        raw = payload
    if isinstance(raw, dict):
        # {"0": 0.9, "1": 0.2} or {"0": {"score": ...}}
        parsed: list[tuple[int, float]] = []
        for key, value in raw.items():
            try:
                index = int(key)
            except (TypeError, ValueError):
                continue
            if isinstance(value, dict):
                value = value.get("relevance_score", value.get("score"))
            try:
                parsed.append((index, float(value)))
            except (TypeError, ValueError):
                continue
        return [
            (index, score) for index, score in parsed if 0 <= index < count
        ]
    if not isinstance(raw, list):
        return []
    parsed = []
    for position, item in enumerate(raw):
        if isinstance(item, dict):
            index_value = item.get("index", item.get("id", position))
            score_value = item.get(
                "relevance_score", item.get("score", item.get("rerank_score")),
            )
            if index_value is None or score_value is None:
                continue
            try:
                index = int(str(index_value))
                score = float(str(score_value))
            except (TypeError, ValueError):
                continue
        elif isinstance(item, (int, float)):
            index, score = position, float(item)
        else:
            continue
        if 0 <= index < count:
            parsed.append((index, score))
    return parsed


def rerank_hits(
    query: str,
    hits: list[dict[str, Any]],
    *,
    top_k: int,
    settings: Settings | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Rerank candidate hits, preserving original order on any failure."""
    cfg = settings or load_settings()
    base_hits = [dict(hit) for hit in hits]
    if not base_hits:
        return [], {
            "enabled": is_configured(cfg),
            "applied": False,
            "reason": "no_candidates",
            "fallback": "original",
        }
    url = (cfg.rerank_url or "").strip()
    if not url:
        return base_hits[:top_k], {
            "enabled": False,
            "applied": False,
            "reason": "rerank_not_configured",
            "fallback": "original",
        }
    model = (cfg.rerank_model or "remote-rerank").strip()
    documents = [str(hit.get("content") or "")[:2000] for hit in base_hits]
    headers = {"Content-Type": "application/json"}
    if cfg.rerank_api_key:
        headers["Authorization"] = f"Bearer {cfg.rerank_api_key}"
    dev = app_config.is_dev_env(cfg.env)
    try:
        response = egress.pinned_http_request(
            "POST",
            url,
            json_body={
                "model": model,
                "query": query,
                "documents": documents,
                "top_n": max(1, int(top_k)),
            },
            headers=headers,
            timeout=float(cfg.rerank_timeout_seconds),
            field="rerankUrl",
            max_bytes=2 * 1024 * 1024,
            dev=dev,
            allow_private=dev,
        )
    except AppError as exc:
        return base_hits[:top_k], {
            "enabled": True,
            "applied": False,
            "model": model,
            "reason": f"rerank_failed:{exc.normalized_code()}",
            "fallback": "lexical",
        }
    except Exception as exc:  # noqa: BLE001 - fail open to pre-rerank hits
        return base_hits[:top_k], {
            "enabled": True,
            "applied": False,
            "model": model,
            "reason": f"rerank_failed:{type(exc).__name__}",
            "fallback": "lexical",
        }
    if response.status < 200 or response.status >= 300:
        return base_hits[:top_k], {
            "enabled": True,
            "applied": False,
            "model": model,
            "reason": f"rerank_http_{response.status}",
            "fallback": "lexical",
        }
    try:
        payload = json.loads(response.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return base_hits[:top_k], {
            "enabled": True,
            "applied": False,
            "model": model,
            "reason": "rerank_invalid_response",
            "fallback": "lexical",
        }
    ranked = _parse_results(payload, len(base_hits))
    if not ranked:
        return base_hits[:top_k], {
            "enabled": True,
            "applied": False,
            "model": model,
            "reason": "rerank_invalid_response",
            "fallback": "lexical",
        }
    # Stable sort keeps original order for equal scores.
    ranked.sort(key=lambda item: item[1], reverse=True)
    reordered: list[dict[str, Any]] = []
    for index, score in ranked[:max(1, int(top_k))]:
        hit = dict(base_hits[index])
        hit["rerankScore"] = round(float(score), 6)
        hit["score"] = round(float(score), 6)
        reordered.append(hit)
    return reordered, {
        "enabled": True,
        "applied": True,
        "model": model,
        "reason": None,
        "fallback": None,
        "candidateCount": len(base_hits),
    }


__all__ = [
    "is_configured",
    "rerank_hits",
    "rerank_status",
]

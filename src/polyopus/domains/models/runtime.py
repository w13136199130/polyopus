"""Runtime adapters for configured model-family services.

The admin pages configure embedding / generation / voice / decision / search
services. This module is the single place that resolves the active service and
performs the actual calls, so knowledge, tools and APIs all agree on routing.
"""

# ruff: noqa: F401 - compatibility facade re-exports core helpers
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from polyopus.domains.models import families
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox
from polyopus.platform.telemetry import log as tlog
from polyopus.platform.telemetry import tracing

from .core import (
    _FASTEMBED_LOCK,
    _FASTEMBED_MODELS,
    TENANT,
    ResolvedService,
    _auth_headers,
    _decrypt_key,
    _estimate_tokens,
    _fail,
    _fastembed_available,
    _fastembed_embeddings,
    _http,
    _json_payload,
    _local_embedding,
    _record_service_usage,
    _route_service,
    _tokens,
    _usage_from_payload,
    _validate_vectors,
    embedding_feature_state,
    embedding_prerequisites,
    embedding_semantic,
    embedding_strategy,
    resolve_service,
)

logger = tlog.get_logger("polyopus.models.runtime")


def _remote_embeddings_response(
    service: ResolvedService, texts: list[str],
) -> tuple[list[list[float]], dict[str, int]]:
    if not service.base_url:
        raise _fail(service, "base_url 未配置")
    if not service.model:
        raise _fail(service, "embedding 模型未配置")
    raw, _content = _http(
        service.base_url + "/embeddings",
        method="POST",
        headers=_auth_headers(service),
        payload={"model": service.model, "input": texts},
        service=service,
    )
    payload = _json_payload(raw, service)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise _fail(service, "embedding 响应缺少 data")
    ordered = sorted(
        data,
        key=lambda item: int(item.get("index", 0)) if isinstance(item, dict) else 0,
    )
    vectors: list[list[float]] = []
    for item in ordered:
        vector = item.get("embedding") if isinstance(item, dict) else None
        if not isinstance(vector, list) or not vector:
            raise _fail(service, "embedding 向量为空")
        vectors.append([float(value) for value in vector])
    if len(vectors) != len(texts):
        raise _fail(service, f"embedding 数量不匹配：{len(vectors)} != {len(texts)}")
    _validate_vectors(service, vectors)
    return vectors, _usage_from_payload(payload)


def _remote_embeddings(
    service: ResolvedService, texts: list[str],
) -> list[list[float]]:
    vectors, _usage = _remote_embeddings_response(service, texts)
    return vectors


def embed_texts(
    conn: sqlite3.Connection,
    tenant_id: str,
    texts: list[str],
    *,
    service_id: str | None = None,
    model: str | None = None,
) -> tuple[list[list[float]], ResolvedService] | None:
    """Return embeddings + resolved service, or None when not configured."""
    service = resolve_service(
        conn, tenant_id, "embedding", service_id=service_id, model=model,
    )
    if service is None:
        return None
    if not texts:
        return [], service
    started = time.perf_counter()
    if service.kind in ("local", "onnx"):
        vectors = [_local_embedding(text) for text in texts]
        usage = {"input_tokens": _estimate_tokens(texts)}
    elif service.kind in ("fastembed", "onnx_local"):
        vectors = _fastembed_embeddings(service, texts)
        usage = {"input_tokens": _estimate_tokens(texts)}
    elif service.kind == "openai_compat":
        vectors, usage = _remote_embeddings_response(service, texts)
    else:
        raise _fail(service, f"不支持的向量服务类型：{service.kind}")
    if not usage.get("input_tokens"):
        usage["input_tokens"] = _estimate_tokens(texts)
    _record_service_usage(
        conn, tenant_id, service, source="embedding",
        input_tokens=usage.get("input_tokens", 0),
        output_tokens=usage.get("output_tokens", 0),
        cached_tokens=usage.get("cached_tokens", 0),
        cached_write_tokens=usage.get("cached_write_tokens", 0),
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
    return vectors, service


# ---- web search -----------------------------------------------------------------


def _normalize_search_results(
    kind: str, payload: Any,
) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    raw_items: Any = []
    if kind == "brave":
        web = payload.get("web")
        raw_items = web.get("results") if isinstance(web, dict) else []
    elif kind == "google":
        raw_items = payload.get("items")
    else:
        raw_items = payload.get("results") or payload.get("data") or payload.get("items")
    if not isinstance(raw_items, list):
        return []
    results: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        results.append({
            "title": str(item.get("title") or item.get("name") or ""),
            "url": str(item.get("url") or item.get("link") or ""),
            "snippet": str(
                item.get("content")
                or item.get("description")
                or item.get("snippet")
                or ""
            ),
            "score": item.get("score"),
        })
    return results


def web_search(
    conn: sqlite3.Connection,
    tenant_id: str,
    query: str,
    *,
    max_results: int = 5,
    service_id: str | None = None,
) -> dict[str, Any]:
    clean_query = query.strip()
    if not clean_query:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "query", "reason": "required"},
        )
    limit = max(1, min(int(max_results or 5), 20))
    started = time.perf_counter()
    service = resolve_service(
        conn, tenant_id, "search", service_id=service_id,
    )
    if service is None:
        return {
            "provider": "builtin",
            "configured": False,
            "degraded": True,
            "degradedReason": "search_service_not_configured",
            "query": clean_query,
            "results": [],
            "message": "未配置第三方搜索服务，已回退内置搜索（当前无联网结果）",
        }
    supported, unsupported_reason = families.preset_support(
        "search", service.provider_key,
    )
    if not supported:
        raise AppError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            details={
                "family": "search",
                "kind": service.kind,
                "providerKey": service.provider_key,
                "supported": False,
                "reason": unsupported_reason,
            },
        )
    if service.kind == "tavily":
        if not service.api_key:
            raise _fail(service, "api_key 未配置")
        raw, _ = _http(
            service.base_url + "/search",
            method="POST",
            headers=_auth_headers(service),
            payload={
                "api_key": service.api_key,
                "query": clean_query,
                "max_results": limit,
            },
            service=service,
        )
        payload = _json_payload(raw, service)
    elif service.kind == "brave":
        if not service.api_key:
            raise _fail(service, "api_key 未配置")
        url = service.base_url + "/res/v1/web/search?" + urlencode({
            "q": clean_query, "count": limit,
        })
        raw, _ = _http(
            url,
            headers={
                "X-Subscription-Token": service.api_key,
                "Accept": "application/json",
            },
            service=service,
        )
        payload = _json_payload(raw, service)
    elif service.kind == "google":
        cx = str(service.config.get("cx") or service.config.get("cseId") or "")
        if not cx:
            raise _fail(service, "Google 搜索需要配置 cx")
        url = service.base_url + "?" + urlencode({
            "key": service.api_key, "cx": cx, "q": clean_query, "num": limit,
        })
        raw, _ = _http(url, service=service)
        payload = _json_payload(raw, service)
    else:
        # Generic HTTP search adapter for custom/OpenAI-compatible providers.
        path = str(service.config.get("searchPath") or "/search")
        raw, _ = _http(
            service.base_url + (path if path.startswith("/") else "/" + path),
            method="POST",
            headers=_auth_headers(service),
            payload={"query": clean_query, "max_results": limit},
            service=service,
        )
        payload = _json_payload(raw, service)
    results = _normalize_search_results(service.kind, payload)[:limit]
    _record_service_usage(
        conn, tenant_id, service, source="search",
        input_tokens=_estimate_tokens([clean_query]),
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
    return {
        "provider": service.name,
        "serviceId": service.service_id,
        "kind": service.kind,
        "configured": True,
        "degraded": False,
        "degradedReason": None,
        "query": clean_query,
        "results": results,
    }


# ---- voice --------------------------------------------------------------------


def _multipart_file(
    fields: dict[str, str],
    file_field: str,
    filename: str,
    content: bytes,
    content_type: str,
) -> tuple[bytes, str]:
    boundary = "----polyopus" + secrets.token_hex(12)
    chunks: list[bytes] = []
    for key, value in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n"
            f"{value}\r\n".encode()
        )
    chunks.append(
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\";"
            f" filename=\"{filename}\"\r\nContent-Type: {content_type}\r\n\r\n"
        ).encode()
    )
    chunks.append(content)
    chunks.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def transcribe_audio(
    conn: sqlite3.Connection,
    tenant_id: str,
    audio: bytes,
    *,
    filename: str = "audio.webm",
    content_type: str = "audio/webm",
    model: str | None = None,
) -> dict[str, Any]:
    service = resolve_service(
        conn, tenant_id, "voice_stt", model=model,
    )
    if service is None:
        raise AppError("MODEL_NOT_CONFIGURED", details={"family": "voice_stt"})
    supported, unsupported_reason = families.preset_support(
        "voice_stt", service.provider_key,
    )
    if not supported:
        raise AppError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            details={
                "kind": service.kind, "family": "voice_stt",
                "supported": False, "reason": unsupported_reason,
            },
        )
    if service.kind != "openai_compat":
        raise AppError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            details={"kind": service.kind, "family": "voice_stt"},
        )
    if not service.model:
        raise _fail(service, "STT 模型未配置")
    body, multipart_type = _multipart_file(
        {"model": service.model}, "file", filename, audio, content_type,
    )
    raw, _ = _http(
        service.base_url + "/audio/transcriptions",
        method="POST",
        headers={
            **_auth_headers(service),
            "Content-Type": multipart_type,
        },
        body=body,
        service=service,
    )
    payload = _json_payload(raw, service)
    text = payload.get("text") if isinstance(payload, dict) else ""
    return {
        "text": str(text or ""),
        "provider": service.name,
        "serviceId": service.service_id,
        "model": service.model,
    }


def synthesize_speech(
    conn: sqlite3.Connection,
    tenant_id: str,
    text: str,
    *,
    voice: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    content = text.strip()
    if not content:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "text", "reason": "required"},
        )
    service = resolve_service(
        conn, tenant_id, "voice_tts", model=model,
    )
    if service is None:
        raise AppError("MODEL_NOT_CONFIGURED", details={"family": "voice_tts"})
    supported, unsupported_reason = families.preset_support(
        "voice_tts", service.provider_key,
    )
    if not supported:
        raise AppError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            details={
                "kind": service.kind, "family": "voice_tts",
                "supported": False, "reason": unsupported_reason,
            },
        )
    if service.kind != "openai_compat":
        raise AppError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            details={"kind": service.kind, "family": "voice_tts"},
        )
    if not service.model:
        raise _fail(service, "TTS 模型未配置")
    chosen_voice = (
        voice
        or str(service.config.get("voice") or "")
        or "alloy"
    )
    raw, content_type = _http(
        service.base_url + "/audio/speech",
        method="POST",
        headers=_auth_headers(service),
        payload={
            "model": service.model,
            "input": content,
            "voice": chosen_voice,
        },
        service=service,
    )
    return {
        "audioBase64": base64.b64encode(raw).decode("ascii"),
        "mime": content_type or "audio/mpeg",
        "provider": service.name,
        "serviceId": service.service_id,
        "model": service.model,
        "voice": chosen_voice,
    }


# ---- media generation -----------------------------------------------------------


def generate_media(
    conn: sqlite3.Connection,
    tenant_id: str,
    capability: str,
    prompt: str,
    *,
    model: str | None = None,
    size: str | None = None,
    count: int = 1,
) -> dict[str, Any]:
    if capability not in ("image", "video"):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "capability", "reason": "image|video"},
        )
    clean_prompt = prompt.strip()
    if not clean_prompt:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "prompt", "reason": "required"},
        )
    service = resolve_service(
        conn, tenant_id, "generation", capability=capability, model=model,
    )
    if service is None:
        raise AppError(
            "MODEL_NOT_CONFIGURED",
            details={"family": "generation", "capability": capability},
        )
    supported, unsupported_reason = families.preset_support(
        "generation", service.provider_key,
    )
    if not supported:
        raise AppError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            details={
                "family": "generation", "capability": capability,
                "kind": service.kind, "providerKey": service.provider_key,
                "supported": False, "reason": unsupported_reason,
            },
        )
    return _generate_with_service(
        service, capability, clean_prompt, size=size, count=count,
    )


def _generate_with_service(
    service: ResolvedService,
    capability: str,
    prompt: str,
    *,
    size: str | None = None,
    count: int = 1,
) -> dict[str, Any]:
    if not service.base_url:
        raise _fail(service, "base_url 未配置")
    if not service.model:
        raise _fail(service, "生成模型未配置")
    if capability == "image":
        path = str(service.config.get("imagePath") or "/images/generations")
        payload: dict[str, Any] = {
            "model": service.model,
            "prompt": prompt,
            "n": max(1, min(int(count or 1), 4)),
        }
        if size:
            payload["size"] = size
    else:
        default_video = (
            "/contents/generations/tasks"
            if service.kind == "ark" else "/videos/generations"
        )
        path = str(service.config.get("videoPath") or default_video)
        if service.kind == "ark":
            payload = {
                "model": service.model,
                "content": [{"type": "text", "text": prompt}],
            }
        else:
            payload = {"model": service.model, "prompt": prompt}
    raw, _ = _http(
        service.base_url + (path if path.startswith("/") else "/" + path),
        method="POST",
        headers=_auth_headers(service),
        payload=payload,
        timeout=120,
        service=service,
    )
    result = _json_payload(raw, service)
    return {
        "serviceId": service.service_id,
        "provider": service.name,
        "kind": service.kind,
        "capability": capability,
        "model": service.model,
        "result": result,
    }


# ---- decision scoring -----------------------------------------------------------


def _local_scores(query: str, items: list[dict[str, Any]]) -> dict[str, float]:
    query_tokens = {token for token in _tokens(query) if len(token) > 1}
    if not query_tokens:
        return {str(item["id"]): 1.0 for item in items}
    scores: dict[str, float] = {}
    for item in items:
        text = " ".join(
            str(item.get(key) or "")
            for key in ("name", "description", "content", "title")
        )
        tokens = {token for token in _tokens(text) if len(token) > 1}
        shared = len(query_tokens & tokens)
        scores[str(item["id"])] = round(
            min(1.0, shared / max(1, len(query_tokens))), 4,
        )
    return scores


def _parse_scores(content: str, ids: list[str]) -> dict[str, float]:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.S)
        if not match:
            return {}
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError:
            return {}
    if not isinstance(parsed, dict):
        return {}
    raw = parsed.get("scores") if isinstance(parsed.get("scores"), dict) else parsed
    scores: dict[str, float] = {}
    if not isinstance(raw, dict):
        return {}
    for key in ids:
        value = raw.get(key)
        if isinstance(value, (int, float)):
            scores[key] = max(0.0, min(1.0, float(value)))
    return scores


def _direct_decision_url(base_url: str) -> bool:
    """O-19: `/decisions` is the direct decision contract (not OpenAI chat)."""
    return base_url.rstrip("/").endswith("/decisions")


def _parse_decision_payload(payload: Any, ids: list[str]) -> dict[str, float]:
    """Normalize direct `/decisions` responses into id -> 0..1 scores."""
    if isinstance(payload, list):
        return _parse_decision_payload({"results": payload}, ids)
    if not isinstance(payload, dict):
        return {}
    raw: Any = payload.get("scores")
    if not isinstance(raw, dict):
        for key in ("results", "decisions", "items"):
            entries = payload.get(key)
            if not isinstance(entries, list):
                continue
            parsed: dict[str, float] = {}
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                entry_id = str(
                    entry.get("id")
                    or entry.get("itemId")
                    or entry.get("item_id")
                    or entry.get("candidateId")
                    or ""
                )
                if not entry_id:
                    continue
                for field in (
                    "score", "probability", "probability_score", "relevance",
                ):
                    value = entry.get(field)
                    if isinstance(value, (int, float)):
                        parsed[entry_id] = max(0.0, min(1.0, float(value)))
                        break
            if parsed:
                return {key: value for key, value in parsed.items() if key in ids}
        if any(str(key) in ids for key in payload):
            raw = payload
    if not isinstance(raw, dict):
        return {}
    scores: dict[str, float] = {}
    for key in ids:
        value = raw.get(key)
        if isinstance(value, (int, float)):
            scores[key] = max(0.0, min(1.0, float(value)))
    return scores


def _decision_remote_scores(
    service: ResolvedService,
    query: str,
    items: list[dict[str, Any]],
    ids: list[str],
) -> tuple[dict[str, float], dict[str, int]]:
    """One decision client for both direct `/decisions` and OpenAI compat."""
    if _direct_decision_url(service.base_url):
        raw, _ = _http(
            service.base_url,
            method="POST",
            headers=_auth_headers(service),
            payload={
                "model": service.model,
                "query": query,
                "items": items,
            },
            service=service,
        )
        payload = _json_payload(raw, service)
        scores = _parse_decision_payload(payload, ids)
        usage = _usage_from_payload(payload)
        if not usage.get("input_tokens"):
            usage["input_tokens"] = _estimate_tokens(
                [query, json.dumps(items, ensure_ascii=False)],
            )
        return scores, usage
    messages = [
        {
            "role": "system",
            "content": (
                "You are a routing decision model. Return ONLY JSON: "
                '{"scores": {"<id>": <0..1>}}. Higher means more relevant.'
            ),
        },
        {
            "role": "user",
            "content": json.dumps(
                {"query": query, "items": items},
                ensure_ascii=False,
            ),
        },
    ]
    raw, _ = _http(
        service.base_url + "/chat/completions",
        method="POST",
        headers=_auth_headers(service),
        payload={
            "model": service.model,
            "messages": messages,
            "temperature": 0,
            "stream": False,
            "response_format": {"type": "json_object"},
        },
        service=service,
    )
    payload = _json_payload(raw, service)
    content = ""
    if isinstance(payload, dict):
        choices = payload.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            message = choices[0].get("message")
            if isinstance(message, dict):
                content = str(message.get("content") or "")
    scores = _parse_scores(content, ids)
    usage = _usage_from_payload(payload)
    if not usage.get("input_tokens"):
        usage["input_tokens"] = _estimate_tokens([
            str(message.get("content") or "") if isinstance(message, dict) else ""
            for message in messages
        ])
    if not usage.get("output_tokens"):
        usage["output_tokens"] = _estimate_tokens([content])
    return scores, usage


def decision_scores(
    conn: sqlite3.Connection,
    tenant_id: str,
    items: list[dict[str, Any]],
    *,
    query: str = "",
    service_id: str | None = None,
    model: str | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, float] | None:
    """Score candidate items 0..1; None when decision model is disabled.

    ``diagnostics`` (when provided) receives provider/model/mode and
    ``degraded``/``degradedReason`` so callers can surface silent fallbacks.
    """
    diag = diagnostics if diagnostics is not None else {}
    if not items:
        diag.update(enabled=True, degraded=False, degradedReason=None)
        return {}
    service = resolve_service(
        conn, tenant_id, "decision", service_id=service_id, model=model,
    )
    if service is None:
        diag.update(enabled=False, degraded=False, degradedReason=None)
        return None
    ids = [str(item["id"]) for item in items]
    started = time.perf_counter()
    local_mode = service.kind == "local" or not service.base_url or not service.model
    mode = "local" if local_mode else (
        "decisions" if _direct_decision_url(service.base_url) else "openai_compat"
    )
    diag.update({
        "enabled": True,
        "serviceId": service.service_id,
        "provider": service.name,
        "model": service.model,
        "mode": mode,
        "degraded": False,
        "degradedReason": None,
        "localFallback": local_mode,
    })
    if local_mode:
        scores = _local_scores(query, items)
        _record_service_usage(
            conn, tenant_id, service, source="decision",
            input_tokens=_estimate_tokens(
                [query, json.dumps(items, ensure_ascii=False)],
            ),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        return scores
    with tracing.span(
        "model.decision", service_id=service.service_id,
        provider=service.name, mode=mode,
    ) as current:
        try:
            scores, usage = _decision_remote_scores(
                service, query, items, ids,
            )
            if not scores:
                raise AppError(
                    "MODEL_NOT_AVAILABLE",
                    details={
                        "reason": "empty_or_invalid_response",
                        "family": "decision",
                        "serviceId": service.service_id,
                    },
                )
        except Exception as exc:  # noqa: BLE001 - degrade explicitly, never silent
            if isinstance(exc, AppError):
                details = exc.details if isinstance(exc.details, dict) else {}
                reason = str(
                    details.get("reason") or exc.message or exc.normalized_code()
                )
                degraded_reason = f"{exc.normalized_code()}: {reason}"
            else:
                degraded_reason = f"{type(exc).__name__}: {exc}"
            degraded_reason = degraded_reason[:300]
            scores = _local_scores(query, items)
            diag["degraded"] = True
            diag["degradedReason"] = degraded_reason
            diag["localFallback"] = True
            current.set_attribute("model.decision.degraded", True)
            current.set_attribute("model.decision.degraded_reason", degraded_reason)
            tlog.log(
                logger, 30, "model.decision_degraded",
                service_id=service.service_id, provider=service.name,
                mode=mode, reason=degraded_reason,
            )
            return scores
        current.set_attribute("model.decision.degraded", False)
        _record_service_usage(
            conn, tenant_id, service, source="decision",
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_tokens=usage.get("cached_tokens", 0),
            cached_write_tokens=usage.get("cached_write_tokens", 0),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        return scores


def decision_filter_settings(
    conn: sqlite3.Connection, tenant_id: str,
) -> dict[str, Any] | None:
    payload = families.list_services(conn, tenant_id, "decision")
    settings = payload["settings"]
    if not settings.get("enabled"):
        return None
    if not settings.get("defaultServiceId"):
        return None
    config = settings.get("config") or {}
    return {
        "filterSkills": bool(config.get("filterSkills", True)),
        "filterTools": bool(config.get("filterTools", False)),
        "filterMembers": bool(config.get("filterMembers", True)),
        "threshold": float(config.get("threshold", 0.5)),
        "toolThreshold": int(config.get("toolThreshold", 8)),
    }


def filter_decision_candidates(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    query: str,
    tools: list[dict[str, Any]] | None = None,
    skills: list[dict[str, Any]] | None = None,
    members: list[dict[str, Any]] | None = None,
) -> dict[str, set[str]] | None:
    """Return IDs kept per category, or None when decision is disabled."""
    settings = decision_filter_settings(conn, tenant_id)
    if settings is None:
        return None
    items: list[dict[str, Any]] = []
    filter_tools = bool(settings["filterTools"]) and bool(tools) and (
        len(tools or []) > int(settings.get("toolThreshold", 8))
    )
    if filter_tools and tools:
        items.extend({**item, "id": f"tool:{item['id']}"} for item in tools)
    if settings["filterSkills"] and skills:
        items.extend({**item, "id": f"skill:{item['id']}"} for item in skills)
    if settings["filterMembers"] and members:
        items.extend({**item, "id": f"member:{item['id']}"} for item in members)
    if not items:
        return {
            "tools": {str(item["id"]) for item in (tools or [])},
            "skills": {str(item["id"]) for item in (skills or [])},
            "members": {str(item["id"]) for item in (members or [])},
        }
    scores = decision_scores(conn, tenant_id, items, query=query) or {}
    threshold = float(settings.get("threshold", 0.5))
    kept: dict[str, set[str]] = {
        "tools": set(),
        "skills": set(),
        "members": set(),
    }
    category_key = {"tool": "tools", "skill": "skills", "member": "members"}
    for item in items:
        item_id = str(item["id"])
        category, original = item_id.split(":", 1)
        if scores.get(item_id, 0.0) >= threshold:
            kept[category_key[category]].add(original)
    return kept


def test_service(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    service_id: str,
    model: str | None = None,
    capability: str | None = None,
    input_text: str = "ping",
) -> dict[str, Any]:
    """Probe one configured model-family service (embedding/generation)."""
    family = families.service_family(conn, tenant_id, service_id)
    _preset_family, preset_supported, preset_reason = families.service_support(
        service_id,
    )
    if not preset_supported:
        return {
            "ok": False,
            "family": family,
            "serviceId": service_id,
            "supported": False,
            "detail": f"暂不支持：{preset_reason}",
        }
    if family == "generation":
        cap = capability if capability in ("image", "video") else "image"
        try:
            service = resolve_service(
                conn, tenant_id, "generation", service_id=service_id,
                capability=cap, model=model,
            )
            if service is None:
                return {
                    "ok": False,
                    "family": family,
                    "detail": "服务未启用或没有可用模型",
                }
            result = _generate_with_service(
                service, cap, input_text.strip() or "ping",
            )
            return {
                "ok": True,
                "family": family,
                "provider": service.name,
                "serviceId": service.service_id,
                "model": service.model,
                "capability": cap,
                "detail": f"{service.model} 请求已提交",
                "result": result.get("result"),
            }
        except AppError as exc:
            return {
                "ok": False,
                "family": family,
                "model": model,
                "detail": str(exc),
            }
    if family == "decision":
        try:
            service = resolve_service(
                conn, tenant_id, "decision", service_id=service_id, model=model,
            )
            if service is None:
                return {
                    "ok": False,
                    "family": family,
                    "detail": "服务未启用或尚未配置",
                }
            if service.kind == "local":
                return {
                    "ok": True,
                    "family": family,
                    "provider": service.name,
                    "serviceId": service.service_id,
                    "model": service.model,
                    "detail": "本地决策评分已就绪",
                }
            if not service.base_url:
                return {
                    "ok": False,
                    "family": family,
                    "detail": "服务地址未配置",
                }
            diag: dict[str, Any] = {}
            scores = decision_scores(
                conn, tenant_id,
                [{"id": "ping", "name": "ping", "description": "connectivity probe"}],
                query="ping", service_id=service_id, model=model,
                diagnostics=diag,
            )
            if scores is None:
                return {
                    "ok": False,
                    "family": family,
                    "detail": "服务未启用或尚未配置",
                }
            if diag.get("degraded"):
                return {
                    "ok": False,
                    "family": family,
                    "provider": service.name,
                    "serviceId": service.service_id,
                    "model": service.model,
                    "degraded": True,
                    "degradedReason": diag.get("degradedReason"),
                    "detail": f"降级：{diag.get('degradedReason')}",
                }
            return {
                "ok": True,
                "family": family,
                "provider": service.name,
                "serviceId": service.service_id,
                "model": service.model,
                "mode": diag.get("mode"),
                "detail": "服务可访问",
            }
        except AppError as exc:
            return {
                "ok": False,
                "family": family,
                "detail": str(exc),
            }
    if family in ("voice_stt", "voice_tts"):
        try:
            service = resolve_service(
                conn, tenant_id, family, service_id=service_id, model=model,
            )
            if service is None:
                return {
                    "ok": False,
                    "family": family,
                    "detail": "服务未启用或尚未配置",
                }
            if service.kind != "openai_compat":
                return {
                    "ok": False,
                    "family": family,
                    "supported": False,
                    "detail": "当前语音服务类型暂不支持在线探测",
                }
            from polyopus.domains.models.service import fetch_models_from_url

            fetched = fetch_models_from_url(service.base_url, service.api_key)
            if not fetched.get("ok"):
                return {
                    "ok": False,
                    "family": family,
                    "detail": str(fetched.get("detail") or "probe failed"),
                }
            return {
                "ok": True,
                "family": family,
                "provider": service.name,
                "serviceId": service.service_id,
                "model": service.model,
                "detail": "凭证可用",
            }
        except AppError as exc:
            return {
                "ok": False,
                "family": family,
                "detail": str(exc),
            }
    if family != "embedding":
        return {
            "ok": False,
            "family": family,
            "detail": "当前仅支持测试 Embedding / Generation / Voice 服务",
        }
    try:
        service = resolve_service(
            conn, tenant_id, "embedding", service_id=service_id, model=model,
        )
        if service is None:
            return {
                "ok": False,
                "family": family,
                "detail": "服务未启用或没有可用模型",
            }
        if service.kind in ("local", "onnx"):
            vectors = [_local_embedding(input_text)]
        elif service.kind in ("fastembed", "onnx_local"):
            vectors = _fastembed_embeddings(service, [input_text])
        elif service.kind == "openai_compat":
            vectors = _remote_embeddings(service, [input_text])
        else:
            raise _fail(service, f"不支持的向量服务类型：{service.kind}")
        strategy = embedding_strategy(service)
        semantic = embedding_semantic(service)
        detail_suffix = (
            " · local-hash（非语义）" if strategy == "local-hash"
            else " · local-onnx（语义）" if strategy == "local-onnx"
            else ""
        )
        return {
            "ok": True,
            "family": family,
            "provider": service.name,
            "serviceId": service.service_id,
            "model": service.model,
            "dimension": len(vectors[0]) if vectors else 0,
            "embeddingStrategy": strategy,
            "semantic": semantic,
            "detail": (
                f"{service.model} · {len(vectors[0]) if vectors else 0} 维"
                f"{detail_suffix}"
            ),
        }
    except AppError as exc:
        return {
            "ok": False,
            "family": family,
            "model": model,
            "detail": str(exc),
        }


__all__ = [
    "ResolvedService",
    "decision_filter_settings",
    "decision_scores",
    "embed_texts",
    "embedding_feature_state",
    "embedding_prerequisites",
    "embedding_semantic",
    "embedding_strategy",
    "filter_decision_candidates",
    "generate_media",
    "resolve_service",
    "synthesize_speech",
    "test_service",
    "transcribe_audio",
    "web_search",
]

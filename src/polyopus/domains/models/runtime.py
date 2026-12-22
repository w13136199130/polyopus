"""Runtime adapters for configured model-family services.

The admin pages configure embedding / generation / voice / decision / search
services. This module is the single place that resolves the active service and
performs the actual calls, so knowledge, tools and APIs all agree on routing.
"""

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

TENANT = "default"


@dataclass(frozen=True)
class ResolvedService:
    service_id: str
    family: str
    provider_key: str
    name: str
    kind: str
    base_url: str
    api_key: str
    model: str
    models: tuple[str, ...]
    config: dict[str, Any]
    builtin: bool


def _decrypt_key(conn: sqlite3.Connection, tenant_id: str, service_id: str) -> str:
    row = conn.execute(
        "SELECT api_key_enc FROM model_services"
        " WHERE tenant_id = ? AND service_id = ?",
        (tenant_id, service_id),
    ).fetchone()
    raw = str(row["api_key_enc"] or "") if row is not None else ""
    if not raw:
        return ""
    try:
        from polyopus.config import load_settings

        plain, migrated = secretbox.decrypt_migrate(
            raw, load_settings().secret_key, purpose="provider",
        )
        if migrated is not None:
            conn.execute(
                "UPDATE model_services SET api_key_enc = ?, updated_at = ?"
                " WHERE tenant_id = ? AND service_id = ?",
                (migrated, int(time.time()), tenant_id, service_id),
            )
            conn.commit()
        return plain
    except (ValueError, TypeError):
        return raw


def _route_service(
    family: str,
    kind: str,
    settings: dict[str, Any],
) -> tuple[str | None, str | None]:
    """Return (service_id, model) from family-level routing settings."""
    if kind == "generation":
        if not settings.get("enabled"):
            return None, None
        key = {
            "image": "defaultImageServiceId",
            "video": "defaultVideoServiceId",
        }.get(family)
        route = str(settings.get("config", {}).get(key or "") or "")
        if not route:
            route = str(settings.get("defaultServiceId") or "")
        if not route:
            return None, None
        if "::" in route:
            service_id, model = route.split("::", 1)
            return service_id or None, model or None
        return route, None
    if kind == "decision":
        if not settings.get("enabled"):
            return None, None
        return str(settings.get("defaultServiceId") or "") or None, None
    if kind in ("voice_stt", "voice_tts"):
        current = str(settings.get("defaultServiceId") or "")
        if current:
            return current, None
        return families._preset_id(kind, "browser"), None
    return str(settings.get("defaultServiceId") or "") or None, None


def resolve_service(
    conn: sqlite3.Connection,
    tenant_id: str,
    family: str,
    *,
    service_id: str | None = None,
    model: str | None = None,
    capability: str | None = None,
) -> ResolvedService | None:
    """Resolve the active configured service for one family.

    Returns None when no service is selected/configured (callers fall back).
    """
    fam = families._check_family(family)
    payload = families.list_services(conn, tenant_id, fam)
    settings = payload["settings"]
    selected_id = service_id
    route_model: str | None = None
    if not selected_id:
        if fam == "generation":
            selected_id, route_model = _route_service(
                capability or "image", "generation", settings,
            )
        else:
            selected_id, route_model = _route_service(
                capability or fam, fam, settings,
            )
    if not selected_id:
        return None
    item = next(
        (row for row in payload["items"] if row["serviceId"] == selected_id),
        None,
    )
    if item is None or not item.get("configured") or not item.get("enabled"):
        return None
    models = tuple(str(value) for value in item.get("models") or [])
    config = dict(item.get("config") or {})
    raw_settings = config.get("modelSettings")
    model_settings = raw_settings if isinstance(raw_settings, dict) else {}
    enabled_models = tuple(
        name for name in models
        if not (
            isinstance(model_settings.get(name), dict)
            and model_settings[name].get("enabled") is False
        )
    )
    if models and not enabled_models and not model:
        return None
    candidate_models = enabled_models if not model else models
    preferred = str(config.get("model") or config.get("defaultModel") or "")
    if preferred and preferred not in candidate_models:
        preferred = ""
    target_model = (
        model
        or route_model
        or preferred
        or (candidate_models[0] if candidate_models else "")
    )
    return ResolvedService(
        service_id=str(item["serviceId"]),
        family=fam,
        provider_key=str(item.get("providerKey") or ""),
        name=str(item.get("name") or item["serviceId"]),
        kind=str(item.get("kind") or "custom"),
        base_url=str(item.get("baseUrl") or "").rstrip("/"),
        api_key=_decrypt_key(conn, tenant_id, str(item["serviceId"])),
        model=target_model,
        models=models,
        config=config,
        builtin=bool(item.get("builtin")),
    )


# ---- HTTP helpers -------------------------------------------------------------


def _fail(service: ResolvedService | None, detail: str) -> AppError:
    return AppError(
        "MODEL_NOT_AVAILABLE",
        details={
            "reason": detail[:300],
            "family": service.family if service else "",
            "serviceId": service.service_id if service else "",
        },
    )


def _http(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: object | None = None,
    body: bytes | None = None,
    timeout: int = 45,
    service: ResolvedService | None = None,
) -> tuple[bytes, str]:
    data = body
    request_headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    if headers:
        request_headers.update(headers)
    request = Request(url, data=data, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            return (
                response.read(),
                str(response.headers.get("Content-Type") or ""),
            )
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:280]
        raise _fail(service, f"HTTP {exc.code}: {detail}") from exc
    except (URLError, OSError) as exc:
        raise _fail(service, str(exc)[:280]) from exc


def _json_payload(raw: bytes, service: ResolvedService | None) -> Any:
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise _fail(service, "provider returned invalid JSON") from exc


def _auth_headers(service: ResolvedService) -> dict[str, str]:
    return (
        {"Authorization": f"Bearer {service.api_key}"}
        if service.api_key
        else {}
    )


# ---- embeddings ---------------------------------------------------------------


def _tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for run in re.findall(r"[一-鿿]+|[A-Za-z0-9_.\-/]+", text):
        if re.match(r"[一-鿿]", run):
            if len(run) == 1:
                tokens.append(run)
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
        else:
            tokens.append(run.lower())
    return tokens


def embedding_strategy(service: ResolvedService) -> str:
    """How an embedding service computes vectors (P2-02 / D-04 honesty)."""
    if service.kind in ("local", "onnx"):
        return "local-hash"
    if service.kind in ("fastembed", "onnx_local"):
        return "local-onnx"
    if service.kind == "openai_compat":
        return "remote"
    return "unknown"


def embedding_semantic(service: ResolvedService) -> bool:
    return embedding_strategy(service) in ("remote", "local-onnx")


def embedding_feature_state(
    conn: sqlite3.Connection, tenant_id: str,
) -> dict[str, Any]:
    """Separate the family feature switch from resolved provider readiness."""
    payload = families.list_services(conn, tenant_id, "embedding")
    settings = payload["settings"]
    feature_enabled = bool(settings.get("enabled"))
    service = (
        resolve_service(conn, tenant_id, "embedding")
        if feature_enabled else None
    )
    if not feature_enabled:
        reason = "feature_disabled"
    elif service is None:
        reason = "service_not_configured"
    else:
        reason = None
    return {
        "featureEnabled": feature_enabled,
        "service": service,
        "selectedServiceId": settings.get("defaultServiceId"),
        "reason": reason,
    }


def embedding_prerequisites(service: ResolvedService) -> list[dict[str, Any]]:
    """Provider/model/dependency checks returned by retrieval capabilities."""
    checks: list[dict[str, Any]] = []
    model_ok = bool(service.model.strip())
    checks.append({
        "id": "embedding_model",
        "ok": model_ok,
        "detail": service.model or "embedding 模型未配置",
    })
    strategy = embedding_strategy(service)
    if service.kind == "openai_compat":
        checks.append({
            "id": "provider_base_url",
            "ok": bool(service.base_url),
            "detail": service.base_url or "base_url 未配置",
        })
    elif service.kind in ("fastembed", "onnx_local"):
        ok, detail = _fastembed_available()
        checks.append({
            "id": "fastembed",
            "ok": ok,
            "detail": detail,
        })
    elif strategy == "local-hash":
        checks.append({
            "id": "local_hash",
            "ok": True,
            "detail": "local-hash 非语义向量（仅开发/测试）",
        })
    else:
        checks.append({
            "id": "embedding_provider",
            "ok": False,
            "detail": f"不支持的向量服务类型：{service.kind}",
        })
    return checks


_FASTEMBED_LOCK = threading.Lock()
_FASTEMBED_MODELS: dict[str, Any] = {}


def _fastembed_available() -> tuple[bool, str]:
    try:
        import fastembed  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        return False, "fastembed 未安装（可选依赖：pip install fastembed）"
    return True, "fastembed 本地 ONNX 就绪"


def _fastembed_embeddings(
    service: ResolvedService, texts: list[str],
) -> list[list[float]]:
    try:
        from fastembed import TextEmbedding
    except ImportError as exc:
        raise _fail(service, "fastembed 未安装（可选依赖：pip install fastembed）") from exc
    model_name = service.model or "BAAI/bge-small-zh-v1.5"
    with _FASTEMBED_LOCK:
        model = _FASTEMBED_MODELS.get(model_name)
        if model is None:
            try:
                model = TextEmbedding(model_name=model_name)
            except Exception as exc:  # noqa: BLE001 - provider dependency failure
                raise _fail(service, f"fastembed 模型加载失败：{exc}") from exc
            _FASTEMBED_MODELS[model_name] = model
    try:
        vectors = [[float(value) for value in vector] for vector in model.embed(texts)]
    except Exception as exc:  # noqa: BLE001 - optional local runtime failure
        raise _fail(service, f"fastembed 推理失败：{exc}") from exc
    _validate_vectors(service, vectors)
    return vectors


def _validate_vectors(
    service: ResolvedService, vectors: list[list[float]],
) -> None:
    if not vectors:
        return
    dimensions = {len(vector) for vector in vectors}
    if 0 in dimensions:
        raise _fail(service, "embedding 向量为空")
    if len(dimensions) != 1:
        raise _fail(service, f"embedding 维度不一致：{sorted(dimensions)}")


def _local_embedding(text: str, dim: int = 256) -> list[float]:
    """Deterministic local token-hash embedding (local-hash, non-semantic)."""
    vector = [0.0] * dim
    for token in _tokens(text):
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if digest[4] & 1 else -1.0
        vector[index] += sign
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0.0:
        vector[0] = 1.0
        return vector
    return [value / norm for value in vector]


def _estimate_tokens(texts: list[str]) -> int:
    return sum(max(1, len(text) // 4) for text in texts)


def _usage_from_payload(payload: Any) -> dict[str, int]:
    usage: dict[str, int] = {}
    if not isinstance(payload, dict):
        return usage
    raw = payload.get("usage")
    if not isinstance(raw, dict):
        return usage
    def pick(*keys: str) -> int:
        for key in keys:
            value = raw.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return max(0, int(value))
        return 0
    usage["input_tokens"] = pick("prompt_tokens", "input_tokens", "total_tokens")
    usage["output_tokens"] = pick("completion_tokens", "output_tokens")
    details = raw.get("prompt_tokens_details")
    if isinstance(details, dict):
        usage["cached_tokens"] = max(
            usage.get("cached_tokens", 0),
            int(details.get("cached_tokens") or 0),
        )
        usage["cached_write_tokens"] = max(
            usage.get("cached_write_tokens", 0),
            int(details.get("cache_creation_input_tokens") or 0),
        )
    return usage


def _record_service_usage(
    conn: sqlite3.Connection,
    tenant_id: str,
    service: ResolvedService,
    *,
    source: str,
    input_tokens: int,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    cached_write_tokens: int = 0,
    latency_ms: int | None = None,
) -> None:
    if not (input_tokens or output_tokens):
        return
    model = (service.model or "").strip() or service.service_id
    try:
        from polyopus.domains.usage import service as usage_svc

        usage_svc.record_usage(
            conn, tenant_id=tenant_id, model=model,
            provider=service.service_id, source=source,
            input_tokens=input_tokens, output_tokens=output_tokens,
            cached_tokens=cached_tokens,
            cached_write_tokens=cached_write_tokens,
            latency_ms=latency_ms,
        )
    except Exception:  # noqa: BLE001 - metering must not break the model call
        return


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
    service = resolve_service(
        conn, tenant_id, "search", service_id=service_id,
    )
    if service is None:
        return {
            "provider": "builtin",
            "configured": False,
            "degraded": True,
            "query": clean_query,
            "results": [],
            "message": "未配置第三方搜索服务，已回退内置搜索（当前无联网结果）",
        }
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
    return {
        "provider": service.name,
        "serviceId": service.service_id,
        "kind": service.kind,
        "configured": True,
        "degraded": False,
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
    if service.kind == "browser":
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "browser_stt_is_client_side"},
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
    if service.kind == "browser":
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "browser_tts_is_client_side"},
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


def decision_scores(
    conn: sqlite3.Connection,
    tenant_id: str,
    items: list[dict[str, Any]],
    *,
    query: str = "",
    service_id: str | None = None,
) -> dict[str, float] | None:
    """Score candidate items 0..1; None when decision model is disabled."""
    if not items:
        return {}
    service = resolve_service(
        conn, tenant_id, "decision", service_id=service_id,
    )
    if service is None:
        return None
    ids = [str(item["id"]) for item in items]
    started = time.perf_counter()
    if service.kind == "local" or not service.base_url or not service.model:
        scores = _local_scores(query, items)
        _record_service_usage(
            conn, tenant_id, service, source="decision",
            input_tokens=_estimate_tokens(
                [query, json.dumps(items, ensure_ascii=False)],
            ),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        return scores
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
    if not scores:
        scores = _local_scores(query, items)
    usage = _usage_from_payload(payload)
    if not usage.get("input_tokens"):
        usage["input_tokens"] = _estimate_tokens([
            str(message.get("content") or "") if isinstance(message, dict) else ""
            for message in messages
        ])
    if not usage.get("output_tokens"):
        usage["output_tokens"] = _estimate_tokens([content])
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
            if service.base_url.rstrip("/").endswith("/decisions"):
                raw, _ = _http(
                    service.base_url,
                    method="POST",
                    headers=_auth_headers(service),
                    payload={
                        "model": service.model,
                        "query": "ping",
                        "items": [{
                            "id": "ping", "name": "ping",
                            "description": "connectivity probe",
                        }],
                    },
                    service=service,
                )
                _json_payload(raw, service)
                return {
                    "ok": True,
                    "family": family,
                    "provider": service.name,
                    "serviceId": service.service_id,
                    "model": service.model,
                    "detail": "服务可访问",
                }
            scores = decision_scores(
                conn, tenant_id,
                [{"id": "ping", "name": "ping", "description": "connectivity probe"}],
                query="ping", service_id=service_id,
            )
            if scores is None:
                return {
                    "ok": False,
                    "family": family,
                    "detail": "服务未启用或尚未配置",
                }
            return {
                "ok": True,
                "family": family,
                "provider": service.name,
                "serviceId": service.service_id,
                "model": service.model,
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

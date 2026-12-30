"""Model runtime service resolution, HTTP helpers and local embedding support.

Split from runtime.py (LV3-02) so the runtime facade stays below the module
size ceiling. Tests monkeypatch ``runtime._http`` for runtime API calls; the
HTTP caller itself remains imported into runtime.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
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
        # O-19: unsupported browser default removed; only an explicitly
        # configured, supported service resolves.
        current = str(settings.get("defaultServiceId") or "")
        return (current or None), None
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
    if item is not None and item.get("supported") is False:
        raise AppError(
            "CLOUD_PROVIDER_UNSUPPORTED",
            details={
                "family": fam,
                "serviceId": selected_id,
                "kind": str(item.get("kind") or ""),
                "supported": False,
                "reason": str(item.get("unsupportedReason") or "service_unsupported"),
            },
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
            payload = (
                response.read(),
                str(response.headers.get("Content-Type") or ""),
            )
            if service is not None:
                from polyopus.kernel.models.health import default_registry

                default_registry().record_success(service.service_id)
            return payload
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:280]
        if service is not None:
            from polyopus.kernel.models.health import default_registry

            kind = (
                "rate_limit" if exc.code == 429
                else "auth" if exc.code in (401, 403)
                else "upstream" if exc.code >= 500
                else "client"
            )
            default_registry().record_failure(service.service_id, kind)
        raise _fail(service, f"HTTP {exc.code}: {detail}") from exc
    except (URLError, OSError) as exc:
        if service is not None:
            from polyopus.kernel.models.health import default_registry

            default_registry().record_failure(service.service_id, "network")
        raise _fail(service, str(exc)[:280]) from exc


def _json_payload(raw: bytes, service: ResolvedService | None) -> Any:
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        if service is not None:
            from polyopus.kernel.models.health import default_registry

            default_registry().record_failure(service.service_id, "upstream")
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
            requested_model=model,
            finish_reason="stop",
            attempt_status="completed",
            caps_json=json.dumps(
                {
                    "family": service.family,
                    "kind": service.kind,
                    "model": service.model,
                },
                ensure_ascii=False,
            ),
            duration_ms=latency_ms,
        )
        from polyopus.kernel.models.health import default_registry

        default_registry().record_success(service.service_id)
    except Exception:  # noqa: BLE001 - metering must not break the model call
        return

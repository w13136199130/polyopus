"""Safe HTTP transport for connector adapters (SSRF, retries, rate limits).

Every outbound call goes through ``request`` so the same rules apply to OAuth
token exchange, refresh, revoke, probe/discovery and tool execution:

- only http(s) URLs without embedded credentials;
- HTTPS required unless ``allowPrivateNetwork`` is explicitly set;
- loopback/private/link-local targets blocked unless opted in;
- redirects are not followed;
- bounded response bodies and timeouts;
- retry with exponential backoff on 429/5xx and transient network errors;
- classification into stable AppError codes;
- an injectable token-bucket rate limiter (memory default, shared SQLite store
  for multi-worker tool calls).

All connections are made through ``platform.security.egress`` so the resolved
IP is pinned (DNS rebinding/TOCTOU safe) and duplicate SSRF logic stays out of
this module; connector-specific AppError codes are mapped by thin wrappers.
"""

from __future__ import annotations

import base64
import http.client
import json
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from polyopus.platform.errors import AppError
from polyopus.platform.security import egress
from polyopus.platform.security.rate_limit import (
    MemoryRateLimitStore,
    RateLimitStore,
    SqliteRateLimitStore,
)

MAX_RESPONSE_BYTES = 512 * 1024
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_RETRIES = 2
DEFAULT_RETRY_BASE_SECONDS = 0.2
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def allow_private(config: dict[str, Any]) -> bool:
    return bool(
        config.get("allowPrivateNetwork")
        or config.get("allow_private_network")
    )


def timeout_seconds(config: dict[str, Any]) -> float:
    raw = config.get("timeoutSeconds", config.get("timeout_seconds"))
    try:
        value = float(raw) if raw is not None else DEFAULT_TIMEOUT_SECONDS
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(1.0, min(value, 30.0))


def retry_settings(config: dict[str, Any]) -> tuple[int, float]:
    raw_retries = config.get("maxRetries", config.get("max_retries"))
    try:
        retries = int(raw_retries) if raw_retries is not None else DEFAULT_MAX_RETRIES
    except (TypeError, ValueError):
        retries = DEFAULT_MAX_RETRIES
    raw_base = config.get(
        "retryBaseSeconds", config.get("retry_base_seconds"),
    )
    try:
        base = (
            float(raw_base)
            if raw_base is not None else DEFAULT_RETRY_BASE_SECONDS
        )
    except (TypeError, ValueError):
        base = DEFAULT_RETRY_BASE_SECONDS
    return max(0, min(retries, 5)), max(0.0, min(base, 5.0))


def _map_egress_error(exc: AppError, *, purpose: str) -> AppError:
    if exc.code != "VALIDATION_FAILED":
        return exc
    details = exc.details if isinstance(exc.details, dict) else {}
    reason = str(details.get("reason") or "")
    host = str(details.get("host") or "")
    if reason == "private_target_blocked":
        return AppError(
            "CONNECTOR_NETWORK_BLOCKED",
            details={
                "host": host or "target",
                "reason": "private_or_reserved_target",
            },
        )
    if reason == "cannot_resolve_host":
        return AppError(
            "CONNECTOR_EXECUTION_FAILED",
            details={
                "reason": "url_resolve_failed",
                "message": str(details.get("message") or "")[:160],
            },
        )
    if reason == "https_required":
        if purpose == "oauth":
            return AppError(
                "CONNECTOR_OAUTH_HTTPS_REQUIRED",
                details={"host": host, "reason": "https_required"},
            )
        return AppError(
            "VALIDATION_FAILED",
            details={"field": "url", "reason": "https required"},
        )
    if reason == "credentials in url are not allowed":
        return AppError(
            "VALIDATION_FAILED",
            details={"field": "url", "reason": reason},
        )
    if reason == "invalid port":
        return AppError(
            "VALIDATION_FAILED",
            details={"field": "url", "reason": "invalid port"},
        )
    return AppError(
        "VALIDATION_FAILED",
        details={"field": "url", "reason": "http(s) url required"},
    )


def _https_required_error(url: str, *, purpose: str) -> AppError:
    host = urllib.parse.urlsplit(url).hostname or ""
    if purpose == "oauth":
        return AppError(
            "CONNECTOR_OAUTH_HTTPS_REQUIRED",
            details={"host": host, "reason": "https_required"},
        )
    return AppError(
        "VALIDATION_FAILED",
        details={"field": "url", "reason": "https required"},
    )


def validate_target_url(
    url: str,
    *,
    allow_private: bool,
    purpose: str = "api",
) -> str:
    """Validate an outbound URL and resolve hosts for SSRF protection."""
    parsed = urllib.parse.urlsplit(url)
    secure_scheme = parsed.scheme == "https"
    try:
        egress.validate_url(
            url,
            field="url",
            dev=False,
            require_https=False,
            allow_private=allow_private,
            resolve=not allow_private,
            fail_on_resolve_error=(
                not allow_private and secure_scheme
            ),
        )
    except AppError as exc:
        raise _map_egress_error(exc, purpose=purpose) from exc
    if not allow_private and not secure_scheme:
        raise _https_required_error(url, purpose=purpose)
    return url


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    latency_ms: int = 0
    attempts: int = 1
    url: str = ""
    truncated: bool = False


class RateLimiter:
    """Token-bucket limiter keyed by tenant/instance; store is injectable."""

    def __init__(self, store: RateLimitStore | None = None) -> None:
        self._store: RateLimitStore = store or MemoryRateLimitStore()

    def check(
        self, key: str, limit_per_minute: int, *, tenant_id: str = "default",
    ) -> None:
        if limit_per_minute <= 0:
            return
        decision = self._store.consume(
            key, limit=limit_per_minute, window_seconds=60.0,
            tenant_id=tenant_id,
        )
        if not decision.allowed:
            retry_after = max(1, decision.retry_after)
            raise AppError(
                "RATE_LIMITED",
                message="连接器调用过于频繁，请稍后重试",
                details={
                    "reason": "connector_rate_limited",
                    "limitPerMinute": limit_per_minute,
                    "retryAfterSeconds": retry_after,
                },
                retry_after=retry_after,
            )

    def reset(self) -> None:
        self._store.reset()


RATE_LIMITER = RateLimiter()


def check_rate_limit(
    conn: Any | None,
    key: str,
    limit_per_minute: int,
    *,
    tenant_id: str = "default",
) -> None:
    """Enforce a connector limit; use shared DB buckets when conn is given."""
    if limit_per_minute <= 0:
        return
    if conn is None:
        RATE_LIMITER.check(key, limit_per_minute, tenant_id=tenant_id)
        return
    RateLimiter(SqliteRateLimitStore(conn)).check(
        key, limit_per_minute, tenant_id=tenant_id,
    )


def reset_rate_limiter() -> None:
    """Test hook: clear in-process rate-limit state."""
    RATE_LIMITER.reset()


def _retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, min(float(value), 5.0))
    except ValueError:
        return None


def request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    form_body: dict[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    allow_private: bool = False,
    purpose: str = "api",
    retry: bool = True,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_base_seconds: float = DEFAULT_RETRY_BASE_SECONDS,
) -> HttpResponse:
    """Perform one bounded HTTP request with retry/backoff."""
    validate_target_url(url, allow_private=allow_private, purpose=purpose)
    request_headers = {"User-Agent": "PolyOpus-Connector/1.0", **(headers or {})}
    attempts_allowed = 1 + (max(0, max_retries) if retry else 0)
    started = time.monotonic()
    for attempt in range(1, attempts_allowed + 1):
        try:
            response = egress.pinned_http_request(
                method,
                url,
                json_body=json_body,
                form_body=form_body,
                headers=request_headers,
                timeout=timeout,
                field="url",
                max_bytes=MAX_RESPONSE_BYTES,
                dev=False,
                require_https=not allow_private,
                allow_private=allow_private,
            )
        except AppError as exc:
            raise _map_egress_error(exc, purpose=purpose) from exc
        except (TimeoutError, OSError, http.client.HTTPException) as exc:
            if attempt < attempts_allowed:
                delay = retry_base_seconds * (2 ** (attempt - 1))
                if delay:
                    time.sleep(min(delay, 5.0))
                continue
            reason = (
                "timeout"
                if isinstance(exc, TimeoutError)
                or "timed out" in str(exc).lower()
                else "network_error"
            )
            raise AppError(
                "CONNECTOR_EXECUTION_FAILED",
                message=f"connector request failed: {reason}",
                details={
                    "reason": reason,
                    "attempts": attempt,
                    "retryable": True,
                    "message": str(exc)[:200],
                },
            ) from exc
        if response.status in RETRYABLE_STATUS and attempt < attempts_allowed:
            delay = _retry_after_seconds(response.headers.get("retry-after"))
            if delay is None:
                delay = retry_base_seconds * (2 ** (attempt - 1))
            if delay:
                time.sleep(min(delay, 5.0))
            continue
        return HttpResponse(
            status=response.status,
            headers=response.headers,
            body=response.body,
            latency_ms=int((time.monotonic() - started) * 1000),
            attempts=attempt,
            url=url,
            truncated=response.truncated,
        )
    raise AppError(
        "CONNECTOR_EXECUTION_FAILED",
        details={"reason": "request_failed", "attempts": attempts_allowed},
    )


def parse_payload(result: HttpResponse) -> Any:
    text = result.body.decode("utf-8", errors="replace")
    if not text.strip():
        return {}
    try:
        return json.loads(text)
    except ValueError:
        pass
    content_type = result.headers.get("content-type", "").lower()
    if "x-www-form-urlencoded" in content_type or "=" in text:
        parsed = urllib.parse.parse_qs(text, keep_blank_values=True)
        if parsed:
            return {key: values[-1] for key, values in parsed.items()}
    return {"raw": text[:2000]}


def provider_error_message(payload: Any, result: HttpResponse) -> str:
    if isinstance(payload, dict):
        for key in ("error_description", "message", "msg", "error"):
            value = payload.get(key)
            if isinstance(value, dict):
                value = value.get("message") or value.get("code")
            if value:
                return str(value)[:300]
    text = result.body.decode("utf-8", errors="replace").strip()
    return text[:300] if text else f"HTTP {result.status}"


def _provider_code(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    raw = payload.get("error")
    if isinstance(raw, dict):
        raw = raw.get("code") or raw.get("message")
    if raw:
        return str(raw)[:80]
    if payload.get("code") not in (None, 0, "0"):
        return str(payload.get("code"))[:80]
    return ""


def ensure_ok(
    result: HttpResponse,
    *,
    provider: str,
    action: str,
    oauth: bool = False,
) -> Any:
    """Parse a response and raise a classified AppError on non-2xx."""
    payload = parse_payload(result)
    if 200 <= result.status < 300:
        if isinstance(payload, dict):
            code = payload.get("code")
            err = payload.get("error")
            if err or (code not in (None, 0, "0")):
                raise _oauth_or_provider_error(
                    payload, result, provider=provider, action=action,
                    oauth=oauth,
                )
        return payload
    raise _oauth_or_provider_error(
        payload, result, provider=provider, action=action, oauth=oauth,
    )


def _oauth_or_provider_error(
    payload: Any,
    result: HttpResponse,
    *,
    provider: str,
    action: str,
    oauth: bool,
) -> AppError:
    code = _provider_code(payload)
    message = provider_error_message(payload, result)
    details: dict[str, Any] = {
        "provider": provider,
        "action": action,
        "statusCode": result.status,
        "attempts": result.attempts,
        "providerError": code or message[:160],
    }
    if result.status == 429:
        retry_after = _retry_after_seconds(
            result.headers.get("retry-after"),
        )
        details["reason"] = "connector_upstream_rate_limited"
        details["retryable"] = True
        if retry_after is not None:
            details["retryAfterSeconds"] = int(retry_after)
        return AppError(
            "RATE_LIMITED",
            message=message or "上游限流",
            details=details,
            retry_after=int(retry_after) if retry_after is not None else None,
        )
    if oauth and (
        result.status in (400, 401)
        or code in {
            "invalid_grant", "access_denied", "consent_required",
            "unauthorized_client", "invalid_client",
        }
    ):
        if code in {"access_denied", "consent_required", "invalid_grant"}:
            details["reason"] = "oauth_denied_or_invalid_grant"
            return AppError(
                "CONNECTOR_OAUTH_DENIED", message=message, details=details,
            )
        details["reason"] = "oauth_token_failed"
        return AppError(
            "CONNECTOR_INVALID_CREDENTIALS", message=message, details=details,
        )
    if result.status in (401, 403) or code in {
        "bad_credentials", "unauthorized", "invalid_token",
    }:
        details["reason"] = "upstream_auth_failed"
        return AppError(
            "CONNECTOR_INVALID_CREDENTIALS", message=message, details=details,
        )
    if result.status >= 500:
        details["reason"] = "upstream_5xx"
        details["retryable"] = True
        return AppError(
            "CONNECTOR_EXECUTION_FAILED", message=message, details=details,
        )
    details["reason"] = "upstream_rejected"
    details["retryable"] = False
    return AppError(
        "CONNECTOR_EXECUTION_FAILED", message=message, details=details,
    )


def basic_auth(username: str, password: str) -> str:
    token = f"{username}:{password}".encode()
    return "Basic " + base64.b64encode(token).decode("ascii")


__all__ = [
    "RATE_LIMITER",
    "HttpResponse",
    "RateLimiter",
    "allow_private",
    "basic_auth",
    "check_rate_limit",
    "ensure_ok",
    "parse_payload",
    "request",
    "reset_rate_limiter",
    "retry_settings",
    "timeout_seconds",
    "validate_target_url",
]

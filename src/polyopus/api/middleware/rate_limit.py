"""Global API rate-limit middleware (LV1-02).

Sliding-window limits keyed by authenticated identity (tenant + user), hashed
token, or client IP, combined with the route group. The default in-process
store is intentionally swappable through the ``SlidingWindowStore`` protocol
(future DB/Redis backend). Paths that must never be throttled here (static
assets, health/docs/metrics, SSE streams, public callbacks) are whitelisted.

Rejections return the standard error envelope with HTTP 429 + ``Retry-After``
and write a redacted audit row.
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from polyopus.api.middleware.audit import audit_security_event, trace_id_of
from polyopus.api.middleware.security import SECURITY_HEADERS
from polyopus.config import Settings
from polyopus.platform.errors import AppError
from polyopus.platform.security import tokens
from polyopus.platform.security.rate_limit import RateLimitDecision

_SSE_PATH = re.compile(r"^/api/v1/threads/[^/]+/events$")


class SlidingWindowStore(Protocol):
    def hit(
        self, key: str, *, limit: int, window_seconds: float = 60.0,
    ) -> RateLimitDecision: ...

    def reset(self) -> None: ...


class MemorySlidingWindowStore:
    """Process-local sliding window log with an injectable clock."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._events: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(
        self, key: str, *, limit: int, window_seconds: float = 60.0,
    ) -> RateLimitDecision:
        if limit <= 0:
            return RateLimitDecision(True, 0, 0)
        now = self._clock()
        cutoff = now - max(0.001, window_seconds)
        with self._lock:
            bucket = self._events.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry = max(1, math.ceil(window_seconds - (now - bucket[0])))
                return RateLimitDecision(False, int(retry), 0)
            bucket.append(now)
            return RateLimitDecision(True, 0, max(0, limit - len(bucket)))

    def reset(self) -> None:
        with self._lock:
            self._events.clear()


def is_rate_limit_exempt(method: str, path: str) -> bool:
    if method.upper() == "OPTIONS":
        return True
    if not path.startswith("/api/"):
        return True
    if path == "/api/v1/connectors/oauth/callback":
        return True
    if path.startswith("/api/v1/webhooks/"):
        return True
    if path.startswith("/api/v1/channels/") and path.endswith("/events"):
        return True
    if _SSE_PATH.match(path):
        return True
    return False


def route_key(path: str) -> str:
    parts = [part for part in path.split("/") if part]
    if len(parts) >= 3 and parts[0] == "api" and parts[1] == "v1":
        return "/" + "/".join(parts[:3])
    return "/" + "/".join(parts[:2])


@dataclass(frozen=True)
class ApiIdentity:
    tenant_id: str
    actor_id: str | None
    key: str


def _request_token(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.cookies.get("poly_session") or ""


def identify(request: Request, settings: Settings) -> ApiIdentity:
    token = _request_token(request)
    if token and not token.startswith("poly_"):
        try:
            claims = tokens.verify(settings.secret_key, token)
            user_id = str(claims.get("uid") or "")
            tenant_id = str(claims.get("tid") or "default")
            if user_id:
                return ApiIdentity(
                    tenant_id, user_id, f"user:{tenant_id}:{user_id}",
                )
        except tokens.TokenError:
            pass
    if token:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
        return ApiIdentity("default", None, f"token:{digest}")
    ip = request.client.host if request.client else "unknown"
    return ApiIdentity("default", None, f"ip:{ip}")


class ApiRateLimitMiddleware:
    """Apply sliding-window limits to API routes."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        settings: Settings,
        store: SlidingWindowStore | None = None,
    ) -> None:
        self.app = app
        self.settings = settings
        self.store: SlidingWindowStore = store or MemorySlidingWindowStore()

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        limit = int(self.settings.api_rate_limit_per_minute or 0)
        path = request.url.path
        if limit <= 0 or is_rate_limit_exempt(request.method, path):
            await self.app(scope, receive, send)
            return

        window = max(1.0, float(self.settings.api_rate_limit_window_seconds))
        route = route_key(path)
        identity = identify(request, self.settings)
        decision = self.store.hit(
            f"api:global:{identity.key}", limit=limit, window_seconds=window,
        )
        if decision.allowed:
            decision = self.store.hit(
                f"api:route:{identity.key}:{route}",
                limit=limit,
                window_seconds=window,
            )
        from polyopus.platform.observability import metrics

        if decision.allowed:
            metrics.http_request("allowed")
            await self.app(scope, receive, send)
            return

        metrics.http_request("rate_limited")
        metrics.rate_limited("api_rate_limited")
        retry_after = max(1, int(decision.retry_after))
        await audit_security_event(
            request,
            action="security.rate_limited",
            reason="api_rate_limited",
            tenant_id=identity.tenant_id,
            actor_id=identity.actor_id,
            extra={
                "route": route,
                "limitPerMinute": limit,
                "retryAfterSeconds": retry_after,
            },
        )
        error = AppError(
            "RATE_LIMITED",
            details={
                "reason": "api_rate_limited",
                "route": route,
                "limitPerMinute": limit,
                "retryAfterSeconds": retry_after,
            },
            retry_after=retry_after,
        )
        locale = request.headers.get("Accept-Language") or "en"
        response = JSONResponse(
            status_code=429,
            content=error.to_payload(
                trace_id=trace_id_of(request), locale=locale,
            ),
            headers={"Retry-After": str(retry_after)},
        )
        for name, value in SECURITY_HEADERS.items():
            if name not in response.headers:
                response.headers[name] = value
        await response(scope, receive, send)


__all__ = [
    "ApiIdentity",
    "ApiRateLimitMiddleware",
    "MemorySlidingWindowStore",
    "SlidingWindowStore",
    "identify",
    "is_rate_limit_exempt",
    "route_key",
]

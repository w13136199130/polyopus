"""Security response headers + Origin/CSRF validation middleware (LV1-02).

Ordering contract (see api/app.py):
    trace -> SecurityMiddleware -> ApiRateLimitMiddleware -> CORS -> router

- Every HTTP response receives the baseline security headers.
- Unsafe methods on cookie-authenticated browser requests require an allowed
  Origin and a matching double-submit ``poly_csrf`` cookie / ``X-CSRF-Token``
  header. Non-browser clients without Origin/Sec-Fetch headers (CLI/tests)
  and Bearer-token API clients are not blocked by the double-submit check.
- Public callbacks (webhooks, channel events, OAuth callback) and login/invite
  acceptance are whitelisted from the double-submit token check so existing
  integrations keep working; cross-site Origins are still rejected unless the
  path is explicitly exempt.
"""

from __future__ import annotations

import hmac
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from polyopus.api.middleware.audit import audit_security_event, trace_id_of
from polyopus.config import Settings
from polyopus.platform.errors import AppError
from polyopus.platform.security.csrf import CSRF_COOKIE, CSRF_HEADER

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "X-Permitted-Cross-Domain-Policies": "none",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Content-Security-Policy": (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "connect-src 'self'; "
        "media-src 'self' blob: data:; "
        "worker-src 'self' blob:; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "frame-ancestors 'none'; "
        "form-action 'self'"
    ),
}

# Paths that never need the double-submit token (no ambient session cookie,
# external HMAC/token auth, or login before a CSRF cookie can exist).
_TOKEN_EXEMPT_EXACT = frozenset({
    "/api/v1/auth/login",
    "/api/v1/invites/accept",
})


def is_public_callback(path: str) -> bool:
    if path == "/api/v1/connectors/oauth/callback":
        return True
    if path.startswith("/api/v1/webhooks/"):
        return True
    if path.startswith("/api/v1/channels/") and path.endswith("/events"):
        return True
    return False


def is_csrf_exempt(path: str) -> bool:
    return path in _TOKEN_EXEMPT_EXACT or is_public_callback(path)


def normalize_origin(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw or raw.lower() == "null":
        return ""
    parsed = urlsplit(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    host = parsed.hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = parsed.port
    except ValueError:
        return ""
    default = 443 if parsed.scheme == "https" else 80
    netloc = host if port in (None, default) else f"{host}:{port}"
    return f"{parsed.scheme}://{netloc}"


def allowed_origins(request: Request, settings: Settings) -> set[str]:
    values: set[str] = set()
    same = normalize_origin(f"{request.url.scheme}://{request.url.netloc}")
    if same:
        values.add(same)
    for item in settings.cors_origins:
        normalized = normalize_origin(item)
        if normalized:
            values.add(normalized)
    public = normalize_origin(settings.public_base_url)
    if public:
        values.add(public)
    return values


def _cookie_auth_present(request: Request) -> bool:
    return bool(
        request.cookies.get("poly_session")
        or request.cookies.get("poly_refresh")
    )


def _bearer_auth_present(request: Request) -> bool:
    header = request.headers.get("Authorization", "")
    return header.lower().startswith("bearer ")


def _is_browser_context(request: Request) -> bool:
    return bool(
        request.headers.get("Origin") is not None
        or request.headers.get("Sec-Fetch-Site") is not None
        or request.headers.get("Sec-Fetch-Mode") is not None
    )


def _error_response(
    request: Request,
    *,
    reason: str,
    detail_key: str,
) -> JSONResponse:
    error = AppError("FORBIDDEN", details={detail_key: reason})
    locale = request.headers.get("Accept-Language") or "en"
    response = JSONResponse(
        status_code=error.status(),
        content=error.to_payload(
            trace_id=trace_id_of(request), locale=locale,
        ),
    )
    for name, value in SECURITY_HEADERS.items():
        if name not in response.headers:
            response.headers[name] = value
    return response


async def _csrf_rejection(
    request: Request, settings: Settings,
) -> JSONResponse | None:
    if request.method not in UNSAFE_METHODS:
        return None
    path = request.url.path
    if is_public_callback(path):
        return None

    origin_header = request.headers.get("Origin")
    if origin_header is not None:
        normalized = normalize_origin(origin_header)
        if not normalized or normalized not in allowed_origins(request, settings):
            await audit_security_event(
                request,
                action="security.origin_rejected",
                reason="origin_not_allowed",
                extra={"origin": origin_header[:200]},
            )
            return _error_response(
                request, reason="origin_not_allowed", detail_key="reason",
            )

    if (
        not is_csrf_exempt(path)
        and _cookie_auth_present(request)
        and not _bearer_auth_present(request)
        and _is_browser_context(request)
    ):
        cookie_token = request.cookies.get(CSRF_COOKIE) or ""
        header_token = request.headers.get(CSRF_HEADER) or ""
        if (
            not cookie_token
            or not header_token
            or not hmac.compare_digest(cookie_token, header_token)
        ):
            await audit_security_event(
                request,
                action="security.csrf_rejected",
                reason="csrf_token_invalid",
            )
            return _error_response(
                request, reason="csrf_token_invalid", detail_key="reason",
            )
    return None


class SecurityMiddleware:
    """Baseline security headers and cookie-write Origin/CSRF checks."""

    def __init__(self, app: ASGIApp, *, settings: Settings) -> None:
        self.app = app
        self.settings = settings

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        rejection = await _csrf_rejection(request, self.settings)
        if rejection is not None:
            await rejection(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    if name not in headers:
                        headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_headers)


__all__ = [
    "SECURITY_HEADERS",
    "SecurityMiddleware",
    "allowed_origins",
    "is_csrf_exempt",
    "is_public_callback",
    "normalize_origin",
]

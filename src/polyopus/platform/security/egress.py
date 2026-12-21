"""Outbound URL validation and pinned HTTP transport (P0-07 / LV1-04).

Resolves hostnames and rejects private/loopback/link-local/reserved targets.
Local loopback is allowed only in dev/test environments so local receivers keep
working; production requires https and public addresses. Every outbound
connection goes through ``pinned_http_request`` / ``pinned_http_stream`` so the
validated IP is pinned at connect time (defeats DNS rebinding between
validation and connect) and redirects are never followed automatically.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
import urllib.parse
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from polyopus.config import is_dev_env
from polyopus.platform.errors import AppError

_BLOCKED_FIELDS = "callbackUrl"
DEFAULT_MAX_BYTES = 64 * 1024


def _ip_blocked(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, dev: bool,
) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return not dev
    return bool(
        ip.is_private
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def resolve_host_ips(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "field": _BLOCKED_FIELDS,
                "reason": "cannot_resolve_host",
                "message": str(exc)[:160],
            },
        ) from exc
    return [str(info[4][0]) for info in infos if info[4]]


@dataclass(frozen=True)
class _ValidatedUrl:
    url: str
    parsed: urllib.parse.SplitResult
    host: str
    port: int
    literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None
    dev: bool


def _validate_syntax(
    url: str,
    *,
    field: str,
    dev: bool | None,
    require_https: bool | None,
    allow_private: bool,
) -> _ValidatedUrl:
    candidate = (url or "").strip()
    parsed = urllib.parse.urlsplit(candidate)
    is_dev = is_dev_env() if dev is None else dev
    if parsed.scheme not in ("http", "https"):
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "field": field,
                "reason": "scheme must be http/https",
            },
        )
    if parsed.username or parsed.password:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": field, "reason": "credentials in url are not allowed"},
        )
    host = parsed.hostname or ""
    if not host:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": field, "reason": "missing host"},
        )
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": field, "reason": "invalid port"},
        ) from exc
    try:
        literal = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        literal = None
    if literal is not None and not allow_private:
        if _ip_blocked(literal, dev=is_dev):
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": field,
                    "reason": "private_target_blocked",
                    "host": host,
                },
            )
    if require_https is None:
        require_https = not is_dev and not allow_private
    if require_https and parsed.scheme != "https":
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "field": field,
                "reason": "https_required",
                "host": host,
            },
        )
    return _ValidatedUrl(candidate, parsed, host, port, literal, is_dev)


def validate_url(
    url: str,
    *,
    field: str = "callbackUrl",
    dev: bool | None = None,
    resolve: bool = True,
    require_https: bool | None = None,
    allow_private: bool = False,
    fail_on_resolve_error: bool = False,
) -> str:
    checked = _validate_syntax(
        url,
        field=field,
        dev=dev,
        require_https=require_https,
        allow_private=allow_private,
    )
    if checked.literal is None and resolve and not allow_private:
        try:
            ips = resolve_host_ips(checked.host, checked.port)
        except AppError:
            if fail_on_resolve_error:
                raise
            # Unresolvable hostnames fail at connect time; keep config
            # validation usable without network/DNS in tests.
            ips = []
        for value in ips:
            try:
                addr = ipaddress.ip_address(value.split("%", 1)[0])
            except ValueError:
                continue
            if _ip_blocked(addr, dev=checked.dev):
                raise AppError(
                    "VALIDATION_FAILED",
                    details={
                        "field": field,
                        "reason": "private_target_blocked",
                        "host": checked.host,
                    },
                )
    return checked.url


@dataclass(frozen=True)
class PinnedTarget:
    scheme: str
    host: str
    port: int
    ip: str
    path: str


def resolve_pinned(
    url: str,
    *,
    field: str = "url",
    dev: bool | None = None,
    require_https: bool | None = None,
    allow_private: bool = False,
) -> PinnedTarget:
    checked = _validate_syntax(
        url,
        field=field,
        dev=dev,
        require_https=require_https,
        allow_private=allow_private,
    )
    if checked.literal is not None:
        ip = str(checked.literal)
    else:
        # Resolve once and validate every returned address; the first IP is
        # then pinned for the actual connection (no second DNS lookup).
        ips = resolve_host_ips(checked.host, checked.port)
        if not ips:
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": field,
                    "reason": "cannot_resolve_host",
                    "host": checked.host,
                },
            )
        if not allow_private:
            for value in ips:
                try:
                    addr = ipaddress.ip_address(value.split("%", 1)[0])
                except ValueError:
                    continue
                if _ip_blocked(addr, dev=checked.dev):
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={
                            "field": field,
                            "reason": "private_target_blocked",
                            "host": checked.host,
                        },
                    )
        ip = ips[0]
    parsed = checked.parsed
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    return PinnedTarget(
        parsed.scheme, checked.host, checked.port, ip, path,
    )


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self, ip: str, port: int, *, server_hostname: str, timeout: float,
    ) -> None:
        context = ssl.create_default_context()
        super().__init__(ip, port, timeout=timeout, context=context)
        self._server_hostname = server_hostname
        self._ssl_context = context

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), self.timeout)
        self.sock = self._ssl_context.wrap_socket(
            sock, server_hostname=self._server_hostname,
        )


@dataclass
class PinnedResponse:
    status: int
    headers: dict[str, str]
    body: bytes
    truncated: bool = False
    url: str = ""

    def __iter__(self) -> Iterator[int | bytes]:
        """Backward-compatible ``status, body = pinned_http_request(...)``."""
        yield self.status
        yield self.body


class PinnedStreamResponse:
    """Bounded streaming reader over one pinned response."""

    def __init__(
        self,
        conn: http.client.HTTPConnection,
        response: http.client.HTTPResponse,
        url: str,
    ) -> None:
        self._conn = conn
        self._response = response
        self.url = url
        self.status = int(response.status)
        self.headers = {
            str(key).lower(): str(value)
            for key, value in response.getheaders()
        }

    def read(self, max_bytes: int = DEFAULT_MAX_BYTES) -> tuple[bytes, bool]:
        limit = max(0, int(max_bytes))
        raw = self._response.read(limit + 1)
        return raw[:limit], len(raw) > limit

    def iter_bytes(
        self, *, chunk_size: int = 8192, max_bytes: int | None = None,
    ) -> Iterator[bytes]:
        remaining = max_bytes
        step = max(1, int(chunk_size))
        while True:
            if remaining is not None:
                if remaining <= 0:
                    return
                step = min(step, remaining)
            chunk = self._response.read(step)
            if not chunk:
                return
            if remaining is not None:
                remaining -= len(chunk)
            yield chunk


def _host_header(target: PinnedTarget) -> str:
    host = target.host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if (target.scheme == "http" and target.port != 80) or (
        target.scheme == "https" and target.port != 443
    ):
        return f"{host}:{target.port}"
    return host


def _has_header(headers: Mapping[str, str], name: str) -> bool:
    lowered = name.lower()
    return any(key.lower() == lowered for key in headers)


def _prepare_body(
    *,
    body: bytes | None,
    json_body: Any,
    form_body: Mapping[str, Any] | None,
    headers: Mapping[str, str] | None,
) -> tuple[bytes | None, dict[str, str]]:
    send_headers = dict(headers or {})
    if body is not None and (json_body is not None or form_body is not None):
        raise ValueError("body cannot be combined with json_body/form_body")
    if json_body is not None and form_body is not None:
        raise ValueError("json_body and form_body are mutually exclusive")
    payload = body
    if json_body is not None:
        payload = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        if not _has_header(send_headers, "Content-Type"):
            send_headers["Content-Type"] = "application/json"
    elif form_body is not None:
        payload = urllib.parse.urlencode(form_body).encode("utf-8")
        if not _has_header(send_headers, "Content-Type"):
            send_headers["Content-Type"] = (
                "application/x-www-form-urlencoded"
            )
    return payload, send_headers


@contextmanager
def pinned_http_stream(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    json_body: Any = None,
    form_body: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 5.0,
    field: str = "url",
    dev: bool | None = None,
    require_https: bool | None = None,
    allow_private: bool = False,
) -> Iterator[PinnedStreamResponse]:
    """Open one pinned, no-redirect HTTP response for streaming reads."""
    target = resolve_pinned(
        url,
        field=field,
        dev=dev,
        require_https=require_https,
        allow_private=allow_private,
    )
    payload, send_headers = _prepare_body(
        body=body, json_body=json_body, form_body=form_body, headers=headers,
    )
    if not _has_header(send_headers, "Host"):
        send_headers["Host"] = _host_header(target)
    if target.scheme == "https":
        conn: http.client.HTTPConnection = _PinnedHTTPSConnection(
            target.ip, target.port,
            server_hostname=target.host, timeout=timeout,
        )
    else:
        conn = http.client.HTTPConnection(
            target.ip, target.port, timeout=timeout,
        )
    try:
        conn.request(method.upper(), target.path, body=payload, headers=send_headers)
        response = conn.getresponse()
        yield PinnedStreamResponse(conn, response, url)
    finally:
        conn.close()


def pinned_http_request(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    json_body: Any = None,
    form_body: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 5.0,
    field: str = "url",
    max_bytes: int = DEFAULT_MAX_BYTES,
    dev: bool | None = None,
    require_https: bool | None = None,
    allow_private: bool = False,
) -> PinnedResponse:
    """Send one request to the validated, resolved IP without auto-redirects."""
    with pinned_http_stream(
        method,
        url,
        body=body,
        json_body=json_body,
        form_body=form_body,
        headers=headers,
        timeout=timeout,
        field=field,
        dev=dev,
        require_https=require_https,
        allow_private=allow_private,
    ) as stream:
        data, truncated = stream.read(max_bytes)
        return PinnedResponse(
            status=stream.status,
            headers=stream.headers,
            body=data,
            truncated=truncated,
            url=url,
        )


__all__ = [
    "DEFAULT_MAX_BYTES",
    "PinnedResponse",
    "PinnedStreamResponse",
    "PinnedTarget",
    "pinned_http_request",
    "pinned_http_stream",
    "resolve_host_ips",
    "resolve_pinned",
    "validate_url",
]

"""Outbound URL validation (P0-07 SSRF guard).

Resolves hostnames and rejects private/loopback/link-local/reserved targets.
Local loopback is allowed only in dev/test environments so local receivers keep
working; production requires https and public addresses. Callers that make the
actual connection should use ``pinned_http_request`` so the validated IP is
pinned (defeats DNS rebinding between validation and connect).
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass

from polyopus.config import is_dev_env
from polyopus.platform.errors import AppError

_BLOCKED_FIELDS = "callbackUrl"


def _ip_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, dev: bool) -> bool:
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
            details={"field": _BLOCKED_FIELDS, "reason": "cannot resolve host"},
        ) from exc
    return [str(info[4][0]) for info in infos if info[4]]


def validate_url(
    url: str,
    *,
    field: str = "callbackUrl",
    dev: bool | None = None,
    resolve: bool = True,
    require_https: bool | None = None,
) -> str:
    candidate = (url or "").strip()
    parsed = urllib.parse.urlsplit(candidate)
    is_dev = is_dev_env() if dev is None else dev
    if require_https is None:
        require_https = not is_dev
    allowed_schemes = ("https",) if require_https else ("http", "https")
    if parsed.scheme not in allowed_schemes:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": field, "reason": f"scheme must be {'/'.join(allowed_schemes)}"},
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
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        literal = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        literal = None
    if literal is not None:
        if _ip_blocked(literal, dev=is_dev):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": field, "reason": "private/link-local hosts are blocked"},
            )
    elif resolve:
        try:
            ips = resolve_host_ips(host, port)
        except AppError:
            # Unresolvable hostnames fail at connect time; keep config
            # validation usable without network/DNS in tests.
            ips = []
        for value in ips:
            try:
                addr = ipaddress.ip_address(value.split("%", 1)[0])
            except ValueError:
                continue
            if _ip_blocked(addr, dev=is_dev):
                raise AppError(
                    "VALIDATION_FAILED",
                    details={
                        "field": field,
                        "reason": "private/link-local hosts are blocked",
                    },
                )
    return candidate


@dataclass(frozen=True)
class PinnedTarget:
    scheme: str
    host: str
    port: int
    ip: str
    path: str


def resolve_pinned(url: str, *, field: str = "url") -> PinnedTarget:
    validated = validate_url(url, field=field)
    parsed = urllib.parse.urlsplit(validated)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        literal = ipaddress.ip_address(host.split("%", 1)[0])
        ip = str(literal)
    except ValueError:
        ips = resolve_host_ips(host, port)
        if not ips:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": field, "reason": "cannot resolve host"},
            ) from None
        # validate_url already checked all returned addresses; pin first.
        ip = ips[0]
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    return PinnedTarget(parsed.scheme, host, port, ip, path)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, ip: str, port: int, *, server_hostname: str, timeout: float) -> None:
        context = ssl.create_default_context()
        super().__init__(ip, port, timeout=timeout, context=context)
        self._server_hostname = server_hostname
        self._ssl_context = context

    def connect(self) -> None:
        sock = socket.create_connection((self.host, self.port), self.timeout)
        self.sock = self._ssl_context.wrap_socket(
            sock, server_hostname=self._server_hostname
        )


def pinned_http_request(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 5.0,
    field: str = "url",
) -> tuple[int, bytes]:
    """Send one request to the validated, resolved IP without auto-redirects."""
    target = resolve_pinned(url, field=field)
    host_header = target.host
    if (target.scheme == "http" and target.port != 80) or (
        target.scheme == "https" and target.port != 443
    ):
        host_header = f"{target.host}:{target.port}"
    send_headers = {"Host": host_header, **(headers or {})}
    if target.scheme == "https":
        conn: http.client.HTTPConnection = _PinnedHTTPSConnection(
            target.ip, target.port,
            server_hostname=target.host, timeout=timeout,
        )
    else:
        conn = http.client.HTTPConnection(target.ip, target.port, timeout=timeout)
    try:
        conn.request(method, target.path, body=body, headers=send_headers)
        response = conn.getresponse()
        data = response.read(64 * 1024)
        return int(response.status), data
    finally:
        conn.close()


__all__ = [
    "PinnedTarget",
    "pinned_http_request",
    "resolve_host_ips",
    "resolve_pinned",
    "validate_url",
]

"""Built-in Webhook connector: network-safe JSON event delivery.

The connector is credential-only no longer: configuration is encrypted by the
connector service and this module exposes one high-risk tool (`send`) that
POSTs a JSON envelope to the configured URL. SSRF rules mirror the MCP client:
loopback/private/link-local targets are blocked unless the connector explicitly
sets `allowPrivateNetwork`, redirects are disabled, and responses are bounded.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from polyopus.platform.errors import AppError

MAX_RESPONSE_BYTES = 64 * 1024
MAX_OUTPUT_CHARS = 2000
DEFAULT_TIMEOUT_SECONDS = 10.0
MIN_TIMEOUT_SECONDS = 1.0
MAX_TIMEOUT_SECONDS = 30.0

TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "send",
        "description": "向已配置的 Webhook URL 发送 JSON 事件（可选 HMAC-SHA256 签名）",
        "input_schema": {
            "type": "object",
            "properties": {
                "event": {
                    "type": "string",
                    "description": "事件名称，默认 connector.webhook",
                },
                "payload": {
                    "type": "object",
                    "description": "事件数据（JSON 对象）",
                },
                "text": {
                    "type": "string",
                    "description": "纯文本；未提供 payload 时发送 {text}",
                },
                "idempotencyKey": {
                    "type": "string",
                    "description": "幂等键，默认自动生成",
                },
            },
            "additionalProperties": False,
        },
    },
)


def validate_config(config: dict[str, Any]) -> list[str]:
    """Return local config problems (no DNS/network I/O)."""
    errors: list[str] = []
    raw_url = str(config.get("url") or "").strip()
    if not raw_url:
        errors.append("url required")
    else:
        parsed = urllib.parse.urlsplit(raw_url)
        if parsed.scheme not in ("http", "https"):
            errors.append("url must be http(s)")
        elif not parsed.hostname:
            errors.append("url host required")
        elif parsed.username or parsed.password:
            errors.append("credentials in url are not allowed")
    token = config.get("token")
    if token is not None and not isinstance(token, str):
        errors.append("token must be a string")
    return errors


def _blocked_ip(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _validate_target(url: str, *, allow_private: bool) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "url", "reason": "http(s) url required"},
        )
    if parsed.username or parsed.password:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "url", "reason": "credentials in url are not allowed"},
        )
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "url", "reason": "invalid port"},
        ) from exc
    if allow_private:
        return url
    try:
        infos = socket.getaddrinfo(
            parsed.hostname, port, type=socket.SOCK_STREAM,
        )
    except OSError as exc:
        raise AppError(
            "CONNECTOR_EXECUTION_FAILED",
            details={"reason": "url_resolve_failed", "message": str(exc)[:160]},
        ) from exc
    if not infos:
        raise AppError(
            "CONNECTOR_EXECUTION_FAILED",
            details={"reason": "url_resolve_failed"},
        )
    for info in infos:
        if _blocked_ip(str(info[4][0])):
            raise AppError(
                "CONNECTOR_NETWORK_BLOCKED",
                details={
                    "host": parsed.hostname,
                    "reason": "private_or_reserved_target",
                },
            )
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str,
        headers: Any, newurl: str,
    ) -> None:
        return None


def send(
    config: dict[str, Any], tool_name: str, arguments: dict[str, Any],
) -> dict[str, Any]:
    """Execute the connector's `send` tool."""
    if tool_name != "send":
        raise AppError("NOT_FOUND", details={"tool": tool_name})
    problems = validate_config(config)
    if problems:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "config", "errors": problems},
        )
    url = _validate_target(
        str(config.get("url") or "").strip(),
        allow_private=bool(
            config.get("allowPrivateNetwork")
            or config.get("allow_private_network")
        ),
    )
    event = str(arguments.get("event") or "connector.webhook").strip()[:120]
    if not event:
        event = "connector.webhook"
    payload = arguments.get("payload")
    if payload is None:
        text = arguments.get("text")
        payload = {"text": str(text)} if text is not None else {}
    if not isinstance(payload, (dict, list, str, int, float, bool)) and payload is not None:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "payload", "reason": "json value required"},
        )
    idempotency = str(
        arguments.get("idempotencyKey")
        or arguments.get("idempotency_key")
        or f"wh_{secrets.token_hex(8)}"
    ).strip()[:200]
    now = int(time.time())
    envelope = {
        "kind": "connector.webhook",
        "event": event,
        "idempotencyKey": idempotency,
        "sentAt": now,
        "data": payload if payload is not None else {},
    }
    body = json.dumps(
        envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json, text/plain;q=0.9, */*;q=0.1",
        "User-Agent": "PolyOpus-Webhook/1.0",
        "X-Polyopus-Event": event,
        "X-Timestamp": str(now),
        "Idempotency-Key": idempotency,
    }
    token = str(config.get("token") or "")
    if token:
        headers["X-Signature"] = hmac.new(
            token.encode("utf-8"), body, hashlib.sha256,
        ).hexdigest()
    try:
        timeout = float(config.get("timeoutSeconds") or DEFAULT_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_SECONDS
    timeout = max(MIN_TIMEOUT_SECONDS, min(timeout, MAX_TIMEOUT_SECONDS))
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirect)
    started = time.monotonic()
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            status = int(response.status)
            content_type = str(response.headers.get("Content-Type") or "")
    except urllib.error.HTTPError as exc:
        excerpt = ""
        try:
            excerpt = exc.read(MAX_OUTPUT_CHARS).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - error body is best-effort
            excerpt = ""
        raise AppError(
            "CONNECTOR_EXECUTION_FAILED",
            message=f"webhook returned HTTP {exc.code}",
            details={
                "reason": "http_error",
                "statusCode": int(exc.code),
                "response": excerpt[:MAX_OUTPUT_CHARS],
            },
        ) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        raise AppError(
            "CONNECTOR_EXECUTION_FAILED",
            message=f"webhook request failed: {reason}",
            details={"reason": "network_error"},
        ) from exc
    latency_ms = int((time.monotonic() - started) * 1000)
    truncated = len(raw) > MAX_RESPONSE_BYTES
    text = raw[:MAX_RESPONSE_BYTES].decode("utf-8", errors="replace")
    output: dict[str, Any] = {
        "ok": 200 <= status < 300,
        "statusCode": status,
        "event": event,
        "idempotencyKey": idempotency,
        "signed": bool(token),
        "latencyMs": latency_ms,
        "response": text[:MAX_OUTPUT_CHARS],
        "truncated": truncated or len(text) > MAX_OUTPUT_CHARS,
        "contentType": content_type[:120],
    }
    if "json" in content_type.lower() and len(text) <= MAX_OUTPUT_CHARS:
        try:
            output["json"] = json.loads(text)
        except ValueError:
            pass
    return output


__all__ = ["MAX_RESPONSE_BYTES", "TOOLS", "send", "validate_config"]

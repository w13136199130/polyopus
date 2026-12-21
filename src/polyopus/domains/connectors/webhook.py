"""Built-in Webhook connector: network-safe JSON event delivery.

The connector is credential-only no longer: configuration is encrypted by the
connector service and this module exposes one high-risk tool (`send`) that
POSTs a JSON envelope to the configured URL. Outbound calls reuse the shared
``platform.security.egress`` pinned transport: loopback/private/link-local
targets are blocked unless the connector explicitly sets
`allowPrivateNetwork`, redirects are disabled, and responses are bounded.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import secrets
import time
import urllib.parse
from typing import Any

from polyopus.platform.errors import AppError
from polyopus.platform.security import egress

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


def _map_egress_error(exc: AppError) -> AppError:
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
    url = str(config.get("url") or "").strip()
    allow_private = bool(
        config.get("allowPrivateNetwork")
        or config.get("allow_private_network")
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
    started = time.monotonic()
    try:
        response = egress.pinned_http_request(
            "POST",
            url,
            body=body,
            headers=headers,
            timeout=timeout,
            field="url",
            max_bytes=MAX_RESPONSE_BYTES,
            dev=False,
            require_https=not allow_private,
            allow_private=allow_private,
        )
    except AppError as exc:
        raise _map_egress_error(exc) from exc
    except (TimeoutError, OSError, http.client.HTTPException, ValueError) as exc:
        raise AppError(
            "CONNECTOR_EXECUTION_FAILED",
            message=f"webhook request failed: {exc}",
            details={"reason": "network_error"},
        ) from exc
    if response.status >= 300:
        excerpt = response.body.decode(
            "utf-8", errors="replace",
        )[:MAX_OUTPUT_CHARS]
        raise AppError(
            "CONNECTOR_EXECUTION_FAILED",
            message=f"webhook returned HTTP {response.status}",
            details={
                "reason": "http_error",
                "statusCode": int(response.status),
                "response": excerpt,
            },
        )
    latency_ms = int((time.monotonic() - started) * 1000)
    text = response.body.decode("utf-8", errors="replace")
    content_type = str(response.headers.get("content-type") or "")
    output: dict[str, Any] = {
        "ok": 200 <= response.status < 300,
        "statusCode": response.status,
        "event": event,
        "idempotencyKey": idempotency,
        "signed": bool(token),
        "latencyMs": latency_ms,
        "response": text[:MAX_OUTPUT_CHARS],
        "truncated": response.truncated or len(text) > MAX_OUTPUT_CHARS,
        "contentType": content_type[:120],
    }
    if "json" in content_type.lower() and len(text) <= MAX_OUTPUT_CHARS:
        try:
            output["json"] = json.loads(text)
        except ValueError:
            pass
    return output


__all__ = ["MAX_RESPONSE_BYTES", "TOOLS", "send", "validate_config"]

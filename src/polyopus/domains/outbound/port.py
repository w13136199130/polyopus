"""Outbound reply transport port (v0.5 card V05-08 / LV1-04).

The outbox loop owns WHEN a reply is delivered; this port owns HOW. The
default adapter uses the shared ``platform.security.egress`` pinned transport:
one DNS resolution validated against SSRF rules, no redirects, bounded body
and explicit retry-after extraction.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from polyopus.platform.errors import AppError


@dataclass(frozen=True)
class DeliveryResult:
    """One POST attempt. `status_code` None means the request never got a
    response (DNS/refused/timeout) — treated as retryable."""

    status_code: int | None
    ok: bool
    error: str | None = None
    retry_after: float | None = None  # seconds, from a 429 Retry-After


class ReplyTransport(Protocol):
    def post(
        self, url: str, body: bytes, headers: Mapping[str, str], *, timeout: float
    ) -> DeliveryResult: ...


class UrllibTransport:
    """Default ReplyTransport over a pinned, no-redirect HTTP client (P0-07)."""

    def post(
        self, url: str, body: bytes, headers: Mapping[str, str], *, timeout: float
    ) -> DeliveryResult:
        from polyopus.platform.security import egress

        try:
            response = egress.pinned_http_request(
                "POST", url, body=body, headers=headers, timeout=timeout,
                max_bytes=1,
            )
        except AppError as exc:
            return DeliveryResult(status_code=None, ok=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - network/timeout/refused
            return DeliveryResult(status_code=None, ok=False, error=str(exc))
        status = response.status
        ok = 200 <= status < 300
        error = None if ok else f"HTTP {status}"
        retry_after: float | None = None
        if status == 429:
            raw_retry = response.headers.get("retry-after")
            if raw_retry:
                try:
                    retry_after = max(0.0, min(float(raw_retry), 5.0))
                except ValueError:
                    retry_after = None
        return DeliveryResult(
            status_code=status, ok=ok, error=error, retry_after=retry_after,
        )

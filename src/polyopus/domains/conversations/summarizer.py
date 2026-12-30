"""Model-backed synchronous summarizer for context compaction (P0-04).

Compaction runs inside a synchronous domain function. Callers in an event
loop (the turn worker) therefore invoke ``compact_thread`` through
``asyncio.to_thread``; this module's summarizer owns its short-lived loop and
never touches the caller's loop. Every model call is settled in the shared
usage ledger (source=summary), including failed attempts.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from polyopus.kernel.models import gateway as gateway_types


def _caps_json(caps: Any) -> str:
    if caps is None:
        return ""
    try:
        return json.dumps(asdict(caps), ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 - custom test objects
        return ""


def usage_recorder(
    conn: Any,
    *,
    tenant_id: str,
    source: str = "summary",
) -> Callable[[dict[str, Any]], None]:
    """Build a callback that writes one summary attempt to usage_ledger."""

    def record(attempt: dict[str, Any]) -> None:
        try:
            from polyopus.domains.usage import service as usage_svc

            usage_svc.record_usage(
                conn,
                tenant_id=tenant_id,
                model=str(attempt.get("model") or ""),
                provider=str(attempt.get("provider") or ""),
                source=source,
                input_tokens=int(attempt.get("input_tokens") or 0),
                output_tokens=int(attempt.get("output_tokens") or 0),
                cached_tokens=int(attempt.get("cached_tokens") or 0),
                cached_write_tokens=int(attempt.get("cached_write_tokens") or 0),
                turn_id=attempt.get("turn_id"),
                latency_ms=int(attempt.get("duration_ms") or 0),
                run_id=str(attempt.get("run_id") or ""),
                requested_model=str(attempt.get("requested_model") or ""),
                finish_reason=str(attempt.get("finish_reason") or "error"),
                attempt_status=str(attempt.get("attempt_status") or "failed"),
                caps_json=str(attempt.get("caps_json") or ""),
                duration_ms=int(attempt.get("duration_ms") or 0),
            )
        except Exception:  # noqa: BLE001 - metering must not break summarization
            return

    return record


def build_model_summarizer(
    gateway: gateway_types.ModelGateway,
    *,
    model: str,
    provider: str = "",
    caps: object | None = None,
    tenant_id: str = "default",
    requested_model: str = "",
    turn_id: str | None = None,
    run_id: str = "",
    max_output_tokens: int = 800,
    temperature: float = 0.2,
    on_attempt: Callable[[dict[str, Any]], None] | None = None,
) -> Callable[[str], str]:
    """Return a synchronous ``prompt -> summary text`` callable.

    One call emits exactly one model request (no tools, no retry beyond the
    gateway's own pre-stream retry policy). The returned text is empty on
    failure; the caller's probe/tier logic decides whether to degrade.
    """

    def summarize(prompt: str) -> str:
        request = gateway_types.ModelRequest(
            model=model,
            messages=(gateway_types.ChatMessage(role="user", content=prompt),),
            max_output_tokens=max_output_tokens,
            temperature=temperature,
            tenant_id=tenant_id,
        )
        started = time.monotonic()
        parts: list[str] = []
        usage = {
            "input_tokens": 0,
            "output_tokens": 0,
            "cached_tokens": 0,
            "cached_write_tokens": 0,
        }
        finish_reason = ""
        attempt_status = "failed"

        async def collect() -> None:
            nonlocal finish_reason, attempt_status
            async for delta in gateway.stream(request):
                if isinstance(delta, gateway_types.TextDelta):
                    parts.append(delta.text)
                elif isinstance(delta, gateway_types.UsageDelta):
                    usage["input_tokens"] += delta.input_tokens
                    usage["output_tokens"] += delta.output_tokens
                    usage["cached_tokens"] += delta.cached_tokens
                    usage["cached_write_tokens"] += delta.cached_write_tokens
                elif isinstance(delta, gateway_types.FinishDelta):
                    finish_reason = str(delta.reason)
            attempt_status = "completed"
            if not finish_reason:
                finish_reason = "stop"

        try:
            asyncio.run(collect())
        except Exception:  # noqa: BLE001 - tiered fallback handles the empty text
            attempt_status = "failed"
            finish_reason = finish_reason or "error"
        effective_model = str(getattr(gateway, "last_model", "") or model)
        effective_provider = str(
            getattr(gateway, "last_provider_id", "") or provider
        )
        effective_caps = caps
        try:
            effective_caps = gateway.capabilities(effective_model)
        except Exception:  # noqa: BLE001 - custom test gateways
            pass
        if on_attempt is not None:
            try:
                on_attempt({
                    "model": effective_model,
                    "provider": effective_provider,
                    "requested_model": requested_model or model,
                    "turn_id": turn_id,
                    "run_id": run_id,
                    "caps_json": _caps_json(effective_caps),
                    "finish_reason": finish_reason or "error",
                    "attempt_status": attempt_status,
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    **usage,
                })
            except Exception:  # noqa: BLE001 - metering must not hide text
                pass
        return "".join(parts).strip()

    return summarize


__all__ = ["build_model_summarizer", "usage_recorder"]

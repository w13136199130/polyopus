"""OpenAI-compatible async streaming client.

Works with DeepSeek / OpenAI / vLLM / Ollama's /v1 endpoints. Uses
``httpx.AsyncClient`` so slow providers never block the event loop; retries use
awaited backoff and cancellation closes the underlying stream.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any

import httpx

from polyopus.kernel.models import gateway as gt
from polyopus.kernel.models.gateway import (
    FinishDelta,
    ModelCaps,
    ModelDelta,
    ModelMetricsHooks,
    ModelRequest,
    ModelUnavailableError,
    ReasoningDelta,
    TextDelta,
    ToolCallDelta,
    UsageDelta,
)

RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})
MAX_RETRIES = 3
BACKOFF = (0.5, 1.0, 2.0)
MAX_RETRY_DELAY_SECONDS = 5.0


@dataclass
class ProviderConfig:
    base_url: str
    api_key: str = ""
    timeout_seconds: int = 120
    extra_headers: dict[str, str] | None = None


def _retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    if value < 0:
        return None
    return min(value, MAX_RETRY_DELAY_SECONDS)


def _status_error(
    status_code: int, detail: str, headers: httpx.Headers,
) -> ModelUnavailableError:
    retryable = status_code in RETRYABLE_STATUS
    if status_code == 429:
        failure_kind = "rate_limit"
    elif status_code in (408, 504):
        failure_kind = "timeout"
    elif status_code >= 500:
        failure_kind = "upstream"
    elif status_code in (401, 403):
        failure_kind = "auth"
    elif status_code in (400, 413, 422):
        failure_kind = "content"
    else:
        failure_kind = "client"
    return ModelUnavailableError(
        "MODEL_NOT_AVAILABLE" if retryable else "PROVIDER_AUTH_FAILED",
        f"HTTP {status_code}: {detail}",
        retryable=retryable,
        failure_kind=failure_kind,
        status_code=status_code,
        retry_after=_retry_after(headers),
    )


class OpenAICompatProvider:
    """Implements the ModelGateway protocol over POST /chat/completions."""

    def __init__(
        self,
        config: ProviderConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = MAX_RETRIES,
        hooks: ModelMetricsHooks | None = None,
    ) -> None:
        self._config = config
        self._hooks = hooks
        self._caps: dict[str, ModelCaps] = {}
        self._transport = transport
        self._max_retries = max(0, max_retries)

    def capabilities(self, model: str) -> ModelCaps:
        return self._caps.get(model, ModelCaps())

    def set_caps(self, model: str, caps: ModelCaps) -> None:
        self._caps[model] = caps

    async def stream(self, req: ModelRequest) -> AsyncIterator[ModelDelta]:
        payload = self._payload(req)
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"
        if self._config.extra_headers:
            headers.update(self._config.extra_headers)

        url = self._config.base_url.rstrip("/") + "/chat/completions"
        started = time.perf_counter()
        first_token_at: float | None = None
        result_label = "error"
        yielded = False
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self._config.timeout_seconds),
                transport=self._transport,
            ) as client:
                for attempt in range(self._max_retries + 1):
                    try:
                        async with client.stream(
                            "POST", url, content=body, headers=headers,
                        ) as response:
                            if response.status_code >= 400:
                                raw = await response.aread()
                                detail = raw.decode(
                                    "utf-8", errors="replace",
                                )[:300]
                                raise _status_error(
                                    response.status_code, detail, response.headers,
                                )
                            calls: dict[int, dict[str, str]] = {}
                            async for raw_line in response.aiter_lines():
                                line = raw_line.strip()
                                if not line.startswith("data:"):
                                    continue
                                data = line[len("data:"):].strip()
                                if data == "[DONE]":
                                    break
                                try:
                                    chunk = json.loads(data)
                                except json.JSONDecodeError:
                                    continue
                                for delta in self._parse_chunk(chunk, calls):
                                    if (
                                        first_token_at is None
                                        and isinstance(
                                            delta, (TextDelta, ReasoningDelta),
                                        )
                                    ):
                                        first_token_at = time.perf_counter()
                                    yielded = True
                                    yield delta
                            for index in sorted(calls):
                                frag = calls[index]
                                if first_token_at is None:
                                    first_token_at = time.perf_counter()
                                yielded = True
                                yield ToolCallDelta(
                                    id=frag.get("id") or f"tc_{index}",
                                    name=frag.get("name", ""),
                                    arguments_json=frag.get("arguments", ""),
                                )
                        result_label = "ok"
                        return
                    except ModelUnavailableError as exc:
                        result_label = exc.failure_kind or "error"
                        if yielded:
                            # Never replay a stream that already emitted
                            # deltas: the caller would concatenate a second
                            # full answer onto the partial one.
                            raise
                        if not exc.retryable or attempt >= self._max_retries:
                            raise
                        delay = (
                            exc.retry_after
                            if exc.retry_after is not None
                            else BACKOFF[min(attempt, len(BACKOFF) - 1)]
                        )
                        self._record_retry(req.model, result_label)
                        await asyncio.sleep(
                            max(0.0, min(delay, MAX_RETRY_DELAY_SECONDS)),
                        )
                    except httpx.TimeoutException as exc:
                        result_label = "timeout"
                        if yielded:
                            raise ModelUnavailableError(
                                "MODEL_NOT_AVAILABLE",
                                str(exc) or "model request timed out after partial output",
                                retryable=False, failure_kind="timeout",
                            ) from exc
                        if attempt >= self._max_retries:
                            raise ModelUnavailableError(
                                "MODEL_NOT_AVAILABLE",
                                str(exc) or "model request timed out",
                                retryable=True,
                                failure_kind="timeout",
                            ) from exc
                        self._record_retry(req.model, "timeout")
                        await asyncio.sleep(
                            BACKOFF[min(attempt, len(BACKOFF) - 1)],
                        )
                    except httpx.RequestError as exc:
                        result_label = "network"
                        if yielded:
                            raise ModelUnavailableError(
                                "MODEL_NOT_AVAILABLE",
                                str(exc) or "model network error after partial output",
                                retryable=False, failure_kind="network",
                            ) from exc
                        if attempt >= self._max_retries:
                            raise ModelUnavailableError(
                                "MODEL_NOT_AVAILABLE",
                                str(exc) or "model network error",
                                retryable=True,
                                failure_kind="network",
                            ) from exc
                        self._record_retry(req.model, "network")
                        await asyncio.sleep(
                            BACKOFF[min(attempt, len(BACKOFF) - 1)],
                        )
        except asyncio.CancelledError:
            result_label = "cancelled"
            raise
        except GeneratorExit:
            result_label = "cancelled"
            raise
        finally:
            elapsed = max(0.0, time.perf_counter() - started)
            first_seconds = (
                max(0.0, first_token_at - started)
                if first_token_at is not None else None
            )
            if self._hooks is not None and self._hooks.on_request is not None:
                self._hooks.on_request(
                    req.model, result_label, elapsed, first_seconds,
                )

    def _record_retry(self, model: str, result: str) -> None:
        if self._hooks is not None and self._hooks.on_retry is not None:
            self._hooks.on_retry(model, result)

    def _payload(self, req: ModelRequest) -> dict[str, Any]:
        def to_wire(m: gt.ChatMessage) -> dict[str, object]:
            content: object = m.content
            if m.images and m.role == "user" and not m.tool_calls:
                parts: list[dict[str, object]] = []
                if m.content:
                    parts.append({"type": "text", "text": m.content})
                for image in m.images:
                    parts.append({
                        "type": "image_url",
                        "image_url": {"url": image.data_url},
                    })
                content = parts
            body: dict[str, object] = {"role": m.role, "content": content}
            if m.tool_calls:
                body["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {
                            "name": c.name.replace(".", "_"),
                            "arguments": c.arguments_json,
                        },
                    }
                    for c in m.tool_calls
                ]
                body["content"] = m.content or None
            if m.tool_call_id is not None:
                body["tool_call_id"] = m.tool_call_id
            if m.reasoning_content is not None:
                body["reasoning_content"] = m.reasoning_content
            return body

        payload: dict[str, Any] = {
            "model": req.model,
            "messages": [to_wire(m) for m in req.messages],
            "temperature": req.temperature,
            "max_tokens": req.max_output_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if req.response_format == "json_object":
            payload["response_format"] = {"type": "json_object"}
        if req.reasoning is not None:
            payload["reasoning_effort"] = req.reasoning.effort
        if req.tools:
            # OpenAI wire names only allow [a-zA-Z0-9_-]; internal names use dots
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name.replace(".", "_"),
                        "description": t.description,
                        **(
                            {"parameters": t.parameters_json_schema}
                            if t.parameters_json_schema else {}
                        ),
                    },
                }
                for t in req.tools
            ]
        return payload

    def _parse_chunk(
        self, chunk: dict[str, object], calls: dict[int, dict[str, str]]
    ) -> Iterator[ModelDelta]:
        choices = chunk.get("choices") or []
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            choice = choices[0]
            delta = choice.get("delta") or {}
            if isinstance(delta, dict):
                text = delta.get("content")
                if text:
                    yield TextDelta(text=str(text))
                reasoning = delta.get("reasoning_content")
                if reasoning:
                    yield ReasoningDelta(text=str(reasoning))
                fragments = delta.get("tool_calls")
                if isinstance(fragments, list):
                    for frag in fragments:
                        if not isinstance(frag, dict):
                            continue
                        index = int(frag.get("index", 0))
                        slot = calls.setdefault(index, {})
                        if frag.get("id"):
                            slot["id"] = str(frag["id"])
                        fn = frag.get("function")
                        if isinstance(fn, dict):
                            if fn.get("name"):
                                slot["name"] = slot.get("name", "") + str(fn["name"])
                            if fn.get("arguments"):
                                slot["arguments"] = slot.get("arguments", "") + str(
                                    fn["arguments"]
                                )
            finish = choice.get("finish_reason")
            if finish:
                reason = finish if finish in ("stop", "length", "tool_calls") else "stop"
                yield FinishDelta(reason=reason)  # type: ignore[arg-type]
        usage = chunk.get("usage")
        if isinstance(usage, dict):
            details = usage.get("prompt_tokens_details")
            details_dict = details if isinstance(details, dict) else {}
            cached_read = int(details_dict.get("cached_tokens") or 0)
            cache_write = int(
                details_dict.get("cache_creation_input_tokens")
                or details_dict.get("cache_write_tokens")
                or 0
            )
            yield UsageDelta(
                input_tokens=int(usage.get("prompt_tokens", 0)),
                output_tokens=int(usage.get("completion_tokens", 0)),
                cached_tokens=cached_read,
                cached_write_tokens=cache_write,
            )

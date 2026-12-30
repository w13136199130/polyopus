"""Health-aware model gateway routing with cross-provider fallback (LV2-05).

The engine always talks to one ``ModelGateway``. ``RoutingGateway`` wraps an
ordered fallback chain: it skips open circuits, reserves a half-open probe,
fails over on transient provider errors before any delta was emitted, and
records success/failure back into the process-wide health registry.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from polyopus.kernel.models.gateway import (
    FinishDelta,
    ModelCaps,
    ModelDelta,
    ModelGateway,
    ModelRequest,
    ModelUnavailableError,
)
from polyopus.kernel.models.health import (
    HealthRegistry,
    classify_failure,
    default_registry,
    is_health_failure,
)

logger = logging.getLogger("polyopus.models.routing")


@dataclass(frozen=True)
class ModelCandidate:
    provider_id: str
    model: str
    gateway: ModelGateway
    caps: ModelCaps
    rate_limit_per_minute: int = 0
    max_concurrency: int = 0


def _estimate_tokens(text: str) -> int:
    """Conservative kernel-side estimate (routing must not import the app)."""
    if not text:
        return 0
    cjk = sum(1 for char in text if "\u4e00" <= char <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(cjk / 1.6 + other / 3.0))


def _request_input_tokens(req: ModelRequest) -> int:
    total = 0
    for message in req.messages:
        total += 4 + _estimate_tokens(message.content)
        total += _estimate_tokens(message.reasoning_content or "")
        for call in message.tool_calls:
            total += (
                _estimate_tokens(call.name)
                + _estimate_tokens(call.arguments_json)
                + 8
            )
        total += 256 * len(message.images)
    for tool in req.tools:
        total += 8 + _estimate_tokens(tool.name)
        total += _estimate_tokens(tool.description)
        try:
            schema = json.dumps(
                tool.parameters_json_schema, ensure_ascii=False,
            )
        except (TypeError, ValueError):
            schema = ""
        total += _estimate_tokens(schema)
    return total


def _capability_problem(
    req: ModelRequest, candidate: ModelCandidate,
) -> str:
    """Return a stable skip reason when a fallback cannot honour the request."""
    caps = candidate.caps
    if req.tools and not caps.supports_tools:
        return "tools_unsupported"
    if any(message.images for message in req.messages) and not caps.supports_vision:
        return "vision_unsupported"
    needed = _request_input_tokens(req)
    if int(caps.max_input_tokens or 0) > 0 and needed > int(caps.max_input_tokens):
        return "context_too_large"
    return ""


async def _empty_stream() -> AsyncIterator[ModelDelta]:  # pragma: no cover
    if False:
        yield FinishDelta(reason="stop")


class RoutingGateway:
    """Fallback chain over several provider/model candidates."""

    def __init__(
        self,
        candidates: list[ModelCandidate],
        *,
        health: HealthRegistry | None = None,
        on_fallback: Callable[[str, str, str], None] | None = None,
        total_timeout_seconds: float | None = None,
        idle_timeout_seconds: float | None = None,
        before_attempt: Callable[[ModelCandidate], Awaitable[None]] | None = None,
        after_attempt: Callable[[ModelCandidate], Awaitable[None]] | None = None,
    ) -> None:
        if not candidates:
            raise ValueError("RoutingGateway requires at least one candidate")
        self.candidates = list(candidates)
        self.health = health or default_registry()
        self._on_fallback = on_fallback
        self.total_timeout_seconds = total_timeout_seconds
        self.idle_timeout_seconds = idle_timeout_seconds
        self._before_attempt = before_attempt
        self._after_attempt = after_attempt
        self.last_provider_id = self.candidates[0].provider_id
        self.last_model = self.candidates[0].model
        self.last_fallback = False
        self.attempts: list[str] = []
        self.attempt_log: list[dict[str, Any]] = []

    def capabilities(self, model: str) -> ModelCaps:
        for candidate in self.candidates:
            if candidate.model == model:
                return candidate.caps
        return self.candidates[0].caps

    async def stream(self, req: ModelRequest) -> AsyncIterator[ModelDelta]:
        errors: list[BaseException] = []
        capability_reasons: list[str] = []
        loop = asyncio.get_running_loop()
        self.last_fallback = False
        self.attempts = []
        self.attempt_log = []
        self.last_provider_id = ""
        self.last_model = ""
        deadline = (
            loop.time() + float(self.total_timeout_seconds)
            if self.total_timeout_seconds and self.total_timeout_seconds > 0
            else None
        )
        for index, candidate in enumerate(self.candidates):
            if deadline is not None and loop.time() >= deadline:
                timeout_error = ModelUnavailableError(
                    "MODEL_TIMEOUT", "model call exceeded its total deadline",
                    retryable=True, failure_kind="timeout",
                )
                errors.append(timeout_error)
                break
            problem = _capability_problem(req, candidate)
            if problem:
                capability_reasons.append(f"{candidate.provider_id}:{problem}")
                self.attempt_log.append({
                    "providerId": candidate.provider_id,
                    "model": candidate.model,
                    "outcome": "skipped",
                    "reason": problem,
                })
                continue
            if not self.health.reserve(candidate.provider_id):
                self.attempt_log.append({
                    "providerId": candidate.provider_id,
                    "model": candidate.model,
                    "outcome": "skipped",
                    "reason": "circuit_open",
                })
                continue
            self.attempts.append(candidate.provider_id)
            # Attribute a failed round to the last candidate actually tried,
            # not to the first configured one.
            self.last_provider_id = candidate.provider_id
            self.last_model = candidate.model
            model_req = (
                req if candidate.model == req.model
                else replace(req, model=candidate.model)
            )
            output_trimmed = False
            if (
                int(candidate.caps.max_output_tokens or 0) > 0
                and model_req.max_output_tokens
                > int(candidate.caps.max_output_tokens)
            ):
                model_req = replace(
                    model_req,
                    max_output_tokens=int(candidate.caps.max_output_tokens),
                )
                output_trimmed = True
            yielded = False
            guarded = False
            attempt_started = loop.time()
            iterator: Any = None
            try:
                if self._before_attempt is not None:
                    await self._before_attempt(candidate)
                    guarded = True
                iterator = candidate.gateway.stream(model_req).__aiter__()
                while True:
                    waiting: float | None = None
                    if deadline is not None:
                        remaining = deadline - loop.time()
                        if remaining <= 0:
                            raise TimeoutError("model total deadline exceeded")
                        waiting = remaining
                    if (
                        self.idle_timeout_seconds
                        and self.idle_timeout_seconds > 0
                    ):
                        idle = float(self.idle_timeout_seconds)
                        waiting = idle if waiting is None else min(waiting, idle)
                    try:
                        if waiting is None:
                            delta = await anext(iterator)
                        else:
                            delta = await asyncio.wait_for(
                                anext(iterator), timeout=waiting,
                            )
                    except StopAsyncIteration:
                        break
                    yielded = True
                    yield delta
                self.health.record_success(candidate.provider_id)
                self.last_provider_id = candidate.provider_id
                self.last_model = candidate.model
                self.attempt_log.append({
                    "providerId": candidate.provider_id,
                    "model": candidate.model,
                    "outcome": "completed",
                    "durationMs": int((loop.time() - attempt_started) * 1000),
                    "outputTrimmed": output_trimmed,
                })
                return
            except TimeoutError as exc:
                self.health.record_failure(candidate.provider_id, "timeout")
                wrapped = ModelUnavailableError(
                    "MODEL_TIMEOUT", str(exc) or "model stream timed out",
                    retryable=True, failure_kind="timeout",
                )
                errors.append(wrapped)
                self.attempt_log.append({
                    "providerId": candidate.provider_id,
                    "model": candidate.model,
                    "outcome": "timeout",
                    "reason": "total_deadline" if (
                        deadline is not None and loop.time() >= deadline
                    ) else "idle_timeout",
                    "durationMs": int((loop.time() - attempt_started) * 1000),
                    "yielded": yielded,
                    "outputTrimmed": output_trimmed,
                })
                if yielded:
                    raise wrapped from exc
                if self._on_fallback is not None and index + 1 < len(self.candidates):
                    self._on_fallback(
                        candidate.provider_id,
                        self.candidates[index + 1].provider_id,
                        "timeout",
                    )
                self.last_fallback = True
                continue
            except ModelUnavailableError as exc:
                kind = exc.failure_kind or classify_failure(exc)
                if not getattr(exc, "local_rate_limit", False):
                    self.health.record_failure(
                        candidate.provider_id, kind,
                        retry_after=exc.retry_after,
                    )
                errors.append(exc)
                self.attempt_log.append({
                    "providerId": candidate.provider_id,
                    "model": candidate.model,
                    "outcome": "failed",
                    "reason": kind,
                    "errorCode": exc.code,
                    "durationMs": int((loop.time() - attempt_started) * 1000),
                    "yielded": yielded,
                    "outputTrimmed": output_trimmed,
                })
                if yielded:
                    raise
                if not is_health_failure(kind):
                    raise
                if self._on_fallback is not None and index + 1 < len(self.candidates):
                    self._on_fallback(
                        candidate.provider_id,
                        self.candidates[index + 1].provider_id,
                        kind,
                    )
                self.last_fallback = True
                continue
            except Exception as exc:  # noqa: BLE001 - health-classified failover
                kind = classify_failure(exc)
                if is_health_failure(kind):
                    self.health.record_failure(candidate.provider_id, kind)
                if yielded:
                    raise
                wrapped = exc if isinstance(exc, ModelUnavailableError) else (
                    ModelUnavailableError(
                        "MODEL_NOT_AVAILABLE",
                        str(exc) or type(exc).__name__,
                        retryable=True,
                        failure_kind=kind,
                    )
                )
                errors.append(wrapped)
                self.attempt_log.append({
                    "providerId": candidate.provider_id,
                    "model": candidate.model,
                    "outcome": "failed",
                    "reason": kind,
                    "errorCode": getattr(wrapped, "code", ""),
                    "durationMs": int((loop.time() - attempt_started) * 1000),
                    "yielded": yielded,
                    "outputTrimmed": output_trimmed,
                })
                if not is_health_failure(kind):
                    raise wrapped from exc
                self.last_fallback = True
                continue
            except BaseException as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                self.health.cancel_probe(candidate.provider_id)
                self.attempt_log.append({
                    "providerId": candidate.provider_id,
                    "model": candidate.model,
                    "outcome": "cancelled",
                    "reason": type(exc).__name__,
                    "durationMs": int((loop.time() - attempt_started) * 1000),
                    "yielded": yielded,
                })
                raise
            finally:
                if iterator is not None:
                    close = getattr(iterator, "aclose", None)
                    if close is not None:
                        try:
                            await close()
                        except Exception:  # noqa: BLE001 - cleanup only
                            pass
                if guarded and self._after_attempt is not None:
                    await self._after_attempt(candidate)
        if errors:
            raise errors[-1]
        if capability_reasons:
            raise ModelUnavailableError(
                "MODEL_CAPABILITY_MISMATCH",
                "no model candidate supports this request: "
                + ", ".join(capability_reasons),
                retryable=False,
                failure_kind="content",
            )
        raise ModelUnavailableError(
            "MODEL_NOT_AVAILABLE",
            "all configured model providers are temporarily unavailable",
            retryable=True,
            failure_kind="unavailable",
        )

    def health_snapshot(self) -> dict[str, Any]:
        return {
            candidate.provider_id: self.health.get(
                candidate.provider_id,
            ).snapshot().as_dict()
            for candidate in self.candidates
        }


__all__ = ["ModelCandidate", "RoutingGateway"]

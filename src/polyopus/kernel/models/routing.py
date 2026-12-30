"""Health-aware model gateway routing with cross-provider fallback (LV2-05).

The engine always talks to one ``ModelGateway``. ``RoutingGateway`` wraps an
ordered fallback chain: it skips open circuits, reserves a half-open probe,
fails over on transient provider errors before any delta was emitted, and
records success/failure back into the process-wide health registry.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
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
    ) -> None:
        if not candidates:
            raise ValueError("RoutingGateway requires at least one candidate")
        self.candidates = list(candidates)
        self.health = health or default_registry()
        self._on_fallback = on_fallback
        self.last_provider_id = self.candidates[0].provider_id
        self.last_model = self.candidates[0].model
        self.last_fallback = False
        self.attempts: list[str] = []

    def capabilities(self, model: str) -> ModelCaps:
        for candidate in self.candidates:
            if candidate.model == model:
                return candidate.caps
        return self.candidates[0].caps

    async def stream(self, req: ModelRequest) -> AsyncIterator[ModelDelta]:
        errors: list[BaseException] = []
        self.last_fallback = False
        self.attempts = []
        self.last_provider_id = ""
        self.last_model = ""
        first_attempt = True
        for candidate in self.candidates:
            if not self.health.reserve(candidate.provider_id):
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
            yielded = False
            try:
                async for delta in candidate.gateway.stream(model_req):
                    yielded = True
                    yield delta
            except ModelUnavailableError as exc:
                kind = exc.failure_kind or classify_failure(exc)
                self.health.record_failure(
                    candidate.provider_id, kind, retry_after=exc.retry_after,
                )
                errors.append(exc)
                if yielded:
                    raise
                if not is_health_failure(kind):
                    raise
                if not first_attempt and self._on_fallback is not None:
                    self._on_fallback(
                        self.last_provider_id, candidate.provider_id, kind,
                    )
                first_attempt = False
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
                if not is_health_failure(kind):
                    raise wrapped from exc
                first_attempt = False
                self.last_fallback = True
                continue
            except BaseException as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                self.health.cancel_probe(candidate.provider_id)
                raise
            else:
                self.health.record_success(candidate.provider_id)
                self.last_provider_id = candidate.provider_id
                self.last_model = candidate.model
                return
        if errors:
            raise errors[-1]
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

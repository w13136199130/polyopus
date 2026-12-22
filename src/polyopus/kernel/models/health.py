"""In-process provider health state machine (LV2-05 / MD-2).

States: ``healthy`` -> ``open`` (default 60s cooldown) -> ``half_open`` (one
probe allowed) -> ``healthy`` on success or ``open`` again on failure.
Failure classification drives transitions: transient provider failures
(rate_limit / timeout / network / upstream) and auth failures open the
circuit; request/content errors (content / client) never penalize the
provider. Health is runtime-only and never persisted to the database.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

HEALTHY = "healthy"
OPEN = "open"
HALF_OPEN = "half_open"

OPEN_SECONDS = 60.0
HEALTH_FAILURES = frozenset({
    "rate_limit", "timeout", "network", "upstream", "auth",
})
NON_HEALTH_FAILURES = frozenset({"content", "client"})


def is_health_failure(kind: str | None) -> bool:
    return (kind or "unknown") in HEALTH_FAILURES


def classify_model_failure(exc: BaseException) -> str:
    return classify_failure(exc)


def classify_failure(exc: BaseException) -> str:
    """Best-effort failure classification for routing/health transitions."""
    kind = getattr(exc, "failure_kind", None)
    if isinstance(kind, str) and kind:
        return kind
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
        return "timeout"
    if isinstance(exc, (ConnectionError, OSError)):
        return "network"
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        if status == 429:
            return "rate_limit"
        if status in (401, 403):
            return "auth"
        if status in (408, 504):
            return "timeout"
        if status >= 500:
            return "upstream"
    return "unknown"


@dataclass
class HealthSnapshot:
    provider_id: str
    state: str
    failure_kind: str | None
    failures: int
    successes: int
    opened_at: float | None
    cooldown_seconds: float
    probe_in_flight: bool
    retry_after: float | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "providerId": self.provider_id,
            "state": self.state,
            "failureKind": self.failure_kind,
            "failures": self.failures,
            "successes": self.successes,
            "openedAt": self.opened_at,
            "cooldownSeconds": self.cooldown_seconds,
            "probeInFlight": self.probe_in_flight,
            "retryAfter": self.retry_after,
        }


class ProviderHealth:
    """One provider's circuit state, safe for concurrent worker threads."""

    def __init__(
        self,
        provider_id: str,
        *,
        open_seconds: float = OPEN_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.provider_id = provider_id
        self.open_seconds = float(open_seconds)
        self._clock = clock
        self._lock = threading.RLock()
        self._state = HEALTHY
        self._opened_at: float | None = None
        self._cooldown = float(open_seconds)
        self._failure_kind: str | None = None
        self._retry_after: float | None = None
        self.failures = 0
        self.successes = 0
        self._probe_in_flight = False

    def state_at(self, now: float) -> str:
        with self._lock:
            if self._state == OPEN:
                opened = self._opened_at or 0.0
                if now - opened >= self._cooldown:
                    return HALF_OPEN
            return self._state

    def _now(self) -> float:
        return (
            float(self._clock()) if self._clock is not None else time.monotonic()
        )

    @property
    def state(self) -> str:
        return self.state_at(self._now())

    def available(self, now: float | None = None) -> bool:
        ts = self._now() if now is None else float(now)
        with self._lock:
            state = self.state_at(ts)
            if state == HEALTHY:
                return True
            if state == HALF_OPEN:
                return not self._probe_in_flight
            return False

    def reserve(self, now: float | None = None) -> bool:
        """Reserve one attempt; half_open allows exactly one probe at a time."""
        ts = self._now() if now is None else float(now)
        with self._lock:
            state = self.state_at(ts)
            if state == HEALTHY:
                return True
            if state == HALF_OPEN:
                if self._probe_in_flight:
                    return False
                self._state = HALF_OPEN
                self._probe_in_flight = True
                return True
            return False

    def cancel_probe(self) -> None:
        """Release an abandoned half-open probe without changing state."""
        with self._lock:
            if self._state == HALF_OPEN:
                self._probe_in_flight = False

    def record_success(self, now: float | None = None) -> None:
        _ = now
        with self._lock:
            self._state = HEALTHY
            self._opened_at = None
            self._failure_kind = None
            self._retry_after = None
            self._probe_in_flight = False
            self._cooldown = self.open_seconds
            self.successes += 1

    def record_failure(
        self,
        kind: str | None,
        *,
        now: float | None = None,
        retry_after: float | None = None,
    ) -> bool:
        """Record a failure; returns True when it opened the circuit."""
        ts = self._now() if now is None else float(now)
        failure_kind = kind or "unknown"
        with self._lock:
            self._probe_in_flight = False
            if not is_health_failure(failure_kind):
                return False
            self._state = OPEN
            self._opened_at = ts
            self._failure_kind = failure_kind
            self._retry_after = retry_after
            hint = float(retry_after) if retry_after is not None else 0.0
            self._cooldown = max(self.open_seconds, hint)
            self.failures += 1
            return True

    def snapshot(self, now: float | None = None) -> HealthSnapshot:
        ts = self._now() if now is None else float(now)
        with self._lock:
            return HealthSnapshot(
                provider_id=self.provider_id,
                state=self.state_at(ts),
                failure_kind=self._failure_kind,
                failures=self.failures,
                successes=self.successes,
                opened_at=self._opened_at,
                cooldown_seconds=self._cooldown,
                probe_in_flight=self._probe_in_flight,
                retry_after=self._retry_after,
            )

    def reset(self) -> None:
        with self._lock:
            self._state = HEALTHY
            self._opened_at = None
            self._failure_kind = None
            self._retry_after = None
            self._probe_in_flight = False
            self._cooldown = self.open_seconds
            self.failures = 0
            self.successes = 0


class HealthRegistry:
    """Process-wide health states keyed by provider id (or env/fake)."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        open_seconds: float = OPEN_SECONDS,
    ) -> None:
        self._clock = clock
        self.open_seconds = float(open_seconds)
        self._lock = threading.RLock()
        self._states: dict[str, ProviderHealth] = {}

    def now(self) -> float:
        return (
            float(self._clock()) if self._clock is not None else time.monotonic()
        )

    def get(self, provider_id: str) -> ProviderHealth:
        with self._lock:
            state = self._states.get(provider_id)
            if state is None:
                state = ProviderHealth(
                    provider_id, open_seconds=self.open_seconds,
                    clock=self._clock,
                )
                self._states[provider_id] = state
            return state

    def reserve_healthy(
        self, candidates: Sequence[str], *, now: float | None = None,
    ) -> list[str]:
        """Reserve the healthy candidates in order (at most one half-open probe)."""
        ts = self.now() if now is None else float(now)
        reserved: list[str] = []
        for provider_id in candidates:
            if self.get(provider_id).reserve(ts):
                reserved.append(provider_id)
        return reserved

    def available(self, provider_id: str, *, now: float | None = None) -> bool:
        ts = self.now() if now is None else float(now)
        return self.get(provider_id).available(ts)

    def reserve(self, provider_id: str, *, now: float | None = None) -> bool:
        ts = self.now() if now is None else float(now)
        return self.get(provider_id).reserve(ts)

    def cancel_probe(self, provider_id: str) -> None:
        self.get(provider_id).cancel_probe()

    def record_success(
        self, provider_id: str, *, now: float | None = None,
    ) -> None:
        ts = self.now() if now is None else float(now)
        self.get(provider_id).record_success(ts)

    def record_failure(
        self,
        provider_id: str,
        kind: str | None,
        *,
        now: float | None = None,
        retry_after: float | None = None,
    ) -> bool:
        ts = self.now() if now is None else float(now)
        return self.get(provider_id).record_failure(
            kind, now=ts, retry_after=retry_after,
        )

    def snapshot(self, *, now: float | None = None) -> dict[str, dict[str, Any]]:
        ts = self.now() if now is None else float(now)
        with self._lock:
            items = list(self._states.items())
        return {
            provider_id: state.snapshot(ts).as_dict()
            for provider_id, state in sorted(items)
        }

    def reset(self) -> None:
        with self._lock:
            self._states.clear()

    def mark_healthy(self, provider_id: str) -> None:
        self.get(provider_id).reset()


_DEFAULT = HealthRegistry()


def default_registry() -> HealthRegistry:
    return _DEFAULT


def reserve_healthy(
    candidates: Iterable[str], *, now: float | None = None,
) -> list[str]:
    return _DEFAULT.reserve_healthy(list(candidates), now=now)


def health_snapshot(*, now: float | None = None) -> dict[str, dict[str, Any]]:
    return _DEFAULT.snapshot(now=now)


def reset_health() -> None:
    _DEFAULT.reset()


__all__ = [
    "HALF_OPEN",
    "HEALTHY",
    "HEALTH_FAILURES",
    "NON_HEALTH_FAILURES",
    "OPEN",
    "OPEN_SECONDS",
    "HealthRegistry",
    "HealthSnapshot",
    "ProviderHealth",
    "classify_failure",
    "classify_model_failure",
    "default_registry",
    "health_snapshot",
    "is_health_failure",
    "reset_health",
    "reserve_healthy",
]

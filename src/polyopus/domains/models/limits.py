"""P1-08: provider-level token buckets and concurrent-request slots.

Both chat turns and auxiliary model calls resolve through the same registry,
so these guards are shared by reports, memory extraction, planning and
summaries.  RPM buckets live in the application DB (``rate_limit_buckets``)
so parallel workers see one budget; concurrency slots are process-wide and
keyed by the database target, tenant and provider.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from polyopus.kernel.models.gateway import ModelUnavailableError
from polyopus.kernel.models.routing import ModelCandidate
from polyopus.platform.security.rate_limit import SqliteRateLimitStore

_SEM_LOCK = threading.Lock()
_SEMAPHORES: dict[
    tuple[str, str, str, int], threading.BoundedSemaphore,
] = {}


def _db_key(conn: Any) -> str:
    try:
        from polyopus.platform.db.connection import runtime_target_of

        return str(runtime_target_of(conn))
    except Exception:  # noqa: BLE001 - identity fallback for test doubles
        return f"conn:{id(conn)}"


class ProviderAttemptLimiter:
    def __init__(self, conn: Any, tenant_id: str) -> None:
        self._conn = conn
        self._tenant_id = tenant_id
        self._db_key = _db_key(conn)
        self._store = SqliteRateLimitStore(conn) if conn is not None else None
        self._held: dict[tuple[int, str], threading.BoundedSemaphore] = {}

    def _semaphore(self, candidate: ModelCandidate) -> threading.BoundedSemaphore:
        limit = max(1, int(candidate.max_concurrency or 0))
        key = (
            self._db_key, self._tenant_id, candidate.provider_id, limit,
        )
        with _SEM_LOCK:
            semaphore = _SEMAPHORES.get(key)
            if semaphore is None:
                semaphore = threading.BoundedSemaphore(limit)
                _SEMAPHORES[key] = semaphore
            return semaphore

    @staticmethod
    def _task_key(provider_id: str) -> tuple[int, str]:
        task = asyncio.current_task()
        return (id(task) if task is not None else 0, provider_id)

    async def acquire(self, candidate: ModelCandidate) -> None:
        semaphore: threading.BoundedSemaphore | None = None
        if int(candidate.max_concurrency or 0) > 0:
            semaphore = self._semaphore(candidate)
            await asyncio.to_thread(semaphore.acquire)
        try:
            rpm = int(candidate.rate_limit_per_minute or 0)
            if rpm > 0 and self._store is not None:
                decision = self._store.consume(
                    f"provider:{candidate.provider_id}",
                    limit=rpm,
                    window_seconds=60.0,
                    cost=1.0,
                    tenant_id=self._tenant_id,
                )
                if not decision.allowed:
                    limited = ModelUnavailableError(
                        "RATE_LIMITED",
                        f"provider {candidate.provider_id} local rate limit",
                        retryable=True,
                        failure_kind="rate_limit",
                        retry_after=float(decision.retry_after),
                        local_rate_limit=True,
                    )
                    raise limited
        except BaseException:
            if semaphore is not None:
                semaphore.release()
            raise
        if semaphore is not None:
            self._held[self._task_key(candidate.provider_id)] = semaphore

    async def release(self, candidate: ModelCandidate) -> None:
        semaphore = self._held.pop(
            self._task_key(candidate.provider_id), None,
        )
        if semaphore is not None:
            semaphore.release()


__all__ = ["ProviderAttemptLimiter"]

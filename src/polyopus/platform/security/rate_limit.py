"""Injectable token-bucket rate-limit stores (LV1-04).

The default store is process-local memory (single process / embedded serve).
Multi-worker deployments can inject ``SqliteRateLimitStore`` backed by the
shared application database so every worker process enforces the same bucket;
a Redis-backed implementation can satisfy the same ``RateLimitStore`` protocol.
"""

from __future__ import annotations

import math
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from polyopus.platform.db.tx import transaction


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    retry_after: int = 0
    remaining: int = 0


class RateLimitStore(Protocol):
    def consume(
        self,
        key: str,
        *,
        limit: int,
        window_seconds: float = 60.0,
        cost: float = 1.0,
        tenant_id: str = "default",
    ) -> RateLimitDecision: ...

    def reset(self) -> None: ...


class MemoryRateLimitStore:
    """Process-local token bucket; injectable clock makes tests deterministic."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.time
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}
        self._lock = threading.Lock()

    def consume(
        self,
        key: str,
        *,
        limit: int,
        window_seconds: float = 60.0,
        cost: float = 1.0,
        tenant_id: str = "default",
    ) -> RateLimitDecision:
        capacity = float(limit)
        rate = capacity / max(0.001, window_seconds)
        now = self._clock()
        bucket_key = (tenant_id, key)
        with self._lock:
            row = self._buckets.get(bucket_key)
            if row is None:
                tokens = capacity
            else:
                tokens = min(capacity, row[0] + max(0.0, now - row[1]) * rate)
            if tokens >= cost:
                tokens -= cost
                self._buckets[bucket_key] = (tokens, now)
                return RateLimitDecision(True, 0, int(tokens))
            self._buckets[bucket_key] = (tokens, now)
            retry = max(1, math.ceil((cost - tokens) / rate)) if rate > 0 else int(
                math.ceil(window_seconds)
            )
            return RateLimitDecision(False, retry, int(tokens))

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


class SqliteRateLimitStore:
    """Shared token buckets in the application DB (cross-process consistent)."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._conn = conn
        self._clock = clock or time.time

    def consume(
        self,
        key: str,
        *,
        limit: int,
        window_seconds: float = 60.0,
        cost: float = 1.0,
        tenant_id: str = "default",
    ) -> RateLimitDecision:
        capacity = float(limit)
        rate = capacity / max(0.001, window_seconds)
        now = self._clock()
        with transaction(self._conn):
            row = self._conn.execute(
                "SELECT tokens, updated_at FROM rate_limit_buckets"
                " WHERE tenant_id = ? AND bucket_key = ?",
                (tenant_id, key),
            ).fetchone()
            if row is None:
                tokens = capacity
            else:
                tokens = min(
                    capacity,
                    float(row[0])
                    + max(0.0, now - float(row[1])) * rate,
                )
            if tokens >= cost:
                tokens -= cost
                allowed = True
                retry_after = 0
            else:
                allowed = False
                retry_after = (
                    max(1, math.ceil((cost - tokens) / rate))
                    if rate > 0 else int(math.ceil(window_seconds))
                )
            if row is None:
                self._conn.execute(
                    "INSERT INTO rate_limit_buckets"
                    " (tenant_id, bucket_key, tokens, updated_at)"
                    " VALUES (?, ?, ?, ?)",
                    (tenant_id, key, tokens, now),
                )
            else:
                self._conn.execute(
                    "UPDATE rate_limit_buckets SET tokens = ?, updated_at = ?"
                    " WHERE tenant_id = ? AND bucket_key = ?",
                    (tokens, now, tenant_id, key),
                )
        return RateLimitDecision(allowed, retry_after, int(tokens))

    def reset(self) -> None:
        with transaction(self._conn):
            self._conn.execute("DELETE FROM rate_limit_buckets")


__all__ = [
    "MemoryRateLimitStore",
    "RateLimitDecision",
    "RateLimitStore",
    "SqliteRateLimitStore",
]

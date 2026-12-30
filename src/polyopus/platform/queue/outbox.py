"""Transactional outbox with per-topic concurrency caps (M1-03).

`docs/31` has no lease columns on `outbox`, so the lease is expressed with
`next_retry_at` (a visibility timeout): while a row is leased, other workers
skip it; when it expires, the row becomes visible again with attempts+1.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from polyopus.platform.db.tx import transaction


@dataclass(frozen=True)
class OutboxItem:
    id: int
    tenant_id: str
    event_id: str
    topic: str
    payload: dict[str, Any]
    attempts: int
    lease_until: int = 0


class Outbox:
    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], float] = time.time) -> None:
        self._conn = conn
        self._clock = clock

    def _now(self) -> int:
        return int(self._clock())

    def enqueue(
        self,
        tenant_id: str,
        topic: str,
        payload: Mapping[str, Any],
        *,
        event_id: str | None = None,
    ) -> int:
        body = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":"))
        # Deterministic across processes (Python's hash() is randomized).
        eid = event_id or (
            f"ob_{topic}_{hashlib.sha256(body.encode('utf-8')).hexdigest()[:32]}"
        )
        self._conn.execute(
            """
            INSERT INTO outbox (tenant_id, event_id, topic, payload_json, status, created_at)
            VALUES (?, ?, ?, ?, 'pending', ?)
            ON CONFLICT(event_id) DO NOTHING
            """,
            (tenant_id, eid, topic, body, self._now()),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT id FROM outbox WHERE event_id = ?", (eid,)).fetchone()
        return int(row[0])

    def lease_batch(
        self,
        *,
        lease_seconds: int = 60,
        limits: Mapping[str, int] | None = None,
        default_limit: int = 4,
        now: int | None = None,
    ) -> list[OutboxItem]:
        ts = now or self._now()
        caps: Mapping[str, int] = limits or {}
        leased: list[OutboxItem] = []
        from polyopus.platform.db.dialect import (
            POSTGRESQL,
            dialect_of_connection,
        )

        is_pg = dialect_of_connection(self._conn) == POSTGRESQL

        with transaction(self._conn):
            topics = [
                str(r[0])
                for r in self._conn.execute(
                    "SELECT DISTINCT topic FROM outbox "
                    "WHERE status = 'pending'"
                    " AND (next_retry_at IS NULL OR next_retry_at <= ?)"
                    " ORDER BY topic",
                    (ts,),
                )
            ]
            for topic in topics:
                if is_pg:
                    # The per-topic cap is count()+claim; serialize admission
                    # for that topic so two workers cannot both take the free
                    # slots. Transaction-scoped, matching EventStore locks.
                    self._conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtext(?))",
                        (f"outbox:topic:{topic}",),
                    )
                in_flight = self._conn.execute(
                    "SELECT COUNT(*) FROM outbox WHERE topic = ?"
                    " AND status = 'pending' AND next_retry_at IS NOT NULL"
                    " AND next_retry_at > ?",
                    (topic, ts),
                ).fetchone()
                occupied = int(in_flight[0]) if in_flight is not None else 0
                free = caps.get(topic, default_limit) - occupied
                if free <= 0:
                    continue
                rows = self._conn.execute(
                    "SELECT id, tenant_id, event_id, topic, payload_json, attempts FROM outbox "
                    "WHERE status = 'pending' AND topic = ? "
                    "AND (next_retry_at IS NULL OR next_retry_at <= ?) "
                    "ORDER BY id LIMIT ?"
                    + (" FOR UPDATE SKIP LOCKED" if is_pg else ""),
                    (topic, ts, free),
                ).fetchall()
                if not rows:
                    continue
                ids = [int(r[0]) for r in rows]
                lease_until = ts + lease_seconds
                placeholders = ",".join("?" * len(ids))
                self._conn.execute(
                    f"UPDATE outbox SET next_retry_at = ?, attempts = attempts + 1 "
                    f"WHERE id IN ({placeholders}) AND status = 'pending'"
                    " AND (next_retry_at IS NULL OR next_retry_at <= ?)",
                    (lease_until, *ids, ts),
                )
                for r in rows:
                    leased.append(
                        OutboxItem(
                            id=int(r[0]),
                            tenant_id=str(r[1]),
                            event_id=str(r[2]),
                            topic=str(r[3]),
                            payload=json.loads(r[4]),
                            attempts=int(r[5]) + 1,
                            lease_until=lease_until,
                        )
                    )

        return leased

    def _owned(self, item: OutboxItem, *, status: str = "pending") -> bool:
        """True only while this exact lease+attempt still owns the row."""
        row = self._conn.execute(
            "SELECT id FROM outbox WHERE id = ? AND status = ? AND attempts = ?"
            " AND next_retry_at = ?",
            (item.id, status, item.attempts, item.lease_until),
        ).fetchone()
        return row is not None

    def mark_sent(self, item: OutboxItem) -> bool:
        if item.lease_until:
            cur = self._conn.execute(
                "UPDATE outbox SET status = 'sent', next_retry_at = NULL"
                " WHERE id = ? AND status = 'pending' AND attempts = ?"
                " AND next_retry_at = ?",
                (item.id, item.attempts, item.lease_until),
            )
        else:
            cur = self._conn.execute(
                "UPDATE outbox SET status = 'sent', next_retry_at = NULL"
                " WHERE id = ? AND status = 'pending'",
                (item.id,),
            )
        self._conn.commit()
        return cur.rowcount == 1

    def mark_failed(
        self, item: OutboxItem, *, max_attempts: int = 5, backoff: float | None = None
    ) -> str | None:
        """Retry with backoff, or dead-letter (`status='failed'`) once
        `attempts` reaches `max_attempts`. Returns None when the lease was
        lost to another worker (never overwrite its outcome)."""
        ts = self._now()
        if item.lease_until:
            owned = (
                " AND status = 'pending' AND attempts = ? AND next_retry_at = ?"
            )
            params_tail: tuple[object, ...] = (item.attempts, item.lease_until)
        else:
            owned = " AND status = 'pending'"
            params_tail = ()
        if item.attempts >= max_attempts:
            cur = self._conn.execute(
                "UPDATE outbox SET status = 'failed', next_retry_at = NULL"
                " WHERE id = ?" + owned,
                (item.id, *params_tail),
            )
            self._conn.commit()
            return "failed" if cur.rowcount == 1 else None
        delay = min(2**item.attempts, 300) if backoff is None else backoff
        cur = self._conn.execute(
            "UPDATE outbox SET next_retry_at = ? WHERE id = ?" + owned,
            (ts + delay, item.id, *params_tail),
        )
        self._conn.commit()
        return "pending" if cur.rowcount == 1 else None

    def mark_dead(self, item: OutboxItem) -> bool:
        """Dead-letter immediately: for permanent failures (4xx callbacks,
        deleted sources) that retrying can never fix (V05-08)."""
        if item.lease_until:
            cur = self._conn.execute(
                "UPDATE outbox SET status = 'failed', next_retry_at = NULL"
                " WHERE id = ? AND status = 'pending' AND attempts = ?"
                " AND next_retry_at = ?",
                (item.id, item.attempts, item.lease_until),
            )
        else:
            cur = self._conn.execute(
                "UPDATE outbox SET status = 'failed', next_retry_at = NULL"
                " WHERE id = ? AND status = 'pending'",
                (item.id,),
            )
        self._conn.commit()
        return cur.rowcount == 1

    def dispatch(
        self,
        handler: Callable[[OutboxItem], None],
        *,
        lease_seconds: int = 60,
        limits: Mapping[str, int] | None = None,
        default_limit: int = 4,
        max_batches: int = 10,
    ) -> dict[str, int]:
        stats = {"sent": 0, "failed": 0, "retried": 0}
        for _ in range(max_batches):
            batch = self.lease_batch(
                lease_seconds=lease_seconds, limits=limits, default_limit=default_limit
            )
            if not batch:
                break
            for item in batch:
                try:
                    handler(item)
                except Exception:
                    outcome = self.mark_failed(item)
                    if outcome == "failed":
                        stats["failed"] += 1
                    elif outcome == "pending":
                        stats["retried"] += 1
                else:
                    if self.mark_sent(item):
                        stats["sent"] += 1
        return stats

"""Append-only event store (M0-13 / M0-14 / O-16).

Truth is the `events` table; projections are derived. `(thread_id, seq)` is the
identity: seq is allocated inside the same transaction as the insert.

O-16 hardening:
- ``append_many`` allocates contiguous seqs for a batch in one transaction and
  emits one notification per touched thread, cutting write amplification;
- PostgreSQL appends take a per-thread transaction advisory lock and retry on
  ``UNIQUE(thread_id, seq)`` conflicts so concurrent writers never surface a
  unique-key error;
- sequence allocation still happens inside the write transaction so a failed
  batch leaves no gaps.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from polyopus.platform.db.tx import transaction


@dataclass(frozen=True)
class Event:
    seq: int
    thread_id: str
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    ts: int = 0
    tenant_id: str = "default"
    turn_id: str | None = None
    run_id: str | None = None
    task_id: str | None = None
    plan_id: str | None = None
    trace_id: str | None = None


@dataclass(frozen=True)
class EventDraft:
    """Input for ``EventStore.append_many``."""

    thread_id: str
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    tenant_id: str = "default"
    turn_id: str | None = None
    run_id: str | None = None
    task_id: str | None = None
    plan_id: str | None = None
    trace_id: str | None = None


class EventStore:
    APPEND_RETRIES = 5

    def __init__(self, conn: sqlite3.Connection, clock: Any = time.time) -> None:
        self._conn = conn
        self._clock = clock

    def last_seq(self, thread_id: str) -> int:
        row = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM events WHERE thread_id = ?", (thread_id,)
        ).fetchone()
        return int(row[0])

    def _notify(self, threads: Iterable[str]) -> None:
        from collections.abc import Callable

        try:
            from polyopus.platform.db.dialect import (
                POSTGRESQL,
                dialect_of_connection,
            )
            from polyopus.platform.events.bus import bus

            unique = sorted(set(threads))
            notify_fn: Callable[[Any, str], bool] | None = None
            if dialect_of_connection(self._conn) == POSTGRESQL:
                from polyopus.platform.events.pg_notify import (
                    pg_notify as notify_fn,
                )
            for thread_id in unique:
                bus.notify(thread_id)
                if notify_fn is not None:
                    notify_fn(self._conn, thread_id)
        except Exception:  # noqa: BLE001 - notifications are best-effort
            pass

    def _acquire_pg_locks(self, threads: Iterable[str]) -> None:
        from polyopus.platform.db.dialect import (
            POSTGRESQL,
            dialect_of_connection,
        )

        if dialect_of_connection(self._conn) != POSTGRESQL:
            return
        for thread_id in sorted(set(threads)):
            # Transaction-scoped advisory lock per room/thread; serializes seq
            # allocation across concurrent PG writers without a sequence table.
            self._conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(?))", (thread_id,),
            )

    def _write_batch(
        self, items: list[EventDraft], ts: int,
    ) -> list[Event]:
        threads = {draft.thread_id for draft in items}
        self._acquire_pg_locks(threads)
        marks = ",".join("?" for _ in threads)
        rows = self._conn.execute(
            "SELECT thread_id, COALESCE(MAX(seq), 0) AS max_seq FROM events"
            f" WHERE thread_id IN ({marks}) GROUP BY thread_id",
            tuple(sorted(threads)),
        ).fetchall()
        next_seq = {str(row["thread_id"]): int(row["max_seq"]) for row in rows}
        params: list[tuple[object, ...]] = []
        events: list[Event] = []
        for draft in items:
            seq = next_seq.get(draft.thread_id, 0) + 1
            next_seq[draft.thread_id] = seq
            body = json.dumps(
                draft.payload or {}, ensure_ascii=False, separators=(",", ":"),
            )
            params.append((
                draft.tenant_id, draft.thread_id, seq, draft.turn_id,
                draft.run_id, draft.task_id, draft.plan_id, draft.type,
                body, ts, draft.trace_id,
            ))
            events.append(Event(
                seq=seq,
                thread_id=draft.thread_id,
                type=draft.type,
                payload=json.loads(body),
                ts=ts,
                tenant_id=draft.tenant_id,
                turn_id=draft.turn_id,
                run_id=draft.run_id,
                task_id=draft.task_id,
                plan_id=draft.plan_id,
                trace_id=draft.trace_id,
            ))
        self._conn.executemany(
            "INSERT INTO events"
            " (tenant_id, thread_id, seq, turn_id, run_id, task_id, plan_id,"
            "  type, payload_json, ts, trace_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            params,
        )
        return events

    def append(
        self,
        thread_id: str,
        type_: str,
        payload: dict[str, Any] | None = None,
        *,
        tenant_id: str = "default",
        turn_id: str | None = None,
        run_id: str | None = None,
        task_id: str | None = None,
        plan_id: str | None = None,
        trace_id: str | None = None,
        commit: bool = True,
    ) -> Event:
        if not type_:
            raise ValueError("event type must not be empty")
        body = payload or {}
        if run_id is None and body.get("run_id"):
            run_id = str(body["run_id"])
        if task_id is None and body.get("task_id"):
            task_id = str(body["task_id"])
        if plan_id is None and body.get("plan_id"):
            plan_id = str(body["plan_id"])
        return self.append_many([EventDraft(
            thread_id=thread_id,
            type=type_,
            payload=body,
            tenant_id=tenant_id,
            turn_id=turn_id,
            run_id=run_id,
            task_id=task_id,
            plan_id=plan_id,
            trace_id=trace_id,
        )], commit=commit)[0]

    def append_many(
        self,
        drafts: Iterable[EventDraft],
        *,
        commit: bool = True,
    ) -> list[Event]:
        """Append a batch with contiguous per-thread seqs in one transaction."""
        items = list(drafts)
        if not items:
            return []
        for draft in items:
            if not draft.type:
                raise ValueError("event type must not be empty")
            if not draft.thread_id:
                raise ValueError("thread_id must not be empty")
        if commit and self._conn.in_transaction:
            raise sqlite3.OperationalError(
                "cannot append with commit=True inside an open transaction",
            )
        ts = int(self._clock())
        attempts = self.APPEND_RETRIES if commit else 1
        events: list[Event] = []
        for attempt in range(attempts):
            try:
                if commit:
                    with transaction(self._conn):
                        events = self._write_batch(items, ts)
                else:
                    events = self._write_batch(items, ts)
                break
            except sqlite3.IntegrityError:
                if attempt + 1 >= attempts:
                    raise
                # PG concurrent writer won the seq; retry with fresh max(seq).
                time.sleep(min(0.05, 0.002 * (2 ** attempt)))
        if commit:
            self._notify(draft.thread_id for draft in items)
        return events

    def read(
        self,
        thread_id: str,
        after_seq: int = 0,
        to_seq: int | None = None,
        batch: int = 500,
    ) -> Iterator[Event]:
        cursor = after_seq
        while True:
            if to_seq is None:
                rows = self._conn.execute(
                    "SELECT * FROM events WHERE thread_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                    (thread_id, cursor, batch),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM events WHERE thread_id = ? AND seq > ? AND seq <= ? "
                    "ORDER BY seq LIMIT ?",
                    (thread_id, cursor, to_seq, batch),
                ).fetchall()
            if not rows:
                return
            for row in rows:
                yield self._row_to_event(row)
            cursor = int(rows[-1]["seq"])

    def count(self, thread_id: str) -> int:
        row = self._conn.execute(
            "SELECT count(*) FROM events WHERE thread_id = ?", (thread_id,)
        ).fetchone()
        return int(row[0])

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> Event:
        return Event(
            seq=int(row["seq"]),
            thread_id=str(row["thread_id"]),
            type=str(row["type"]),
            payload=json.loads(row["payload_json"]),
            ts=int(row["ts"]),
            tenant_id=str(row["tenant_id"]),
            turn_id=row["turn_id"],
            run_id=row["run_id"],
            task_id=row["task_id"] if "task_id" in row.keys() else None,
            plan_id=row["plan_id"] if "plan_id" in row.keys() else None,
            trace_id=row["trace_id"],
        )


__all__ = ["Event", "EventDraft", "EventStore"]

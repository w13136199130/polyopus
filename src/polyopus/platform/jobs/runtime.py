"""Unified durable job runtime (LV2-01).

One table (`jobs`) and one state machine for background work:

``pending -> running -> done``
``pending/running -> failed (retry with backoff) -> dead``
``pending/running -> cancelled``

Claims are atomic ``UPDATE ... WHERE status='pending'`` statements inside
``platform.db.tx.transaction``. Leases use the database clock (90/30/25
defaults), expired leases are reconciled on the next claim, and a job can
only be completed/failed by its current lease owner. A handler only needs to
implement ``handle(ctx, payload)``; the runtime owns leasing, heartbeat,
attempts, backoff, dead-letter, cancellation and replay.

Side effects should be keyed by ``ctx.idempotency_key`` (or ``job_id``) so a
retry after a crash between the side effect and completion is a no-op.
"""

from __future__ import annotations

import json
import random
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.queue.lease import new_executor_id

LEASE_SECONDS = 90
HEARTBEAT_SECONDS = 30
RECONCILE_SECONDS = 25
DEFAULT_MAX_ATTEMPTS = 5
BACKOFF_BASE_SECONDS = 1
BACKOFF_MAX_SECONDS = 300
STATUSES = (
    "pending", "running", "done", "failed", "dead", "cancelled",
)

HandlerFn = Callable[["JobContext", dict[str, Any]], Any]


def db_now(conn: sqlite3.Connection, now: int | None = None) -> int:
    """Unix seconds from the database clock unless explicitly overridden."""
    if now is not None:
        return int(now)
    from polyopus.platform.db.dialect import dialect_of_connection, now_epoch_sql

    row = conn.execute(
        "SELECT " + now_epoch_sql(dialect_of_connection(conn))
    ).fetchone()
    if row is not None and row[0] is not None:
        return int(row[0])
    return int(time.time())


class JobCancelled(RuntimeError):
    """Raised by ``ctx.check_cancelled`` after cooperative cancellation."""


class JobLeaseLost(RuntimeError):
    """Raised when a worker no longer owns the job lease."""


@dataclass(frozen=True)
class Job:
    id: int
    job_id: str
    tenant_id: str
    queue: str
    kind: str
    payload: dict[str, Any]
    status: str
    priority: int
    attempts: int
    max_attempts: int
    idempotency_key: str
    lease_owner: str | None
    lease_token: str | None
    lease_until: int | None
    heartbeat_at: int | None
    run_after: int
    error_code: str
    error_text: str
    result: Any
    created_at: int
    updated_at: int
    finished_at: int | None


def _json_dict(raw: Any) -> dict[str, Any]:
    try:
        parsed = json.loads(str(raw or "{}"))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _json_any(raw: Any) -> Any:
    if raw is None:
        return None
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return raw


def _job_from_row(row: sqlite3.Row) -> Job:
    return Job(
        id=int(row["id"]),
        job_id=str(row["job_id"]),
        tenant_id=str(row["tenant_id"] or ""),
        queue=str(row["queue"]),
        kind=str(row["kind"] or ""),
        payload=_json_dict(row["payload_json"]),
        status=str(row["status"]),
        priority=int(row["priority"] or 0),
        attempts=int(row["attempts"] or 0),
        max_attempts=int(row["max_attempts"] or DEFAULT_MAX_ATTEMPTS),
        idempotency_key=str(row["idempotency_key"] or ""),
        lease_owner=(
            str(row["lease_owner"]) if row["lease_owner"] is not None else None
        ),
        # Older databases may not have the fenced-lease column yet; a missing
        # token can never pass a token CAS.
        lease_token=(
            str(row["lease_token"])
            if "lease_token" in row.keys()
            and row["lease_token"] is not None
            else None
        ),
        lease_until=(
            int(row["lease_until"]) if row["lease_until"] is not None else None
        ),
        heartbeat_at=(
            int(row["heartbeat_at"]) if row["heartbeat_at"] is not None else None
        ),
        run_after=int(row["run_after"] or 0),
        error_code=str(row["error_code"] or ""),
        error_text=str(row["error_text"] or ""),
        result=_json_any(row["result_json"]),
        created_at=int(row["created_at"]),
        updated_at=int(row["updated_at"]),
        finished_at=(
            int(row["finished_at"]) if row["finished_at"] is not None else None
        ),
    )


class JobHandler:
    """Handler registration metadata and entry point.

    A new job type only implements ``handle(ctx, payload)`` either by passing
    a callable or by subclassing and setting ``queue``/overriding ``handle``.
    """

    queue: str = ""
    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    lease_seconds: int = LEASE_SECONDS
    backoff_base: int = BACKOFF_BASE_SECONDS
    backoff_max: int = BACKOFF_MAX_SECONDS
    max_concurrency: int | None = None

    def __init__(
        self,
        queue: str | None = None,
        fn: HandlerFn | None = None,
        *,
        max_attempts: int | None = None,
        lease_seconds: int | None = None,
        backoff_base: int | None = None,
        backoff_max: int | None = None,
        max_concurrency: int | None = None,
    ) -> None:
        self.queue = queue or type(self).queue
        if not self.queue:
            raise ValueError("job handler queue is required")
        self._fn = fn
        if max_attempts is not None:
            self.max_attempts = max(1, int(max_attempts))
        if lease_seconds is not None:
            self.lease_seconds = max(1, int(lease_seconds))
        if backoff_base is not None:
            self.backoff_base = max(0, int(backoff_base))
        if backoff_max is not None:
            self.backoff_max = max(0, int(backoff_max))
        if max_concurrency is not None:
            self.max_concurrency = max(1, int(max_concurrency))

    def handle(self, ctx: JobContext, payload: dict[str, Any]) -> Any:
        if self._fn is None:
            raise NotImplementedError(
                f"handler for queue {self.queue!r} must implement handle()"
            )
        return self._fn(ctx, payload)


@dataclass
class JobContext:
    runtime: JobRuntime
    job: Job
    owner: str

    @property
    def conn(self) -> sqlite3.Connection:
        return self.runtime.conn

    @property
    def attempts(self) -> int:
        return self.job.attempts

    @property
    def idempotency_key(self) -> str:
        return self.job.idempotency_key or self.job.job_id

    def heartbeat(self) -> bool:
        return self.runtime.heartbeat(
            self.job.job_id, self.owner,
            lease_token=self.job.lease_token or "",
        )

    def update_result(self, result: Any) -> bool:
        """Persist an in-flight snapshot (progress/summary) for pollers."""
        return self.runtime.update_result(
            self.job.job_id, owner=self.owner, result=result,
            lease_token=self.job.lease_token or "",
        )

    def is_cancelled(self) -> bool:
        row = self.conn.execute(
            "SELECT status FROM jobs WHERE job_id = ?", (self.job.job_id,),
        ).fetchone()
        return row is not None and str(row["status"]) == "cancelled"

    def check_cancelled(self) -> None:
        """Cooperative cancellation/lease check for long-running handlers."""
        row = self.conn.execute(
            "SELECT status, lease_owner, lease_token, lease_until"
            " FROM jobs WHERE job_id = ?",
            (self.job.job_id,),
        ).fetchone()
        if row is None:
            raise JobLeaseLost(self.job.job_id)
        status = str(row["status"])
        if status == "cancelled":
            raise JobCancelled(self.job.job_id)
        if (
            status != "running"
            or str(row["lease_owner"] or "") != self.owner
            or str(row["lease_token"] or "")
            != str(self.job.lease_token or "")
        ):
            raise JobLeaseLost(self.job.job_id)
        lease_until = row["lease_until"]
        if lease_until is None or int(lease_until) < db_now(self.conn):
            raise JobLeaseLost(self.job.job_id)


class JobRuntime:
    """DB-backed claim/lease/retry/dead-letter/replay runtime."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        owner: str | None = None,
        lease_seconds: int = LEASE_SECONDS,
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
        reconcile_seconds: int = RECONCILE_SECONDS,
        backoff_base: int = BACKOFF_BASE_SECONDS,
        backoff_max: int = BACKOFF_MAX_SECONDS,
    ) -> None:
        self.conn = conn
        # A pid/tid is reusable after a process crash or thread recycle, so it
        # must never be the lease identity. new_executor_id adds a random
        # process-lifetime suffix per instance.
        self.owner = owner or new_executor_id("jobs")
        self.lease_seconds = max(1, int(lease_seconds))
        self.heartbeat_seconds = max(0.0, float(heartbeat_seconds))
        self.reconcile_seconds = max(0, int(reconcile_seconds))
        self.backoff_base = max(0, int(backoff_base))
        self.backoff_max = max(0, int(backoff_max))
        self._handlers: dict[str, JobHandler] = {}

    # ---- handler registry -------------------------------------------------

    def register(
        self,
        queue_or_handler: str | JobHandler,
        fn: HandlerFn | None = None,
        **kwargs: Any,
    ) -> JobHandler:
        if isinstance(queue_or_handler, JobHandler):
            handler = queue_or_handler
        else:
            handler = JobHandler(queue_or_handler, fn, **kwargs)
        self._handlers[handler.queue] = handler
        return handler

    def handler(self, queue: str) -> JobHandler | None:
        return self._handlers.get(queue)

    @property
    def handlers(self) -> dict[str, JobHandler]:
        return dict(self._handlers)

    # ---- read helpers -----------------------------------------------------

    def get_job(self, job_id: str) -> Job | None:
        row = self.conn.execute(
            "SELECT * FROM jobs WHERE job_id = ?", (job_id,),
        ).fetchone()
        return _job_from_row(row) if row is not None else None

    def list_jobs(
        self,
        *,
        queue: str | None = None,
        status: str | None = None,
        tenant_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Job]:
        where = ["1 = 1"]
        params: list[Any] = []
        if queue:
            where.append("queue = ?")
            params.append(queue)
        if status:
            where.append("status = ?")
            params.append(status)
        if tenant_id is not None:
            where.append("tenant_id = ?")
            params.append(tenant_id)
        rows = self.conn.execute(
            "SELECT * FROM jobs WHERE " + " AND ".join(where)
            + " ORDER BY priority DESC, id ASC LIMIT ? OFFSET ?",
            (*params, max(1, min(int(limit), 500)), max(0, int(offset))),
        ).fetchall()
        return [_job_from_row(row) for row in rows]

    def stats(
        self, *, queue: str | None = None, tenant_id: str | None = None,
    ) -> dict[str, int]:
        counts = {status: 0 for status in STATUSES}
        where = ["1 = 1"]
        params: list[Any] = []
        if queue:
            where.append("queue = ?")
            params.append(queue)
        if tenant_id is not None:
            where.append("tenant_id = ?")
            params.append(tenant_id)
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS count FROM jobs WHERE "
            + " AND ".join(where) + " GROUP BY status",
            tuple(params),
        ).fetchall()
        for row in rows:
            status = str(row["status"])
            if status in counts:
                counts[status] = int(row["count"])
        counts["total"] = sum(counts.values())
        return counts

    # ---- enqueue / claim / lease ------------------------------------------

    def enqueue(
        self,
        queue: str,
        payload: dict[str, Any] | None = None,
        *,
        tenant_id: str = "",
        kind: str = "",
        idempotency_key: str = "",
        job_id: str | None = None,
        priority: int | None = None,
        max_attempts: int | None = None,
        run_after: int | None = None,
        delay_seconds: float = 0.0,
        now: int | None = None,
    ) -> Job:
        """Insert a job; a non-empty (queue, idempotency_key) is deduplicated."""
        handler = self._handlers.get(queue)
        body = json.dumps(
            dict(payload or {}), ensure_ascii=False, separators=(",", ":"),
            default=str,
        )
        key = str(idempotency_key or "")
        with transaction(self.conn):
            ts = db_now(self.conn, now)
            scheduled = (
                int(run_after) if run_after is not None
                else ts + max(0, int(delay_seconds))
            )
            attempts_limit = max(
                1,
                int(
                    max_attempts
                    if max_attempts is not None
                    else (handler.max_attempts if handler else DEFAULT_MAX_ATTEMPTS)
                ),
            )
            prio = int(priority) if priority is not None else 0
            if key:
                existing = self.conn.execute(
                    "SELECT * FROM jobs WHERE queue = ? AND idempotency_key = ?",
                    (queue, key),
                ).fetchone()
                if existing is not None:
                    if str(existing["status"]) in ("pending", "running"):
                        return _job_from_row(existing)
                    # Reopening a terminal key must schedule fresh work instead
                    # of silently returning the old done/dead/cancelled job.
                    self.conn.execute(
                        "UPDATE jobs SET status = 'pending', payload_json = ?,"
                        " kind = ?, priority = ?, attempts = 0,"
                        " max_attempts = ?, tenant_id = ?, lease_owner = NULL,"
                        " lease_token = NULL,"
                        " lease_until = NULL, run_after = ?, error_code = '',"
                        " error_text = '', result_json = NULL, finished_at = NULL,"
                        " updated_at = ? WHERE id = ?",
                        (
                            body, kind, prio, attempts_limit, tenant_id,
                            scheduled, ts, int(existing["id"]),
                        ),
                    )
                    row = self.conn.execute(
                        "SELECT * FROM jobs WHERE id = ?", (int(existing["id"]),),
                    ).fetchone()
                    assert row is not None
                    return _job_from_row(row)
            jid = job_id or "jb_" + secrets.token_hex(8)
            self.conn.execute(
                "INSERT INTO jobs (job_id, tenant_id, queue, kind, payload_json,"
                " status, priority, attempts, max_attempts, idempotency_key,"
                " run_after, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'pending', ?, 0, ?, ?, ?, ?, ?)",
                (
                    jid, tenant_id, queue, kind, body, prio, attempts_limit,
                    key, scheduled, ts, ts,
                ),
            )
            row = self.conn.execute(
                "SELECT * FROM jobs WHERE job_id = ?", (jid,),
            ).fetchone()
        assert row is not None
        return _job_from_row(row)

    def _reconcile_locked(self, ts: int) -> dict[str, int]:
        from polyopus.platform.observability import metrics

        dead_rows = self.conn.execute(
            "SELECT queue, COUNT(*) AS n FROM jobs WHERE status = 'running'"
            " AND lease_until IS NOT NULL AND lease_until < ?"
            " AND attempts >= max_attempts GROUP BY queue",
            (ts,),
        ).fetchall()
        dead = self.conn.execute(
            "UPDATE jobs SET status = 'dead', lease_owner = NULL,"
            " lease_token = NULL, lease_until = NULL,"
            " error_code = 'lease_expired',"
            " error_text = 'worker lease expired', finished_at = ?,"
            " updated_at = ? WHERE status = 'running'"
            " AND lease_until IS NOT NULL AND lease_until < ?"
            " AND attempts >= max_attempts",
            (ts, ts, ts),
        )
        for queue_row in dead_rows:
            metrics.job_dead(str(queue_row["queue"]),)
        expired = self.conn.execute(
            "SELECT * FROM jobs WHERE status = 'running'"
            " AND lease_until IS NOT NULL AND lease_until < ?"
            " AND attempts < max_attempts ORDER BY id",
            (ts,),
        ).fetchall()
        requeued_count = 0
        for row in expired:
            queue = str(row["queue"])
            handler = self._handlers.get(queue)
            base = handler.backoff_base if handler is not None else self.backoff_base
            cap = handler.backoff_max if handler is not None else self.backoff_max
            attempts = int(row["attempts"] or 0)
            # First expiry is recoverable immediately (crash takeover); a job
            # that repeatedly loses its worker back offs with jitter.
            delay = 0
            if attempts > 1:
                raw = min(base * (2 ** (attempts - 2)), cap)
                delay = int(raw + random.uniform(0, min(1.0, raw * 0.1)))
            cur = self.conn.execute(
                "UPDATE jobs SET status = 'pending', lease_owner = NULL,"
                " lease_token = NULL, lease_until = NULL,"
                " run_after = ?, updated_at = ?,"
                " error_code = CASE WHEN error_code = ''"
                "   THEN 'lease_expired' ELSE error_code END,"
                " error_text = CASE WHEN error_text = ''"
                "   THEN 'worker lease expired; retrying' ELSE error_text END"
                " WHERE id = ? AND status = 'running'",
                (ts + delay, ts, int(row["id"])),
            )
            requeued_count += int(cur.rowcount or 0)
        dead_count = int(dead.rowcount or 0)
        recovered_count = requeued_count + dead_count
        if recovered_count:
            metrics.recovery("job", recovered_count)
            metrics.lease_event("job", "lost", recovered_count)
        return {
            "requeued": requeued_count,
            "dead": dead_count,
        }

    def reconcile_expired(self, *, now: int | None = None) -> dict[str, int]:
        with transaction(self.conn):
            ts = db_now(self.conn, now)
            return self._reconcile_locked(ts)

    def claim(
        self,
        *,
        queue: str | None = None,
        owner: str | None = None,
        lease_seconds: int | None = None,
        now: int | None = None,
    ) -> Job | None:
        """Atomically claim one due job. Reconciles expired leases first."""
        claim_owner = owner or self.owner
        with transaction(self.conn):
            ts = db_now(self.conn, now)
            self._reconcile_locked(ts)
            where = [
                "status = 'pending'",
                "run_after <= ?",
                "attempts < max_attempts",
            ]
            params: list[Any] = [ts]
            if queue:
                where.append("queue = ?")
                params.append(queue)
            from polyopus.platform.db.dialect import (
                POSTGRESQL,
                dialect_of_connection,
            )

            is_pg = dialect_of_connection(self.conn) == POSTGRESQL
            lock_clause = " FOR UPDATE SKIP LOCKED" if is_pg else ""
            queue_sql = (
                "SELECT DISTINCT queue FROM jobs WHERE " + " AND ".join(where)
                + " ORDER BY queue"
            )
            queue_rows = self.conn.execute(queue_sql, tuple(params)).fetchall()
            if is_pg:
                # Serialize max_concurrency admission per queue. Row locks on
                # the selected job alone cannot protect a COUNT()+claim cap.
                for qrow in queue_rows:
                    self.conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtext(?))",
                        (f"jobs:queue:{qrow[0]}",),
                    )
            chosen: sqlite3.Row | None = None
            chosen_handler: JobHandler | None = None
            chosen_key: tuple[int, int, int] | None = None
            for qrow in queue_rows:
                row_queue = str(qrow[0])
                handler = self._handlers.get(row_queue)
                if handler is not None and handler.max_concurrency is not None:
                    running = self.conn.execute(
                        "SELECT COUNT(*) FROM jobs WHERE queue = ?"
                        " AND status = 'running'",
                        (row_queue,),
                    ).fetchone()
                    if running is not None and int(running[0]) >= (
                        handler.max_concurrency
                    ):
                        continue
                row = self.conn.execute(
                    "SELECT * FROM jobs WHERE " + " AND ".join(where)
                    + " AND queue = ? ORDER BY priority DESC, run_after ASC,"
                    " id ASC LIMIT 1" + lock_clause,
                    (*params, row_queue),
                ).fetchone()
                if row is None:
                    continue
                key = (
                    -int(row["priority"] or 0),
                    int(row["run_after"] or 0),
                    int(row["id"]),
                )
                if chosen_key is None or key < chosen_key:
                    chosen = row
                    chosen_handler = handler
                    chosen_key = key
            if chosen is None:
                return None
            ttl = max(
                1,
                int(
                    lease_seconds
                    if lease_seconds is not None
                    else (
                        chosen_handler.lease_seconds
                        if chosen_handler is not None
                        else self.lease_seconds
                    )
                ),
            )
            token = "jt_" + secrets.token_hex(12)
            cur = self.conn.execute(
                "UPDATE jobs SET status = 'running', lease_owner = ?,"
                " lease_token = ?, lease_until = ?, heartbeat_at = ?,"
                " attempts = attempts + 1,"
                " updated_at = ? WHERE id = ? AND status = 'pending'",
                (claim_owner, token, ts + ttl, ts, ts, int(chosen["id"])),
            )
            if cur.rowcount != 1:
                from polyopus.platform.observability import metrics

                metrics.duplicate_claim("job")
                return None
            updated = self.conn.execute(
                "SELECT * FROM jobs WHERE id = ?", (int(chosen["id"]),),
            ).fetchone()
        return _job_from_row(updated) if updated is not None else None

    claim_next = claim

    def heartbeat(
        self,
        job_id: str,
        owner: str | None = None,
        *,
        lease_token: str,
        lease_seconds: int | None = None,
        now: int | None = None,
    ) -> bool:
        claim_owner = owner or self.owner
        ts = db_now(self.conn, now)
        ttl = max(1, int(lease_seconds if lease_seconds is not None else self.lease_seconds))
        cur = self.conn.execute(
            "UPDATE jobs SET lease_until = ?, heartbeat_at = ?, updated_at = ?"
            " WHERE job_id = ? AND lease_owner = ? AND lease_token = ?"
            " AND status = 'running'"
            " AND (lease_until IS NULL OR lease_until >= ?)",
            (ts + ttl, ts, ts, job_id, claim_owner, lease_token, ts),
        )
        self.conn.commit()
        renewed = cur.rowcount == 1
        if not renewed:
            from polyopus.platform.observability import metrics

            metrics.lease_event("job", "renew_failed")
        return renewed

    def update_result(
        self,
        job_id: str,
        *,
        owner: str | None = None,
        lease_token: str,
        result: Any = None,
        now: int | None = None,
    ) -> bool:
        """Persist an in-flight progress/summary snapshot for pollers.

        The lease is owned by ``owner``; terminal transitions still overwrite
        ``result_json`` via ``complete``/``fail``.
        """
        claim_owner = owner or self.owner
        ts = db_now(self.conn, now)
        result_json = json.dumps(result, ensure_ascii=False, default=str)
        cur = self.conn.execute(
            "UPDATE jobs SET result_json = ?, updated_at = ?"
            " WHERE job_id = ? AND lease_owner = ? AND lease_token = ?"
            " AND status = 'running'"
            " AND (lease_until IS NULL OR lease_until >= ?)",
            (result_json, ts, job_id, claim_owner, lease_token, ts),
        )
        self.conn.commit()
        return cur.rowcount == 1

    # ---- terminal transitions --------------------------------------------

    def complete(
        self,
        job_id: str,
        *,
        owner: str | None = None,
        lease_token: str,
        result: Any = None,
        now: int | None = None,
    ) -> bool:
        claim_owner = owner or self.owner
        ts = db_now(self.conn, now)
        result_json = (
            None if result is None
            else json.dumps(result, ensure_ascii=False, default=str)
        )
        cur = self.conn.execute(
            "UPDATE jobs SET status = 'done', result_json = ?,"
            " lease_owner = NULL, lease_token = NULL, lease_until = NULL,"
            " error_code = '',"
            " error_text = '', finished_at = ?, updated_at = ?"
            " WHERE job_id = ? AND lease_owner = ? AND lease_token = ?"
            " AND status = 'running'"
            " AND (lease_until IS NULL OR lease_until >= ?)",
            (result_json, ts, ts, job_id, claim_owner, lease_token, ts),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def fail(
        self,
        job_id: str,
        *,
        owner: str | None = None,
        lease_token: str,
        error: str = "",
        error_code: str = "",
        retry_after: int | float | None = None,
        force_dead: bool = False,
        now: int | None = None,
    ) -> str:
        """Record a failure; returns ``pending``, ``dead``, or ``""``."""
        claim_owner = owner or self.owner
        with transaction(self.conn):
            ts = db_now(self.conn, now)
            row = self.conn.execute(
                "SELECT * FROM jobs WHERE job_id = ? AND lease_owner = ?"
                " AND lease_token = ? AND status = 'running'"
                " AND (lease_until IS NULL OR lease_until >= ?)",
                (job_id, claim_owner, lease_token, ts),
            ).fetchone()
            if row is None:
                return ""
            attempts = int(row["attempts"] or 0)
            max_attempts = int(row["max_attempts"] or DEFAULT_MAX_ATTEMPTS)
            code = str(error_code or "JOB_FAILED")[:80]
            text = str(error or "")[:2000]
            if force_dead or attempts >= max_attempts:
                self.conn.execute(
                    "UPDATE jobs SET status = 'dead', lease_owner = NULL,"
                    " lease_token = NULL, lease_until = NULL,"
                    " error_code = ?, error_text = ?,"
                    " finished_at = ?, updated_at = ? WHERE id = ?",
                    (code, text, ts, ts, int(row["id"])),
                )
                from polyopus.platform.observability import metrics

                metrics.job_dead(str(row["queue"]))
                return "dead"
            handler = self._handlers.get(str(row["queue"]))
            base = handler.backoff_base if handler is not None else self.backoff_base
            cap = handler.backoff_max if handler is not None else self.backoff_max
            delay = (
                int(max(0, float(retry_after)))
                if retry_after is not None
                else int(
                    min(base * (2 ** max(0, attempts - 1)), cap)
                    + random.uniform(0, min(1.0, max(1, base) * 0.1))
                )
            )
            self.conn.execute(
                "UPDATE jobs SET status = 'pending', lease_owner = NULL,"
                " lease_token = NULL, lease_until = NULL,"
                " run_after = ?, error_code = ?,"
                " error_text = ?, finished_at = NULL, updated_at = ?"
                " WHERE id = ?",
                (ts + delay, code, text, ts, int(row["id"])),
            )
            return "pending"

    def mark_dead(
        self,
        job_id: str,
        *,
        owner: str | None = None,
        lease_token: str | None = None,
        error: str = "",
        error_code: str = "JOB_DEAD",
        now: int | None = None,
    ) -> bool:
        claim_owner = owner or self.owner
        ts = db_now(self.conn, now)
        if claim_owner:
            if not lease_token:
                return False
            cur = self.conn.execute(
                "UPDATE jobs SET status = 'dead', lease_owner = NULL,"
                " lease_token = NULL, lease_until = NULL,"
                " error_code = ?, error_text = ?,"
                " finished_at = ?, updated_at = ? WHERE job_id = ?"
                " AND lease_owner = ? AND lease_token = ?"
                " AND status = 'running'",
                (
                    error_code[:80], error[:2000], ts, ts, job_id,
                    claim_owner, lease_token,
                ),
            )
        else:
            cur = self.conn.execute(
                "UPDATE jobs SET status = 'dead', lease_owner = NULL,"
                " lease_token = NULL, lease_until = NULL,"
                " error_code = ?, error_text = ?,"
                " finished_at = ?, updated_at = ? WHERE job_id = ?"
                " AND status IN ('pending', 'running')",
                (error_code[:80], error[:2000], ts, ts, job_id),
            )
        self.conn.commit()
        return cur.rowcount == 1

    def cancel(
        self,
        job_id: str,
        *,
        tenant_id: str | None = None,
        reason: str = "cancelled",
        now: int | None = None,
    ) -> bool:
        ts = db_now(self.conn, now)
        sql = (
            "UPDATE jobs SET status = 'cancelled', lease_owner = NULL,"
            " lease_token = NULL, lease_until = NULL,"
            " error_code = 'cancelled', error_text = ?,"
            " finished_at = ?, updated_at = ? WHERE job_id = ?"
            " AND status IN ('pending', 'running')"
        )
        params: list[Any] = [reason[:2000], ts, ts, job_id]
        if tenant_id is not None:
            sql += " AND tenant_id = ?"
            params.append(tenant_id)
        cur = self.conn.execute(sql, tuple(params))
        self.conn.commit()
        return cur.rowcount == 1

    def replay(
        self,
        job_id: str,
        *,
        reset_attempts: bool = True,
        now: int | None = None,
    ) -> Job | None:
        """Replay one dead/failed/cancelled job back to pending."""
        with transaction(self.conn):
            ts = db_now(self.conn, now)
            row = self.conn.execute(
                "SELECT * FROM jobs WHERE job_id = ?", (job_id,),
            ).fetchone()
            if row is None:
                return None
            if str(row["status"]) not in ("dead", "failed", "cancelled"):
                raise AppError(
                    "CONFLICT",
                    details={
                        "jobId": job_id,
                        "reason": "job_not_replayable",
                        "status": str(row["status"]),
                    },
                )
            attempts = int(row["attempts"] or 0)
            next_attempts = 0 if reset_attempts else attempts
            self.conn.execute(
                "UPDATE jobs SET status = 'pending', attempts = ?,"
                " lease_owner = NULL, lease_token = NULL, lease_until = NULL,"
                " run_after = ?,"
                " error_code = '', error_text = '', finished_at = NULL,"
                " updated_at = ? WHERE id = ?",
                (next_attempts, ts, ts, int(row["id"])),
            )
            updated = self.conn.execute(
                "SELECT * FROM jobs WHERE id = ?", (int(row["id"]),),
            ).fetchone()
        return _job_from_row(updated) if updated is not None else None

    def replay_dead(
        self,
        *,
        queue: str | None = None,
        tenant_id: str | None = None,
        limit: int = 100,
        reset_attempts: bool = True,
        now: int | None = None,
    ) -> int:
        where = ["status = 'dead'"]
        params: list[Any] = []
        if queue:
            where.append("queue = ?")
            params.append(queue)
        if tenant_id is not None:
            where.append("tenant_id = ?")
            params.append(tenant_id)
        with transaction(self.conn):
            ts = db_now(self.conn, now)
            rows = self.conn.execute(
                "SELECT job_id FROM jobs WHERE " + " AND ".join(where)
                + " ORDER BY id LIMIT ?",
                (*params, max(1, min(int(limit), 500))),
            ).fetchall()
            for row in rows:
                self.conn.execute(
                    "UPDATE jobs SET status = 'pending',"
                    " attempts = CASE WHEN ? THEN 0 ELSE attempts END,"
                    " lease_owner = NULL, lease_token = NULL,"
                    " lease_until = NULL, run_after = ?,"
                    " error_code = '', error_text = '', finished_at = NULL,"
                    " updated_at = ? WHERE job_id = ?",
                    (1 if reset_attempts else 0, ts, ts, str(row["job_id"])),
                )
        return len(rows)

    # ---- execution --------------------------------------------------------

    def _db_file(self) -> str:
        try:
            rows = self.conn.execute("PRAGMA database_list").fetchall()
        except Exception:  # noqa: BLE001 - PG adapter has no PRAGMA
            return ""
        for row in rows:
            if len(row) >= 3 and str(row[1]) == "main" and row[2]:
                return str(row[2])
        return ""

    def _start_heartbeat(
        self, job_id: str, owner: str, lease_token: str, lease_seconds: int,
    ) -> tuple[threading.Event, threading.Thread] | None:
        if self.heartbeat_seconds <= 0:
            return None
        path = self._db_file()
        dsn = str(getattr(self.conn, "dsn", "") or "")
        if not path and not dsn:
            return None
        stop = threading.Event()
        interval = max(0.01, self.heartbeat_seconds)
        ttl = max(1, int(lease_seconds))

        def open_hb() -> Any:
            if path:
                conn = sqlite3.connect(path, timeout=5)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA busy_timeout=5000")
                return conn
            from polyopus.platform.db.connection import PostgresConnection

            return PostgresConnection(dsn)

        def run() -> None:
            hb_conn: Any = None
            try:
                hb_conn = open_hb()
            except Exception:  # noqa: BLE001 - heartbeat is best effort
                return
            try:
                while not stop.wait(interval):
                    try:
                        ts = db_now(hb_conn)
                        cur = hb_conn.execute(
                            "UPDATE jobs SET lease_until = ?, heartbeat_at = ?,"
                            " updated_at = ? WHERE job_id = ?"
                            " AND lease_owner = ? AND lease_token = ?"
                            " AND status = 'running'"
                            " AND (lease_until IS NULL OR lease_until >= ?)",
                            (ts + ttl, ts, ts, job_id, owner, lease_token, ts),
                        )
                        hb_conn.commit()
                    except Exception:  # noqa: BLE001 - transient DB busy: retry
                        continue
                    if cur.rowcount != 1:
                        break
            finally:
                try:
                    hb_conn.close()
                except Exception:  # noqa: BLE001
                    pass

        thread = threading.Thread(
            target=run, name=f"job-heartbeat-{job_id}", daemon=True,
        )
        thread.start()
        return stop, thread

    def run_one(
        self,
        *,
        queue: str | None = None,
        owner: str | None = None,
    ) -> str | None:
        """Claim and execute one job; returns outcome or ``None`` if idle."""
        job = self.claim(queue=queue, owner=owner)
        if job is None:
            return None
        run_owner = job.lease_owner or owner or self.owner
        run_token = job.lease_token or ""
        handler = self._handlers.get(job.queue)
        if handler is None:
            self.mark_dead(
                job.job_id, owner=run_owner, lease_token=run_token,
                error=f"no handler registered for queue {job.queue}",
                error_code="NO_HANDLER",
            )
            return "dead"
        ctx = JobContext(self, job, run_owner)
        heartbeat = self._start_heartbeat(
            job.job_id, run_owner, run_token,
            handler.lease_seconds or self.lease_seconds,
        )
        try:
            try:
                ctx.check_cancelled()
                result = handler.handle(ctx, job.payload)
            except JobCancelled:
                current = self.get_job(job.job_id)
                if current is not None and current.status == "running":
                    self.cancel(
                        job.job_id, reason="cancelled by handler",
                    )
                return "cancelled"
            except JobLeaseLost:
                return "lease_lost"
            except AppError as exc:
                text = (
                    f"{exc.code}: {exc.message}"
                    if exc.message else f"{exc.code}: {exc.details}"
                )
                outcome = self.fail(
                    job.job_id, owner=run_owner, lease_token=run_token,
                    error=text,
                    error_code=exc.normalized_code(),
                )
                if not outcome:
                    current = self.get_job(job.job_id)
                    return (
                        "cancelled"
                        if current is not None and current.status == "cancelled"
                        else "lease_lost"
                    )
                return outcome
            except Exception as exc:  # noqa: BLE001 - handler failure is data
                outcome = self.fail(
                    job.job_id, owner=run_owner, lease_token=run_token,
                    error=f"{type(exc).__name__}: {exc}",
                    error_code="JOB_FAILED",
                )
                if not outcome:
                    current = self.get_job(job.job_id)
                    return (
                        "cancelled"
                        if current is not None and current.status == "cancelled"
                        else "lease_lost"
                    )
                return outcome
            if self.complete(
                job.job_id, owner=run_owner, lease_token=run_token,
                result=result,
            ):
                return "done"
            return "lease_lost"
        finally:
            if heartbeat is not None:
                stop_evt, thread = heartbeat
                stop_evt.set()
                thread.join(timeout=0.5)

    def run_pending(
        self,
        *,
        queue: str | None = None,
        owner: str | None = None,
        max_jobs: int = 100,
    ) -> dict[str, int]:
        stats = {
            "done": 0,
            "retried": 0,
            "dead": 0,
            "cancelled": 0,
            "lease_lost": 0,
            "processed": 0,
        }
        for _ in range(max(1, int(max_jobs))):
            outcome = self.run_one(queue=queue, owner=owner)
            if outcome is None:
                break
            stats["processed"] += 1
            if outcome == "pending":
                stats["retried"] += 1
            elif outcome in stats:
                stats[outcome] += 1
        return stats


__all__ = [
    "BACKOFF_BASE_SECONDS",
    "BACKOFF_MAX_SECONDS",
    "DEFAULT_MAX_ATTEMPTS",
    "HEARTBEAT_SECONDS",
    "LEASE_SECONDS",
    "RECONCILE_SECONDS",
    "STATUSES",
    "Job",
    "JobCancelled",
    "JobContext",
    "JobHandler",
    "JobLeaseLost",
    "JobRuntime",
    "db_now",
]

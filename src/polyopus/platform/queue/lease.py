"""Minimal DB lease for runs (M0-17) using database-clock time.

The lease is fenced by a per-claim token (LV3-01/O-01): every claim mints a
fresh ``lease_token`` and every renewal/assertion checks both owner and token.
A worker whose lease expired or was taken over can no longer write state.
"""

from __future__ import annotations

import os
import secrets
import socket
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path


class LeaseLost(RuntimeError):
    """The caller no longer owns the run lease (expired or taken over)."""


def new_executor_id(prefix: str = "worker") -> str:
    """Process-unique executor identity: host + pid + random suffix."""
    host = socket.gethostname() or "host"
    return f"{prefix}:{host}:{os.getpid()}:{secrets.token_hex(4)}"


def _new_token() -> str:
    return "lt_" + secrets.token_hex(12)


def _now(conn: sqlite3.Connection, now: int | None = None) -> int:
    """Return Unix seconds from the database clock unless a test overrides it.

    Using the database clock keeps leases comparable when an API process and a
    worker process have slightly different wall clocks (Octop uses the same
    approach for its channel/cron leases).
    """
    if now is not None:
        return int(now)
    from polyopus.platform.db.dialect import dialect_of_connection, now_epoch_sql

    row = conn.execute(
        "SELECT " + now_epoch_sql(dialect_of_connection(conn))
    ).fetchone()
    if row is not None and row[0] is not None:
        return int(row[0])
    return int(time.time())


def claim(
    conn: sqlite3.Connection,
    run_id: str,
    owner: str,
    ttl: int = 60,
    now: int | None = None,
) -> str | None:
    """Claim a run lease; returns the fencing token or None when denied.

    A live lease owned by someone else is never stealable before expiry. The
    initial ``leased`` hand-off row created by the engine is the only case
    where the same owner may claim before expiry.
    """
    ts = _now(conn, now)
    token = _new_token()
    cur = conn.execute(
        """
        UPDATE runs
           SET status = 'running', lease_owner = ?, lease_token = ?,
               lease_until = ?, heartbeat_at = ?
         WHERE run_id = ?
           AND (
             (status = 'leased'
              AND (lease_owner IS NULL OR lease_owner = ?
                   OR lease_until IS NULL OR lease_until < ?))
             OR (status IN ('pending', 'waiting')
                 AND (lease_owner IS NULL OR lease_until IS NULL
                      OR lease_until < ?))
             OR (status = 'running'
                 AND (lease_until IS NULL OR lease_until < ?))
           )
        """,
        (
            owner, token, ts + ttl, ts, run_id, owner, ts, ts, ts,
        ),
    )
    conn.commit()
    return token if cur.rowcount == 1 else None


def heartbeat(
    conn: sqlite3.Connection,
    run_id: str,
    owner: str,
    ttl: int = 60,
    now: int | None = None,
    *,
    token: str | None = None,
) -> bool:
    """Renew a live lease; never revives an already expired/stolen one."""
    ts = _now(conn, now)
    sql = (
        "UPDATE runs SET lease_until = ?, heartbeat_at = ?"
        " WHERE run_id = ? AND lease_owner = ? AND status = 'running'"
        " AND lease_until IS NOT NULL AND lease_until >= ?"
    )
    params: list[object] = [ts + ttl, ts, run_id, owner, ts]
    if token is not None:
        sql += " AND lease_token = ?"
        params.append(token)
    cur = conn.execute(sql, tuple(params))
    conn.commit()
    renewed = cur.rowcount == 1
    if not renewed:
        from polyopus.platform.observability import metrics

        metrics.lease_event("run", "renew_failed")
    return renewed


def release(
    conn: sqlite3.Connection,
    run_id: str,
    owner: str,
    *,
    token: str | None = None,
) -> None:
    sql = (
        "UPDATE runs SET lease_owner = NULL, lease_until = NULL,"
        " lease_token = NULL WHERE run_id = ? AND lease_owner = ?"
    )
    params: list[object] = [run_id, owner]
    if token is not None:
        sql += " AND lease_token = ?"
        params.append(token)
    conn.execute(sql, tuple(params))
    conn.commit()


def assert_owned(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    owner: str,
    token: str | None = None,
    now: int | None = None,
) -> None:
    """Raise ``LeaseLost`` unless this owner/token still owns a live lease."""
    from polyopus.platform.observability import metrics

    def _lost(message: str) -> LeaseLost:
        metrics.lease_event("run", "lost")
        return LeaseLost(message)

    row = conn.execute(
        "SELECT status, lease_owner, lease_token, lease_until FROM runs"
        " WHERE run_id = ?",
        (run_id,),
    ).fetchone()
    ts = _now(conn, now)
    if row is None:
        raise _lost(f"run {run_id} does not exist")
    status = str(row["status"])
    lease_owner = row["lease_owner"]
    lease_token = row["lease_token"]
    lease_until = row["lease_until"]
    if status != "running":
        raise _lost(f"run {run_id} lease lost: status={status}")
    if lease_owner != owner:
        raise _lost(
            f"run {run_id} lease owned by {lease_owner!r}, not {owner!r}",
        )
    if token is not None and lease_token != token:
        raise _lost(f"run {run_id} lease token mismatch")
    if lease_until is None or int(lease_until) < ts:
        raise _lost(f"run {run_id} lease expired")


def expired(
    conn: sqlite3.Connection, now: int | None = None
) -> list[sqlite3.Row]:
    ts = _now(conn, now)
    rows = conn.execute(
        """
        SELECT * FROM runs
         WHERE status IN ('leased', 'running')
           AND lease_until IS NOT NULL AND lease_until < ?
         ORDER BY started_at
        """,
        (ts,),
    ).fetchall()
    return list(rows)


# ---- background renewal ------------------------------------------------------
#
# Sync tool calls and subagent child streams can block the event loop for
# minutes, so renewal runs in a single daemon monitor thread with short-lived
# connections (no long-held SQLite handles, safe for temp-dir cleanup).

@dataclass
class _HeartbeatEntry:
    db_path: str
    owner: str
    token: str
    ttl: int
    interval: float
    last: float


_BEAT_LOCK = threading.Lock()
_BEATS: dict[str, _HeartbeatEntry] = {}
_BEAT_THREAD: threading.Thread | None = None
_BEAT_WAKE = threading.Event()


def _db_path_of(conn: sqlite3.Connection) -> str:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except sqlite3.Error:
        return ""
    for row in rows:
        if len(row) >= 3 and str(row[1]) == "main" and row[2]:
            return str(Path(str(row[2])).resolve())
    return ""


def _monitor() -> None:
    while True:
        with _BEAT_LOCK:
            entries = list(_BEATS.items())
        if not entries:
            _BEAT_WAKE.wait(1.0)
            _BEAT_WAKE.clear()
            continue
        now = time.monotonic()
        for run_id, entry in entries:
            if now - entry.last < entry.interval:
                continue
            from polyopus.platform.db.migrator import connect

            path = entry.db_path
            if not path:
                continue
            conn: sqlite3.Connection | None = None
            try:
                conn = connect(Path(path))
                ok = heartbeat(
                    conn, run_id, entry.owner, entry.ttl, token=entry.token,
                )
            except Exception:  # noqa: BLE001 - retry next tick
                ok = True
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass
            with _BEAT_LOCK:
                current = _BEATS.get(run_id)
                if current is entry:
                    if ok:
                        entry.last = time.monotonic()
                    else:
                        _BEATS.pop(run_id, None)
        _BEAT_WAKE.wait(0.5)
        _BEAT_WAKE.clear()


def start_heartbeat(
    conn: sqlite3.Connection,
    run_id: str,
    owner: str,
    token: str,
    *,
    ttl: int = 60,
    interval: float = 15.0,
) -> None:
    """Register a renewing heartbeat for a claimed run lease."""
    global _BEAT_THREAD
    path = _db_path_of(conn)
    if not path:
        return
    entry = _HeartbeatEntry(
        db_path=path,
        owner=owner,
        token=token,
        ttl=max(1, int(ttl)),
        interval=max(0.05, float(interval)),
        last=time.monotonic(),
    )
    with _BEAT_LOCK:
        _BEATS[run_id] = entry
        if _BEAT_THREAD is None or not _BEAT_THREAD.is_alive():
            _BEAT_THREAD = threading.Thread(
                target=_monitor, name="lease-heartbeat", daemon=True,
            )
            _BEAT_THREAD.start()
    _BEAT_WAKE.set()


def stop_heartbeat(run_id: str, token: str | None = None) -> None:
    with _BEAT_LOCK:
        entry = _BEATS.get(run_id)
        if entry is None:
            return
        if token is None or entry.token == token:
            _BEATS.pop(run_id, None)
    _BEAT_WAKE.set()


def active_heartbeats() -> int:
    """Test/introspection hook."""
    with _BEAT_LOCK:
        return len(_BEATS)

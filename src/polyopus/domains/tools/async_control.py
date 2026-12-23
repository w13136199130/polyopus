"""Async tool cancellation registry shared by domains and workers (P1-09).

Moving this state to the domain layer lets ``tickets.stop`` cancel running
async tools without importing ``polyopus.workers.async_tools``.
"""

from __future__ import annotations

import os
import signal
import socket
import sqlite3
import subprocess
import threading
import time

from polyopus.platform.db.tx import transaction
from polyopus.platform.events.store import EventStore

_CANCEL_LOCK = threading.Lock()
_CANCEL: dict[str, threading.Event] = {}


def make_cancel_event(tool_call_id: str) -> threading.Event:
    event = threading.Event()
    with _CANCEL_LOCK:
        _CANCEL[tool_call_id] = event
    return event


def drop_cancel_event(tool_call_id: str) -> None:
    with _CANCEL_LOCK:
        _CANCEL.pop(tool_call_id, None)


def cancel_async(
    conn: sqlite3.Connection, store: EventStore, tool_call_id: str
) -> bool:
    """Best-effort cancel; the DB CAS decides whether an event is emitted."""
    row = conn.execute(
        "SELECT * FROM tool_calls WHERE tool_call_id = ?", (tool_call_id,)
    ).fetchone()
    if row is None or str(row["status"]) != "running":
        return False
    with _CANCEL_LOCK:
        flag = _CANCEL.get(tool_call_id)
    if flag is not None:
        flag.set()
        # The DB rows are the source of truth; drop local registry even when
        # the job was still pending and no handler will run to clean it up.
        drop_cancel_event(tool_call_id)
    ts = int(time.time())
    changed = conn.execute(
        "UPDATE tool_calls SET status = 'failed', error_code = 'cancelled', "
        "ended_at = ? WHERE tool_call_id = ? AND status = 'running'",
        (ts, tool_call_id),
    ).rowcount
    # O-08b: the tool.call job is the execution authority; cancel it too so
    # JobRuntime never retries or overwrites the terminal tool call.
    try:
        conn.execute(
            "UPDATE jobs SET status = 'cancelled', lease_owner = NULL,"
            " lease_until = NULL, error_code = 'cancelled', error_text = ?,"
            " finished_at = ?, updated_at = ?"
            " WHERE queue = 'tool.call' AND idempotency_key = ?"
            " AND status IN ('pending', 'running')",
            ("cancelled by user", ts, ts, tool_call_id),
        )
    except sqlite3.Error:
        pass
    conn.commit()
    if not changed:
        return False
    thread_row = conn.execute(
        "SELECT thread_id FROM turns WHERE turn_id = ?", (row["turn_id"],),
    ).fetchone()
    thread_id = str(thread_row[0]) if thread_row is not None else ""
    if thread_id:
        store.append(
            thread_id,
            "tool.async_cancelled",
            {
                "tool_call_id": tool_call_id,
                "handle_id": tool_call_id,
                "reason": "cancelled by user",
            },
            tenant_id=str(row["tenant_id"]),
            turn_id=str(row["turn_id"]),
            run_id=str(row["run_id"]) if row["run_id"] else None,
        )
    return True


def cancel_for_turn(
    conn: sqlite3.Connection, store: EventStore, turn_id: str
) -> int:
    rows = conn.execute(
        "SELECT tool_call_id FROM tool_calls "
        "WHERE turn_id = ? AND status = 'running'",
        (turn_id,),
    ).fetchall()
    return sum(cancel_async(conn, store, str(r[0])) for r in rows)


def cancel_for_thread(
    conn: sqlite3.Connection, store: EventStore, thread_id: str
) -> int:
    rows = conn.execute(
        "SELECT tool_call_id FROM tool_calls WHERE status = 'running' "
        "AND turn_id IN (SELECT turn_id FROM turns WHERE thread_id = ?)",
        (thread_id,),
    ).fetchall()
    return sum(cancel_async(conn, store, str(r[0])) for r in rows)


def active_async_count() -> int:
    with _CANCEL_LOCK:
        return len(_CANCEL)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _executor_alive(
    executor_id: str, heartbeat_at: int, *, ttl_seconds: int, now: int,
) -> bool:
    if not executor_id or not heartbeat_at:
        return False
    if now - heartbeat_at > ttl_seconds:
        return False
    parts = executor_id.split(":")
    if len(parts) < 2:
        return False
    host = parts[0]
    try:
        pid = int(parts[1])
    except ValueError:
        return False
    if host != socket.gethostname():
        return True  # remote host: rely on fresh heartbeat
    return _pid_alive(pid)


def _executor_host(executor_id: str) -> str:
    return executor_id.split(":", 1)[0] if executor_id else ""


def _kill_child_pid(pid: int) -> None:
    """Best-effort process-group kill for a local orphaned child process."""
    if pid <= 0:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            killpg = getattr(os, "killpg", None)
            getpgid = getattr(os, "getpgid", None)
            sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
            if killpg is not None and getpgid is not None:
                pgid = getpgid(pid)
                if pgid == pid:
                    # Process-group leader (async children use start_new_session).
                    killpg(pgid, sigkill)
                else:
                    os.kill(pid, sigkill)
            else:
                os.kill(pid, sigkill)
    except OSError:
        pass


def kill_child_pid(pid: int) -> None:
    """Public wrapper used by graceful shutdown (O-18)."""
    _kill_child_pid(pid)


def recover_orphaned_async_calls(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    ttl_seconds: int = 300,
    now: int | None = None,
) -> list[str]:
    """Mark running async tool rows whose supervisor is gone as interrupted.

    Same-host orphaned child processes are killed before the row/event commit;
    the row CAS and `tool.failed` event share one transaction so a crash
    cannot emit the event without terminalizing the call.
    """
    ts = int(now if now is not None else time.time())
    rows = conn.execute(
        "SELECT tc.tool_call_id, tc.tenant_id, tc.turn_id, tc.run_id,"
        " tc.executor_id, tc.heartbeat_at, tc.child_pid, t.thread_id"
        " FROM tool_calls tc LEFT JOIN turns t ON t.turn_id = tc.turn_id"
        " WHERE tc.status = 'running'",
    ).fetchall()
    with _CANCEL_LOCK:
        local = set(_CANCEL)
    recovered: list[str] = []
    for row in rows:
        tool_call_id = str(row["tool_call_id"])
        if tool_call_id in local:
            continue
        executor_id = str(row["executor_id"] or "")
        heartbeat_at = int(row["heartbeat_at"] or 0)
        if _executor_alive(
            executor_id, heartbeat_at, ttl_seconds=ttl_seconds, now=ts,
        ):
            continue
        child_pid = int(row["child_pid"] or 0)
        if (
            child_pid > 0
            and _executor_host(executor_id) == socket.gethostname()
        ):
            _kill_child_pid(child_pid)
        thread_id = str(row["thread_id"] or "")
        with transaction(conn):
            changed = conn.execute(
                "UPDATE tool_calls SET status = 'failed',"
                " error_code = 'interrupted', ended_at = ?"
                " WHERE tool_call_id = ? AND status = 'running'",
                (ts, tool_call_id),
            ).rowcount
            if not changed:
                continue
            # Keep the JobRuntime authority consistent with the interrupted
            # mirror row; dead jobs can be replayed explicitly.
            try:
                conn.execute(
                    "UPDATE jobs SET status = 'dead', lease_owner = NULL,"
                    " lease_until = NULL, error_code = 'interrupted',"
                    " error_text = ?, finished_at = ?, updated_at = ?"
                    " WHERE queue = 'tool.call' AND idempotency_key = ?"
                    " AND status IN ('pending', 'running')",
                    (
                        "async tool interrupted by process restart",
                        ts, ts, tool_call_id,
                    ),
                )
            except sqlite3.Error:
                pass
            if thread_id:
                store.append(
                    thread_id,
                    "tool.failed",
                    {
                        "tool_call_id": tool_call_id,
                        "code": "interrupted",
                        "message": "async tool interrupted by process restart",
                        "retryable": True,
                    },
                    tenant_id=str(row["tenant_id"]),
                    turn_id=str(row["turn_id"]),
                    run_id=str(row["run_id"]) if row["run_id"] else None,
                    commit=False,
                )
        recovered.append(tool_call_id)
    if recovered:
        from polyopus.platform.observability import metrics

        metrics.recovery("async_tool", len(recovered))
    return recovered


__all__ = [
    "active_async_count",
    "cancel_async",
    "cancel_for_thread",
    "cancel_for_turn",
    "drop_cancel_event",
    "kill_child_pid",
    "make_cancel_event",
    "recover_orphaned_async_calls",
]

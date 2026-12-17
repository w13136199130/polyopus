"""Async tool cancellation registry shared by domains and workers (P1-09).

Moving this state to the domain layer lets ``tickets.stop`` cancel running
async tools without importing ``polyopus.workers.async_tools``.
"""

from __future__ import annotations

import sqlite3
import threading
import time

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
    changed = conn.execute(
        "UPDATE tool_calls SET status = 'failed', error_code = 'cancelled', "
        "ended_at = ? WHERE tool_call_id = ? AND status = 'running'",
        (int(time.time()), tool_call_id),
    ).rowcount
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


__all__ = [
    "cancel_async",
    "cancel_for_thread",
    "cancel_for_turn",
    "drop_cancel_event",
    "make_cancel_event",
]

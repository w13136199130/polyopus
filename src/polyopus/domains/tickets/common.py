"""Shared ticket primitives: lookup helpers, tenant resolution and usage totals.

P1-09 split from ``tickets/service.py``; re-exported there for compatibility.
"""

from __future__ import annotations

import json
import sqlite3
import time

from polyopus.platform.errors import AppError

TENANT = "default"
EXECUTOR = "builtin"


def _now() -> int:
    return int(time.time())


def _latest_human_message(conn: sqlite3.Connection, ticket_id: str) -> str:
    """The ticket's newest human instruction (V05-11), '' when none."""
    row = conn.execute(
        "SELECT payload_json FROM timeline_events "
        "WHERE ticket_id = ? AND kind = 'human_message' ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    if row is None:
        return ""
    return str(json.loads(row[0]).get("content", "")).strip()


def _ticket(
    conn: sqlite3.Connection, ticket_id: str, tenant_id: str | None = None
) -> sqlite3.Row:
    if tenant_id is None:
        row = conn.execute(
            "SELECT * FROM tickets WHERE ticket_id = ?", (ticket_id,)
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM tickets WHERE tenant_id = ? AND ticket_id = ?",
            (tenant_id, ticket_id),
        ).fetchone()
    if row is None:
        raise AppError("TICKET_NOT_FOUND")
    return row  # type: ignore[no-any-return]


def _tenant_of_ticket(conn: sqlite3.Connection, ticket_id: str) -> str:
    row = conn.execute(
        "SELECT tenant_id FROM tickets WHERE ticket_id = ?", (ticket_id,)
    ).fetchone()
    return str(row[0]) if row is not None and row[0] else TENANT


def _usage_of_thread(conn: sqlite3.Connection, thread_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(input_tokens + output_tokens), 0) FROM usage_ledger "
        "WHERE turn_id IN (SELECT turn_id FROM turns WHERE thread_id = ?)",
        (thread_id,),
    ).fetchone()
    return int(row[0])


def _release_subscriptions(conn: sqlite3.Connection, ticket_id: str) -> None:
    """V05-10: an ended ticket releases its event-thread subscription so the
    thread can open new tickets. Best-effort — the fan-out lookup re-checks
    tickets.state, so a failure here can never leak forever."""
    from polyopus.domains.intake import service as intake

    intake.release_ticket_subscriptions(conn, ticket_id)

"""Ticket visibility rules shared by the API, inbox and resource grants."""

from __future__ import annotations

import sqlite3
from sqlite3 import Connection
from typing import Literal, cast

from polyopus.platform.errors import AppError

AccessMode = Literal["read", "write", "share"]


def _row(conn: Connection, tenant_id: str, ticket_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM tickets WHERE tenant_id = ? AND ticket_id = ?",
        (tenant_id, ticket_id),
    ).fetchone()
    if row is None:
        raise AppError("TICKET_NOT_FOUND")
    return cast(sqlite3.Row, row)


def _visibility(row: sqlite3.Row) -> str:
    keys = row.keys()
    return str(row["visibility"] or "owner") if "visibility" in keys else "owner"


def is_owner_or_assignee(row: sqlite3.Row, user_id: str) -> bool:
    owner = str(row["owner_id"] or "")
    assignee = str(row["assignee_id"] or "")
    return user_id in (owner, assignee)


def can_share(row: sqlite3.Row, user_id: str, *, is_admin: bool) -> bool:
    owner = str(row["owner_id"] or "")
    return owner == user_id or (not owner and is_admin)


def check_access(
    conn: Connection,
    *,
    tenant_id: str,
    ticket_id: str,
    user_id: str,
    is_admin: bool,
    mode: AccessMode = "read",
) -> sqlite3.Row:
    """Check ticket visibility.

    Read: owner/assignee, unowned system ticket for admins, explicit all, or
    a user/group grant. Write: owner/assignee or admin on unowned system
    tickets. Share: owner only (unowned system tickets may be shared by an
    admin). Shared viewers never receive write or re-share access.
    """
    row = _row(conn, tenant_id, ticket_id)
    owner = str(row["owner_id"] or "")
    if mode == "share":
        allowed = can_share(row, user_id, is_admin=is_admin)
    elif mode == "write":
        allowed = is_owner_or_assignee(row, user_id) or (not owner and is_admin)
    else:
        allowed = is_owner_or_assignee(row, user_id) or (not owner and is_admin)
        if not allowed:
            visibility = _visibility(row)
            if visibility == "all":
                allowed = True
            else:
                from polyopus.domains.identity import grants

                allowed = grants.has_view(
                    conn, tenant_id=tenant_id, resource_type="ticket",
                    resource_key=ticket_id, user_id=user_id,
                )
    if not allowed:
        raise AppError("TICKET_NOT_FOUND")
    return row

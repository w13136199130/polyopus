"""Source visibility rules shared by the API and resource grants."""

from __future__ import annotations

import sqlite3
from sqlite3 import Connection
from typing import cast

from polyopus.platform.errors import AppError


def ensure_access(
    conn: Connection,
    *,
    tenant_id: str,
    source_id: str,
    user_id: str,
    write: bool = False,
) -> sqlite3.Row:
    """Owner edits; shared sources (all/user/group grants) are read-only."""
    row = conn.execute(
        "SELECT * FROM sources WHERE tenant_id = ? AND source_id = ?",
        (tenant_id, source_id),
    ).fetchone()
    if row is None:
        raise AppError("SOURCE_NOT_FOUND")
    owner = str(row["created_by"] or "")
    if write:
        allowed = owner == user_id
    else:
        visibility = (
            str(row["visibility"] or "owner")
            if "visibility" in row.keys() else "owner"
        )
        allowed = owner == user_id or visibility == "all"
        if not allowed:
            from polyopus.domains.identity import grants

            allowed = grants.has_view(
                conn, tenant_id=tenant_id, resource_type="source",
                resource_key=source_id, user_id=user_id,
            )
    if not allowed:
        raise AppError("SOURCE_NOT_FOUND")
    return cast(sqlite3.Row, row)

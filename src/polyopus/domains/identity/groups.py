"""Tenant user groups: membership only, no permissions or resource grants yet.

Groups are deliberately thin. A group can be used by the admin console to
organise people now; resource grants will reference `group_id` in a later
migration. Membership changing never changes a user's role or permissions.
"""

from __future__ import annotations

import secrets
import sqlite3
import time
from typing import Any, cast

from polyopus.domains.audit import service as audit
from polyopus.platform.errors import AppError


def _now() -> int:
    return int(time.time())


def _group_row(
    conn: sqlite3.Connection, tenant_id: str, group_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM groups WHERE tenant_id = ? AND group_id = ?",
        (tenant_id, group_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"groupId": group_id})
    return cast(sqlite3.Row, row)


def _member_ids(conn: sqlite3.Connection, group_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT user_id FROM group_members WHERE group_id = ?"
        " ORDER BY created_at, user_id",
        (group_id,),
    ).fetchall()
    return [str(row["user_id"]) for row in rows]


def _view(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    members = _member_ids(conn, str(row["group_id"]))
    return {
        "id": str(row["group_id"]),
        "groupId": str(row["group_id"]),
        "name": str(row["name"]),
        "description": row["description"],
        "memberCount": len(members),
        "memberIds": members,
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _clean_name(name: str) -> str:
    value = name.strip()
    if not value:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "name", "reason": "required"},
        )
    return value[:64]


def _normalize_members(
    conn: sqlite3.Connection, tenant_id: str, user_ids: list[str],
) -> list[str]:
    wanted = list(dict.fromkeys(str(user_id).strip() for user_id in user_ids))
    wanted = [user_id for user_id in wanted if user_id]
    if not wanted:
        return []
    marks = ",".join("?" for _ in wanted)
    rows = conn.execute(
        f"SELECT user_id FROM users WHERE tenant_id = ? AND deleted_at IS NULL"
        f" AND user_id IN ({marks})",
        (tenant_id, *wanted),
    ).fetchall()
    known = {str(row["user_id"]) for row in rows}
    missing = [user_id for user_id in wanted if user_id not in known]
    if missing:
        raise AppError("NOT_FOUND", details={"userId": missing[0]})
    return wanted


def _replace_members(
    conn: sqlite3.Connection, group_id: str, user_ids: list[str],
) -> None:
    conn.execute("DELETE FROM group_members WHERE group_id = ?", (group_id,))
    now = _now()
    conn.executemany(
        "INSERT INTO group_members (group_id, user_id, created_at)"
        " VALUES (?, ?, ?)",
        [(group_id, user_id, now) for user_id in user_ids],
    )


def list_groups(
    conn: sqlite3.Connection, tenant_id: str,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT group_id, name, description, created_at, updated_at"
        " FROM groups WHERE tenant_id = ?"
        " ORDER BY updated_at DESC, id DESC LIMIT 500",
        (tenant_id,),
    ).fetchall()
    return [_view(conn, row) for row in rows]


def get_group(
    conn: sqlite3.Connection, tenant_id: str, group_id: str,
) -> dict[str, Any]:
    return _view(conn, _group_row(conn, tenant_id, group_id))


def list_members(
    conn: sqlite3.Connection, tenant_id: str, group_id: str,
) -> list[dict[str, Any]]:
    _group_row(conn, tenant_id, group_id)
    rows = conn.execute(
        "SELECT u.user_id, u.username, u.display_name, u.email, u.status"
        " FROM group_members gm JOIN users u ON u.user_id = gm.user_id"
        " WHERE gm.group_id = ? AND u.tenant_id = ? AND u.deleted_at IS NULL"
        " ORDER BY u.username COLLATE NOCASE, u.id",
        (group_id, tenant_id),
    ).fetchall()
    return [
        {
            "userId": str(row["user_id"]),
            "username": str(row["username"]),
            "displayName": str(row["display_name"] or row["username"]),
            "email": row["email"],
            "status": str(row["status"]),
        }
        for row in rows
    ]


def create_group(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    name: str,
    description: str | None,
    user_ids: list[str],
    by: str,
) -> dict[str, Any]:
    clean = _clean_name(name)
    members = _normalize_members(conn, tenant_id, user_ids)
    group_id = "grp_" + secrets.token_hex(8)
    now = _now()
    try:
        conn.execute(
            "INSERT INTO groups"
            " (group_id, tenant_id, name, description, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (group_id, tenant_id, clean, description, now, now),
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise AppError(
            "CONFLICT", details={"field": "name", "reason": "name_taken"},
        ) from exc
    _replace_members(conn, group_id, members)
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="group.create", result="ok",
        actor_id=by, resource_type="group", resource_id=group_id,
        detail={"name": clean, "memberCount": len(members)},
    )
    return _view(conn, _group_row(conn, tenant_id, group_id))


def update_group(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    group_id: str,
    name: str | None,
    description: str | None,
    user_ids: list[str] | None,
    by: str,
) -> dict[str, Any]:
    row = _group_row(conn, tenant_id, group_id)
    updates: list[str] = ["updated_at = ?"]
    params: list[Any] = [_now()]
    if name is not None:
        clean = _clean_name(name)
        duplicate = conn.execute(
            "SELECT 1 FROM groups WHERE tenant_id = ? AND name = ?"
            " AND group_id != ?",
            (tenant_id, clean, group_id),
        ).fetchone()
        if duplicate is not None:
            raise AppError(
                "CONFLICT", details={"field": "name", "reason": "name_taken"},
            )
        updates.append("name = ?")
        params.append(clean)
    if description is not None:
        updates.append("description = ?")
        params.append(description)
    conn.execute(
        f"UPDATE groups SET {', '.join(updates)} WHERE tenant_id = ?"
        " AND group_id = ?",
        (*params, tenant_id, group_id),
    )
    members = _normalize_members(conn, tenant_id, user_ids) if user_ids is not None else None
    if members is not None:
        _replace_members(conn, group_id, members)
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="group.update", result="ok",
        actor_id=by, resource_type="group", resource_id=group_id,
        detail={"name": str(row["name"]), "membersChanged": members is not None},
    )
    return _view(conn, _group_row(conn, tenant_id, group_id))


def delete_group(
    conn: sqlite3.Connection, *, tenant_id: str, group_id: str, by: str,
) -> None:
    row = _group_row(conn, tenant_id, group_id)
    conn.execute("DELETE FROM group_members WHERE group_id = ?", (group_id,))
    conn.execute(
        "DELETE FROM groups WHERE tenant_id = ? AND group_id = ?",
        (tenant_id, group_id),
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="group.delete", result="ok",
        actor_id=by, resource_type="group", resource_id=group_id,
        detail={"name": str(row["name"])},
    )


def set_members(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    group_id: str,
    user_ids: list[str],
    by: str,
) -> dict[str, Any]:
    _group_row(conn, tenant_id, group_id)
    members = _normalize_members(conn, tenant_id, user_ids)
    _replace_members(conn, group_id, members)
    conn.execute(
        "UPDATE groups SET updated_at = ? WHERE tenant_id = ? AND group_id = ?",
        (_now(), tenant_id, group_id),
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="group.members", result="ok",
        actor_id=by, resource_type="group", resource_id=group_id,
        detail={"memberCount": len(members)},
    )
    return get_group(conn, tenant_id, group_id)

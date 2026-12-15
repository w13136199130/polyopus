"""Principal-based read grants for tenant resources.

A grant widens read/use visibility to a specific user or group. Resource
writes remain owner-only; domain `ensure_access` helpers consult this module
only after their owner / explicit-all checks fail.
"""

from __future__ import annotations

import secrets
import sqlite3
import time
from typing import Any

from polyopus.domains.audit import service as audit
from polyopus.platform.errors import AppError

RESOURCE_TYPES = (
    "agent", "connector", "skill_pack", "knowledge_base", "channel",
    "thread", "ticket",
)
PRINCIPAL_TYPES = ("user", "group")


def _now() -> int:
    return int(time.time())


def _check_type(resource_type: str) -> str:
    value = resource_type.strip()
    if value not in RESOURCE_TYPES:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "resourceType", "reason": "unsupported"},
        )
    return value


def has_view(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    resource_type: str,
    resource_key: str,
    user_id: str,
) -> bool:
    row = conn.execute(
        """
        SELECT 1
          FROM resource_grants g
         WHERE g.tenant_id = ? AND g.resource_type = ?
           AND g.resource_key = ? AND g.permission = 'view'
           AND g.effect = 'allow'
           AND (g.expires_at IS NULL OR g.expires_at > ?)
           AND (
             (g.principal_type = 'user' AND g.principal_id = ?)
             OR (
               g.principal_type = 'group'
               AND EXISTS (
                 SELECT 1 FROM group_members gm
                  WHERE gm.group_id = g.principal_id AND gm.user_id = ?
               )
             )
           )
         LIMIT 1
        """,
        (
            tenant_id, _check_type(resource_type), resource_key, _now(),
            user_id, user_id,
        ),
    ).fetchone()
    return row is not None


def viewable_keys(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    resource_type: str,
    user_id: str,
) -> set[str]:
    rows = conn.execute(
        """
        SELECT DISTINCT g.resource_key
          FROM resource_grants g
         WHERE g.tenant_id = ? AND g.resource_type = ?
           AND g.permission = 'view' AND g.effect = 'allow'
           AND (g.expires_at IS NULL OR g.expires_at > ?)
           AND (
             (g.principal_type = 'user' AND g.principal_id = ?)
             OR (
               g.principal_type = 'group'
               AND EXISTS (
                 SELECT 1 FROM group_members gm
                  WHERE gm.group_id = g.principal_id AND gm.user_id = ?
               )
             )
           )
        """,
        (
            tenant_id, _check_type(resource_type), _now(), user_id, user_id,
        ),
    ).fetchall()
    return {str(row["resource_key"]) for row in rows}


def group_options(
    conn: sqlite3.Connection, tenant_id: str,
) -> list[dict[str, str]]:
    rows = conn.execute(
        "SELECT group_id, name FROM groups WHERE tenant_id = ?"
        " ORDER BY name COLLATE NOCASE, id",
        (tenant_id,),
    ).fetchall()
    return [
        {"groupId": str(row["group_id"]), "name": str(row["name"])}
        for row in rows
    ]


def principal_options(
    conn: sqlite3.Connection, tenant_id: str,
) -> dict[str, list[dict[str, str]]]:
    """Users and groups available for explicit resource sharing."""
    users = conn.execute(
        "SELECT user_id, username, display_name FROM users"
        " WHERE tenant_id = ? AND deleted_at IS NULL AND status = 'active'"
        " ORDER BY username COLLATE NOCASE, id",
        (tenant_id,),
    ).fetchall()
    return {
        "users": [
            {
                "userId": str(row["user_id"]),
                "username": str(row["username"]),
                "displayName": str(row["display_name"] or row["username"]),
            }
            for row in users
        ],
        "groups": group_options(conn, tenant_id),
    }


def list_for_resource(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    resource_type: str,
    resource_key: str,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT g.*,
               CASE g.principal_type
                 WHEN 'user' THEN COALESCE(
                   (SELECT COALESCE(u.display_name, u.username) FROM users u
                     WHERE u.tenant_id = g.tenant_id AND u.user_id = g.principal_id),
                   g.principal_id
                 )
                 ELSE COALESCE(
                   (SELECT gr.name FROM groups gr
                     WHERE gr.tenant_id = g.tenant_id AND gr.group_id = g.principal_id),
                   g.principal_id
                 )
               END AS principal_name
          FROM resource_grants g
         WHERE g.tenant_id = ? AND g.resource_type = ?
           AND g.resource_key = ? AND g.permission = 'view'
         ORDER BY g.principal_type, principal_name COLLATE NOCASE, g.id
        """,
        (tenant_id, _check_type(resource_type), resource_key),
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = {
            "grantId": str(row["grant_id"]),
            "principalType": str(row["principal_type"]),
            "principalId": str(row["principal_id"]),
            "principalName": str(row["principal_name"]),
            "permission": str(row["permission"]),
            "createdAt": row["created_at"],
        }
        # Backward-compatible aliases while the UI migrates to principals.
        if str(row["principal_type"]) == "group":
            item["groupId"] = str(row["principal_id"])
            item["groupName"] = str(row["principal_name"])
        items.append(item)
    return items


def _validate_principals(
    conn: sqlite3.Connection,
    tenant_id: str,
    user_ids: list[str],
    group_ids: list[str],
) -> tuple[list[str], list[str]]:
    users = list(dict.fromkeys(str(item).strip() for item in user_ids))
    users = [item for item in users if item]
    groups = list(dict.fromkeys(str(item).strip() for item in group_ids))
    groups = [item for item in groups if item]
    if users:
        marks = ",".join("?" for _ in users)
        rows = conn.execute(
            f"SELECT user_id FROM users WHERE tenant_id = ?"
            f" AND deleted_at IS NULL AND user_id IN ({marks})",
            (tenant_id, *users),
        ).fetchall()
        known = {str(row["user_id"]) for row in rows}
        missing = [item for item in users if item not in known]
        if missing:
            raise AppError("NOT_FOUND", details={"userId": missing[0]})
    if groups:
        marks = ",".join("?" for _ in groups)
        rows = conn.execute(
            f"SELECT group_id FROM groups WHERE tenant_id = ?"
            f" AND group_id IN ({marks})",
            (tenant_id, *groups),
        ).fetchall()
        known = {str(row["group_id"]) for row in rows}
        missing = [item for item in groups if item not in known]
        if missing:
            raise AppError("NOT_FOUND", details={"groupId": missing[0]})
    return users, groups


def set_for_resource(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    resource_type: str,
    resource_key: str,
    group_ids: list[str],
    user_ids: list[str] | None = None,
    by: str,
) -> list[dict[str, Any]]:
    kind = _check_type(resource_type)
    users, groups = _validate_principals(
        conn, tenant_id, list(user_ids or []), list(group_ids),
    )
    conn.execute(
        "DELETE FROM resource_grants WHERE tenant_id = ?"
        " AND resource_type = ? AND resource_key = ? AND permission = 'view'",
        (tenant_id, kind, resource_key),
    )
    now = _now()
    rows: list[tuple[object, ...]] = []
    for principal_type, ids in (("user", users), ("group", groups)):
        for principal_id in ids:
            rows.append((
                "rg_" + secrets.token_hex(8), tenant_id, kind, resource_key,
                principal_type, principal_id, by, now, now,
            ))
    conn.executemany(
        """
        INSERT INTO resource_grants
          (grant_id, tenant_id, resource_type, resource_key, principal_type,
           principal_id, permission, effect, granted_by, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, 'view', 'allow', ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="resource.grant.update", result="ok",
        actor_id=by, resource_type=kind, resource_id=resource_key,
        detail={
            "userIds": users, "groupIds": groups,
            "principalCount": len(rows),
        },
    )
    return list_for_resource(
        conn, tenant_id=tenant_id, resource_type=kind,
        resource_key=resource_key,
    )

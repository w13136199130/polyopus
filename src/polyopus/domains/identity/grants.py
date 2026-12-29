"""Principal-based read grants for tenant resources.

A grant widens read/use visibility to a specific user or group. Resource
writes remain owner-only; domain `ensure_access` helpers consult this module
only after their owner / explicit-all checks fail.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from typing import Any, cast

from polyopus.domains.audit import service as audit
from polyopus.platform.errors import AppError

RESOURCE_TYPES = (
    "agent", "connector", "skill_pack", "knowledge_base", "channel",
    "thread", "ticket", "source", "cron_job",
)
PRINCIPAL_TYPES = ("user", "group")


def _now() -> int:
    return int(time.time())


def _expired(expires_at: object, now: int | None = None) -> bool:
    if expires_at is None:
        return False
    try:
        value = int(str(expires_at))
    except (TypeError, ValueError):
        return True
    return value <= (now if now is not None else _now())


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
        " ORDER BY LOWER(name), id",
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
        " ORDER BY LOWER(username), id",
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
        SELECT * FROM (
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
        ) grant_rows
         ORDER BY principal_type, LOWER(principal_name), id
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
            "expiresAt": row["expires_at"],
            "expired": _expired(row["expires_at"]),
            "grantedBy": str(row["granted_by"] or ""),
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
    expires_at: int | None = None,
) -> list[dict[str, Any]]:
    kind = _check_type(resource_type)
    users, groups = _validate_principals(
        conn, tenant_id, list(user_ids or []), list(group_ids),
    )
    now = _now()
    if expires_at is not None:
        try:
            expires_at = int(expires_at)
        except (TypeError, ValueError):
            raise AppError(
                "VALIDATION_FAILED", details={"field": "expiresAt"},
            ) from None
        if expires_at <= now:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "expiresAt", "reason": "must_be_future"},
            )
    conn.execute(
        "DELETE FROM resource_grants WHERE tenant_id = ?"
        " AND resource_type = ? AND resource_key = ? AND permission = 'view'",
        (tenant_id, kind, resource_key),
    )
    rows: list[tuple[object, ...]] = []
    for principal_type, ids in (("user", users), ("group", groups)):
        for principal_id in ids:
            rows.append((
                "rg_" + secrets.token_hex(8), tenant_id, kind, resource_key,
                principal_type, principal_id, expires_at, by, now, now,
            ))
    conn.executemany(
        """
        INSERT INTO resource_grants
          (grant_id, tenant_id, resource_type, resource_key, principal_type,
           principal_id, permission, effect, expires_at, granted_by,
           created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, 'view', 'allow', ?, ?, ?, ?)
        """,
        rows,
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="resource.grant.update", result="ok",
        actor_id=by, resource_type=kind, resource_id=resource_key,
        detail={
            "userIds": users, "groupIds": groups,
            "principalCount": len(rows), "expiresAt": expires_at,
        },
    )
    return list_for_resource(
        conn, tenant_id=tenant_id, resource_type=kind,
        resource_key=resource_key,
    )


def fetch_by_ids(
    conn: sqlite3.Connection, tenant_id: str, grant_ids: list[str],
) -> list[sqlite3.Row]:
    ids = list(dict.fromkeys(str(item).strip() for item in grant_ids))
    ids = [item for item in ids if item]
    if not ids:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "grantIds", "reason": "required"},
        )
    marks = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT * FROM resource_grants WHERE tenant_id = ?"
        f" AND grant_id IN ({marks})",
        (tenant_id, *ids),
    ).fetchall()
    found = {str(row["grant_id"]) for row in rows}
    missing = [item for item in ids if item not in found]
    if missing:
        raise AppError("NOT_FOUND", details={"grantId": missing[0]})
    return [cast(sqlite3.Row, row) for row in rows]


def revoke_by_ids(
    conn: sqlite3.Connection, *, tenant_id: str, grant_ids: list[str], by: str,
) -> list[sqlite3.Row]:
    rows = fetch_by_ids(conn, tenant_id, grant_ids)
    ids = [str(row["grant_id"]) for row in rows]
    marks = ",".join("?" for _ in ids)
    conn.execute(
        f"DELETE FROM resource_grants WHERE tenant_id = ?"
        f" AND grant_id IN ({marks})",
        (tenant_id, *ids),
    )
    conn.commit()
    resources = sorted({
        (str(row["resource_type"]), str(row["resource_key"])) for row in rows
    })
    audit.record(
        conn, tenant_id=tenant_id, action="resource.grant.revoke", result="ok",
        actor_id=by, resource_type="resource_grant",
        resource_id=ids[0] if len(ids) == 1 else None,
        detail={
            "grantIds": ids,
            "count": len(ids),
            "resources": [
                {"resourceType": kind, "resourceKey": key}
                for kind, key in resources
            ],
        },
    )
    return rows


def access_diagnostics(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    resource_type: str,
    resource_key: str,
    owner_id: str | None,
    visibility: str,
    write_reasons: list[tuple[str, dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Who can currently access a resource and where the permission came from."""
    kind = _check_type(resource_type)
    items = list_for_resource(
        conn, tenant_id=tenant_id, resource_type=kind,
        resource_key=resource_key,
    )
    user_rows = conn.execute(
        "SELECT user_id, username, display_name, status, deleted_at"
        " FROM users WHERE tenant_id = ?",
        (tenant_id,),
    ).fetchall()
    user_info = {
        str(row["user_id"]): {
            "userId": str(row["user_id"]),
            "username": str(row["username"]),
            "displayName": str(row["display_name"] or row["username"]),
            "active": row["deleted_at"] is None and str(row["status"]) == "active",
        }
        for row in user_rows
    }
    access: dict[str, dict[str, Any]] = {}
    reason_keys: dict[str, set[str]] = {}

    def add(user_id: str, level: str, reason: dict[str, Any]) -> None:
        info = user_info.get(user_id)
        if info is None:
            return
        if not info["active"] and level != "owner":
            return
        entry = access.get(user_id)
        if entry is None:
            entry = {
                "userId": user_id,
                "username": info["username"],
                "displayName": info["displayName"],
                "access": "read",
                "reasons": [],
            }
            access[user_id] = entry
            reason_keys[user_id] = set()
        rank = {"owner": 0, "write": 1, "read": 2}
        if rank[level] < rank[str(entry["access"])]:
            entry["access"] = level
        key = json.dumps(reason, sort_keys=True, ensure_ascii=False)
        if key not in reason_keys[user_id]:
            reason_keys[user_id].add(key)
            reasons = entry["reasons"]
            if isinstance(reasons, list):
                reasons.append(reason)

    if owner_id:
        add(owner_id, "owner", {"kind": "owner"})
    if visibility == "all":
        for user_id, info in user_info.items():
            if info["active"]:
                add(user_id, "read", {"kind": "all"})
    for item in items:
        if item["expired"]:
            continue
        base_reason: dict[str, Any] = {
            "kind": "user_grant" if item["principalType"] == "user" else "group_grant",
            "grantId": item["grantId"],
            "principalId": item["principalId"],
            "expiresAt": item["expiresAt"],
        }
        if item["principalType"] == "user":
            add(str(item["principalId"]), "read", base_reason)
        else:
            group_reason: dict[str, Any] = {
                **base_reason,
                "groupId": item["principalId"],
                "groupName": item["principalName"],
            }
            members = conn.execute(
                "SELECT u.user_id FROM group_members gm"
                " JOIN users u ON u.user_id = gm.user_id"
                " WHERE gm.group_id = ? AND u.tenant_id = ?"
                "   AND u.deleted_at IS NULL AND u.status = 'active'",
                (item["principalId"], tenant_id),
            ).fetchall()
            for member in members:
                add(str(member["user_id"]), "read", group_reason)
    for user_id, reason in write_reasons or []:
        add(user_id, "write", reason)
    rank = {"owner": 0, "write": 1, "read": 2}
    users = sorted(
        access.values(),
        key=lambda item: (
            rank.get(str(item["access"]), 9),
            str(item["username"]).lower(),
        ),
    )
    owner = user_info.get(owner_id or "")
    return {
        "resourceType": kind,
        "resourceKey": resource_key,
        "ownerId": owner_id,
        "ownerName": owner["displayName"] if owner else None,
        "visibility": visibility,
        "items": items,
        "users": users,
    }


def group_access_summary(
    conn: sqlite3.Connection, tenant_id: str,
) -> list[dict[str, Any]]:
    """Admin-oriented view of every group and the resource grants it holds."""
    now = _now()
    group_rows = conn.execute(
        "SELECT group_id, name, description FROM groups"
        " WHERE tenant_id = ? ORDER BY LOWER(name), id",
        (tenant_id,),
    ).fetchall()
    member_rows = conn.execute(
        "SELECT gm.group_id, u.user_id, u.username, u.display_name"
        " FROM group_members gm"
        " JOIN groups gr ON gr.group_id = gm.group_id"
        " JOIN users u ON u.user_id = gm.user_id"
        " WHERE gr.tenant_id = ? AND u.tenant_id = ?"
        "   AND u.deleted_at IS NULL AND u.status = 'active'"
        " ORDER BY LOWER(u.username), u.id",
        (tenant_id, tenant_id),
    ).fetchall()
    members: dict[str, list[dict[str, str]]] = {}
    for row in member_rows:
        members.setdefault(str(row["group_id"]), []).append({
            "userId": str(row["user_id"]),
            "username": str(row["username"]),
            "displayName": str(row["display_name"] or row["username"]),
        })
    grant_rows = conn.execute(
        "SELECT g.*, COALESCE(u.display_name, u.username) AS granted_by_name"
        " FROM resource_grants g"
        " LEFT JOIN users u ON u.user_id = g.granted_by"
        " WHERE g.tenant_id = ? AND g.principal_type = 'group'"
        "   AND g.permission = 'view'"
        " ORDER BY g.created_at DESC, g.id DESC",
        (tenant_id,),
    ).fetchall()
    grants: dict[str, list[dict[str, Any]]] = {}
    for row in grant_rows:
        expired = _expired(row["expires_at"], now)
        grants.setdefault(str(row["principal_id"]), []).append({
            "grantId": str(row["grant_id"]),
            "resourceType": str(row["resource_type"]),
            "resourceKey": str(row["resource_key"]),
            "permission": str(row["permission"]),
            "expiresAt": row["expires_at"],
            "expired": expired,
            "grantedBy": str(row["granted_by"] or ""),
            "grantedByName": str(row["granted_by_name"] or row["granted_by"] or ""),
            "createdAt": row["created_at"],
        })
    out: list[dict[str, Any]] = []
    for row in group_rows:
        group_id = str(row["group_id"])
        group_members = members.get(group_id, [])
        group_grants = grants.get(group_id, [])
        out.append({
            "groupId": group_id,
            "name": str(row["name"]),
            "description": row["description"],
            "memberCount": len(group_members),
            "members": group_members,
            "grantCount": len(group_grants),
            "activeGrantCount": sum(1 for item in group_grants if not item["expired"]),
            "resourceTypes": sorted({str(item["resourceType"]) for item in group_grants}),
            "grants": group_grants,
        })
    return out

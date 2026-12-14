"""Group-based read grants for tenant resources.

A grant only widens read visibility. Resource writes remain owner-only; the
domain `ensure_access` helpers consult this module only after their owner /
explicit-share checks fail.
"""

from __future__ import annotations

import secrets
import sqlite3
import time
from typing import Any

from polyopus.domains.audit import service as audit
from polyopus.platform.errors import AppError

RESOURCE_TYPES = ("agent", "connector", "skill_pack", "knowledge_base")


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
          FROM resource_group_grants g
          JOIN group_members gm ON gm.group_id = g.group_id
         WHERE g.tenant_id = ? AND g.resource_type = ?
           AND g.resource_key = ? AND gm.user_id = ?
           AND g.permission = 'view' AND g.effect = 'allow'
           AND (g.expires_at IS NULL OR g.expires_at > ?)
         LIMIT 1
        """,
        (tenant_id, _check_type(resource_type), resource_key, user_id, _now()),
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
          FROM resource_group_grants g
          JOIN group_members gm ON gm.group_id = g.group_id
         WHERE g.tenant_id = ? AND g.resource_type = ?
           AND gm.user_id = ? AND g.permission = 'view'
           AND g.effect = 'allow'
           AND (g.expires_at IS NULL OR g.expires_at > ?)
        """,
        (tenant_id, _check_type(resource_type), user_id, _now()),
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


def list_for_resource(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    resource_type: str,
    resource_key: str,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT g.*, gr.name AS group_name
          FROM resource_group_grants g
          JOIN groups gr ON gr.group_id = g.group_id
         WHERE g.tenant_id = ? AND g.resource_type = ?
           AND g.resource_key = ? AND g.permission = 'view'
         ORDER BY gr.name COLLATE NOCASE, g.id
        """,
        (tenant_id, _check_type(resource_type), resource_key),
    ).fetchall()
    return [
        {
            "grantId": str(row["grant_id"]),
            "groupId": str(row["group_id"]),
            "groupName": str(row["group_name"]),
            "permission": str(row["permission"]),
            "createdAt": row["created_at"],
        }
        for row in rows
    ]


def set_for_resource(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    resource_type: str,
    resource_key: str,
    group_ids: list[str],
    by: str,
) -> list[dict[str, Any]]:
    kind = _check_type(resource_type)
    wanted = list(dict.fromkeys(str(group_id).strip() for group_id in group_ids))
    wanted = [group_id for group_id in wanted if group_id]
    if wanted:
        marks = ",".join("?" for _ in wanted)
        rows = conn.execute(
            f"SELECT group_id FROM groups WHERE tenant_id = ?"
            f" AND group_id IN ({marks})",
            (tenant_id, *wanted),
        ).fetchall()
        known = {str(row["group_id"]) for row in rows}
        missing = [group_id for group_id in wanted if group_id not in known]
        if missing:
            raise AppError("NOT_FOUND", details={"groupId": missing[0]})

    conn.execute(
        "DELETE FROM resource_group_grants WHERE tenant_id = ?"
        " AND resource_type = ? AND resource_key = ? AND permission = 'view'",
        (tenant_id, kind, resource_key),
    )
    now = _now()
    conn.executemany(
        """
        INSERT INTO resource_group_grants
          (grant_id, tenant_id, resource_type, resource_key, group_id,
           permission, effect, granted_by, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, 'view', 'allow', ?, ?, ?)
        """,
        [
            (
                "rgg_" + secrets.token_hex(8), tenant_id, kind,
                resource_key, group_id, by, now, now,
            )
            for group_id in wanted
        ],
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="resource.grant.update", result="ok",
        actor_id=by, resource_type=kind, resource_id=resource_key,
        detail={"groupCount": len(wanted), "groupIds": wanted},
    )
    return list_for_resource(
        conn, tenant_id=tenant_id, resource_type=kind,
        resource_key=resource_key,
    )

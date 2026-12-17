"""Role-based access control (V1-02).

Three builtin roles per tenant:

- admin   -> ``*`` (all permission points)
- member  -> day-to-day work: chat, tickets, sources, cron, usage
- auditor -> read-only tickets/chat/usage + audit

Roles are materialized lazily per tenant (existing tenants get them on the
next login). `set_roles` refuses to remove the last active admin.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from polyopus.domains.audit import service as audit
from polyopus.domains.identity.service import User
from polyopus.platform.errors import AppError

MEMBER_PERMISSIONS = (
    "chat:read", "chat:write",
    "ticket:read", "ticket:write",
    "attention:read", "attention:write",
    "source:read", "source:write",
    "channel:read", "channel:write",
    "cron:read", "cron:write",
    "usage:read",
    "agent:read", "agent:write",
    "team:read", "team:write",
    "knowledge:read", "knowledge:write",
    "memory:read", "memory:write", "memory:export",
    "extension:read", "extension:write",
    "connector:read", "connector:write",
    "settings:read",
)
AUDITOR_PERMISSIONS = (
    "chat:read", "ticket:read", "attention:read", "usage:read",
    "audit:read", "settings:read", "user:read", "invite:read", "role:read",
    "knowledge:read", "memory:read", "memory:export",
)
BUILTIN: dict[str, tuple[str, ...]] = {
    "admin": ("*",),
    "member": MEMBER_PERMISSIONS,
    "auditor": AUDITOR_PERMISSIONS,
}

# Every point a custom role may grant. `*` stays reserved for the builtin
# admin role; the write points below are otherwise only reachable through it.
_ALLOWED_CUSTOM_PERMISSIONS = frozenset(
    set(MEMBER_PERMISSIONS) | set(AUDITOR_PERMISSIONS)
    | {"admin:write", "user:write", "invite:write", "channel:read", "channel:write"},
)
ALL_PERMISSIONS: tuple[str, ...] = tuple(sorted(_ALLOWED_CUSTOM_PERMISSIONS))


def role_id_for(tenant_id: str, name: str) -> str:
    return f"rl_{tenant_id}_{name}"


def ensure_builtin_roles(conn: sqlite3.Connection, tenant_id: str) -> None:
    """Materialize the builtin roles once per tenant.

    Existing rows are left untouched: builtin role permissions are editable in
    the admin console, so re-syncing them on every login would silently undo
    an administrator's changes.
    """
    now = int(time.time())
    for name, permissions in BUILTIN.items():
        row = conn.execute(
            "SELECT role_id FROM roles WHERE tenant_id = ? AND name = ?",
            (tenant_id, name),
        ).fetchone()
        if row is not None:
            continue
        conn.execute(
            """
            INSERT INTO roles
              (role_id, tenant_id, name, description, builtin,
               permissions_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (role_id_for(tenant_id, name), tenant_id, name,
             f"builtin {name}", json.dumps(list(permissions)), now, now),
        )
    conn.commit()


def ensure_user_role(conn: sqlite3.Connection, user: User) -> None:
    """Existing users without an assignment get the least surprising role:
    owners -> admin, everyone else -> member."""
    ensure_builtin_roles(conn, user.tenant_id)
    row = conn.execute(
        "SELECT 1 FROM user_roles WHERE user_id = ? LIMIT 1", (user.user_id,)
    ).fetchone()
    if row is not None:
        return
    name = "admin" if user.is_owner else "member"
    role = conn.execute(
        "SELECT role_id FROM roles WHERE tenant_id = ? AND name = ?",
        (user.tenant_id, name),
    ).fetchone()
    if role is None:
        return
    conn.execute(
        "INSERT OR IGNORE INTO user_roles (user_id, role_id, created_at) VALUES (?, ?, ?)",
        (user.user_id, str(role[0]), int(time.time())),
    )
    conn.commit()


def roles_for_user(conn: sqlite3.Connection, user: User) -> tuple[str, ...]:
    rows = conn.execute(
        "SELECT r.name FROM roles r JOIN user_roles ur ON ur.role_id = r.role_id "
        "WHERE r.tenant_id = ? AND ur.user_id = ? ORDER BY r.name",
        (user.tenant_id, user.user_id),
    ).fetchall()
    return tuple(str(row[0]) for row in rows)


def _role_permission_union(
    conn: sqlite3.Connection, *, tenant_id: str, user_id: str,
) -> set[str]:
    rows = conn.execute(
        "SELECT r.permissions_json FROM roles r "
        "JOIN user_roles ur ON ur.role_id = r.role_id "
        "WHERE r.tenant_id = ? AND ur.user_id = ?",
        (tenant_id, user_id),
    ).fetchall()
    permissions: set[str] = set()
    for row in rows:
        try:
            permissions.update(str(p) for p in json.loads(row[0] or "[]"))
        except (ValueError, TypeError):
            continue
    return permissions


def permissions_for_user(conn: sqlite3.Connection, user: User) -> tuple[str, ...]:
    union = _role_permission_union(
        conn, tenant_id=user.tenant_id, user_id=user.user_id,
    )
    if "*" in union:
        return ("*",)
    row = conn.execute(
        "SELECT permissions_json FROM users WHERE tenant_id = ? AND user_id = ?",
        (user.tenant_id, user.user_id),
    ).fetchone()
    if row is not None and row[0] is not None:
        try:
            return tuple(sorted(str(p) for p in json.loads(row[0])))
        except (ValueError, TypeError):
            pass
    return tuple(sorted(union))


def set_permission_override(
    conn: sqlite3.Connection, *, tenant_id: str, user_id: str,
    permissions: list[str] | None,
) -> None:
    """Persist a per-user effective permission snapshot.

    `None` clears the snapshot (the user inherits the role). A snapshot equal
    to the current role union is also stored as NULL so role edits keep
    applying; only genuinely customized sets are pinned.
    """
    row = conn.execute(
        "SELECT 1 FROM user_roles ur JOIN roles r ON r.role_id = ur.role_id "
        "WHERE r.tenant_id = ? AND ur.user_id = ? AND r.name = 'admin'",
        (tenant_id, user_id),
    ).fetchone()
    if row is not None:
        # Admin always has *; never pin a reduced set.
        conn.execute(
            "UPDATE users SET permissions_json = NULL WHERE user_id = ?",
            (user_id,),
        )
        conn.commit()
        return
    if permissions is None:
        conn.execute(
            "UPDATE users SET permissions_json = NULL WHERE user_id = ?",
            (user_id,),
        )
        conn.commit()
        return
    clean = _normalize_permissions(permissions)
    union = _role_permission_union(
        conn, tenant_id=tenant_id, user_id=user_id,
    )
    payload = None if set(clean) == union else json.dumps(sorted(set(clean)))
    conn.execute(
        "UPDATE users SET permissions_json = ? WHERE user_id = ?",
        (payload, user_id),
    )
    conn.commit()


def with_permissions(conn: sqlite3.Connection, user: User) -> User:
    ensure_user_role(conn, user)
    return replace(
        user,
        roles=roles_for_user(conn, user),
        permissions=permissions_for_user(conn, user),
    )


def has_permission(user: User, permission: str) -> bool:
    return "*" in user.permissions or permission in user.permissions


def set_roles(
    conn: sqlite3.Connection, *, tenant_id: str, user_id: str,
    role_names: list[str], by: str = "system",
) -> tuple[str, ...]:
    """Replace a user's builtin role set, refusing to remove the last admin."""
    ensure_builtin_roles(conn, tenant_id)
    target = conn.execute(
        "SELECT tenant_id FROM users WHERE user_id = ? AND deleted_at IS NULL",
        (user_id,),
    ).fetchone()
    if target is None or str(target[0]) != tenant_id:
        raise AppError("NOT_FOUND", details={"userId": user_id})
    known = conn.execute(
        "SELECT name, role_id FROM roles WHERE tenant_id = ?", (tenant_id,)
    ).fetchall()
    by_name = {str(row[0]): str(row[1]) for row in known}
    unknown = [name for name in role_names if name not in by_name]
    if unknown:
        raise AppError("VALIDATION_FAILED", details={"roles": unknown})
    if not role_names:
        raise AppError("VALIDATION_FAILED", details={"roles": "at least one"})

    current = conn.execute(
        "SELECT role_id FROM user_roles WHERE user_id = ?", (user_id,)
    ).fetchall()
    current_ids = {str(row[0]) for row in current}
    admin_id = by_name["admin"]
    losing_admin = admin_id in current_ids and admin_id not in {
        by_name[name] for name in role_names
    }
    if losing_admin:
        admins = conn.execute(
            "SELECT count(DISTINCT ur.user_id) FROM user_roles ur "
            "JOIN roles r ON r.role_id = ur.role_id "
            "JOIN users u ON u.user_id = ur.user_id "
            "WHERE r.tenant_id = ? AND r.name = 'admin' "
            "AND u.deleted_at IS NULL AND u.status = 'active'",
            (tenant_id,),
        ).fetchone()
        if int(admins[0]) <= 1:
            raise AppError(
                "CONFLICT",
                details={"reason": "last_admin", "userId": user_id},
            )

    now = int(time.time())
    conn.execute("DELETE FROM user_roles WHERE user_id = ?", (user_id,))
    for name in role_names:
        conn.execute(
            "INSERT OR IGNORE INTO user_roles (user_id, role_id, created_at) "
            "VALUES (?, ?, ?)",
            (user_id, by_name[name], now),
        )
    conn.commit()
    return tuple(sorted(role_names))


def _role_audit(conn: sqlite3.Connection, *, action: str, tenant_id: str,
                actor: str, role_id: str,
                detail: dict[str, Any] | None = None) -> None:
    audit.record(
        conn, tenant_id=tenant_id, action=action, result="ok",
        actor_id=actor, resource_type="role", resource_id=role_id,
        detail=detail or {},
    )


_IMPLIED_READ: dict[str, str] = {
    "chat:write": "chat:read",
    "ticket:write": "ticket:read",
    "attention:write": "attention:read",
    "agent:write": "agent:read",
    "team:write": "team:read",
    "knowledge:write": "knowledge:read",
    "connector:write": "connector:read",
    "source:write": "source:read",
    "channel:write": "channel:read",
    "cron:write": "cron:read",
    "extension:write": "extension:read",
    "memory:write": "memory:read",
    "memory:export": "memory:read",
    "user:write": "user:read",
    "invite:write": "invite:read",
}


def _normalize_permissions(permissions: list[str]) -> list[str]:
    unknown = sorted({name for name in permissions
                      if name not in _ALLOWED_CUSTOM_PERMISSIONS})
    if unknown:
        raise AppError("VALIDATION_FAILED", details={"permissions": unknown})
    expanded = list(dict.fromkeys(permissions))
    # A write/action permission is unusable when its menu is hidden, so imply
    # the matching read permission.
    for name in list(expanded):
        read = _IMPLIED_READ.get(name)
        if read and read not in expanded:
            expanded.append(read)
    return expanded


UNSET = object()
STORAGE_KINDS = ("local", "s3")


def _column(row: sqlite3.Row, name: str, default: Any = None) -> Any:
    return row[name] if name in row.keys() else default


def _json_list(value: Any) -> list[str]:
    if value is None:
        return []
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if str(item).strip()]


def _normalize_limit(value: int | None, field: str) -> int | None:
    """None/0 = no explicit role limit."""
    if value is None or value == 0:
        return None
    if value < 0:
        raise AppError("VALIDATION_FAILED", details={field: "negative"})
    return int(value)


def _normalize_backend_types(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    items = list(dict.fromkeys(str(item).strip() for item in value))
    items = [item for item in items if item]
    unknown = [item for item in items if item not in STORAGE_KINDS]
    if unknown:
        raise AppError(
            "VALIDATION_FAILED",
            details={"allowedBackendTypes": unknown},
        )
    return items or None


def _normalize_storage_roots(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    roots: list[str] = []
    for raw in value:
        text = str(raw).strip()
        if not text:
            continue
        path = Path(text).expanduser()
        if not path.is_absolute():
            raise AppError(
                "VALIDATION_FAILED",
                details={"storageRoots": "absolute_path_required"},
            )
        roots.append(str(path.resolve()))
    return list(dict.fromkeys(roots)) or None


def role_view(row: sqlite3.Row, user_count: int = 0) -> dict[str, Any]:
    try:
        permissions = list(json.loads(row["permissions_json"] or "[]"))
    except (ValueError, TypeError):
        permissions = []
    return {
        "id": row["role_id"],
        "name": row["name"],
        "description": row["description"],
        "builtin": bool(row["builtin"]),
        "permissions": permissions,
        "userCount": int(user_count),
        "maxAgents": _column(row, "max_agents"),
        "monthlyTokenLimit": _column(row, "monthly_token_limit"),
        "allowedBackendTypes": _json_list(
            _column(row, "allowed_backend_types"),
        ),
        "storageRoots": _json_list(_column(row, "storage_roots")),
    }


def role_member_count(conn: sqlite3.Connection, role_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(DISTINCT ur.user_id) FROM user_roles ur "
        "JOIN users u ON u.user_id = ur.user_id "
        "WHERE ur.role_id = ? AND u.deleted_at IS NULL",
        (role_id,),
    ).fetchone()
    return int(row[0]) if row is not None else 0


def user_policy(
    conn: sqlite3.Connection, tenant_id: str, user_id: str,
) -> dict[str, Any]:
    """Most permissive policy across a user's roles.

    `None` means unrestricted. Multiple roles union their allowed backends and
    roots; a role without a limit makes that dimension unbounded. The admin
    role (`*`) is always unrestricted.
    """
    unrestricted = {
        "maxAgents": None,
        "monthlyTokenLimit": None,
        "allowedBackendTypes": None,
        "storageRoots": None,
    }
    rows = conn.execute(
        "SELECT r.* FROM roles r JOIN user_roles ur ON ur.role_id = r.role_id "
        "JOIN users u ON u.user_id = ur.user_id "
        "WHERE ur.user_id = ? AND u.tenant_id = ? AND u.deleted_at IS NULL",
        (user_id, tenant_id),
    ).fetchall()
    if not rows:
        return unrestricted

    max_agents_unbounded = False
    token_unbounded = False
    backends_unbounded = False
    roots_unbounded = False
    max_agents = 0
    token_limit = 0
    backends: set[str] = set()
    roots: set[str] = set()
    for row in rows:
        try:
            permissions = list(json.loads(row["permissions_json"] or "[]"))
        except (TypeError, ValueError):
            permissions = []
        if "*" in permissions:
            return unrestricted
        role_max = _column(row, "max_agents")
        if role_max is None or int(role_max) == 0:
            max_agents_unbounded = True
        else:
            max_agents = max(max_agents, int(role_max))
        role_token = _column(row, "monthly_token_limit")
        if role_token is None or int(role_token) == 0:
            token_unbounded = True
        else:
            token_limit = max(token_limit, int(role_token))
        role_backends = _json_list(_column(row, "allowed_backend_types"))
        if not role_backends:
            backends_unbounded = True
        else:
            backends.update(role_backends)
        role_roots = _json_list(_column(row, "storage_roots"))
        if not role_roots:
            roots_unbounded = True
        else:
            roots.update(role_roots)
    return {
        "maxAgents": None if max_agents_unbounded else max_agents,
        "monthlyTokenLimit": None if token_unbounded else token_limit,
        "allowedBackendTypes": None if backends_unbounded else sorted(backends),
        "storageRoots": None if roots_unbounded else sorted(roots),
    }


def _get_role(
    conn: sqlite3.Connection, tenant_id: str, role_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM roles WHERE tenant_id = ? AND role_id = ?",
        (tenant_id, role_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"roleId": role_id})
    return cast(sqlite3.Row, row)


def get_role(
    conn: sqlite3.Connection, *, tenant_id: str, role_id: str,
) -> dict[str, Any]:
    ensure_builtin_roles(conn, tenant_id)
    row = _get_role(conn, tenant_id, role_id)
    return role_view(row, role_member_count(conn, role_id))


def create_role(
    conn: sqlite3.Connection, *, tenant_id: str, name: str,
    description: str | None, permissions: list[str], by: str = "system",
    max_agents: int | None = None,
    monthly_token_limit: int | None = None,
    allowed_backend_types: list[str] | None = None,
    storage_roots: list[str] | None = None,
) -> dict[str, Any]:
    ensure_builtin_roles(conn, tenant_id)
    clean_name = name.strip()
    if not clean_name:
        raise AppError("VALIDATION_FAILED", details={"name": "required"})
    clean_permissions = _normalize_permissions(permissions)
    clean_max_agents = _normalize_limit(max_agents, "maxAgents")
    clean_token_limit = _normalize_limit(
        monthly_token_limit, "monthlyTokenLimit",
    )
    clean_backends = _normalize_backend_types(allowed_backend_types)
    clean_roots = _normalize_storage_roots(storage_roots)
    now = int(time.time())
    role_id = new_role_id()
    try:
        conn.execute(
            "INSERT INTO roles (role_id, tenant_id, name, description, builtin,"
            " permissions_json, max_agents, monthly_token_limit,"
            " allowed_backend_types, storage_roots, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)",
            (
                role_id, tenant_id, clean_name, description or None,
                json.dumps(clean_permissions), clean_max_agents,
                clean_token_limit,
                json.dumps(clean_backends) if clean_backends else None,
                json.dumps(clean_roots) if clean_roots else None,
                now, now,
            ),
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise AppError(
            "CONFLICT", details={"reason": "role_name_taken"},
        ) from exc
    conn.commit()
    _role_audit(conn, action="role.create", tenant_id=tenant_id, actor=by,
                role_id=role_id,
                detail={
                    "name": clean_name, "permissions": clean_permissions,
                    "maxAgents": clean_max_agents,
                    "monthlyTokenLimit": clean_token_limit,
                })
    return role_view(_get_role(conn, tenant_id, role_id))


def update_role(
    conn: sqlite3.Connection, *, tenant_id: str, role_id: str,
    name: str | None = None, description: str | None = None,
    permissions: list[str] | None = None, by: str = "system",
    max_agents: int | None | object = UNSET,
    monthly_token_limit: int | None | object = UNSET,
    allowed_backend_types: list[str] | None | object = UNSET,
    storage_roots: list[str] | None | object = UNSET,
) -> dict[str, Any]:
    row = _get_role(conn, tenant_id, role_id)
    builtin = bool(row["builtin"])
    current_name = str(row["name"])
    policy_changed = any(
        value is not UNSET for value in (
            max_agents, monthly_token_limit,
            allowed_backend_types, storage_roots,
        )
    )
    if builtin:
        if name is not None and name.strip() != current_name:
            raise AppError(
                "CONFLICT", details={"reason": "builtin_role_name"},
            )
        if current_name == "admin" and (permissions is not None or policy_changed):
            raise AppError(
                "CONFLICT", details={"reason": "admin_role_locked"},
            )
    clean_permissions = (
        _normalize_permissions(permissions)
        if permissions is not None and not (builtin and current_name == "admin")
        else None
    )
    updates: list[str] = []
    values: list[Any] = []
    if name is not None and not builtin:
        clean_name = name.strip()
        if not clean_name:
            raise AppError("VALIDATION_FAILED", details={"name": "required"})
        updates.append("name = ?")
        values.append(clean_name)
    if description is not None:
        updates.append("description = ?")
        values.append(description.strip() or None)
    if clean_permissions is not None:
        updates.append("permissions_json = ?")
        values.append(json.dumps(clean_permissions))
    clean_max_agents: int | None = None
    clean_token_limit: int | None = None
    clean_backends: list[str] | None = None
    clean_roots: list[str] | None = None
    if max_agents is not UNSET:
        clean_max_agents = _normalize_limit(
            cast(int | None, max_agents), "maxAgents",
        )
        updates.append("max_agents = ?")
        values.append(clean_max_agents)
    if monthly_token_limit is not UNSET:
        clean_token_limit = _normalize_limit(
            cast(int | None, monthly_token_limit), "monthlyTokenLimit",
        )
        updates.append("monthly_token_limit = ?")
        values.append(clean_token_limit)
    if allowed_backend_types is not UNSET:
        clean_backends = _normalize_backend_types(
            cast(list[str] | None, allowed_backend_types),
        )
        updates.append("allowed_backend_types = ?")
        values.append(json.dumps(clean_backends) if clean_backends else None)
    if storage_roots is not UNSET:
        clean_roots = _normalize_storage_roots(
            cast(list[str] | None, storage_roots),
        )
        updates.append("storage_roots = ?")
        values.append(json.dumps(clean_roots) if clean_roots else None)
    if not updates:
        return role_view(row, role_member_count(conn, role_id))
    updates.append("updated_at = ?")
    values.append(int(time.time()))
    values.append(role_id)
    try:
        conn.execute(
            f"UPDATE roles SET {', '.join(updates)} WHERE role_id = ?",
            tuple(values),
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise AppError(
            "CONFLICT", details={"reason": "role_name_taken"},
        ) from exc
    conn.commit()
    _role_audit(conn, action="role.update", tenant_id=tenant_id, actor=by,
                role_id=role_id,
                detail={
                    "name": name, "description": description,
                    "permissions": clean_permissions,
                    "maxAgents": clean_max_agents,
                    "monthlyTokenLimit": clean_token_limit,
                })
    return role_view(
        _get_role(conn, tenant_id, role_id), role_member_count(conn, role_id),
    )


def delete_role(
    conn: sqlite3.Connection, *, tenant_id: str, role_id: str,
    by: str = "system",
) -> None:
    row = _get_role(conn, tenant_id, role_id)
    if bool(row["builtin"]):
        raise AppError("CONFLICT", details={"reason": "builtin_role"})
    members = role_member_count(conn, role_id)
    if members:
        raise AppError(
            "CONFLICT",
            details={"reason": "role_in_use", "userCount": members},
        )
    conn.execute("DELETE FROM user_roles WHERE role_id = ?", (role_id,))
    conn.execute("DELETE FROM roles WHERE role_id = ?", (role_id,))
    conn.commit()
    _role_audit(conn, action="role.delete", tenant_id=tenant_id, actor=by,
                role_id=role_id, detail={"name": str(row["name"])})


def new_role_id() -> str:
    return "rl_" + secrets.token_hex(8)


__all__ = [
    "ALL_PERMISSIONS",
    "AUDITOR_PERMISSIONS",
    "BUILTIN",
    "MEMBER_PERMISSIONS",
    "create_role",
    "delete_role",
    "ensure_builtin_roles",
    "ensure_user_role",
    "get_role",
    "has_permission",
    "new_role_id",
    "permissions_for_user",
    "role_id_for",
    "role_member_count",
    "role_view",
    "roles_for_user",
    "set_permission_override",
    "set_roles",
    "update_role",
    "with_permissions",
]

"""User, role-assignment and invite management (V1-04)."""

from __future__ import annotations

import base64
import csv
import io
import json
import re
import secrets
import sqlite3
import time
from typing import Any, cast

from polyopus.domains.audit import service as audit
from polyopus.domains.identity import lockout, rbac
from polyopus.platform.db.seed import hash_password
from polyopus.platform.errors import AppError
from polyopus.platform.security import tokens

TENANT = "default"
_AVATAR_PREFIX = "emoji:"
_AVATAR_MAX_CHARS = 16
_AVATAR_DATA_RE = re.compile(
    r"^data:image/(png|jpeg|webp|gif);base64,([A-Za-z0-9+/=\s]+)$", re.S,
)
_AVATAR_MAX_BYTES = 512 * 1024


def _audit(conn: sqlite3.Connection, *, action: str, tenant_id: str,
           actor: str, resource_id: str, ticket_id: str | None = None,
           detail: dict[str, Any] | None = None) -> None:
    audit.record(
        conn, tenant_id=tenant_id, action=action, result="ok",
        actor_id=actor, resource_type="user", resource_id=resource_id,
        ticket_id=ticket_id, detail=detail or {},
    )


def _normalize_avatar(value: str | None) -> str | None:
    """Accept a preset emoji or a small uploaded image data URL.

    The admin UI downscales uploads to a 256px avatar before sending, so the
    stored payload stays small; 512KB is the hard ceiling.
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if text.startswith(_AVATAR_PREFIX):
        emoji = text[len(_AVATAR_PREFIX):]
        if not emoji or len(emoji) > _AVATAR_MAX_CHARS or "\n" in emoji or "\r" in emoji:
            raise AppError("VALIDATION_FAILED", details={"avatar": "invalid_preset"})
        return text
    match = _AVATAR_DATA_RE.match(text)
    if match is None:
        raise AppError("VALIDATION_FAILED", details={"avatar": "invalid_format"})
    try:
        decoded = base64.b64decode("".join(match.group(2).split()), validate=True)
    except (ValueError, TypeError) as exc:
        raise AppError("VALIDATION_FAILED", details={"avatar": "invalid_base64"}) from exc
    if len(decoded) > _AVATAR_MAX_BYTES:
        raise AppError("VALIDATION_FAILED", details={"avatar": "too_large"})
    return text


def _user_view(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    lockout_states: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    roles = [r for r in str(row["roles"] or "").split(",") if r]
    avatar = str(row["avatar"] or "")
    avatar_emoji = (
        avatar[len(_AVATAR_PREFIX):] if avatar.startswith(_AVATAR_PREFIX) else None
    )
    avatar_data = avatar if avatar.startswith("data:image/") else None
    override_raw = row["permissions_json"]
    permissions_override: list[str] | None = None
    if override_raw is not None:
        try:
            permissions_override = sorted(
                str(item) for item in json.loads(override_raw)
            )
        except (ValueError, TypeError):
            permissions_override = None
    if lockout_states is not None:
        lock_state = lockout.state_from_map(
            lockout_states, str(row["username"]),
        )
    else:
        lock_state = lockout.state_for(
            conn, tenant_id=str(row["tenant_id"]), username=str(row["username"]),
        )
    return {
        "id": row["user_id"],
        "userId": row["user_id"],
        "username": row["username"],
        "displayName": row["display_name"] or row["username"],
        "email": row["email"],
        "tenantId": row["tenant_id"],
        "status": row["status"],
        "isOwner": bool(row["is_owner"]),
        "roles": roles,
        "role": roles[0] if roles else "member",
        "avatarEmoji": avatar_emoji,
        "avatarDataUrl": avatar_data,
        "permissionsOverride": permissions_override,
        "maxAgents": row["max_agents"],
        "defaultAgentId": row["default_agent_id"],
        "hasPassword": bool(row["password_hash"]),
        "mfaEnabled": bool(row["mfa_enabled"]),
        "agentCount": int(row["agent_count"] or 0),
        "loginFailedAttempts": lock_state["failedAttempts"],
        "loginLockedUntil": lock_state["lockedUntil"],
        "createdAt": row["created_at"],
        "lastLoginAt": row["last_login_at"],
    }


def _role_aggregate(conn: sqlite3.Connection) -> str:
    from polyopus.platform.db.dialect import POSTGRESQL, dialect_of_connection

    return "string_agg" if dialect_of_connection(conn) == POSTGRESQL else "group_concat"


def list_users(conn: sqlite3.Connection, tenant_id: str) -> list[dict[str, Any]]:
    agg = _role_aggregate(conn)
    rows = conn.execute(
        f"""
        SELECT u.*, {agg}(r.name, ',') AS roles,
               (SELECT COUNT(*) FROM agents a
                 WHERE a.tenant_id = u.tenant_id AND a.created_by = u.user_id
                   AND a.deleted_at IS NULL) AS agent_count,
               EXISTS(SELECT 1 FROM user_mfa m
                       WHERE m.user_id = u.user_id AND m.enabled = 1) AS mfa_enabled
        FROM users u
        LEFT JOIN user_roles ur ON ur.user_id = u.user_id
        LEFT JOIN roles r ON r.role_id = ur.role_id
        WHERE u.tenant_id = ? AND u.deleted_at IS NULL
        GROUP BY u.id ORDER BY u.id LIMIT 500
        """,
        (tenant_id,),
    ).fetchall()
    lockouts = lockout.states(conn, tenant_id=tenant_id)
    return [_user_view(conn, row, lockouts) for row in rows]


def _get_user(conn: sqlite3.Connection, tenant_id: str, user_id: str) -> sqlite3.Row:
    agg = _role_aggregate(conn)
    row = conn.execute(
        f"""
        SELECT u.*, {agg}(r.name, ',') AS roles,
               (SELECT COUNT(*) FROM agents a
                 WHERE a.tenant_id = u.tenant_id AND a.created_by = u.user_id
                   AND a.deleted_at IS NULL) AS agent_count,
               EXISTS(SELECT 1 FROM user_mfa m
                       WHERE m.user_id = u.user_id AND m.enabled = 1) AS mfa_enabled
        FROM users u
        LEFT JOIN user_roles ur ON ur.user_id = u.user_id
        LEFT JOIN roles r ON r.role_id = ur.role_id
        WHERE u.tenant_id = ? AND u.user_id = ? AND u.deleted_at IS NULL
        GROUP BY u.id
        """,
        (tenant_id, user_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"userId": user_id})
    return cast(sqlite3.Row, row)


def _validate_default_agent(
    conn: sqlite3.Connection, *, tenant_id: str, user_id: str,
    agent_id: str | None,
) -> str | None:
    """The default expert must be an existing published expert the user can
    actually see (public, or their own)."""
    if agent_id is None:
        return None
    text = agent_id.strip()
    if not text:
        return None
    row = conn.execute(
        "SELECT status, visibility, created_by FROM agents WHERE tenant_id = ? "
        "AND agent_id = ? AND deleted_at IS NULL",
        (tenant_id, text),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"agentId": text})
    if str(row["status"]) != "published":
        raise AppError(
            "VALIDATION_FAILED",
            details={"defaultAgentId": "not_published"},
        )
    if str(row["visibility"] or "private") != "all" and str(row["created_by"]) != user_id:
        raise AppError(
            "VALIDATION_FAILED",
            details={"defaultAgentId": "not_visible"},
        )
    return text


def _validate_max_agents(value: int | None) -> int | None:
    """0 = no explicit limit (the drawer switch is off)."""
    if value is None or value == 0:
        return None
    if value < 0:
        raise AppError("VALIDATION_FAILED", details={"maxAgents": "negative"})
    return value


def create_user(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    username: str,
    display_name: str | None,
    password: str,
    roles: list[str],
    email: str | None = None,
    avatar: str | None = None,
    permissions: list[str] | None = None,
    max_agents: int | None = None,
    default_agent_id: str | None = None,
    by: str = "system",
) -> dict[str, Any]:
    now = int(time.time())
    user_id = "us_" + secrets.token_hex(8)
    avatar_value = _normalize_avatar(avatar)
    max_agents_value = _validate_max_agents(max_agents)
    default_agent_value = _validate_default_agent(
        conn, tenant_id=tenant_id, user_id=user_id, agent_id=default_agent_id,
    )
    try:
        conn.execute(
            "INSERT INTO users (tenant_id, user_id, username, display_name,"
            " email, avatar, max_agents, default_agent_id, password_hash,"
            " status, is_owner, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, ?)",
            (tenant_id, user_id, username, display_name or username,
             email, avatar_value, max_agents_value, default_agent_value,
             hash_password(password), now, now),
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        reason = "email_taken" if "email" in str(exc).lower() else "username_taken"
        raise AppError("CONFLICT", details={"reason": reason}) from exc
    conn.commit()
    rbac.set_roles(conn, tenant_id=tenant_id, user_id=user_id,
                   role_names=roles, by=by)
    if permissions is not None:
        rbac.set_permission_override(
            conn, tenant_id=tenant_id, user_id=user_id,
            permissions=permissions,
        )
    _audit(conn, action="user.create", tenant_id=tenant_id, actor=by,
           resource_id=user_id, detail={
               "username": username, "roles": roles,
               "permissions": permissions, "maxAgents": max_agents_value,
           })
    return _user_view(conn, _get_user(conn, tenant_id, user_id))


def update_user(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str,
    display_name: str | None = None,
    email: str | None = None,
    avatar: str | None = None,
    status: str | None = None,
    roles: list[str] | None = None,
    permissions: list[str] | None = None,
    max_agents: int | None = None,
    default_agent_id: str | None = None,
    by: str = "system",
) -> dict[str, Any]:
    _get_user(conn, tenant_id, user_id)
    now = int(time.time())
    avatar_value = _normalize_avatar(avatar)
    max_agents_value = _validate_max_agents(max_agents)
    default_agent_value = _validate_default_agent(
        conn, tenant_id=tenant_id, user_id=user_id, agent_id=default_agent_id,
    )
    if display_name is not None:
        conn.execute("UPDATE users SET display_name = ? WHERE user_id = ?",
                     (display_name, user_id))
    if email is not None:
        normalized_email = email.strip() or None
        if normalized_email is not None:
            taken = conn.execute(
                "SELECT 1 FROM users WHERE tenant_id = ? AND email = ? "
                "AND user_id != ? LIMIT 1",
                (tenant_id, normalized_email, user_id),
            ).fetchone()
            if taken is not None:
                raise AppError("CONFLICT", details={"reason": "email_taken"})
        try:
            conn.execute("UPDATE users SET email = ? WHERE user_id = ?",
                         (normalized_email, user_id))
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            raise AppError(
                "CONFLICT", details={"reason": "email_taken"},
            ) from exc
    if avatar is not None:
        conn.execute("UPDATE users SET avatar = ? WHERE user_id = ?",
                     (avatar_value, user_id))
    if max_agents is not None:
        conn.execute("UPDATE users SET max_agents = ? WHERE user_id = ?",
                     (max_agents_value, user_id))
    if default_agent_id is not None:
        conn.execute("UPDATE users SET default_agent_id = ? WHERE user_id = ?",
                     (default_agent_value, user_id))
    if status is not None:
        if status not in ("active", "disabled"):
            raise AppError("VALIDATION_FAILED", details={"status": status})
        conn.execute("UPDATE users SET status = ? WHERE user_id = ?",
                     (status, user_id))
        if status == "disabled":
            conn.execute(
                "UPDATE sessions SET revoked_at = ? WHERE tenant_id = ? "
                "AND user_id = ? AND revoked_at IS NULL",
                (now, tenant_id, user_id),
            )
    if roles is not None:
        rbac.set_roles(conn, tenant_id=tenant_id, user_id=user_id,
                       role_names=roles, by=by)
        # A role change without an explicit permission list resets the user
        # to the new role's defaults.
        rbac.set_permission_override(
            conn, tenant_id=tenant_id, user_id=user_id,
            permissions=permissions if permissions is not None else None,
        )
    elif permissions is not None:
        rbac.set_permission_override(
            conn, tenant_id=tenant_id, user_id=user_id,
            permissions=permissions,
        )
    conn.execute("UPDATE users SET updated_at = ? WHERE user_id = ?",
                 (now, user_id))
    conn.commit()
    _audit(conn, action="user.update", tenant_id=tenant_id, actor=by,
           resource_id=user_id,
           detail={
               "displayName": display_name, "email": email,
               "avatar": bool(avatar_value), "status": status, "roles": roles,
               "permissions": permissions, "maxAgents": max_agents,
           })
    return _user_view(conn, _get_user(conn, tenant_id, user_id))


def reset_password(
    conn: sqlite3.Connection, *, tenant_id: str, user_id: str, by: str,
) -> dict[str, Any]:
    """Reset a user's password, revoke their sessions and return the
    one-time temporary password (docs/29: reset returns a temp password)."""
    row = _get_user(conn, tenant_id, user_id)
    temporary = secrets.token_urlsafe(9)
    now = int(time.time())
    conn.execute(
        "UPDATE users SET password_hash = ?, updated_at = ? WHERE user_id = ?",
        (hash_password(temporary), now, user_id),
    )
    conn.execute(
        "UPDATE sessions SET revoked_at = ? WHERE tenant_id = ? AND user_id = ?"
        " AND revoked_at IS NULL", (now, tenant_id, user_id),
    )
    conn.commit()
    lockout.clear(
        conn, tenant_id=tenant_id, username=str(row["username"]),
    )
    _audit(conn, action="user.reset_password", tenant_id=tenant_id, actor=by,
           resource_id=user_id)
    return {"userId": user_id, "temporaryPassword": temporary}


def unlock_login(
    conn: sqlite3.Connection, *, tenant_id: str, user_id: str, by: str,
) -> dict[str, Any]:
    """Clear a user's persistent login failures and active lockout."""
    row = _get_user(conn, tenant_id, user_id)
    lockout.clear(conn, tenant_id=tenant_id, username=str(row["username"]))
    _audit(
        conn, action="user.unlock_login", tenant_id=tenant_id, actor=by,
        resource_id=user_id, detail={"username": str(row["username"])},
    )
    return _user_view(conn, _get_user(conn, tenant_id, user_id))


def delete_user(
    conn: sqlite3.Connection, *, tenant_id: str, user_id: str, actor_id: str,
) -> None:
    if user_id == actor_id:
        raise AppError("CONFLICT", details={"reason": "cannot_delete_self"})
    row = _get_user(conn, tenant_id, user_id)
    role_rows = conn.execute(
        "SELECT r.name FROM roles r JOIN user_roles ur ON ur.role_id = r.role_id "
        "WHERE ur.user_id = ?", (user_id,),
    ).fetchall()
    if any(str(r[0]) == "admin" for r in role_rows):
        admins = conn.execute(
            "SELECT count(DISTINCT ur.user_id) FROM user_roles ur "
            "JOIN roles r ON r.role_id = ur.role_id JOIN users u ON u.user_id = ur.user_id "
            "WHERE r.tenant_id = ? AND r.name = 'admin' AND u.deleted_at IS NULL "
            "AND u.status = 'active'", (tenant_id,),
        ).fetchone()
        if int(admins[0]) <= 1:
            raise AppError("CONFLICT", details={"reason": "last_admin"})
    now = int(time.time())
    conn.execute(
        "UPDATE users SET deleted_at = ?, status = 'disabled', updated_at = ? "
        "WHERE user_id = ?", (now, now, user_id),
    )
    conn.execute(
        "UPDATE sessions SET revoked_at = ? WHERE tenant_id = ? AND user_id = ? "
        "AND revoked_at IS NULL", (now, tenant_id, user_id),
    )
    conn.commit()
    lockout.clear(
        conn, tenant_id=tenant_id, username=str(row["username"]),
    )
    # V1-06: keep the audit trail, drop the deleted user's identity.
    audit.anonymize_actor(conn, tenant_id=tenant_id, actor_id=user_id)
    _audit(conn, action="user.delete", tenant_id=tenant_id, actor=actor_id,
           resource_id=user_id, detail={"username": str(row["username"])})


def batch_users(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    user_ids: list[str],
    action: str,
    actor_id: str,
) -> dict[str, Any]:
    """Apply enable/disable/delete to a set of users with per-item results."""
    if action not in ("enable", "disable", "delete"):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "action", "allowed": ["enable", "disable", "delete"]},
        )
    ok = 0
    failed: list[dict[str, str]] = []
    for user_id in dict.fromkeys(user_ids):
        try:
            if action == "delete":
                delete_user(
                    conn, tenant_id=tenant_id, user_id=user_id, actor_id=actor_id,
                )
            else:
                update_user(
                    conn, tenant_id=tenant_id, user_id=user_id,
                    status="active" if action == "enable" else "disabled",
                    by=actor_id,
                )
            ok += 1
        except AppError as exc:
            reason = str(exc.details.get("reason") or exc.message or exc.code)
            failed.append({
                "id": user_id, "code": exc.normalized_code(), "message": reason,
            })
    return {"ok": ok, "failed": failed}


def import_users_csv(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    csv_base64: str,
    dry_run: bool,
    by: str,
) -> dict[str, Any]:
    """Validate/import users from CSV; created rows return one-time passwords."""
    try:
        payload = base64.b64decode(csv_base64, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "csvBase64", "reason": "invalid_base64"},
        ) from exc
    if len(payload) > 1_000_000:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "csvBase64", "reason": "too_large", "limit": 1_000_000},
        )
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "csvBase64", "reason": "invalid_utf8"},
        ) from exc
    raw_rows = [
        row for row in csv.reader(io.StringIO(text))
        if any(cell.strip() for cell in row)
    ]
    if not raw_rows:
        return {
            "dryRun": dry_run, "total": 0, "created": 0, "skipped": 0,
            "failed": [], "rows": [],
        }
    aliases = {
        "username": "username", "user": "username",
        "display_name": "display_name", "displayname": "display_name",
        "name": "display_name", "role": "role", "email": "email",
    }
    columns: dict[str, int] = {}
    for index, header_cell in enumerate(raw_rows[0]):
        key = aliases.get(header_cell.strip().lower().replace(" ", "_"))
        if key is not None and key not in columns:
            columns[key] = index
    if "username" not in columns:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "csv", "reason": "missing_username_column"},
        )
    data_rows = raw_rows[1:]

    rbac.ensure_builtin_roles(conn, tenant_id)
    role_names = {
        str(row[0]) for row in conn.execute(
            "SELECT name FROM roles WHERE tenant_id = ?", (tenant_id,),
        ).fetchall()
    }
    existing = {
        str(row[0]) for row in conn.execute(
            "SELECT username FROM users WHERE tenant_id = ?", (tenant_id,),
        ).fetchall()
    }
    seen: set[str] = set()
    rows_out: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []
    skipped = 0
    created = 0

    def cell_value(raw: list[str], key: str) -> str:
        index = columns.get(key)
        if index is None or index >= len(raw):
            return ""
        return raw[index].strip()

    for line_no, raw in enumerate(data_rows, start=2):
        username = cell_value(raw, "username")
        display_name = cell_value(raw, "display_name") or username
        role = cell_value(raw, "role")
        email = cell_value(raw, "email") or None
        entry: dict[str, Any] = {
            "line": line_no, "username": username, "displayName": display_name,
            "role": role, "email": email, "verdict": "create", "reason": "—",
            "userId": None, "temporaryPassword": None,
        }
        reason: str | None = None
        verdict = "create"
        if not username:
            verdict, reason = "fail", "username 为空"
        elif len(username) > 100:
            verdict, reason = "fail", "username 超过 100 字符"
        elif username in existing or username in seen:
            verdict, reason = "skip", "用户名已存在"
        elif not role or role not in role_names:
            verdict, reason = "fail", f"角色 {role or '（空）'} 不存在"
        elif email and len(email) > 200:
            verdict, reason = "fail", "email 超过 200 字符"
        elif any(len(value) > 100 for value in (display_name,)):
            verdict, reason = "fail", "显示名称超过 100 字符"

        if verdict == "create":
            if dry_run:
                created += 1
                seen.add(username)
            else:
                temporary = secrets.token_urlsafe(9)
                try:
                    user = create_user(
                        conn, tenant_id=tenant_id, username=username,
                        display_name=display_name, password=temporary,
                        roles=[role], email=email, by=by,
                    )
                    entry["userId"] = user["userId"]
                    entry["temporaryPassword"] = temporary
                    entry["reason"] = "已创建"
                    created += 1
                    seen.add(username)
                except AppError as exc:
                    verdict = "fail"
                    reason = str(
                        exc.details.get("reason") or exc.message or exc.code
                    )
        if verdict == "skip":
            skipped += 1
        if verdict == "fail":
            failed.append({
                "id": str(line_no), "code": "VALIDATION_FAILED",
                "message": f"{username or '第 ' + str(line_no) + ' 行'}: {reason}",
            })
        entry["verdict"] = verdict
        if reason is not None:
            entry["reason"] = reason
        rows_out.append(entry)

    if not dry_run and created:
        _audit(
            conn, action="user.import", tenant_id=tenant_id, actor=by,
            resource_id="csv", detail={
                "created": created, "skipped": skipped, "failed": len(failed),
            },
        )
    return {
        "dryRun": dry_run,
        "total": len(data_rows),
        "created": created,
        "skipped": skipped,
        "failed": failed,
        "rows": rows_out,
    }


# ---- invites ----------------------------------------------------------------


def _invite_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["invite_id"],
        "inviteId": row["invite_id"],
        "email": row["email"],
        "role": row["role_name"],
        "status": row["status"],
        "expiresAt": row["expires_at"],
        "createdAt": row["created_at"],
    }


def create_invite(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    email: str,
    role: str,
    invited_by: str,
    expires_in_hours: int = 72,
) -> dict[str, Any]:
    rbac.ensure_builtin_roles(conn, tenant_id)
    role_row = conn.execute(
        "SELECT role_id FROM roles WHERE tenant_id = ? AND name = ?",
        (tenant_id, role),
    ).fetchone()
    if role_row is None:
        raise AppError("VALIDATION_FAILED", details={"role": role})
    token = "inv_" + secrets.token_urlsafe(24)
    invite_id = "iv_" + secrets.token_hex(8)
    now = int(time.time())
    try:
        conn.execute(
            "INSERT INTO invites (tenant_id, invite_id, email, role_id,"
            " token_hash, invited_by, status, expires_at, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
            (tenant_id, invite_id, email.strip().lower(), str(role_row[0]),
             tokens.hash_token(token), invited_by, now + expires_in_hours * 3600,
             now),
        )
    except sqlite3.IntegrityError as exc:
        raise AppError("CONFLICT", details={"reason": "pending_invite"}) from exc
    conn.commit()
    _audit(conn, action="invite.create", tenant_id=tenant_id, actor=invited_by,
           resource_id=invite_id, detail={"email": email, "role": role})
    view = get_invite_row(conn, tenant_id, invite_id)
    return {**view, "token": token}


def list_invites(
    conn: sqlite3.Connection, tenant_id: str, status: str | None = None,
) -> list[dict[str, Any]]:
    where = "i.tenant_id = ?"
    params: list[object] = [tenant_id]
    if status:
        where += " AND i.status = ?"
        params.append(status)
    rows = conn.execute(
        "SELECT i.*, r.name AS role_name FROM invites i "
        "JOIN roles r ON r.role_id = i.role_id "
        f"WHERE {where} ORDER BY i.id DESC", params,
    ).fetchall()
    return [_invite_view(row) for row in rows]


def get_invite_row(
    conn: sqlite3.Connection, tenant_id: str, invite_id: str
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT i.*, r.name AS role_name FROM invites i "
        "JOIN roles r ON r.role_id = i.role_id "
        "WHERE i.tenant_id = ? AND i.invite_id = ?",
        (tenant_id, invite_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"inviteId": invite_id})
    return _invite_view(row)


def preview_invite(conn: sqlite3.Connection, token: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT i.*, r.name AS role_name, t.name AS tenant_name,"
        " t.tenant_id AS tenant_id FROM invites i "
        "JOIN roles r ON r.role_id = i.role_id "
        "JOIN tenants t ON t.tenant_id = i.tenant_id WHERE i.token_hash = ?",
        (tokens.hash_token(token),),
    ).fetchone()
    if row is None:
        raise AppError("INVITE_INVALID")
    if row["status"] == "accepted":
        raise AppError("INVITE_USED")
    if row["status"] == "revoked":
        raise AppError("INVITE_INVALID")
    if str(row["status"]) == "expired" or int(row["expires_at"]) < int(time.time()):
        raise AppError("INVITE_EXPIRED")
    return {
        "email": row["email"],
        "role": row["role_name"],
        "tenantId": row["tenant_id"],
        "tenantName": row["tenant_name"],
        "expiresAt": row["expires_at"],
    }


def accept_invite(
    conn: sqlite3.Connection, token: str, password: str,
    display_name: str | None = None,
) -> list[dict[str, Any]]:
    """Create the invited user; returns [user view, invite view]."""
    preview = preview_invite(conn, token)
    row = conn.execute(
        "SELECT * FROM invites WHERE token_hash = ?", (tokens.hash_token(token),)
    ).fetchone()
    assert row is not None
    email = str(row["email"])
    username = email.split("@", 1)[0]
    now = int(time.time())
    user_id = "us_" + secrets.token_hex(8)
    try:
        conn.execute(
            "INSERT INTO users (tenant_id, user_id, username, display_name,"
            " email, password_hash, status, is_owner, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'active', 0, ?, ?)",
            (row["tenant_id"], user_id, username, display_name or username,
             email, hash_password(password), now, now),
        )
    except sqlite3.IntegrityError as exc:
        raise AppError("CONFLICT", details={"reason": "username_taken"}) from exc
    conn.execute(
        "UPDATE invites SET status = 'accepted', accepted_at = ? "
        "WHERE invite_id = ?", (now, row["invite_id"]),
    )
    conn.commit()
    role = conn.execute(
        "SELECT name FROM roles WHERE role_id = ?", (row["role_id"],)
    ).fetchone()
    rbac.set_roles(
        conn, tenant_id=str(row["tenant_id"]), user_id=user_id,
        role_names=[str(role[0]) if role else "member"],
        by=f"invite:{row['invite_id']}",
    )
    _audit(conn, action="invite.accept", tenant_id=str(row["tenant_id"]),
           actor=user_id, resource_id=str(row["invite_id"]),
           detail={"email": email})
    user_row = _get_user(conn, str(row["tenant_id"]), user_id)
    invite_row = conn.execute(
        "SELECT i.*, r.name AS role_name FROM invites i "
        "JOIN roles r ON r.role_id = i.role_id WHERE i.invite_id = ?",
        (row["invite_id"],),
    ).fetchone()
    assert invite_row is not None
    _ = preview  # validated before mutation
    return [_user_view(conn, user_row), _invite_view(invite_row)]


def revoke_invite(
    conn: sqlite3.Connection, tenant_id: str, invite_id: str
) -> None:
    cur = conn.execute(
        "UPDATE invites SET status = 'revoked' WHERE tenant_id = ? "
        "AND invite_id = ? AND status = 'pending'", (tenant_id, invite_id),
    )
    conn.commit()
    if not cur.rowcount:
        raise AppError("NOT_FOUND", details={"inviteId": invite_id})
    _audit(conn, action="invite.revoke", tenant_id=tenant_id,
           actor="system", resource_id=invite_id, detail={})


__all__ = [
    "accept_invite", "batch_users", "create_invite", "create_user",
    "delete_user", "get_invite_row", "import_users_csv", "list_invites",
    "list_users", "preview_invite", "reset_password", "revoke_invite",
    "unlock_login", "update_user",
]

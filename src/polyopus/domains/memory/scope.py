"""Explicit memory owner scopes for a thread (P0-05).

A user-owned thread reads exactly that user's memories. A system/ticket/channel
thread no longer passes ``owner_id=None`` (which meant "all owners"): its
accessible owners are derived from the linked ticket actor and inbound channel
actors, resolved through direct user ids or ``source_actors.linked_user_id``.
Actors without an internal user become an explicit ``system:<actor>`` scope
instead of widening the query.

The returned owner ids are the raw values stored on ``memory_atoms.owner_id``;
labels are kept for audit/manifest use (``user:<id>`` / ``system:<actor>``).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import cast


@dataclass(frozen=True)
class MemoryAccess:
    scopes: tuple[tuple[str, str], ...]
    owner_ids: tuple[str, ...]
    enabled: bool
    skipped_reason: str = ""


def _thread_row(
    conn: sqlite3.Connection, tenant_id: str, thread_id: str,
) -> sqlite3.Row | None:
    return cast(sqlite3.Row | None, conn.execute(
        "SELECT owner_id, COALESCE(agent_id, '') AS agent_id"
        " FROM threads WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone())


def _ticket_actor_id(
    conn: sqlite3.Connection, tenant_id: str, ticket_id: str,
) -> str:
    try:
        row = conn.execute(
            "SELECT actor_json FROM tickets WHERE tenant_id = ? AND ticket_id = ?",
            (tenant_id, ticket_id),
        ).fetchone()
    except sqlite3.Error:
        return ""
    if row is None or not row["actor_json"]:
        return ""
    try:
        actor = json.loads(str(row["actor_json"]))
    except (TypeError, ValueError):
        return ""
    if not isinstance(actor, dict):
        return ""
    return str(actor.get("id") or "").strip()


def _ticket_of_thread(
    conn: sqlite3.Connection, thread_id: str,
) -> str:
    try:
        from polyopus.domains.tickets import lifecycle

        return str(lifecycle.ticket_of_thread(conn, thread_id) or "")
    except Exception:  # noqa: BLE001 - plain chat/system threads have none
        return ""


def _actor_user_id(
    conn: sqlite3.Connection, tenant_id: str, actor_id: str,
) -> str:
    if not actor_id:
        return ""
    row = conn.execute(
        "SELECT 1 FROM users WHERE tenant_id = ? AND user_id = ?"
        " AND deleted_at IS NULL",
        (tenant_id, actor_id),
    ).fetchone()
    if row is not None:
        return actor_id
    try:
        mapped = conn.execute(
            "SELECT linked_user_id FROM source_actors"
            " WHERE tenant_id = ? AND actor_id = ? AND status = 'active'",
            (tenant_id, actor_id),
        ).fetchone()
    except sqlite3.Error:
        mapped = None
    linked = str(mapped["linked_user_id"] or "") if mapped is not None else ""
    if linked:
        row = conn.execute(
            "SELECT 1 FROM users WHERE tenant_id = ? AND user_id = ?"
            " AND deleted_at IS NULL",
            (tenant_id, linked),
        ).fetchone()
        if row is not None:
            return linked
    return ""


def thread_memory_scopes(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    ticket_id: str | None = None,
) -> tuple[tuple[str, str], ...]:
    """Return explicit (label, db-owner-id) pairs for this thread."""
    row = _thread_row(conn, tenant_id, thread_id)
    if row is None:
        return ()
    owner = str(row["owner_id"] or "").strip()
    if owner and owner != "system":
        return ((f"user:{owner}", owner),)

    ticket = (ticket_id or "").strip() or _ticket_of_thread(conn, thread_id)
    actor_ids: list[str] = []
    if ticket:
        actor = _ticket_actor_id(conn, tenant_id, ticket)
        if actor:
            actor_ids.append(actor)
    try:
        if ticket:
            rows = conn.execute(
                "SELECT DISTINCT actor_id FROM channel_messages"
                " WHERE tenant_id = ? AND direction = 'inbound'"
                " AND actor_id IS NOT NULL AND actor_id <> ''"
                " AND (ticket_id = ? OR thread_id = ?)",
                (tenant_id, ticket, thread_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT DISTINCT actor_id FROM channel_messages"
                " WHERE tenant_id = ? AND direction = 'inbound'"
                " AND actor_id IS NOT NULL AND actor_id <> ''"
                " AND thread_id = ?",
                (tenant_id, thread_id),
            ).fetchall()
    except sqlite3.Error:
        rows = []
    actor_ids.extend(str(item["actor_id"]) for item in rows if item["actor_id"])

    scopes: list[tuple[str, str]] = []
    seen: set[str] = set()
    for actor_id in actor_ids:
        if not actor_id or actor_id in seen:
            continue
        seen.add(actor_id)
        user_id = _actor_user_id(conn, tenant_id, actor_id)
        if user_id:
            scopes.append((f"user:{user_id}", user_id))
        else:
            scopes.append((f"system:{actor_id}", f"system:{actor_id}"))
    return tuple(scopes)


def memory_enabled_for(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str,
    agent_id: str,
) -> bool:
    """Agent-specific setting, then the user's default, then enabled."""
    try:
        row = conn.execute(
            "SELECT enabled FROM memory_settings"
            " WHERE tenant_id = ? AND user_id = ? AND agent_id = ?",
            (tenant_id, user_id, agent_id),
        ).fetchone()
        if row is None and agent_id:
            row = conn.execute(
                "SELECT enabled FROM memory_settings"
                " WHERE tenant_id = ? AND user_id = ? AND agent_id = ''",
                (tenant_id, user_id),
            ).fetchone()
    except sqlite3.Error:
        return True
    return True if row is None else bool(row["enabled"])


def memory_access(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    agent_id: str,
    ticket_id: str | None = None,
    expert_enabled: bool = True,
) -> MemoryAccess:
    """Resolve the recall owner set and whether memory recall is enabled."""
    scopes = thread_memory_scopes(
        conn, tenant_id=tenant_id, thread_id=thread_id, ticket_id=ticket_id,
    )
    if not expert_enabled:
        return MemoryAccess(scopes, (), False, "disabled")
    users = [(label, owner) for label, owner in scopes if label.startswith("user:")]
    system_owners = [
        owner for label, owner in scopes if label.startswith("system:")
    ]
    enabled_users: list[str] = []
    disabled_user = False
    for _label, owner in users:
        if memory_enabled_for(
            conn, tenant_id=tenant_id, user_id=owner, agent_id=agent_id,
        ):
            enabled_users.append(owner)
        else:
            disabled_user = True
    owners = tuple(dict.fromkeys([*enabled_users, *system_owners]))
    if owners:
        return MemoryAccess(scopes, owners, True, "")
    reason = "disabled" if disabled_user else "no_owner"
    return MemoryAccess(scopes, (), False, reason)


__all__ = [
    "MemoryAccess",
    "memory_access",
    "memory_enabled_for",
    "thread_memory_scopes",
]

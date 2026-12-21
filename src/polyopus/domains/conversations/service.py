"""Conversations use-cases: threads, turns, event tail (slice ①)."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass, field, replace
from typing import Any, cast

from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

DEFAULT_THREAD_TITLE = "新对话"


def title_from_content(content: str) -> str:
    """First meaningful line, trimmed to a sidebar-friendly length."""
    line = next(
        (part.strip() for part in content.splitlines() if part.strip()), "",
    )
    line = re.sub(r"\s+", " ", line)
    line = re.sub(r"^[#>*`~\-\s]+", "", line).strip()
    return line[:30].strip() or DEFAULT_THREAD_TITLE


def parse_settings(raw: object) -> dict[str, Any]:
    """Decode `threads.settings_json`, failing open to an empty object.

    A corrupt row must not make the thread list unreadable; the next PATCH
    overwrites it with a valid object."""
    if not raw:
        return {}
    try:
        value = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True)
class Thread:
    thread_id: str
    tenant_id: str
    owner_id: str
    title: str
    status: str
    last_message_at: int | None
    unread_count: int
    created_at: int
    agent_id: str | None = None
    agent_version_id: str | None = None
    # Chat parity fields (prototype session list/header): pinning sorts first,
    # branch_of points at the source conversation, settings carries the
    # composer chips (model/KB/connector/sub-agent/approval policy).
    pinned: bool = False
    branch_of: str | None = None
    settings: dict[str, Any] = field(default_factory=dict)
    # Session rail preview: the latest visible message, one line (list only).
    preview: str | None = None
    # Real entry source derived from channel/ticket/branch evidence (P2-12).
    source: str = "web"
    source_label: str = "网页对话"
    # ``owner`` is private; ``groups``/``all`` are explicit read-only sharing.
    visibility: str = "owner"


def _thread(row: sqlite3.Row) -> Thread:
    return Thread(
        thread_id=str(row["thread_id"]),
        tenant_id=str(row["tenant_id"]),
        owner_id=str(row["owner_id"]),
        title=str(row["title"]),
        status=str(row["status"]),
        last_message_at=row["last_message_at"],
        unread_count=int(row["unread_count"]),
        created_at=int(row["created_at"]),
        agent_id=row["agent_id"],
        agent_version_id=row["agent_version_id"],
        pinned=bool(row["pinned"]),
        branch_of=row["branch_of"],
        settings=parse_settings(row["settings_json"]),
        visibility=(
            str(row["visibility"] or "owner")
            if "visibility" in row.keys() else "owner"
        ),
    )


def _initial_settings(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str | None,
    settings: dict[str, Any] | None,
) -> dict[str, Any]:
    """Expert defaults for a fresh conversation.

    The factory is the only place that applies them, so a UI thread, a
    channel thread and a team room start from the same capability set.
    An explicit key (including an empty list) is a session-level override.
    """
    initial = dict(settings or {})
    if not agent_id or "subagentIds" in initial:
        return initial
    from polyopus.domains.subagents import service as subagent_svc

    defaults = [
        row["subagentId"]
        for row in subagent_svc.list_subagents(
            conn, tenant_id=tenant_id, agent_id=agent_id
        )
        if row["enabled"]
    ][:50]
    if defaults:
        initial["subagentIds"] = defaults
    return initial


def _ensure_settings_access(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    owner_id: str,
    agent_id: str | None,
    settings: dict[str, Any],
) -> None:
    """A session may only bind resources its owner can already reach."""
    from polyopus.domains.connectors import service as connector_service
    from polyopus.domains.knowledge import service as knowledge_service
    from polyopus.domains.subagents import service as subagent_service

    kb_ids = settings.get("kbIds")
    if isinstance(kb_ids, list):
        for kb_id in kb_ids:
            knowledge_service.ensure_access(
                conn, str(kb_id), tenant_id=tenant_id, user_id=owner_id,
            )
    connector_ids = settings.get("connectorIds")
    if isinstance(connector_ids, list):
        for connector_id in connector_ids:
            connector_service.ensure_access(
                conn, tenant_id=tenant_id, instance_id=str(connector_id),
                user_id=owner_id,
            )
    subagent_ids = settings.get("subagentIds")
    if isinstance(subagent_ids, list) and subagent_ids:
        if not agent_id:
            raise AppError(
                "NOT_FOUND", details={"subagentId": str(subagent_ids[0])},
            )
        for subagent_id in subagent_ids:
            subagent_service.get_subagent(
                conn, tenant_id=tenant_id, agent_id=agent_id,
                subagent_id=str(subagent_id),
            )


def create_thread(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    owner_id: str,
    title: str = "新对话",
    agent_id: str | None = None,
    settings: dict[str, Any] | None = None,
    branch_of: str | None = None,
    agent_version_id: str | None = None,
    viewer_id: str | None = None,
    commit: bool = True,
) -> Thread:
    """The only thread factory (CAP-06).

    ``owner_id`` stays the execution identity (channels pass ``system``);
    entry-specific choices arrive through ``settings`` and never by inserting
    rows into ``threads`` from another module.
    """
    thread_id = "th_" + secrets.token_hex(12)
    now = int(time.time())
    version_id = None
    initial_settings = _initial_settings(
        conn, tenant_id=tenant_id, agent_id=agent_id, settings=settings,
    )
    if agent_id:
        from polyopus.domains.agents import service as agent_svc

        if viewer_id is not None:
            agent_svc.ensure_access(
                conn, tenant_id=tenant_id, agent_id=agent_id,
                user_id=viewer_id, write=False,
            )
        else:
            agent_svc.get_agent(conn, tenant_id=tenant_id, agent_id=agent_id)
        if agent_version_id:
            row = conn.execute(
                "SELECT id FROM agent_versions WHERE tenant_id = ?"
                " AND agent_id = ? AND CAST(id AS TEXT) = ?",
                (tenant_id, agent_id, agent_version_id),
            ).fetchone()
            if row is None:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "agentVersionId"},
                )
            version_id = str(row[0])
        else:
            version_id = agent_svc.pin_version(
                conn, tenant_id=tenant_id, agent_id=agent_id
            )
    elif agent_version_id:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "agentVersionId"},
        )
    if viewer_id is not None:
        _ensure_settings_access(
            conn, tenant_id=tenant_id, owner_id=viewer_id,
            agent_id=agent_id, settings=initial_settings,
        )
    conn.execute(
        """
        INSERT INTO threads
          (tenant_id, thread_id, owner_id, agent_id, agent_version_id, title,
           status, pinned, branch_of, settings_json, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, 'active', 0, ?, ?, ?, ?)
        """,
        (
            tenant_id, thread_id, owner_id, agent_id, version_id, title,
            branch_of, json.dumps(initial_settings, ensure_ascii=False), now, now,
        ),
    )
    if commit:
        conn.commit()
    return get_thread(conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=thread_id)


def update_thread(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    title: str | None = None,
    pinned: bool | None = None,
    settings: dict[str, Any] | None = None,
    viewer_id: str | None = None,
) -> Thread:
    """Rename / pin / replace composer settings for one session.

    Only fields present in the request change; `settings` is a full
    replacement, which is what the composer's toggle handlers send (they
    always hold the whole object)."""
    current = get_thread(
        conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=thread_id
    )
    updates: list[str] = []
    params: list[object] = []
    if title is not None:
        clean = title.strip()
        if not clean:
            raise AppError(
                "VALIDATION_FAILED", details={"fields": {"title": "required"}}
            )
        updates.append("title = ?")
        params.append(clean[:200])
    if pinned is not None:
        updates.append("pinned = ?")
        params.append(1 if pinned else 0)
    if settings is not None:
        merged = {**current.settings, **settings}
        if viewer_id is not None:
            _ensure_settings_access(
                conn, tenant_id=tenant_id, owner_id=viewer_id,
                agent_id=current.agent_id, settings=merged,
            )
        updates.append("settings_json = ?")
        params.append(json.dumps(merged, ensure_ascii=False))
    if updates:
        updates.append("updated_at = ?")
        params.append(int(time.time()))
        params.append(thread_id)
        conn.execute(
            f"UPDATE threads SET {', '.join(updates)} WHERE thread_id = ?", params
        )
        conn.commit()
    return get_thread(
        conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=thread_id
    )


def _purge_thread_content(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
) -> dict[str, int]:
    """Permanently remove a thread's transcript and execution rows.

    Usage ledger, audit log and artifact rows stay: cost reporting and the
    workspace file list must survive "delete + compact". Returns row counts
    for the audit detail."""
    turn_ids = [
        str(row[0])
        for row in conn.execute(
            "SELECT turn_id FROM turns WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        )
    ]
    counts: dict[str, int] = {}
    if turn_ids:
        marks = ",".join("?" for _ in turn_ids)
        run_ids = [
            str(row[0])
            for row in conn.execute(
                f"SELECT run_id FROM runs WHERE turn_id IN ({marks})", turn_ids,
            )
        ]
        if run_ids:
            run_marks = ",".join("?" for _ in run_ids)
            counts["steps"] = conn.execute(
                f"DELETE FROM steps WHERE run_id IN ({run_marks})", run_ids,
            ).rowcount
        for table, column in (
            ("tool_calls", "turn_id"),
            ("attentions", "turn_id"),
            ("subagent_runs", "parent_turn_id"),
            ("runs", "turn_id"),
        ):
            counts[table] = conn.execute(
                f"DELETE FROM {table} WHERE {column} IN ({marks})", turn_ids,
            ).rowcount
    counts["messages"] = conn.execute(
        "DELETE FROM messages WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).rowcount
    counts["turns"] = conn.execute(
        "DELETE FROM turns WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).rowcount
    counts["events"] = conn.execute(
        "DELETE FROM events WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).rowcount
    for table in ("subscriptions", "channel_messages"):
        column = "event_thread_id" if table == "subscriptions" else "thread_id"
        counts[table] = conn.execute(
            f"DELETE FROM {table} WHERE tenant_id = ? AND {column} = ?",
            (tenant_id, thread_id),
        ).rowcount
    return counts


def delete_thread(
    conn: sqlite3.Connection, *, tenant_id: str, owner_id: str, thread_id: str,
    compact: bool = False,
) -> dict[str, Any]:
    """Soft-delete by default; `compact` also purges content and VACUUMs.

    Plain delete keeps the row, messages and events for audit/replay; list and
    get filter `deleted_at`. Compact is the explicit "delete and tidy" path:
    transcript/execution rows are removed and SQLite reclaims the pages."""
    get_thread(conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=thread_id)
    now = int(time.time())
    conn.execute(
        "UPDATE threads SET status = 'deleted', deleted_at = ?, updated_at = ? "
        "WHERE thread_id = ?",
        (now, now, thread_id),
    )
    result: dict[str, Any] = {"ok": True, "threadId": thread_id, "compact": compact}
    if not compact:
        conn.commit()
        return result

    counts = _purge_thread_content(conn, tenant_id=tenant_id, thread_id=thread_id)
    conn.commit()
    vacuumed = True
    try:
        conn.execute("VACUUM")
    except sqlite3.Error:
        # Another writer can hold the lock; the purge is already committed.
        vacuumed = False
    conn.execute(
        "UPDATE threads SET settings_json = '{}' WHERE thread_id = ?", (thread_id,),
    )
    conn.commit()
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=tenant_id, action="thread.delete.compact", result="ok",
        actor_id=owner_id, resource_type="thread", resource_id=thread_id,
        detail={"rows": counts, "vacuumed": vacuumed},
    )
    conn.commit()
    result["purged"] = counts
    result["vacuumed"] = vacuumed
    return result


def branch_thread(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    title: str | None = None,
    up_to_message_id: str | None = None,
) -> Thread:
    """Fork a conversation: same expert/version/settings, copied messages.

    The copy keeps message order and roles but drops `turn_id` (turns belong
    to the original execution); a branch is a fresh start that still shows
    the context it forked from."""
    source = get_thread(
        conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=thread_id
    )
    suffix = "（分支）"
    base = (title or source.title or "新对话").strip()
    clone = create_thread(
        conn,
        tenant_id=tenant_id,
        owner_id=owner_id,
        title=(base if base.endswith(suffix) else base + suffix)[:200],
        agent_id=source.agent_id,
        settings=source.settings,
        branch_of=source.thread_id,
    )
    limit_seq: int | None = None
    if up_to_message_id:
        anchor = conn.execute(
            "SELECT seq FROM messages WHERE thread_id = ? AND message_id = ? "
            "AND deleted_at IS NULL",
            (source.thread_id, up_to_message_id),
        ).fetchone()
        if anchor is None:
            raise AppError("MESSAGE_NOT_FOUND", details={
                "messageId": up_to_message_id
            })
        limit_seq = int(anchor["seq"])
    rows = conn.execute(
        "SELECT role, content, status, seq, created_at FROM messages "
        "WHERE thread_id = ? AND deleted_at IS NULL "
        "AND (? IS NULL OR seq <= ?) ORDER BY seq",
        (source.thread_id, limit_seq, limit_seq),
    ).fetchall()
    if rows:
        now = int(time.time())
        for row in rows:
            conn.execute(
                """
                INSERT INTO messages
                  (tenant_id, message_id, thread_id, turn_id, role, content,
                   status, seq, created_at, updated_at)
                VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tenant_id, "msg_" + secrets.token_hex(8), clone.thread_id,
                    row["role"], row["content"], row["status"], row["seq"],
                    row["created_at"], now,
                ),
            )
        conn.execute(
            "UPDATE threads SET last_message_at = ?, updated_at = ? WHERE thread_id = ?",
            (now, now, clone.thread_id),
        )
        conn.commit()
    return get_thread(
        conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=clone.thread_id
    )


def list_trace(
    conn: sqlite3.Connection, *, thread_id: str, limit: int = 200
) -> list[dict[str, object]]:
    """Conversation trace for the Dock.

    Deltas and reasoning chunks are intentionally excluded: replaying 600
    token events hides the meaningful turn/tool/approval records. Messages
    are merged in as synthetic records so a branched or pre-upgrade thread
    still shows what the user and assistant said even when no event exists.
    """
    cap = max(1, min(limit, 500))
    event_rows = conn.execute(
        "SELECT seq, type, ts, turn_id, run_id, payload_json FROM events "
        "WHERE thread_id = ? AND type NOT IN "
        "('message.delta', 'message.reasoning') "
        "ORDER BY seq DESC LIMIT ?",
        (thread_id, cap),
    ).fetchall()
    events: list[dict[str, object]] = []
    for row in reversed(event_rows):
        try:
            payload = json.loads(str(row["payload_json"]))
        except ValueError:
            payload = {}
        events.append({
            "seq": int(row["seq"]),
            "type": str(row["type"]),
            "ts": int(row["ts"]),
            "turnId": row["turn_id"],
            "runId": row["run_id"],
            "payload": payload if isinstance(payload, dict) else {},
        })

    completed_turns = {
        str(item["turnId"]) for item in events
        if item["type"] == "message.completed" and item["turnId"]
    }
    message_rows = conn.execute(
        "SELECT id, message_id, turn_id, role, content, created_at FROM messages "
        "WHERE thread_id = ? AND deleted_at IS NULL "
        "AND role IN ('user', 'assistant') AND content <> '' ORDER BY seq",
        (thread_id,),
    ).fetchall()
    synthetic: list[dict[str, object]] = []
    for row in message_rows:
        role = str(row["role"])
        turn_id = row["turn_id"]
        if role == "assistant" and turn_id and str(turn_id) in completed_turns:
            continue
        synthetic.append({
            "seq": -int(row["id"]),
            "type": "message.user" if role == "user" else "message.assistant",
            "ts": int(row["created_at"]),
            "turnId": turn_id,
            "runId": None,
            "payload": {
                "message_id": row["message_id"],
                "content": row["content"],
                "synthetic": True,
            },
        })

    merged = events + synthetic
    merged.sort(key=lambda item: (int(str(item["ts"])), int(str(item["seq"]))))
    return merged[-cap:]


def get_thread(
    conn: sqlite3.Connection, *, tenant_id: str, owner_id: str, thread_id: str
) -> Thread:
    row = conn.execute(
        "SELECT * FROM threads WHERE tenant_id = ? AND thread_id = ? "
        "AND owner_id = ? AND deleted_at IS NULL",
        (tenant_id, thread_id, owner_id),
    ).fetchone()
    if row is None:
        # private by default: no existence leak
        raise AppError("NOT_FOUND", details={"reason": "hidden"})
    return _thread(row)


def ensure_access(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    user_id: str,
    write: bool = False,
) -> sqlite3.Row:
    """Owner edits; shared conversations (all/user/group grants) are read-only."""
    row = conn.execute(
        "SELECT * FROM threads WHERE tenant_id = ? AND thread_id = ? "
        "AND deleted_at IS NULL",
        (tenant_id, thread_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"reason": "hidden"})
    owner = str(row["owner_id"] or "")
    if write:
        allowed = owner == user_id
    else:
        visibility = (
            str(row["visibility"] or "owner")
            if "visibility" in row.keys() else "owner"
        )
        allowed = owner == user_id or visibility == "all"
        if not allowed:
            from polyopus.domains.identity import grants as grant_service

            allowed = grant_service.has_view(
                conn, tenant_id=tenant_id, resource_type="thread",
                resource_key=thread_id, user_id=user_id,
            )
    if not allowed:
        raise AppError("NOT_FOUND", details={"reason": "hidden"})
    return cast(sqlite3.Row, row)


def get_thread_for_viewer(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    viewer_id: str,
) -> Thread:
    row = ensure_access(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        user_id=viewer_id, write=False,
    )
    return _thread(row)


def mark_thread_read(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    user_id: str,
) -> Thread:
    """Idempotently clear the unread counter for a visible thread (CHAT-016)."""
    ensure_access(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        user_id=user_id, write=False,
    )
    now = int(time.time())
    conn.execute(
        "UPDATE threads SET unread_count = 0, updated_at = ?"
        " WHERE tenant_id = ? AND thread_id = ?",
        (now, tenant_id, thread_id),
    )
    conn.commit()
    return get_thread_for_viewer(
        conn, tenant_id=tenant_id, thread_id=thread_id, viewer_id=user_id,
    )


PREVIEW_CHARS = 120


def _preview_of(content: str) -> str:
    """One plain-text line for the session rail: Markdown marks are stripped
    so a heading or bold text reads as words, not as `##` / `**`."""
    text = content.replace("```", " ")
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*>\s?", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*\|?[\s:|-]+\|?\s*$", "", text, flags=re.MULTILINE)
    for mark in ("**", "__", "`", "|"):
        text = text.replace(mark, " ")
    return " ".join(text.split())[:PREVIEW_CHARS]


_CHANNEL_SOURCE_LABELS = {
    "feishu": "飞书",
    "dingtalk": "钉钉",
    "wecom": "企业微信",
    "telegram": "Telegram",
    "discord": "Discord",
}


def _thread_sources(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    threads: list[Thread],
) -> dict[str, tuple[str, str]]:
    """Derive real entry sources for listed threads (P2-12).

    Channel messages own the thread link, ticket execution threads are linked
    through timeline_events, branches carry an explicit marker, and ordinary
    user-created conversations are web sessions.
    """
    ids = [thread.thread_id for thread in threads]
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    found: dict[str, tuple[str, str]] = {}

    channel_rows = conn.execute(
        "SELECT cm.thread_id, c.kind, c.display_name"
        " FROM channel_messages cm"
        " JOIN channels c ON c.tenant_id = cm.tenant_id"
        "   AND c.channel_id = cm.channel_id"
        f" WHERE cm.tenant_id = ? AND cm.thread_id IN ({marks})"
        " ORDER BY cm.id DESC",
        (tenant_id, *ids),
    ).fetchall()
    for row in channel_rows:
        thread_id = str(row["thread_id"] or "")
        if not thread_id or thread_id in found:
            continue
        kind = str(row["kind"] or "channel")
        name = str(row["display_name"] or "").strip()
        kind_label = _CHANNEL_SOURCE_LABELS.get(kind, kind)
        label = f"{kind_label} · {name}" if name else kind_label
        found[thread_id] = ("channel", label)

    ticket_rows = conn.execute(
        "SELECT json_extract(te.payload_json, '$.thread_id') AS thread_id,"
        " s.name AS source_name, s.kind AS source_kind"
        " FROM timeline_events te"
        " JOIN tickets t ON t.tenant_id = te.tenant_id"
        "   AND t.ticket_id = te.ticket_id"
        " LEFT JOIN sources s ON s.tenant_id = t.tenant_id"
        "   AND s.source_id = t.source_id"
        " WHERE te.tenant_id = ? AND te.kind = 'execution_thread'"
        f"   AND json_extract(te.payload_json, '$.thread_id') IN ({marks})"
        " ORDER BY te.id DESC",
        (tenant_id, *ids),
    ).fetchall()
    for row in ticket_rows:
        thread_id = str(row["thread_id"] or "")
        if not thread_id or thread_id in found:
            continue
        source_name = str(row["source_name"] or "").strip()
        source_kind = str(row["source_kind"] or "").strip()
        if source_name:
            label = f"任务 · {source_name}"
        elif source_kind == "schedule":
            label = "定时任务"
        else:
            label = "任务工单"
        found[thread_id] = ("ticket", label)

    for thread in threads:
        if thread.thread_id in found:
            continue
        if thread.branch_of:
            found[thread.thread_id] = ("branch", "会话分支")
        elif thread.owner_id == "system":
            found[thread.thread_id] = ("system", "系统任务")
        else:
            found[thread.thread_id] = ("web", "网页对话")
    return found


def list_threads(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    owner_id: str,
    viewer_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[Thread]:
    viewer = viewer_id or owner_id
    rows = conn.execute(
        "SELECT t.thread_id, t.tenant_id, t.owner_id, t.agent_id,"
        " t.agent_version_id, t.title, t.status, t.pinned, t.branch_of,"
        " t.last_message_at, t.unread_count, t.created_at, t.settings_json,"
        " t.visibility"
        " FROM threads t WHERE t.tenant_id = ? AND t.deleted_at IS NULL "
        "AND (t.owner_id = ? OR t.visibility = 'all' OR EXISTS ("
        "  SELECT 1 FROM resource_grants g"
        "  WHERE g.tenant_id = t.tenant_id AND g.resource_type = 'thread'"
        "    AND g.resource_key = t.thread_id AND g.permission = 'view'"
        "    AND g.effect = 'allow'"
        "    AND (g.expires_at IS NULL OR g.expires_at > ?)"
        "    AND ((g.principal_type = 'user' AND g.principal_id = ?)"
        "      OR (g.principal_type = 'group' AND EXISTS ("
        "        SELECT 1 FROM group_members gm"
        "        WHERE gm.group_id = g.principal_id AND gm.user_id = ?))))) "
        "ORDER BY t.pinned DESC, COALESCE(t.last_message_at, t.created_at) DESC "
        "LIMIT ? OFFSET ?",
        (
            tenant_id, viewer, int(time.time()), viewer, viewer,
            max(1, min(limit, 200)), max(0, offset),
        ),
    ).fetchall()
    threads = [_thread(r) for r in rows]
    if not threads:
        return threads
    ids = [thread.thread_id for thread in threads]
    placeholders = ",".join("?" for _ in ids)
    previews = {
        str(row["thread_id"]): _preview_of(str(row["content"]))
        for row in conn.execute(
            "SELECT thread_id, content FROM ("
            "  SELECT thread_id, content, ROW_NUMBER() OVER ("
            "    PARTITION BY thread_id ORDER BY seq DESC) AS rn"
            f"  FROM messages WHERE thread_id IN ({placeholders})"
            "    AND role IN ('user', 'assistant') AND content != '')"
            " WHERE rn = 1",
            ids,
        ).fetchall()
    }
    sources = _thread_sources(conn, tenant_id=tenant_id, threads=threads)
    return [
        replace(
            thread,
            preview=previews.get(thread.thread_id) or None,
            source=sources[thread.thread_id][0],
            source_label=sources[thread.thread_id][1],
        )
        for thread in threads
    ]


def post_turn(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    content: str,
    idempotency_key: str | None = None,
    system_thread_ok: bool = False,
    status: str = "queued",
    quota_user_id: str | None = None,
    mode: str = "act",
    attachments: list[str] | None = None,
) -> tuple[str, str]:
    """Append a user message + queued turn. Returns (turn_id, message_id).

    `system_thread_ok` lets a human write into a system-owned thread (a
    ticket execution thread — V05-11 human resume); everything else keeps
    the private-by-default ownership check."""
    if system_thread_ok:
        row = conn.execute(
            "SELECT thread_id, agent_id FROM threads WHERE tenant_id = ?"
            " AND thread_id = ? AND owner_id = 'system' AND deleted_at IS NULL",
            (tenant_id, thread_id),
        ).fetchone()
        if row is None:
            raise AppError("NOT_FOUND", details={"reason": "hidden"})
        agent_id = str(row["agent_id"]) if row["agent_id"] else None
    else:
        thread_view = get_thread(
            conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=thread_id,
        )
        agent_id = thread_view.agent_id
    attachment_ids = [str(item) for item in (attachments or []) if str(item).strip()]
    if not content.strip() and not attachment_ids:
        raise AppError("VALIDATION_FAILED", details={"fields": {"content": "required"}})
    if mode not in ("act", "ask", "plan"):
        raise AppError("VALIDATION_FAILED", details={"fields": {"mode": "act|ask|plan"}})

    now = int(time.time())
    if idempotency_key:
        scoped = f"{tenant_id}:{thread_id}:{idempotency_key}"
        message_id = "msg_" + hashlib.sha256(scoped.encode("utf-8")).hexdigest()[:16]
        existing = conn.execute(
            "SELECT turn_id FROM messages WHERE message_id = ?"
            " AND tenant_id = ? AND thread_id = ?",
            (message_id, tenant_id, thread_id),
        ).fetchone()
        if existing and existing[0]:
            return str(existing[0]), message_id
    else:
        message_id = "msg_" + secrets.token_hex(8)

    turn_id = "tu_" + secrets.token_hex(10)
    msg_seq = int(
        conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages WHERE thread_id = ?", (thread_id,)
        ).fetchone()[0]
    )
    turn_seq = int(
        conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM turns WHERE thread_id = ?", (thread_id,)
        ).fetchone()[0]
    )
    # ADR-012: a turn on a ticket execution thread carries the back-reference.
    # Without it the engine cannot see the mandate/source (V05-12 scope gate,
    # V05-16 source-scoped auto-approve).
    ticket_row = conn.execute(
        "SELECT ticket_id FROM timeline_events WHERE kind = 'execution_thread' "
        "AND json_extract(payload_json, '$.thread_id') = ? "
        "ORDER BY id DESC LIMIT 1",
        (thread_id,),
    ).fetchone()
    ticket_id = str(ticket_row[0]) if ticket_row is not None and ticket_row[0] else None

    quota_violation = None
    quota_subject_for_error: str | None = None
    try:
        with transaction(conn):
            from polyopus.domains.usage import quota as quota_svc

            quota_subject = quota_user_id
            if quota_subject is None and owner_id != "system":
                quota_subject = owner_id
            violation = quota_svc.check(
                conn, tenant_id=tenant_id, user_id=quota_subject,
                agent_id=agent_id,
                model=quota_svc.default_model(conn, tenant_id=tenant_id),
            )
            if violation is not None:
                quota_violation = violation
                quota_subject_for_error = quota_subject
                code = (
                    "EXPERT_ACCESS_DENIED" if violation.denied
                    else "QUOTA_EXCEEDED"
                )
                raise AppError(code, details=violation.details())
            from polyopus.domains.conversations import attachments as attachments_svc

            attachment_blocks = attachments_svc.bind_attachments(
                conn,
                tenant_id=tenant_id,
                thread_id=thread_id,
                message_id=message_id,
                turn_id=turn_id,
                attachment_ids=attachment_ids,
            )
            content_json = (
                json.dumps(attachment_blocks, ensure_ascii=False)
                if attachment_blocks else None
            )
            conn.execute(
                """
                INSERT INTO messages
                  (tenant_id, message_id, thread_id, turn_id, role, content,
                   content_json, status, seq, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'user', ?, ?, 'completed', ?, ?, ?)
                """,
                (tenant_id, message_id, thread_id, turn_id, content,
                 content_json, msg_seq, now, now),
            )
            title_row = conn.execute(
                "SELECT title FROM threads WHERE tenant_id = ? AND thread_id = ?",
                (tenant_id, thread_id),
            ).fetchone()
            first_user_message = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE thread_id = ?"
                " AND role = 'user' AND deleted_at IS NULL",
                (thread_id,),
            ).fetchone()[0] == 1
            if (
                title_row is not None
                and first_user_message
                and str(title_row["title"] or "").strip() in ("", DEFAULT_THREAD_TITLE)
            ):
                title_source = content
                if not title_source.strip() and attachment_blocks:
                    title_source = str(
                        attachment_blocks[0].get("name") or attachment_blocks[0].get("filename") or "",
                    )
                conn.execute(
                    "UPDATE threads SET title = ? WHERE tenant_id = ? AND thread_id = ?",
                    (title_from_content(title_source), tenant_id, thread_id),
                )
            conn.execute(
                """
                INSERT INTO turns
                  (tenant_id, turn_id, thread_id, user_message_id, status, mode, seq,
                   ticket_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (tenant_id, turn_id, thread_id, message_id, status, mode, turn_seq,
                 ticket_id, now, now),
            )
            conn.execute(
                "UPDATE threads SET last_message_at = ?, updated_at = ? WHERE thread_id = ?",
                (now, now, thread_id),
            )
    except sqlite3.IntegrityError:
        row = conn.execute(
            "SELECT turn_id FROM messages WHERE message_id = ?"
            " AND tenant_id = ? AND thread_id = ?",
            (message_id, tenant_id, thread_id),
        ).fetchone()
        if row and row[0]:
            return str(row[0]), message_id
        raise AppError("CONFLICT") from None
    except AppError:
        if quota_violation is not None and quota_subject_for_error:
            from polyopus.domains.notifications import service as notifications

            notifications.notify(
                conn, tenant_id=tenant_id, user_id=quota_subject_for_error,
                kind="system",
                title=("专家调用受限" if quota_violation.denied else "配额已超限"),
                body=(f"{quota_violation.scope}/{quota_violation.metric} 已用 "
                      f"{quota_violation.used} >= 上限 {quota_violation.limit}"),
                link="/usage",
                dedupe_key=(f"quota:{quota_violation.scope}:{quota_violation.metric}:"
                            f"{quota_violation.window}:{quota_violation.limit}"),
            )
        raise

    queued_payload: dict[str, object] = {
        "turn_id": turn_id, "delivery": "auto", "input_ref": message_id,
        "mode": mode,
    }
    if attachment_ids:
        queued_payload["attachments"] = attachment_ids
    store.append(
        thread_id,
        "turn.queued",
        queued_payload,
        tenant_id=tenant_id,
        turn_id=turn_id,
    )
    return turn_id, message_id


def _turn_for_owner(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    turn_id: str,
) -> sqlite3.Row:
    get_thread(
        conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=thread_id
    )
    row = conn.execute(
        "SELECT * FROM turns WHERE thread_id = ? AND turn_id = ?",
        (thread_id, turn_id),
    ).fetchone()
    if row is None:
        raise AppError("TURN_NOT_FOUND", details={"turnId": turn_id})
    return cast(sqlite3.Row, row)


def stop_turn(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    turn_id: str,
) -> str:
    """Human stop for one turn.

    Queued turns cancel immediately; a streaming turn is flagged and the
    engine aborts on its next delta check; a turn parked on approval is
    cancelled here (no worker is running to observe the flag)."""
    row = _turn_for_owner(
        conn, tenant_id=tenant_id, owner_id=owner_id,
        thread_id=thread_id, turn_id=turn_id,
    )
    status = str(row["status"])
    now = int(time.time())
    if status in ("queued", "picking"):
        conn.execute(
            "UPDATE turns SET status = 'cancelled', updated_at = ? WHERE turn_id = ?",
            (now, turn_id),
        )
        conn.commit()
        store.append(
            thread_id, "turn.finished",
            {"turn_id": turn_id, "status": "cancelled", "duration_ms": 0,
             "finish_reason": "cancelled"},
            tenant_id=tenant_id, turn_id=turn_id,
        )
        return "cancelled"
    if status == "running":
        conn.execute(
            "UPDATE turns SET status = 'cancel_requested', updated_at = ? "
            "WHERE turn_id = ?",
            (now, turn_id),
        )
        conn.commit()
        store.append(
            thread_id, "turn.cancel_requested",
            {"turn_id": turn_id, "by": owner_id},
            tenant_id=tenant_id, turn_id=turn_id,
        )
        return "cancelling"
    if status == "waiting_approval":
        conn.execute(
            "UPDATE turns SET status = 'cancelled', updated_at = ? WHERE turn_id = ?",
            (now, turn_id),
        )
        conn.execute(
            "UPDATE runs SET status = 'cancelled', finished_at = ?, "
            "lease_owner = NULL, lease_until = NULL WHERE turn_id = ? "
            "AND status IN ('leased', 'running', 'waiting')",
            (now, turn_id),
        )
        conn.execute(
            "UPDATE approvals SET status = 'expired', resolved_at = ? "
            "WHERE turn_id = ? AND status = 'pending'",
            (now, turn_id),
        )
        pending = conn.execute(
            "SELECT attention_id FROM attentions WHERE turn_id = ? "
            "AND status = 'pending'",
            (turn_id,),
        ).fetchall()
        for attention in pending:
            conn.execute(
                "UPDATE attentions SET status = 'resolved', resolved_at = ? "
                "WHERE attention_id = ?",
                (now, attention["attention_id"]),
            )
            store.append(
                thread_id, "approval.resolved",
                {"attention_id": attention["attention_id"],
                 "decision": "cancelled"},
                tenant_id=tenant_id, turn_id=turn_id,
            )
        conn.commit()
        store.append(
            thread_id, "turn.finished",
            {"turn_id": turn_id, "status": "cancelled", "duration_ms": 0,
             "finish_reason": "cancelled"},
            tenant_id=tenant_id, turn_id=turn_id,
        )
        return "cancelled"
    return status


def requeue_turn(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    turn_id: str,
    content: str | None = None,
) -> str:
    """Regenerate / edit-and-resend the latest turn.

    The user message is updated in place (edit) or kept (regenerate); the old
    assistant rows are soft-deleted so the next run reconstructs history
    without the answer being replaced. The turn goes back to `queued` and the
    worker picks it up as attempt 2."""
    row = _turn_for_owner(
        conn, tenant_id=tenant_id, owner_id=owner_id,
        thread_id=thread_id, turn_id=turn_id,
    )
    if str(row["status"]) in ("queued", "picking", "running", "waiting_approval"):
        raise AppError(
            "CONFLICT", details={"reason": "turn_active", "turnId": turn_id}
        )
    latest = conn.execute(
        "SELECT turn_id FROM turns WHERE thread_id = ? ORDER BY seq DESC LIMIT 1",
        (thread_id,),
    ).fetchone()
    if latest is None or str(latest[0]) != turn_id:
        raise AppError(
            "CONFLICT", details={"reason": "not_latest_turn", "turnId": turn_id}
        )
    active_run = conn.execute(
        "SELECT 1 FROM runs WHERE turn_id = ? AND status IN "
        "('leased', 'running', 'waiting') LIMIT 1",
        (turn_id,),
    ).fetchone()
    if active_run is not None:
        raise AppError(
            "CONFLICT", details={"reason": "run_active", "turnId": turn_id}
        )
    now = int(time.time())
    if content is not None:
        clean = content.strip()
        if not clean:
            raise AppError(
                "VALIDATION_FAILED", details={"fields": {"content": "required"}}
            )
        cur = conn.execute(
            "UPDATE messages SET content = ?, updated_at = ? "
            "WHERE turn_id = ? AND role = 'user' AND deleted_at IS NULL",
            (clean, now, turn_id),
        )
        if cur.rowcount == 0:
            raise AppError("MESSAGE_NOT_FOUND", details={"turnId": turn_id})
    conn.execute(
        "UPDATE messages SET deleted_at = ?, updated_at = ? "
        "WHERE turn_id = ? AND role = 'assistant' AND deleted_at IS NULL",
        (now, now, turn_id),
    )
    conn.execute(
        "UPDATE turns SET status = 'queued', updated_at = ? WHERE turn_id = ?",
        (now, turn_id),
    )
    conn.commit()
    store.append(
        thread_id,
        "turn.requeued",
        {"turn_id": turn_id, "by": owner_id,
         "reason": "edit" if content is not None else "regenerate"},
        tenant_id=tenant_id, turn_id=turn_id,
    )
    return turn_id


def list_messages(
    conn: sqlite3.Connection, *, thread_id: str, limit: int = 100,
    tenant_id: str | None = None,
) -> list[dict[str, object]]:
    rows = conn.execute(
        "SELECT message_id, turn_id, role, content, content_json, status, seq,"
        " created_at FROM messages "
        "WHERE thread_id = ? AND deleted_at IS NULL ORDER BY seq LIMIT ?",
        (thread_id, limit),
    ).fetchall()
    tenant = tenant_id
    if not tenant:
        thread_row = conn.execute(
            "SELECT tenant_id FROM threads WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        tenant = str(thread_row["tenant_id"]) if thread_row is not None else ""
    used_by_turn: dict[str, list[dict[str, Any]]] = {}
    if tenant:
        from polyopus.domains.skills import usage as skill_usage

        used_by_turn = skill_usage.for_thread(
            conn, tenant_id=tenant, thread_id=thread_id,
        )
    out: list[dict[str, object]] = []
    for row in rows:
        blocks: list[object] = []
        if row["content_json"]:
            try:
                parsed = json.loads(str(row["content_json"]))
            except ValueError:
                parsed = []
            if isinstance(parsed, list):
                blocks = parsed
        turn_id = str(row["turn_id"] or "")
        used_skills = (
            used_by_turn.get(turn_id, []) if row["role"] == "assistant" else []
        )
        out.append({
            "messageId": row["message_id"],
            "turnId": row["turn_id"],
            "role": row["role"],
            "content": row["content"],
            "blocks": blocks,
            "usedSkills": used_skills,
            "status": row["status"],
            "seq": row["seq"],
            "createdAt": row["created_at"],
        })
    return out

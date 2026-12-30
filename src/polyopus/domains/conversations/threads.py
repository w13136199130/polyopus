"""Conversation thread lifecycle, visibility and listing."""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError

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


def _content_blocks(raw: object) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    return parsed if isinstance(parsed, list) else []


def _block_attachment_id(block: object) -> str:
    if not isinstance(block, dict) or block.get("type") != "file":
        return ""
    return str(block.get("attachmentId") or block.get("fileId") or "").strip()


def _rewrite_branch_blocks(
    raw: object,
    attachment_map: dict[str, str],
    invalid: dict[str, str],
) -> object:
    """Point copied file blocks at cloned attachments; mark broken refs."""
    blocks = _content_blocks(raw)
    if not blocks:
        return raw
    changed = False
    rewritten: list[Any] = []
    for block in blocks:
        old_id = _block_attachment_id(block)
        if not old_id or not isinstance(block, dict):
            rewritten.append(block)
            continue
        new_id = attachment_map.get(old_id)
        if new_id:
            item = dict(block)
            item["attachmentId"] = new_id
            item["fileId"] = new_id
            item["sourceAttachmentId"] = old_id
            for key in ("url", "displayUrl"):
                value = item.get(key)
                if isinstance(value, str):
                    item[key] = value.replace(old_id, new_id)
            item.pop("missing", None)
            item.pop("missingReason", None)
            rewritten.append(item)
            changed = True
            continue
        if old_id in invalid:
            item = dict(block)
            item["missing"] = True
            item["missingReason"] = invalid[old_id]
            rewritten.append(item)
            changed = True
        else:
            rewritten.append(block)
    if not changed:
        return raw
    return json.dumps(rewritten, ensure_ascii=False)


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
    # P1-07: snapshot/attachment/evidence lineage plus explicit loss warnings.
    branch_meta: dict[str, Any] = field(default_factory=dict)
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
        branch_meta=parse_settings(
            row["branch_meta_json"]
            if "branch_meta_json" in row.keys() else "{}"
        ),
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
    status: str | None = None,
    settings: dict[str, Any] | None = None,
    viewer_id: str | None = None,
) -> Thread:
    """Rename / pin / archive / replace composer settings for one session.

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
    if status is not None:
        if status not in ("active", "archived"):
            raise AppError(
                "VALIDATION_FAILED", details={"fields": {"status": "active|archived"}}
            )
        updates.append("status = ?")
        params.append(status)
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


def upgrade_thread_agent_version(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    by: str | None = None,
) -> Thread:
    """D-12: explicitly move a conversation to the latest published version.

    Existing turns keep their own `turns.agent_version_id` snapshot; only
    future turns see the new version. Repeating when already current is a
    no-op (no update, no audit row). A draft-only agent cannot be upgraded.
    """
    current = get_thread(
        conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=thread_id,
    )
    if not current.agent_id:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "agentId", "reason": "thread_has_no_agent"},
        )
    from polyopus.domains.agents import service as agents_service

    agents_service.get_agent(
        conn, tenant_id=tenant_id, agent_id=current.agent_id,
    )
    latest = conn.execute(
        "SELECT id, version FROM agent_versions WHERE tenant_id = ?"
        " AND agent_id = ? AND is_current = 1"
        " ORDER BY version DESC LIMIT 1",
        (tenant_id, current.agent_id),
    ).fetchone()
    if latest is None:
        raise AppError(
            "CONFLICT",
            details={
                "reason": "agent_not_published",
                "agentId": current.agent_id,
            },
        )
    target_version_id = str(latest["id"])
    if current.agent_version_id == target_version_id:
        return current
    now = int(time.time())
    conn.execute(
        "UPDATE threads SET agent_version_id = ?, updated_at = ?"
        " WHERE tenant_id = ? AND thread_id = ? AND owner_id = ?"
        " AND deleted_at IS NULL",
        (target_version_id, now, tenant_id, thread_id, owner_id),
    )
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=tenant_id, action="thread.agent_version.upgrade",
        result="ok", actor_id=by or owner_id, resource_type="thread",
        resource_id=thread_id,
        detail={
            "agentId": current.agent_id,
            "fromVersionId": current.agent_version_id,
            "toVersionId": target_version_id,
            "toVersion": int(latest["version"] or 0),
        },
    )
    conn.commit()
    return get_thread(
        conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=thread_id,
    )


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


def bulk_update_threads(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    owner_id: str,
    thread_ids: list[str],
    action: str,
    compact: bool = False,
) -> dict[str, Any]:
    """Archive/unarchive or delete many owned conversations in one request.

    The management dialog sends explicit ids (from its scrollable multi-select
    list); each row is still permission-checked and failures are returned per
    thread instead of rolling back the successful ones."""
    if action not in ("archive", "unarchive", "delete"):
        raise AppError("VALIDATION_FAILED", details={"fields": {"action": "invalid"}})
    unique_ids: list[str] = []
    seen: set[str] = set()
    for raw in thread_ids:
        thread_id = str(raw).strip()
        if thread_id and thread_id not in seen:
            seen.add(thread_id)
            unique_ids.append(thread_id)
    if not unique_ids:
        raise AppError(
            "VALIDATION_FAILED", details={"fields": {"threadIds": "required"}}
        )
    if len(unique_ids) > 500:
        raise AppError(
            "VALIDATION_FAILED", details={"fields": {"threadIds": "too_many"}}
        )
    affected: list[str] = []
    failed: list[dict[str, str]] = []
    now = int(time.time())
    for thread_id in unique_ids:
        try:
            if action == "delete":
                delete_thread(
                    conn, tenant_id=tenant_id, owner_id=owner_id,
                    thread_id=thread_id, compact=compact,
                )
            else:
                get_thread(
                    conn, tenant_id=tenant_id, owner_id=owner_id,
                    thread_id=thread_id,
                )
                status = "archived" if action == "archive" else "active"
                conn.execute(
                    "UPDATE threads SET status = ?, updated_at = ?"
                    " WHERE tenant_id = ? AND thread_id = ?"
                    " AND owner_id = ? AND deleted_at IS NULL",
                    (status, now, tenant_id, thread_id, owner_id),
                )
                conn.commit()
            affected.append(thread_id)
        except AppError as exc:
            failed.append({
                "threadId": thread_id,
                "reason": exc.normalized_code(),
            })
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=tenant_id, action=f"thread.bulk.{action}", result="ok",
        actor_id=owner_id, resource_type="thread",
        detail={"affected": affected, "failed": failed, "compact": compact},
    )
    conn.commit()
    return {
        "ok": True,
        "action": action,
        "affected": affected,
        "failed": failed,
    }


def branch_thread(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    title: str | None = None,
    up_to_message_id: str | None = None,
    data_dir: Path | str | None = None,
    settings: Any | None = None,
) -> Thread:
    """Fork a conversation with version, content, attachment and snapshot lineage.

    The copy keeps message order/roles/content_json but drops ``turn_id``
    (turns belong to the original execution).  Attachment refs are cloned so
    deleting the source cannot break the branch; broken refs stay visible and
    are reported in ``branchMeta.warnings``.  Context snapshots and tool
    evidence are copied with a link to their source rows, never silently
    replaced by a newer expert version.
    """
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
        agent_version_id=source.agent_version_id,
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
        "SELECT message_id, turn_id, role, content, content_json, status,"
        " finish_reason, seq, created_at FROM messages "
        "WHERE thread_id = ? AND deleted_at IS NULL "
        "AND (CAST(? AS INTEGER) IS NULL OR seq <= CAST(? AS INTEGER)) ORDER BY seq",
        (source.thread_id, limit_seq, limit_seq),
    ).fetchall()
    now = int(time.time())
    cloned_messages: list[dict[str, Any]] = []
    message_id_map: dict[str, str] = {}
    old_turn_ids: set[str] = set()
    attachment_message: dict[str, str] = {}
    attachment_names: dict[str, str] = {}
    for row in rows:
        new_message_id = "msg_" + secrets.token_hex(8)
        old_message_id = str(row["message_id"])
        message_id_map[old_message_id] = new_message_id
        if row["turn_id"]:
            old_turn_ids.add(str(row["turn_id"]))
        for block in _content_blocks(row["content_json"]):
            aid = _block_attachment_id(block)
            if not aid or not isinstance(block, dict):
                continue
            attachment_message[aid] = new_message_id
            attachment_names.setdefault(
                aid, str(block.get("name") or block.get("filename") or "file"),
            )
        cloned_messages.append({
            "newId": new_message_id,
            "row": row,
        })

    # Attachments may also be bound through message_id without a content_json
    # block (older threads).  Copy those references too.
    copied_old_message_ids = list(message_id_map)
    if copied_old_message_ids:
        marks = ",".join("?" for _ in copied_old_message_ids)
        for att_row in conn.execute(
            "SELECT * FROM attachments WHERE tenant_id = ? AND thread_id = ?"
            f" AND message_id IN ({marks})",
            (tenant_id, source.thread_id, *copied_old_message_ids),
        ).fetchall():
            aid = str(att_row["attachment_id"])
            mapped_message = message_id_map.get(str(att_row["message_id"] or ""))
            if mapped_message:
                attachment_message.setdefault(aid, mapped_message)
            attachment_names.setdefault(aid, str(att_row["filename"] or "file"))

    try:
        from polyopus.config import load_settings

        if data_dir is None:
            settings = load_settings()
            data_dir = Path(settings.data_dir)
        else:
            data_dir = Path(data_dir)
            if settings is None:
                settings = load_settings()
    except Exception:  # noqa: BLE001 - storage validation is best effort
        data_dir = None
    from polyopus.domains.conversations import attachments as attachments_svc

    attachment_map: dict[str, str] = {}
    invalid: dict[str, str] = {}
    warnings: list[dict[str, Any]] = []
    for aid in dict.fromkeys(attachment_message):
        att_row = conn.execute(
            "SELECT * FROM attachments WHERE tenant_id = ? AND attachment_id = ?",
            (tenant_id, aid),
        ).fetchone()
        reason = ""
        if att_row is None:
            reason = "attachment_not_found"
        elif str(att_row["status"]) != "ready":
            reason = "attachment_not_ready"
        elif data_dir is None:
            reason = "attachment_storage_unavailable"
        else:
            try:
                target = attachments_svc.download_path(
                    conn, att_row, data_dir=data_dir, settings=settings,
                )
                if not target.is_file():
                    reason = "attachment_blob_missing"
            except (OSError, AppError):
                reason = "attachment_blob_missing"
        name = (
            str(att_row["filename"])
            if att_row is not None else attachment_names.get(aid, "file")
        )
        if reason:
            invalid[aid] = reason
            warnings.append({
                "code": reason,
                "attachmentId": aid,
                "name": name,
                "messageId": attachment_message.get(aid),
            })
            continue
        assert att_row is not None
        new_aid = "af_" + secrets.token_hex(8)
        attachment_map[aid] = new_aid
        mapped_message = attachment_message.get(aid)
        conn.execute(
            "INSERT INTO attachments"
            " (tenant_id, attachment_id, thread_id, owner_id, message_id,"
            "  filename, mime, size, sha256, storage_key, status, created_at,"
            "  width, height, resized, display_storage_key, display_mime,"
            "  display_size)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tenant_id, new_aid, clone.thread_id, owner_id, mapped_message,
                str(att_row["filename"]), str(att_row["mime"]),
                int(att_row["size"]), str(att_row["sha256"]),
                str(att_row["storage_key"]), str(att_row["status"]), now,
                att_row["width"], att_row["height"], int(att_row["resized"] or 0),
                att_row["display_storage_key"], att_row["display_mime"],
                att_row["display_size"],
            ),
        )
        for artifact in conn.execute(
            "SELECT kind, ref, mime, size, sha256, created_at FROM artifacts"
            " WHERE tenant_id = ? AND ref = ? ORDER BY id",
            (tenant_id, f"attachment://{aid}"),
        ).fetchall():
            conn.execute(
                "INSERT INTO artifacts"
                " (artifact_id, tenant_id, thread_id, turn_id, run_id, kind,"
                "  ref, mime, size, sha256, created_at)"
                " VALUES (?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?)",
                (
                    "ar_" + secrets.token_hex(8), tenant_id, clone.thread_id,
                    artifact["kind"], f"attachment://{new_aid}",
                    artifact["mime"], artifact["size"], artifact["sha256"],
                    now,
                ),
            )

    with transaction(conn):
        for item in cloned_messages:
            row = item["row"]
            content_json = _rewrite_branch_blocks(
                row["content_json"], attachment_map, invalid,
            )
            if isinstance(content_json, list):
                content_json = json.dumps(content_json, ensure_ascii=False)
            conn.execute(
                """
                INSERT INTO messages
                  (tenant_id, message_id, thread_id, turn_id, role, content,
                   content_json, status, finish_reason, seq, created_at,
                   updated_at)
                VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tenant_id, item["newId"], clone.thread_id, row["role"],
                    row["content"], content_json, row["status"],
                    row["finish_reason"], row["seq"], row["created_at"], now,
                ),
            )

        # Tool evidence is durable history too: branch must retain the same
        # call ids/refs so follow-up questions remain traceable.
        evidence_copied = 0
        if old_turn_ids:
            marks = ",".join("?" for _ in old_turn_ids)
            evidence_rows = conn.execute(
                "SELECT * FROM tool_evidence WHERE tenant_id = ? AND thread_id = ?"
                f" AND turn_id IN ({marks}) ORDER BY id",
                (tenant_id, source.thread_id, *sorted(old_turn_ids)),
            ).fetchall()
            for evidence in evidence_rows:
                try:
                    refs = json.loads(str(evidence["refs_json"] or "{}"))
                except ValueError:
                    refs = {}
                if not isinstance(refs, dict):
                    refs = {}
                refs["branchSourceThreadId"] = source.thread_id
                refs["branchSourceEvidenceId"] = str(evidence["evidence_id"])
                conn.execute(
                    "INSERT INTO tool_evidence"
                    " (evidence_id, tenant_id, thread_id, turn_id, run_id,"
                    "  tool_call_id, tool_key, args_hash, args_preview, status,"
                    "  result_summary, refs_json, tokens, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        "ev_" + secrets.token_hex(8), tenant_id, clone.thread_id,
                        evidence["turn_id"], evidence["run_id"],
                        evidence["tool_call_id"], evidence["tool_key"],
                        evidence["args_hash"], evidence["args_preview"],
                        evidence["status"], evidence["result_summary"],
                        json.dumps(refs, ensure_ascii=False),
                        int(evidence["tokens"] or 0), evidence["created_at"], now,
                    ),
                )
                evidence_copied += 1

        snapshot_inherited = False
        snapshot_id = None
        snapshot_status = "source_had_no_snapshot"
        source_snapshot_id = None
        try:
            from polyopus.domains.conversations import context_state

            source_snapshot = context_state.latest_snapshot(
                conn, tenant_id=tenant_id, thread_id=source.thread_id,
                data_dir=data_dir,
            )
        except sqlite3.Error:
            source_snapshot = None
        if source_snapshot is not None:
            source_snapshot_id = str(source_snapshot.get("snapshotId") or "")
            through = int(source_snapshot.get("throughSeq") or 0)
            if limit_seq is not None and through > limit_seq:
                snapshot_status = "not_inherited_after_cutoff"
                warnings.append({
                    "code": "snapshot_not_inherited",
                    "reason": "snapshot covers messages after the branch cutoff",
                    "sourceSnapshotId": source_snapshot_id,
                    "throughSeq": through,
                    "cutoffSeq": limit_seq,
                })
            else:
                recent_ids = [
                    message_id_map[str(old_id)]
                    for old_id in source_snapshot.get("recentMessageIds") or []
                    if str(old_id) in message_id_map
                ]
                saved = context_state.save_snapshot(
                    conn,
                    tenant_id=tenant_id,
                    thread_id=clone.thread_id,
                    turn_id=f"branch:{source.thread_id}",
                    before_tokens=int(source_snapshot.get("beforeTokens") or 0),
                    after_tokens=int(source_snapshot.get("afterTokens") or 0),
                    strategy=str(source_snapshot.get("strategy") or ""),
                    through_seq=through,
                    summary=str(source_snapshot.get("summary") or ""),
                    recent_message_ids=recent_ids,
                    data_dir=data_dir,
                    extra={
                        "branchSourceThreadId": source.thread_id,
                        "branchSourceSnapshotId": source_snapshot_id,
                        "previousSnapshotId": source_snapshot_id,
                        "degraded": bool(source_snapshot.get("degraded")),
                        "degradedReason": source_snapshot.get("degradedReason") or "",
                        "summarySource": source_snapshot.get("summarySource") or "",
                        "probesPassed": bool(source_snapshot.get("probesPassed", True)),
                        "coveredSeqFrom": int(source_snapshot.get("coveredSeqFrom") or 0),
                        "coveredSeqTo": int(source_snapshot.get("coveredSeqTo") or 0),
                        "sourceHash": source_snapshot.get("sourceHash") or "",
                        "summaryHash": source_snapshot.get("summaryHash") or "",
                    },
                )
                snapshot_inherited = True
                snapshot_id = str(saved.get("snapshotId") or "")
                snapshot_status = "inherited"

        branch_meta: dict[str, Any] = {
            "sourceThreadId": source.thread_id,
            "sourceAgentVersionId": source.agent_version_id,
            "agentVersionId": clone.agent_version_id,
            "snapshotInherited": snapshot_inherited,
            "snapshotStatus": snapshot_status,
            "sourceSnapshotId": source_snapshot_id,
            "snapshotId": snapshot_id,
            "summaryInherited": snapshot_inherited,
            "messagesCopied": len(cloned_messages),
            "attachmentsReferenced": len(attachment_message),
            "attachmentsCloned": len(attachment_map),
            "toolEvidenceCopied": evidence_copied,
            "copiedThroughMessageId": up_to_message_id,
            "warnings": warnings,
        }
        conn.execute(
            "UPDATE threads SET last_message_at = ?, updated_at = ?,"
            " branch_meta_json = ? WHERE tenant_id = ? AND thread_id = ?",
            (now, now, json.dumps(branch_meta, ensure_ascii=False),
             tenant_id, clone.thread_id),
        )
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
        "SELECT seq, type, ts, turn_id, run_id, task_id, plan_id,"
        " payload_json FROM events "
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
            "taskId": row["task_id"],
            "planId": row["plan_id"],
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
        " t.visibility, t.branch_meta_json"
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

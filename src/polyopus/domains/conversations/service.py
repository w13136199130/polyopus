"""Conversations use-cases: threads, turns, event tail (slice ①)."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from typing import Any, cast

from polyopus.domains.conversations import runs as runs_svc
from polyopus.domains.conversations.threads import (
    DEFAULT_THREAD_TITLE as DEFAULT_THREAD_TITLE,
)
from polyopus.domains.conversations.threads import (
    Thread as Thread,
)
from polyopus.domains.conversations.threads import (
    _ensure_settings_access as _ensure_settings_access,
)
from polyopus.domains.conversations.threads import (
    _initial_settings as _initial_settings,
)
from polyopus.domains.conversations.threads import (
    _preview_of as _preview_of,
)
from polyopus.domains.conversations.threads import (
    _purge_thread_content as _purge_thread_content,
)
from polyopus.domains.conversations.threads import (
    _thread as _thread,
)
from polyopus.domains.conversations.threads import (
    _thread_sources as _thread_sources,
)
from polyopus.domains.conversations.threads import (
    branch_thread as branch_thread,
)
from polyopus.domains.conversations.threads import (
    bulk_update_threads as bulk_update_threads,
)
from polyopus.domains.conversations.threads import (
    create_thread as create_thread,
)
from polyopus.domains.conversations.threads import (
    delete_thread as delete_thread,
)
from polyopus.domains.conversations.threads import (
    ensure_access as ensure_access,
)
from polyopus.domains.conversations.threads import (
    get_thread as get_thread,
)
from polyopus.domains.conversations.threads import (
    get_thread_for_viewer as get_thread_for_viewer,
)
from polyopus.domains.conversations.threads import (
    list_threads as list_threads,
)
from polyopus.domains.conversations.threads import (
    list_trace as list_trace,
)
from polyopus.domains.conversations.threads import (
    mark_thread_read as mark_thread_read,
)
from polyopus.domains.conversations.threads import (
    parse_settings as parse_settings,
)
from polyopus.domains.conversations.threads import (
    title_from_content as title_from_content,
)
from polyopus.domains.conversations.threads import (
    update_thread as update_thread,
)
from polyopus.domains.conversations.threads import (
    upgrade_thread_agent_version as upgrade_thread_agent_version,
)
from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore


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
    plan_id: str | None = None,
    plan_revision: int | None = None,
    plan_task_id: str | None = None,
) -> tuple[str, str]:
    """Append a user message + queued turn. Returns (turn_id, message_id).

    `system_thread_ok` lets a human write into a system-owned thread (a
    ticket execution thread — V05-11 human resume); everything else keeps
    the private-by-default ownership check."""
    if system_thread_ok:
        row = conn.execute(
            "SELECT thread_id, agent_id, agent_version_id FROM threads"
            " WHERE tenant_id = ? AND thread_id = ?"
            " AND owner_id = 'system' AND deleted_at IS NULL",
            (tenant_id, thread_id),
        ).fetchone()
        if row is None:
            raise AppError("NOT_FOUND", details={"reason": "hidden"})
        agent_id = str(row["agent_id"]) if row["agent_id"] else None
        turn_agent_version_id = (
            str(row["agent_version_id"]) if row["agent_version_id"] else None
        )
    else:
        thread_view = get_thread(
            conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=thread_id,
        )
        agent_id = thread_view.agent_id
        turn_agent_version_id = thread_view.agent_version_id
    attachment_ids = [str(item) for item in (attachments or []) if str(item).strip()]
    if not content.strip() and not attachment_ids:
        raise AppError("VALIDATION_FAILED", details={"fields": {"content": "required"}})
    if mode not in ("act", "ask", "plan"):
        raise AppError("VALIDATION_FAILED", details={"fields": {"mode": "act|ask|plan"}})
    from polyopus.domains.security import ai_guard

    injection = ai_guard.detect_prompt_injection(content)
    if injection["flagged"]:
        from polyopus.domains.audit import service as audit

        audit.record(
            conn, tenant_id=tenant_id, action="security.prompt_injection.detected",
            result="warn", actor_id=owner_id, resource_type="thread",
            resource_id=thread_id,
            detail={"categories": injection["categories"],
                    "risk": injection["risk"]},
        )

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
            from polyopus.config import load_settings

            if status == "queued":
                queue_settings = load_settings()
                retry_after = max(
                    1, int(getattr(queue_settings, "queue_retry_after_seconds", 5) or 5),
                )
                tenant_limit = max(
                    0, int(getattr(queue_settings, "max_pending_turns_per_tenant", 200) or 0),
                )
                global_limit = max(
                    0, int(getattr(queue_settings, "max_pending_turns_global", 1000) or 0),
                )
                if tenant_limit:
                    pending_tenant = int(conn.execute(
                        "SELECT COUNT(*) FROM turns WHERE tenant_id = ?"
                        " AND status = 'queued'", (tenant_id,),
                    ).fetchone()[0])
                    if pending_tenant >= tenant_limit:
                        from polyopus.platform.observability import metrics

                        metrics.rate_limited("queue_full")
                        raise AppError(
                            "QUEUE_FULL",
                            message="当前租户排队任务已满，请稍后重试",
                            details={
                                "reason": "queue_full",
                                "scope": "tenant",
                                "pending": pending_tenant,
                                "limit": tenant_limit,
                                "retryAfterSeconds": retry_after,
                            },
                            retry_after=retry_after,
                        )
                if global_limit:
                    pending_global = int(conn.execute(
                        "SELECT COUNT(*) FROM turns WHERE status = 'queued'",
                    ).fetchone()[0])
                    if pending_global >= global_limit:
                        from polyopus.platform.observability import metrics

                        metrics.rate_limited("queue_full")
                        raise AppError(
                            "QUEUE_FULL",
                            message="系统排队任务已满，请稍后重试",
                            details={
                                "reason": "queue_full",
                                "scope": "global",
                                "pending": pending_global,
                                "limit": global_limit,
                                "retryAfterSeconds": retry_after,
                            },
                            retry_after=retry_after,
                        )
            from polyopus.domains.usage import budget_guard
            from polyopus.domains.usage import quota as quota_svc

            quota_subject = quota_user_id
            if quota_subject is None and owner_id != "system":
                quota_subject = owner_id
            breaker = budget_guard.active_for_turn(
                conn, tenant_id=tenant_id, user_id=quota_subject,
                agent_id=agent_id,
            )
            if breaker is not None:
                raise AppError(
                    "QUOTA_EXCEEDED", details=budget_guard.error_details(breaker),
                )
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
                owner_id=owner_id,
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
                  (tenant_id, turn_id, thread_id, agent_version_id, user_message_id,
                   status, mode, seq, ticket_id, created_at, updated_at,
                   plan_id, plan_revision, plan_task_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (tenant_id, turn_id, thread_id, turn_agent_version_id, message_id,
                 status, mode, turn_seq, ticket_id, now, now,
                 plan_id, plan_revision, plan_task_id),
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
        if quota_violation is not None:
            from polyopus.domains.usage import budget_guard

            budget_guard.trip_for_quota_violation(
                conn, tenant_id=tenant_id, violation=quota_violation,
            )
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
    if plan_id:
        queued_payload["plan_id"] = plan_id
        queued_payload["plan_revision"] = plan_revision
        queued_payload["plan_task_id"] = plan_task_id
    store.append(
        thread_id,
        "turn.queued",
        queued_payload,
        tenant_id=tenant_id,
        turn_id=turn_id,
        plan_id=plan_id,
        task_id=plan_task_id,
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
    if status in ("waiting_approval", "waiting_children"):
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
            "SELECT attention_id, source_type, source_id FROM attentions"
            " WHERE turn_id = ? "
            "AND status = 'pending'",
            (turn_id,),
        ).fetchall()
        from polyopus.domains.notifications import service as notifications

        for attention in pending:
            conn.execute(
                "UPDATE attentions SET status = 'resolved', resolved_at = ? "
                "WHERE attention_id = ?",
                (now, attention["attention_id"]),
            )
            dedupe_key = (
                f"approval:{attention['source_id']}"
                if str(attention["source_type"]) == "approval"
                else f"question:{attention['attention_id']}"
            )
            notifications.mark_dedupe_read(
                conn, tenant_id=tenant_id, dedupe_key=dedupe_key,
                now=now, commit=False,
            )
            store.append(
                thread_id, "approval.resolved",
                {"attention_id": attention["attention_id"],
                 "decision": "cancelled"},
                tenant_id=tenant_id, turn_id=turn_id,
            )
        if status == "waiting_children":
            from polyopus.workers.subagent_runtime import cancel_children

            cancel_children(
                conn, store, tenant_id=tenant_id, parent_turn_id=turn_id,
                reason="parent_cancelled",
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
    """Regenerate / edit-and-resend the latest turn (returns turn_id)."""
    requeued, _event_seq = _requeue_turn(
        conn, store, tenant_id=tenant_id, owner_id=owner_id,
        thread_id=thread_id, turn_id=turn_id, content=content,
    )
    return requeued


def requeue_turn_event(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    turn_id: str,
    content: str | None = None,
) -> tuple[str, int]:
    """Regenerate / edit-resend; returns `(turn_id, requeued_event_seq)`.

    The event seq lets the UI start its follow stream after the old attempts
    of this turn, instead of replaying history into the same turn_id."""
    return _requeue_turn(
        conn, store, tenant_id=tenant_id, owner_id=owner_id,
        thread_id=thread_id, turn_id=turn_id, content=content,
    )


def _requeue_turn(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    turn_id: str,
    content: str | None = None,
) -> tuple[str, int]:
    """Regenerate / edit-and-resend the latest turn.

    The user message is updated in place (edit) or kept (regenerate); the old
    assistant rows are soft-deleted so the next run reconstructs history
    without the answer being replaced. The turn goes back to `queued` and the
    worker picks it up as attempt 2."""
    _requeueable_turn(
        conn, tenant_id=tenant_id, owner_id=owner_id,
        thread_id=thread_id, turn_id=turn_id,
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
    # A plain re-run starts from scratch: a step retry still queued for this
    # turn must not hijack it.
    runs_svc.clear_retry(conn, turn_id=turn_id, commit=False)
    conn.commit()
    event = store.append(
        thread_id,
        "turn.requeued",
        {"turn_id": turn_id, "by": owner_id,
         "reason": "edit" if content is not None else "regenerate"},
        tenant_id=tenant_id, turn_id=turn_id,
    )
    return turn_id, int(event.seq)


def _requeueable_turn(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    turn_id: str,
) -> sqlite3.Row:
    """Guards shared by regenerate/edit and step retry: the turn must be the
    thread's latest one, idle, and without a live run (history is rebuilt
    from the messages after it, so re-running an older one is not sound)."""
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
    return row


def retry_step(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    owner_id: str,
    thread_id: str,
    run_id: str,
    step_id: str,
) -> tuple[str, int]:
    """Single-step retry: re-queue the turn from one failed tool step.

    The step's call is re-executed by a NEW run of the same turn under the
    current policy and the model continues from its fresh result. The failed
    run keeps its steps and events; only the turn's assistant answer is
    replaced. Returns `(turn_id, requeued_event_seq)` like regenerate."""
    get_thread(conn, tenant_id=tenant_id, owner_id=owner_id, thread_id=thread_id)
    turn = conn.execute(
        "SELECT turn_id FROM runs WHERE run_id = ? AND turn_id IN"
        " (SELECT turn_id FROM turns WHERE thread_id = ?)",
        (run_id, thread_id),
    ).fetchone()
    if turn is None:
        raise AppError(
            "NOT_FOUND",
            details={"reason": "run_not_found", "runId": run_id},
        )
    turn_id = str(turn[0])
    step = conn.execute(
        "SELECT 1 FROM steps WHERE run_id = ? AND step_id = ? AND kind = 'tool'",
        (run_id, step_id),
    ).fetchone()
    if step is None:
        raise AppError("NOT_FOUND", details={
            "reason": "step_not_found", "runId": run_id, "stepId": step_id,
        })
    _requeueable_turn(
        conn, tenant_id=tenant_id, owner_id=owner_id,
        thread_id=thread_id, turn_id=turn_id,
    )
    plan = runs_svc.retry_plan_for(conn, run_id=run_id, step_id=step_id)
    now = int(time.time())
    runs_svc.insert_retry(conn, tenant_id=tenant_id, plan=plan)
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
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=tenant_id, action="thread.step_retry", result="ok",
        actor_id=owner_id, resource_type="thread", resource_id=thread_id,
        detail={
            "turnId": turn_id, "runId": run_id, "stepId": step_id,
            "toolKey": plan.get("toolKey"),
        },
    )
    conn.commit()
    event = store.append(
        thread_id,
        "turn.requeued",
        {"turn_id": turn_id, "by": owner_id, "reason": "step_retry",
         "run_id": run_id, "step_id": step_id},
        tenant_id=tenant_id, turn_id=turn_id,
    )
    return turn_id, int(event.seq)


def list_messages(
    conn: sqlite3.Connection, *, thread_id: str, limit: int = 100,
    tenant_id: str | None = None,
) -> list[dict[str, object]]:
    rows = conn.execute(
        "SELECT message_id, turn_id, role, content, content_json, status, seq,"
        " created_at, finish_reason FROM messages "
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
            "finishReason": str(row["finish_reason"] or ""),
            "seq": row["seq"],
            "createdAt": row["created_at"],
        })
    return out

"""Ticket lifecycle: thread links, human messages, stop/rerun/delete and manual create.

P1-09 split from ``tickets/service.py``; re-exported there for compatibility.
"""

from __future__ import annotations

import json
import secrets
import sqlite3

from polyopus.domains import conversations
from polyopus.domains.tickets.common import (
    TENANT,
    _now,
    _release_subscriptions,
    _tenant_of_ticket,
    _ticket,
)
from polyopus.domains.tools import async_control
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore


def link_thread(
    conn: sqlite3.Connection, ticket_id: str, thread_id: str,
    *, commit: bool = True,
) -> None:
    tenant = _tenant_of_ticket(conn, ticket_id)
    conn.execute(
        """
        INSERT INTO timeline_events
          (event_id, tenant_id, ticket_id, kind, title, actor, payload_json, created_at)
        VALUES (?, ?, ?, 'execution_thread', '执行线程已关联', 'system', ?, ?)
        """,
        ("tl_" + secrets.token_hex(8), tenant, ticket_id,
         json.dumps({"thread_id": thread_id}), _now()),
    )
    if commit:
        conn.commit()


def thread_of_ticket(conn: sqlite3.Connection, ticket_id: str) -> str:
    row = conn.execute(
        "SELECT payload_json FROM timeline_events WHERE ticket_id = ? "
        "AND kind = 'execution_thread' ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    if row is None or not row[0]:
        raise AppError("TICKET_NOT_FOUND", details={"missing": "execution_thread"})
    return str(json.loads(row[0])["thread_id"])


def ticket_of_thread(conn: sqlite3.Connection, thread_id: str) -> str | None:
    """Reverse lookup: the ticket whose execution thread this is, or None
    for a plain chat thread (V05-11 wake hook)."""
    row = conn.execute(
        "SELECT ticket_id FROM timeline_events WHERE kind = 'execution_thread' "
        "AND json_extract(payload_json, '$.thread_id') = ? "
        "ORDER BY id DESC LIMIT 1",
        (thread_id,),
    ).fetchone()
    return str(row[0]) if row is not None else None


# ---- V05-11: human message resume (S8) ----------------------------------------


def post_human_message(
    conn: sqlite3.Connection,
    store: EventStore,
    ticket_id: str,
    *,
    user_id: str,
    content: str,
    tenant_id: str | None = None,
) -> dict[str, object]:
    """A human message on the ticket's execution thread. A parked OPEN
    ticket resumes once this turn completes (wake_thread_ticket); an ENDED
    ticket just records the message — never resurrected (new work on the
    event thread opens a NEW ticket via intake, V05-10 release)."""
    ticket = _ticket(conn, ticket_id, tenant_id)
    tenant = str(ticket["tenant_id"] or TENANT)
    thread_id = thread_of_ticket(conn, ticket_id)
    from polyopus.domains import conversations

    turn_id, message_id = conversations.post_turn(
        conn, store, tenant_id=tenant, owner_id=user_id,
        thread_id=thread_id, content=content, system_thread_ok=True,
    )
    conn.execute(
        """
        INSERT INTO timeline_events
          (event_id, tenant_id, ticket_id, kind, title, actor, payload_json,
           created_at)
        VALUES (?, ?, ?, 'human_message', '人工消息', ?, ?, ?)
        """,
        ("tl_" + secrets.token_hex(8), tenant, ticket_id, user_id,
         json.dumps({"turn_id": turn_id, "message_id": message_id,
                     "content": content[:120]}, ensure_ascii=False), _now()),
    )
    conn.commit()
    return {
        "turnId": turn_id,
        "messageId": message_id,
        "resumed": False if str(ticket["state"]) != "open" else "pending",
    }


def finish_after_attention(
    conn: sqlite3.Connection, store: EventStore, ticket_id: str, *,
    decision: str,
    expired: bool = False,
    execution_failed: bool = False,
) -> str:
    """Close a ticket whose approval was answered inline (P2 交互还原).

    The approval-resume turn never re-enters run_assignment's tail, so the
    parked ticket would sit in `attention` with nothing pending. This writes
    the closing Report, ends the ticket and releases subscriptions — the
    same effects the assignment path produces, minus a re-run."""
    ticket = _ticket(conn, ticket_id)
    if str(ticket["state"]) != "open":
        return "already_ended"
    tenant = str(ticket["tenant_id"] or TENANT)
    thread_id = thread_of_ticket(conn, ticket_id)
    approved = (
        decision.startswith("approved") and not expired and not execution_failed
    )
    summary = (
        "审批已过期，任务未完成" if expired
        else "审批已允许，但工具执行失败，任务未完成" if execution_failed
        else "审批已处理（允许），工单收尾" if approved
        else "审批已拒绝，任务未完成"
    )
    assignment = conn.execute(
        "SELECT assignment_id FROM assignments WHERE ticket_id = ? "
        "ORDER BY id DESC LIMIT 1", (ticket_id,),
    ).fetchone()
    from polyopus.domains.tickets.runner import (
        _enqueue_reply,
        _open_attention,
        _record_report,
    )

    report_state = "ready" if approved else "failed"
    report_id = _record_report(
        conn, store, ticket_id,
        str(assignment["assignment_id"]) if assignment else "as_inline",
        thread_id, report_state, summary,
        facts={"approval": "expired" if expired else decision},
    )
    if approved:
        try:
            from polyopus.domains.channels import outbound as channels

            channels.enqueue_ticket_reply(
                conn, ticket_id=ticket_id, state="ready", summary=summary,
            )
        except Exception:  # noqa: BLE001 - IM delivery is advisory
            pass
    now = _now()
    conn.execute(
        "UPDATE assignments SET state = 'ended', ended_at = ? "
        "WHERE ticket_id = ? AND state IN ('pending', 'running')", (now, ticket_id),
    )
    if not approved:
        # A refused/expired approval or a failed approved tool is a failed
        # task, not a completed one.
        # Keep the ticket open with a structured failure attention so a human
        # can re-run it; never flip bucket=done or end the ticket here.
        _open_attention(
            conn, store, ticket_id=ticket_id, thread_id=thread_id,
            kind="failed",
            reason=(
                "approval_expired" if expired
                else "tool_execution_failed" if execution_failed
                else "approval_denied"
            ),
            next_action="重新运行并重新审批，或停止工单",
            summary=summary, report_id=report_id,
        )
        _enqueue_reply(conn, ticket_id, report_id, "failed", summary)
        conn.commit()
        store.append(
            thread_id, "ticket.attention",
            {"ticket_id": ticket_id, "reason": (
                "approval_expired" if expired
                else "tool_execution_failed" if execution_failed
                else "approval_denied"
            ), "decision": decision,
             "summary": summary},
            tenant_id=tenant,
        )
        return "failed"

    conn.execute(
        "UPDATE tickets SET state = 'ended', bucket = 'done', summary = ?,"
        " ended_at = ?, updated_at = ? WHERE ticket_id = ? AND state = 'open'",
        (summary, now, now, ticket_id),
    )
    conn.commit()
    _release_subscriptions(conn, ticket_id)
    store.append(
        thread_id, "ticket.ended",
        {"ticket_id": ticket_id, "reason": "attention_resolved",
         "decision": decision, "summary": summary},
        tenant_id=tenant,
    )
    return "ended"


def wake_thread_ticket(
    conn: sqlite3.Connection, store: EventStore, thread_id: str, turn_id: str
) -> bool:
    """Called when a turn COMPLETES on a thread: re-queue the parked open
    ticket this thread belongs to — but ONLY when the completing turn is the
    ticket's latest human message (S8 人消息恢复). Auto/approval-resume turns
    must not wake the ticket: re-running would re-send the old prompt and
    loop straight back into the same pause. Best-effort, never raises."""
    try:
        ticket_id = ticket_of_thread(conn, thread_id)
        if ticket_id is None:
            return False
        tenant = _tenant_of_ticket(conn, ticket_id)
        actor_row = conn.execute(
            "SELECT actor, payload_json FROM timeline_events "
            "WHERE ticket_id = ? AND kind = 'human_message' ORDER BY id DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
        if actor_row is None:
            return False  # no human message: auto/approval turn — leave the park
        payload = json.loads(actor_row[1])
        if str(payload.get("turn_id", "")) != turn_id:
            return False
        cur = conn.execute(
            "UPDATE tickets SET bucket = 'queued', summary = '等待重新执行',"
            " updated_at = ? "
            "WHERE tenant_id = ? AND ticket_id = ? AND state = 'open' "
            "AND bucket = 'attention'",
            (_now(), tenant, ticket_id),
        )
        conn.commit()
        if not cur.rowcount:
            return False
        store.append(
            thread_id,
            "ticket.resumed",
            {
                "ticket_id": ticket_id,
                "by": str(actor_row[0]),
                "input_id": str(payload.get("message_id", "")),
            },
            tenant_id=tenant,
        )
        return True
    except Exception:  # noqa: BLE001 - the turn already finished; wake is extra
        return False


def stop(
    conn: sqlite3.Connection, store: EventStore, ticket_id: str, by: str,
    *, tenant_id: str | None = None,
) -> None:
    """Human stop (docs/09 §7.1): end the ticket, cancel assignments,
    invalidate the mandate."""
    ticket = _ticket(conn, ticket_id, tenant_id)
    tenant = str(ticket["tenant_id"] or TENANT)
    thread_id = thread_of_ticket(conn, ticket_id)
    now = _now()

    active = conn.execute(
        "SELECT assignment_id FROM assignments WHERE ticket_id = ? "
        "AND state IN ('pending', 'running')",
        (ticket_id,),
    ).fetchall()
    for row in active:
        conn.execute(
            "UPDATE assignments SET state = 'ended', ended_at = ? "
            "WHERE assignment_id = ?",
            (now, row["assignment_id"]),
        )
        store.append(
            thread_id,
            "assignment.ended",
            {"assignment_id": row["assignment_id"], "state": "ended",
             "reason": "stopped_by_human"},
            tenant_id=tenant,
        )
    conn.execute(
        "UPDATE mandates SET invalidated_at = ? WHERE ticket_id = ?",
        (now, ticket_id),
    )
    conn.execute(
        "UPDATE tickets SET state = 'ended', bucket = 'done', summary = ?,"
        " ended_at = ?, updated_at = ? WHERE ticket_id = ?",
        ("任务已停止", now, now, ticket_id),
    )
    conn.commit()
    # A stopped ticket has nothing left to decide: dismiss its pending
    # attentions (and invalidate pending approvals) so the inbox/bell clears
    # and a late Feishu card click can never resume the stopped turn.
    from polyopus.domains.attention import service as attention

    attention.dismiss_for_ticket(
        conn, store, tenant_id=tenant, thread_id=thread_id,
        ticket_id=ticket_id, by=by,
    )
    # V05-19: human stop is an auditable, ticket-scoped action.
    from polyopus.domains.audit import service as audit

    audit.record(
        conn,
        tenant_id=tenant,
        action="ticket.stop",
        result="ok",
        actor_id=by,
        resource_type="ticket",
        resource_id=ticket_id,
        ticket_id=ticket_id,
        detail={"reason": "stopped_by_human"},
    )
    # V05-17: a stopped ticket also cancels its running async tools; each
    # cancel emits tool.async_cancelled on the original turn.
    async_control.cancel_for_thread(conn, store, thread_id)
    _release_subscriptions(conn, ticket_id)
    store.append(
        thread_id,
        "ticket.ended",
        {"ticket_id": ticket_id, "reason": "stopped_by_human", "by": by},
        tenant_id=tenant,
    )


def update_ticket(
    conn: sqlite3.Connection,
    *,
    ticket_id: str,
    title: str | None,
    content: str | None,
    by: str,
    tenant_id: str | None = None,
) -> None:
    """Edit a stopped/failed ticket's title and instruction.

    Running/open tickets must be cancelled first. The edited instruction is
    appended as a human_message so a later rerun uses it.
    """
    ticket = _ticket(conn, ticket_id, tenant_id)
    tenant = str(ticket["tenant_id"] or TENANT)
    if str(ticket["state"]) != "ended":
        raise AppError(
            "CONFLICT", details={"reason": "ticket_active", "ticketId": ticket_id}
        )
    now = _now()
    clean_title = title.strip() if title is not None else None
    if title is not None and not clean_title:
        raise AppError("VALIDATION_FAILED", details={"field": "title"})
    if clean_title:
        conn.execute(
            "UPDATE tickets SET title = ?, updated_at = ? WHERE tenant_id = ?"
            " AND ticket_id = ?",
            (clean_title[:200], now, tenant, ticket_id),
        )
    if content is not None and content.strip():
        conn.execute(
            """
            INSERT INTO timeline_events
              (event_id, tenant_id, ticket_id, kind, title, actor, payload_json,
               created_at)
            VALUES (?, ?, ?, 'human_message', '任务说明已更新', ?, ?, ?)
            """,
            ("tl_" + secrets.token_hex(8), tenant, ticket_id, by,
             json.dumps({"content": content[:4000]}, ensure_ascii=False), now),
        )
    conn.commit()
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=tenant, action="ticket.update", result="ok",
        actor_id=by, resource_type="ticket", resource_id=ticket_id,
        detail={"title": clean_title, "contentChanged": content is not None},
    )


def rerun(
    conn: sqlite3.Connection,
    store: EventStore,
    ticket_id: str,
    *,
    by: str,
    tenant_id: str | None = None,
) -> None:
    """Reopen an ended ticket and put it back in the executor queue."""
    ticket = _ticket(conn, ticket_id, tenant_id)
    tenant = str(ticket["tenant_id"] or TENANT)
    if str(ticket["state"]) != "ended":
        raise AppError(
            "CONFLICT", details={"reason": "ticket_not_ended", "ticketId": ticket_id}
        )
    pending = conn.execute(
        "SELECT 1 FROM attentions WHERE tenant_id = ? AND ticket_id = ? "
        "AND status = 'pending' LIMIT 1",
        (tenant, ticket_id),
    ).fetchone()
    if pending is not None:
        raise AppError(
            "CONFLICT",
            details={"reason": "pending_attention", "ticketId": ticket_id},
        )
    now = _now()
    conn.execute(
        "UPDATE tickets SET state = 'open', bucket = 'queued', ended_at = NULL,"
        " summary = ?, updated_at = ? WHERE tenant_id = ? AND ticket_id = ?",
        ("等待重新执行", now, tenant, ticket_id),
    )
    conn.execute(
        """
        INSERT INTO timeline_events
          (event_id, tenant_id, ticket_id, kind, title, actor, payload_json,
           created_at)
        VALUES (?, ?, ?, 'rerun', '再次运行', ?, ?, ?)
        """,
        ("tl_" + secrets.token_hex(8), tenant, ticket_id, by,
         json.dumps({"by": by}, ensure_ascii=False), now),
    )
    conn.commit()


def delete_ticket(
    conn: sqlite3.Connection,
    *,
    ticket_id: str,
    by: str,
    tenant_id: str | None = None,
) -> None:
    """Delete an ended ticket and its execution bookkeeping.

    Events/usage/artifacts stay in the thread for audit and exports; the
    ticket row, assignments, reports, attentions and timeline are removed.
    """
    ticket = _ticket(conn, ticket_id, tenant_id)
    tenant = str(ticket["tenant_id"] or TENANT)
    if str(ticket["state"]) != "ended":
        raise AppError(
            "CONFLICT", details={"reason": "ticket_not_ended", "ticketId": ticket_id}
        )
    conn.execute("DELETE FROM attentions WHERE tenant_id = ? AND ticket_id = ?",
                 (tenant, ticket_id))
    conn.execute("DELETE FROM assignments WHERE ticket_id = ?", (ticket_id,))
    conn.execute("DELETE FROM reports WHERE ticket_id = ?", (ticket_id,))
    conn.execute("DELETE FROM timeline_events WHERE ticket_id = ?", (ticket_id,))
    deleted = conn.execute(
        "DELETE FROM tickets WHERE tenant_id = ? AND ticket_id = ?",
        (tenant, ticket_id),
    )
    if deleted.rowcount != 1:
        conn.rollback()
        raise AppError("TICKET_NOT_FOUND")
    conn.commit()
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=tenant, action="ticket.delete", result="ok",
        actor_id=by, resource_type="ticket", resource_id=ticket_id,
    )


def reassign(
    conn: sqlite3.Connection,
    store: EventStore,
    ticket_id: str,
    *,
    by: str,
    tenant_id: str | None = None,
    executor: str | None = None,
) -> None:
    """Human "重新派工": end current assignments and put the ticket back in
    the queue. The ticket worker claims it again (same builtin executor).

    Refused while an attention is pending: re-running then duplicates the
    waiting turn instead of making progress."""
    ticket = _ticket(conn, ticket_id, tenant_id)
    tenant = str(ticket["tenant_id"] or TENANT)
    from polyopus.domains.tickets import external as external_exec

    next_executor = (
        external_exec.normalize_executor(executor) if executor else None
    )
    if str(ticket["state"]) != "open":
        raise AppError(
            "CONFLICT", details={"reason": "ticket_ended", "ticketId": ticket_id}
        )
    pending = conn.execute(
        "SELECT 1 FROM attentions WHERE tenant_id = ? AND ticket_id = ? "
        "AND status = 'pending' LIMIT 1",
        (tenant, ticket_id),
    ).fetchone()
    if pending is not None:
        raise AppError(
            "CONFLICT",
            details={"reason": "pending_attention", "ticketId": ticket_id},
        )
    thread_id = thread_of_ticket(conn, ticket_id)
    now = _now()
    for row in conn.execute(
        "SELECT assignment_id FROM assignments WHERE ticket_id = ? "
        "AND state IN ('pending', 'running')",
        (ticket_id,),
    ).fetchall():
        conn.execute(
            "UPDATE assignments SET state = 'ended', ended_at = ? "
            "WHERE assignment_id = ?",
            (now, row["assignment_id"]),
        )
    conn.execute(
        "UPDATE tickets SET bucket = 'queued', summary = ?, updated_at = ? "
        "WHERE ticket_id = ?",
        ("等待重新执行", now, ticket_id),
    )
    if next_executor is not None:
        external_exec.set_executor_hint(
            conn, ticket_id, next_executor, by=by, commit=False,
        )
    conn.execute(
        """
        INSERT INTO timeline_events
          (event_id, tenant_id, ticket_id, kind, title, actor, payload_json,
           created_at)
        VALUES (?, ?, ?, 'reassigned', '重新派工', ?, ?, ?)
        """,
        ("tl_" + secrets.token_hex(8), tenant, ticket_id, by,
         json.dumps(
             {"by": by, **({"executor": next_executor} if next_executor else {})},
             ensure_ascii=False,
         ), now),
    )
    conn.commit()
    store.append(
        thread_id,
        "ticket.reassigned",
        {"ticket_id": ticket_id, "by": by,
         **({"executor": next_executor} if next_executor else {})},
        tenant_id=tenant,
    )
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=tenant, action="ticket.reassign", result="ok",
        actor_id=by, resource_type="ticket", resource_id=ticket_id,
        ticket_id=ticket_id, detail={},
    )


def create_manual(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    created_by: str,
    title: str,
    content: str | None = None,
    priority: int = 0,
    scope: list[str] | None = None,
    executor: str | None = None,
) -> str:
    """Manual ticket (P0-3): same execution basis as intake tickets — mandate
    + system execution thread + ticket.opened — just no source/trigger."""
    from polyopus.domains.policy import service as policy
    from polyopus.domains.tickets import external as external_exec

    executor_kind = (
        external_exec.normalize_executor(executor) if executor else "builtin"
    )
    tenant = tenant_id or TENANT
    title = title.strip() or "手动任务"
    now = _now()
    ticket_id = "tk_" + secrets.token_hex(8)
    mandate_id = "md_" + secrets.token_hex(8)
    policy_version = policy.active_version_or_bootstrap(conn, tenant)
    # Manual tickets are explicit user requests; allow the write tool so the
    # policy gate can ask, instead of denying at the mandate scope layer.
    scope = list(scope) if scope else ["workspace:default", "fs:write"]

    conn.execute(
        """
        INSERT INTO tickets
          (tenant_id, ticket_id, title, state, bucket, priority,
           actor_json, owner_id, strength, policy_version, scope_json,
           created_at, updated_at)
        VALUES (?, ?, ?, 'open', 'queued', ?, ?, ?, 'explicit', ?, ?, ?, ?)
        """,
        (tenant, ticket_id, title, priority,
         json.dumps({"id": created_by, "kind": "user"}),
         created_by,
         policy_version, json.dumps(scope), now, now),
    )
    conn.execute(
        """
        INSERT INTO mandates
          (tenant_id, mandate_id, ticket_id, policy_version, scope_json,
           strength, matched_rules_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (tenant, mandate_id, ticket_id, policy_version, json.dumps(scope),
         "explicit", json.dumps(["manual"]), now),
    )
    # CAP-06: the execution thread comes from the factory; manual tickets have
    # no expert, so this inherits nothing and stays a plain system thread.
    thread = conversations.create_thread(
        conn, tenant_id=tenant, owner_id="system", title=title,
    )
    thread_id = thread.thread_id
    conn.commit()
    link_thread(conn, ticket_id, thread_id)
    if executor_kind != "builtin":
        external_exec.set_executor_hint(
            conn, ticket_id, executor_kind, by=created_by, commit=False,
        )
    if content and content.strip():
        conn.execute(
            """
            INSERT INTO timeline_events
              (event_id, tenant_id, ticket_id, kind, title, actor, payload_json,
               created_at)
            VALUES (?, ?, ?, 'human_message', '人工消息', ?, ?, ?)
            """,
            ("tl_" + secrets.token_hex(8), tenant, ticket_id, created_by,
             json.dumps({"content": content[:4000]}, ensure_ascii=False), now),
        )
        conn.commit()
    store.append(
        thread_id,
        "ticket.opened",
        {
            "ticket_id": ticket_id, "title": title, "source_id": None,
            "executor": executor_kind,
            "mandate": {
                "policy_version": policy_version, "scope": scope,
                "strength": "explicit", "matched_rules": ["manual"],
                "actor": {"kind": "user", "id": created_by},
                "granted_at": now,
            },
            "event_thread_id": thread_id,
        },
        tenant_id=tenant,
    )
    return ticket_id

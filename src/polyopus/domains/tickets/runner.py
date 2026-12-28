"""Ticket assignment runner: claim, drive a turn, report and open attentions.

P1-09 split from ``tickets/service.py``; re-exported there for compatibility.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import threading
from pathlib import Path
from typing import Any

from polyopus.domains import conversations
from polyopus.domains import runtime as domain_runtime
from polyopus.domains.tickets.budget import Budget, _budget_exceeded, _budget_summary
from polyopus.domains.tickets.common import (
    TENANT,
    _latest_human_message,
    _now,
    _release_subscriptions,
    _tenant_of_ticket,
    _ticket,
    _usage_of_thread,
)
from polyopus.domains.tickets.lifecycle import thread_of_ticket
from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore


def assign(conn: sqlite3.Connection, store: EventStore, ticket_id: str) -> str:
    """Create the next assignment; UNIQUE(ticket, attempt) arbitrates races.

    Two workers claiming the same queued ticket compute the same next
    attempt number; exactly one INSERT succeeds (docs/48 V05-07) — the loser
    sees sqlite3.IntegrityError and skips.
    """
    ticket = _ticket(conn, ticket_id)
    tenant = str(ticket["tenant_id"] or TENANT)
    if str(ticket["state"]) != "open":
        # stop() may win the race after the loop claimed the ticket; never
        # move an ended ticket back to running.
        raise AppError("CONFLICT", details={
            "reason": "ticket_ended", "ticketId": ticket_id,
        })
    thread_id = thread_of_ticket(conn, ticket_id)
    assignment_id = "as_" + secrets.token_hex(8)
    now = _now()
    attempt = 0
    from polyopus.domains.tickets import external as external_exec

    executor = external_exec.executor_hint_of(conn, ticket_id)
    with transaction(conn):
        claimed = conn.execute(
            "UPDATE tickets SET bucket = 'running', summary = '执行中',"
            " updated_at = ? WHERE ticket_id = ? AND state = 'open'",
            (now, ticket_id),
        )
        if claimed.rowcount != 1:
            raise AppError("CONFLICT", details={
                "reason": "ticket_ended", "ticketId": ticket_id,
            })
        attempt = int(
            conn.execute(
                "SELECT COALESCE(MAX(attempt), 0) + 1 FROM assignments "
                "WHERE ticket_id = ?", (ticket_id,),
            ).fetchone()[0]
        )
        conn.execute(
            """
            INSERT INTO assignments
              (tenant_id, assignment_id, ticket_id, executor, state, attempt,
               started_at)
            VALUES (?, ?, ?, ?, 'pending', ?, ?)
            """,
            (tenant, assignment_id, ticket_id, executor, attempt, now),
        )
    store.append(
        thread_id,
        "assignment.started",
        {"assignment_id": assignment_id, "ticket_id": ticket_id,
         "executor_kind": executor, "attempt": attempt},
        tenant_id=tenant,
    )
    return assignment_id


def _default_engine_config() -> object:
    """Ticket turns get the same workspace/tool wiring as chat turns."""
    from pathlib import Path

    from polyopus.config import load_settings

    path = Path(load_settings().workspace_dir)
    path.mkdir(parents=True, exist_ok=True)
    return domain_runtime.engine_config(path)


def run_assignment(
    conn: sqlite3.Connection,
    store: EventStore,
    ticket_id: str,
    *,
    content: str | None = None,
    engine_config: object | None = None,
) -> str:
    """Drive one assignment to a Report. Returns the report state."""
    ticket = _ticket(conn, ticket_id)
    tenant = str(ticket["tenant_id"] or TENANT)
    thread_id = thread_of_ticket(conn, ticket_id)
    assignment_id = assign(conn, store, ticket_id)

    conn.execute(
        "UPDATE assignments SET state = 'running', heartbeat_at = ? "
        "WHERE assignment_id = ?",
        (_now(), assignment_id),
    )
    conn.commit()

    # O-09: a long ticket turn must keep its heartbeat fresh so the watchdog
    # does not requeue a live assignment.
    heartbeat_stop = _start_assignment_heartbeat(conn, assignment_id)
    try:
        return _run_assignment_body(
            conn, store, ticket, ticket_id, tenant, thread_id, assignment_id,
            content=content, engine_config=engine_config,
        )
    finally:
        heartbeat_stop.set()


def _db_target(conn: sqlite3.Connection) -> Any:
    """Return the SQLite path or PostgreSQL DSN for a heartbeat connection."""
    from polyopus.platform.db.dialect import POSTGRESQL, dialect_of_connection

    if dialect_of_connection(conn) == POSTGRESQL:
        dsn = str(getattr(conn, "dsn", "") or "")
        if not dsn:
            from polyopus.config import load_settings

            dsn = str(load_settings().database_url or "")
        return dsn
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
    except sqlite3.Error:
        return None
    for row in rows:
        if len(row) >= 3 and str(row[1]) == "main" and row[2]:
            return Path(str(row[2])).resolve()
    return None


ASSIGNMENT_HEARTBEAT_SECONDS = 15.0


def _start_assignment_heartbeat(
    conn: sqlite3.Connection, assignment_id: str,
    *, interval: float | None = None,
) -> threading.Event:
    interval_value = (
        ASSIGNMENT_HEARTBEAT_SECONDS if interval is None else interval
    )
    stop = threading.Event()
    target = _db_target(conn)
    if not target:
        return stop

    def beat() -> None:
        from polyopus.platform.db.connection import open_connection

        hconn: Any = None
        try:
            hconn = open_connection(target)
            while not stop.wait(max(0.05, float(interval_value))):
                try:
                    cur = hconn.execute(
                        "UPDATE assignments SET heartbeat_at = ?"
                        " WHERE assignment_id = ? AND state = 'running'",
                        (_now(), assignment_id),
                    )
                    hconn.commit()
                    if cur.rowcount == 0:
                        return
                except Exception:  # noqa: BLE001 - heartbeat is best effort
                    pass
        finally:
            if hconn is not None:
                hconn.close()

    threading.Thread(
        target=beat, name=f"assignment-heartbeat-{assignment_id}", daemon=True,
    ).start()
    return stop


def _precheck_assignment(
    conn: sqlite3.Connection,
    ticket: sqlite3.Row,
    tenant: str,
    thread_id: str,
) -> tuple[bool, str, Any, Any, str | None]:
    """V05-18 source/day + V1-05/CAP-22a tenant/user/expert quota precheck."""
    budget = Budget.of(ticket)
    from polyopus.domains.usage import budget_guard
    from polyopus.domains.usage import quota as quota_svc

    actor = json.loads(ticket["actor_json"] or "{}").get("id")
    quota_subject = quota_svc.subject_for_actor(
        conn, tenant_id=tenant, actor_id=str(actor) if actor else None,
    )
    thread_agent = conn.execute(
        "SELECT agent_id FROM threads WHERE thread_id = ?", (thread_id,),
    ).fetchone()
    quota_agent = (
        str(thread_agent[0]) if thread_agent is not None and thread_agent[0]
        else None
    )
    breaker = budget_guard.active_for_assignment(
        conn, tenant_id=tenant, ticket=ticket, user_id=quota_subject,
        agent_id=quota_agent,
    )
    quota_violation = None
    if breaker is not None:
        pre_exceeded, pre_reason = True, "budget_circuit_open"
    else:
        quota_violation = quota_svc.check(
            conn, tenant_id=tenant, user_id=quota_subject, agent_id=quota_agent,
            model=quota_svc.default_model(conn, tenant_id=tenant),
        )
        if quota_violation is not None:
            pre_exceeded = True
            pre_reason = (
                "expert_access_denied" if quota_violation.denied
                else "quota_exceeded"
            )
        else:
            pre_exceeded, pre_reason = _budget_exceeded(conn, ticket, budget)
    return pre_exceeded, pre_reason, breaker, quota_violation, quota_subject


def _run_assignment_body(
    conn: sqlite3.Connection,
    store: EventStore,
    ticket: sqlite3.Row,
    ticket_id: str,
    tenant: str,
    thread_id: str,
    assignment_id: str,
    *,
    content: str | None = None,
    engine_config: object | None = None,
) -> str:
    status = "blocked"
    (
        pre_exceeded, pre_reason, breaker, quota_violation, quota_subject,
    ) = _precheck_assignment(conn, ticket, tenant, thread_id)
    if not pre_exceeded:
        # S8 人消息优先：a resumed ticket is driven by the latest human
        # instruction, not the original webhook title (which may just loop back
        # into the same approval pause)
        text = content or _latest_human_message(conn, ticket_id) or str(ticket["title"])
        turn_id, _ = conversations.post_turn(
            conn, store,
            tenant_id=tenant, owner_id="system", thread_id=thread_id,
            content=text, status="running",
            quota_user_id=quota_subject,
        )
        try:
            config = engine_config or _default_engine_config()
            result = asyncio.run(
                domain_runtime.run_turn(
                    conn, store, turn_id, owner=f"as:{assignment_id}",
                    config=config,
                )
            )
            status = result if result in ("completed", "waiting_approval") else "failed"
        except AppError as exc:
            if exc.normalized_code() == "THREAD_TURN_ACTIVE":
                status = "waiting_approval"
            else:
                raise

    return _complete_assignment(
        conn, store, ticket, ticket_id, tenant, thread_id, assignment_id,
        status=status, pre_exceeded=pre_exceeded, pre_reason=pre_reason,
        breaker=breaker, quota_violation=quota_violation,
    )


def _complete_assignment(
    conn: sqlite3.Connection,
    store: EventStore,
    ticket: sqlite3.Row,
    ticket_id: str,
    tenant: str,
    thread_id: str,
    assignment_id: str,
    *,
    status: str,
    pre_exceeded: bool = False,
    pre_reason: str = "",
    breaker: Any = None,
    quota_violation: Any = None,
) -> str:
    """Write Report + ticket effects for an assignment outcome."""
    from polyopus.domains.usage import budget_guard

    budget = Budget.of(ticket)
    total_tokens = _usage_of_thread(conn, thread_id)
    if pre_exceeded:
        exceeded, budget_reason = True, pre_reason
    else:
        exceeded, budget_reason = _budget_exceeded(conn, ticket, budget)
    if quota_violation is not None:
        budget_guard.trip_for_quota_violation(
            conn, tenant_id=tenant, violation=quota_violation,
        )
    if exceeded and budget_reason != "budget_circuit_open":
        budget_guard.trip_for_budget_reason(
            conn, tenant_id=tenant, ticket=ticket, reason=budget_reason,
        )
    if exceeded:
        state = "blocked"
    elif status == "completed":
        state = "ready"
    else:
        state = "waiting" if status == "waiting_approval" else "failed"

    from polyopus.domains.usage import service as usage_svc

    external_summary = ""
    external_facts: dict[str, Any] = {}
    ext_row = conn.execute(
        "SELECT payload_json FROM events WHERE thread_id = ?"
        " AND type = 'executor.reported' ORDER BY id DESC LIMIT 1",
        (thread_id,),
    ).fetchone()
    if ext_row is not None and ext_row[0]:
        try:
            ext_payload = json.loads(str(ext_row[0]))
        except (TypeError, ValueError):
            ext_payload = {}
        if (
            isinstance(ext_payload, dict)
            and str(ext_payload.get("assignment_id") or "") == assignment_id
        ):
            external_summary = str(ext_payload.get("summary") or "")
            raw_facts = ext_payload.get("facts")
            if isinstance(raw_facts, dict):
                external_facts = dict(raw_facts)
    ticket_cost = usage_svc.ticket_cost_micros(conn, ticket_id, tenant_id=tenant)
    if breaker is not None:
        summary = (
            f"预算熔断：{breaker.get('scope')} 已达成本阈值，"
            f"冷却至 {breaker.get('cooldownUntil')} 后再试或调整预算"
        )
    elif quota_violation is not None:
        if quota_violation.denied:
            summary = (
                "无权调用该专家："
                f"用户 {quota_violation.subject_id} 的额度为 0"
                f"（{quota_violation.scope}/{quota_violation.window}）"
            )
        else:
            summary = (
                f"配额超限：{quota_violation.metric} 已用 {quota_violation.used} "
                f">= 上限 {quota_violation.limit}"
                f"（{quota_violation.scope}/{quota_violation.window}）"
            )
    elif exceeded:
        summary = _budget_summary(conn, ticket, budget, budget_reason, total_tokens)
    else:
        summary = external_summary or (
            f"执行 {status}（{total_tokens} tokens / {ticket_cost} micros）"
        )
    report_id = _record_report(
        conn, store, ticket_id, assignment_id, thread_id,
        state, summary,
        facts={
            **external_facts,
            "total_tokens": total_tokens,
            "cost_micros": ticket_cost,
        },
    )
    from polyopus.domains.notifications import service as notifications

    notify_title = {
        "ready": "任务完成", "blocked": "任务阻塞", "failed": "任务失败",
    }.get(state)
    if notify_title:
        notifications.notify_ticket(
            conn, ticket_id=ticket_id, kind="task", title=notify_title,
            body=summary[:500], dedupe_key=f"ticket:{ticket_id}:{state}",
        )

    now = _now()
    conn.execute(
        "UPDATE assignments SET state = 'ended', ended_at = ? WHERE assignment_id = ?",
        (now, assignment_id),
    )
    conn.commit()
    store.append(
        thread_id,
        "assignment.ended",
        {"assignment_id": assignment_id, "state": "ended", "reason": state},
        tenant_id=tenant,
    )

    # V05-09 停止后不再接新事件: when a human stop already ended the ticket,
    # the Report still lands (audit) but nothing else may mutate the ticket —
    # no bucket change, no attention, no outbound reply.
    effects = True
    if exceeded:
        block_reason = (
            "budget_circuit_open" if breaker is not None
            else ("quota_exceeded" if quota_violation is not None
                  else "budget_exceeded")
        )
        effects = _open_attention(
            conn, store, ticket_id=ticket_id, thread_id=thread_id, kind="blocked",
            reason=block_reason,
            next_action="调整配额/预算后重派，或停止工单",
            summary=summary, report_id=report_id,
        )
    elif state == "ready":
        ended = conn.execute(
            "UPDATE tickets SET state = 'ended', bucket = 'done', summary = ?,"
            " ended_at = ?, updated_at = ? "
            "WHERE ticket_id = ? AND state = 'open'",
            (summary, now, now, ticket_id),
        ).rowcount
        if ended:
            conn.commit()
            _release_subscriptions(conn, ticket_id)
            store.append(
                thread_id,
                "ticket.ended",
                {"ticket_id": ticket_id, "reason": "completed", "summary": summary},
                tenant_id=tenant,
            )
        else:
            effects = False
    elif state == "failed":
        effects = _open_attention(
            conn, store, ticket_id=ticket_id, thread_id=thread_id, kind="failed",
            reason="report_failed", next_action="查看报告后重派，或停止工单",
            summary=summary, report_id=report_id,
        )
    else:  # waiting: the approval attention already owns the inbox (P0-1)
        conn.execute(
            "UPDATE tickets SET bucket = 'attention', summary = ?, updated_at = ? "
            "WHERE ticket_id = ? AND state = 'open'",
            (summary, _now(), ticket_id),
        )
        conn.commit()
        try:
            from polyopus.domains.channels import outbound as channels

            channels.enqueue_approval_request(conn, ticket_id=ticket_id)
        except Exception:  # noqa: BLE001 - IM delivery is advisory
            pass

    if effects and state in ("ready", "blocked", "failed"):
        _enqueue_reply(conn, ticket_id, report_id, state, summary)
    return state



def enqueue_assignment(
    conn: sqlite3.Connection,
    store: EventStore,
    ticket_id: str,
    *,
    content: str | None = None,
) -> str:
    """Create assignment and enqueue its turn; execution is done by turn workers (O-15)."""
    ticket = _ticket(conn, ticket_id)
    tenant = str(ticket["tenant_id"] or TENANT)
    thread_id = thread_of_ticket(conn, ticket_id)
    assignment_id = assign(conn, store, ticket_id)
    (
        pre_exceeded, pre_reason, breaker, quota_violation, quota_subject,
    ) = _precheck_assignment(conn, ticket, tenant, thread_id)
    if pre_exceeded:
        conn.execute(
            "UPDATE assignments SET state = 'running', heartbeat_at = ?"
            " WHERE assignment_id = ?", (_now(), assignment_id),
        )
        conn.commit()
        return _complete_assignment(
            conn, store, ticket, ticket_id, tenant, thread_id, assignment_id,
            status="blocked", pre_exceeded=True, pre_reason=pre_reason,
            breaker=breaker, quota_violation=quota_violation,
        )
    text = content or _latest_human_message(conn, ticket_id) or str(ticket["title"])
    try:
        conversations.post_turn(
            conn, store,
            tenant_id=tenant, owner_id="system", thread_id=thread_id,
            content=text, status="queued",
            quota_user_id=quota_subject,
        )
    except AppError as exc:
        if exc.normalized_code() == "QUEUE_FULL":
            now = _now()
            conn.execute(
                "UPDATE assignments SET state = 'dead', ended_at = ?"
                " WHERE assignment_id = ?", (now, assignment_id),
            )
            conn.execute(
                "UPDATE tickets SET bucket = 'queued', summary = '等待重新执行',"
                " updated_at = ? WHERE ticket_id = ? AND state = 'open'"
                " AND bucket = 'running'", (now, ticket_id),
            )
            conn.commit()
        raise
    conn.execute(
        "UPDATE assignments SET state = 'running', heartbeat_at = ?"
        " WHERE assignment_id = ?", (_now(), assignment_id),
    )
    conn.commit()
    return "queued"


def observe_assignments(
    conn: sqlite3.Connection, store: EventStore,
) -> int:
    """Finalize queued ticket assignments whose turns reached a terminal state."""
    rows = conn.execute(
        "SELECT a.* FROM assignments a JOIN tickets t"
        " ON t.tenant_id = a.tenant_id AND t.ticket_id = a.ticket_id"
        " WHERE a.state = 'running' AND t.state = 'open' ORDER BY a.id",
    ).fetchall()
    finalized = 0
    for row in rows:
        ticket_id = str(row["ticket_id"])
        tenant = str(row["tenant_id"])
        assignment_id = str(row["assignment_id"])
        try:
            thread_id = thread_of_ticket(conn, ticket_id)
        except AppError:
            continue
        turn = conn.execute(
            "SELECT status FROM turns WHERE thread_id = ?"
            " ORDER BY id DESC LIMIT 1", (thread_id,),
        ).fetchone()
        if turn is None:
            continue
        turn_status = str(turn["status"])
        if turn_status in ("queued", "running", "cancel_requested"):
            conn.execute(
                "UPDATE assignments SET heartbeat_at = ? WHERE assignment_id = ?",
                (_now(), assignment_id),
            )
            conn.commit()
            continue
        claimed = conn.execute(
            "UPDATE assignments SET state = 'ended', ended_at = ?"
            " WHERE assignment_id = ? AND state = 'running'",
            (_now(), assignment_id),
        ).rowcount
        conn.commit()
        if claimed != 1:
            continue
        ticket = _ticket(conn, ticket_id)
        if turn_status == "waiting_approval":
            status = "waiting_approval"
        elif turn_status == "completed":
            status = "completed"
        else:
            status = "failed"
        _complete_assignment(
            conn, store, ticket, ticket_id, tenant, thread_id, assignment_id,
            status=status,
        )
        finalized += 1
    return finalized


def _enqueue_reply(
    conn: sqlite3.Connection,
    ticket_id: str,
    report_id: str,
    state: str,
    summary: str,
) -> None:
    """Queue the outbound reply after all ticket state is committed. A broken
    outbound must never fail the turn that produced the report (V05-08 risk
    note: outbox 异步，绝不阻塞 turn)."""
    from polyopus.platform.telemetry import log as tlog

    try:
        from polyopus.domains.outbound import service as outbound

        outbound.on_report(conn, ticket_id, report_id, state, summary)
    except Exception as exc:  # noqa: BLE001 - log and move on
        tlog.log(tlog.get_logger("polyopus.tickets"), 30, "outbound.enqueue_failed",
                 ticket_id=ticket_id, report_id=report_id, error=str(exc))
    try:
        from polyopus.domains.channels import outbound as channels

        channels.enqueue_ticket_reply(
            conn, ticket_id=ticket_id, state=state, summary=summary,
        )
    except Exception as exc:  # noqa: BLE001 - IM delivery is advisory
        tlog.log(tlog.get_logger("polyopus.tickets"), 30, "channel.reply_failed",
                 ticket_id=ticket_id, error=str(exc))


def _record_report(
    conn: sqlite3.Connection,
    store: EventStore,
    ticket_id: str,
    assignment_id: str,
    thread_id: str,
    state: str,
    summary: str,
    *,
    facts: dict[str, Any] | None = None,
) -> str:
    report_id = "rp_" + secrets.token_hex(8)
    tenant = _tenant_of_ticket(conn, ticket_id)
    conn.execute(
        """
        INSERT INTO reports
          (report_id, tenant_id, ticket_id, assignment_id, state, summary,
           progress, facts_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (report_id, tenant, ticket_id, assignment_id, state, summary,
         1.0 if state == "ready" else 0.0,
         json.dumps(facts or {}, ensure_ascii=False), _now()),
    )
    conn.commit()
    store.append(
        thread_id,
        "assignment.reported",
        {
            "assignment_id": assignment_id,
            "state": state,
            "summary": summary,
            "facts": facts or {},
        },
        tenant_id=tenant,
    )
    return report_id


def _open_attention(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    ticket_id: str,
    thread_id: str,
    kind: str,  # blocked | failed
    reason: str,
    next_action: str,
    summary: str,
    report_id: str,
) -> bool:
    """V05-09: structured Attention for blocked/failed Reports.

    Payload carries only structured fields — reason/next_action/report_id —
    per docs/46 P0-1 (attention is never inferred from free text; `summary`
    stays as the human rendering the inbox already shows). Returns False
    when the ticket is no longer open (human stop won the race): 停止后
    不再接新事件.
    """
    row = conn.execute(
        "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,)
    ).fetchone()
    if row is None or str(row["state"]) != "open":
        return False
    tenant = _tenant_of_ticket(conn, ticket_id)
    attention_id = "at_" + secrets.token_hex(8)
    now = _now()
    expires = now + 24 * 3600
    conn.execute(
        """
        INSERT INTO attentions
          (tenant_id, attention_id, ticket_id, turn_id, kind, source_type,
           source_id, payload_json, status, expires_at, created_at)
        VALUES (?, ?, ?, NULL, ?, 'ticket', ?, ?, 'pending', ?, ?)
        """,
        (tenant, attention_id, ticket_id, kind, ticket_id,
         json.dumps({"reason": reason, "next_action": next_action,
                     "summary": summary, "report_id": report_id},
                    ensure_ascii=False),
         expires, now),
    )
    conn.execute(
        "UPDATE tickets SET bucket = 'attention', summary = ?, updated_at = ? "
        "WHERE ticket_id = ? AND state = 'open'",
        (summary, now, ticket_id),
    )
    conn.commit()
    store.append(
        thread_id,
        "attention.requested",
        {
            "attention_id": attention_id,
            "ticket_id": ticket_id,
            "kind": kind,
            "reason": reason,
            "question": summary,
            "expires_at": expires,
        },
        tenant_id=tenant,
    )
    return True


# ---- card 6: human stop + watchdog ------------------------------------------

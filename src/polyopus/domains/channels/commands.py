"""Feishu command and interactive-card actions (P1-09 split from service).

Handles ``/approve`` / ``/reject`` text commands and card button clicks
(approve/deny/retry/stop). Public callers and tests continue to import these
through :mod:`polyopus.domains.channels.service` for compatibility.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from polyopus.domains import runtime as domain_runtime
from polyopus.domains.audit import service as audit
from polyopus.domains.channels.adapters import get_adapter
from polyopus.domains.channels.outbound import (
    _approval_parts,
    _db_file,
    _origin_inbound,
    _ticket_url,
)
from polyopus.domains.channels.outbound import enqueue_text as enqueue_text
from polyopus.domains.channels.transport import (
    _config,
    _normalize_approvers,
    _record_message,
)
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.channels")


def _workspace() -> Path:
    """Resolve through the service module so test monkeypatches keep working."""
    from polyopus.domains.channels import service as _service

    return _service._workspace()


def _parse_command(text: str) -> tuple[str, str | None] | None:
    cleaned = re.sub(r"^(?:@\S+\s+)+", "", text.strip())
    parts = cleaned.split()
    if not parts:
        return None
    decision = {
        "/approve": "approved",
        "/reject": "denied",
        "/批准": "approved",
        "/拒绝": "denied",
    }.get(parts[0].lower())
    if decision is None:
        return None
    return decision, parts[1] if len(parts) > 1 else None


def _latest_ticket_for_chat(
    conn: sqlite3.Connection, *, tenant_id: str, channel_id: str, chat_id: str,
) -> sqlite3.Row | None:
    return cast(sqlite3.Row | None, conn.execute(
        """
        SELECT ticket_id, thread_id FROM channel_messages
        WHERE tenant_id = ? AND channel_id = ? AND direction = 'inbound'
          AND ticket_id IS NOT NULL
          AND json_extract(payload_json, '$.event.message.chat_id') = ?
        ORDER BY id DESC LIMIT 1
        """,
        (tenant_id, channel_id, chat_id),
    ).fetchone())


def _ticket_creator(conn: sqlite3.Connection, ticket_id: str) -> str | None:
    """Open id of the sender whose message opened the ticket."""
    row = conn.execute(
        "SELECT actor_id FROM channel_messages"
        " WHERE direction = 'inbound' AND ticket_id = ?"
        " ORDER BY id ASC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    value = str(row["actor_id"] or "") if row is not None else ""
    return value or None


def _approver_check(
    conn: sqlite3.Connection, row: sqlite3.Row, ticket_id: str, actor: str,
) -> tuple[bool, str | None]:
    configured = _config(row).get("approvers")
    approvers = set(_normalize_approvers(
        configured if isinstance(configured, list) else None
    ))
    creator = _ticket_creator(conn, ticket_id)
    allowed = actor not in ("", "unknown") and (
        actor in approvers or actor == creator
    )
    return allowed, creator


def _handle_command(
    conn: sqlite3.Connection,
    store: EventStore,
    row: sqlite3.Row,
    *,
    tenant_id: str,
    channel_id: str,
    chat_id: str,
    actor: str,
    text: str,
    body: dict[str, Any],
    external_id: str,
    actor_id: str | None = None,
) -> dict[str, Any]:
    parsed = _parse_command(text)
    assert parsed is not None
    decision, target = parsed
    inserted = _record_message(
        conn, tenant_id=tenant_id, channel_id=channel_id,
        direction="inbound", external_id=external_id,
        thread_id=None, ticket_id=None, actor_id=actor_id or actor,
        actor_kind="user", payload=body, status="command",
    )
    if not inserted:
        return {"duplicate": True, "externalId": external_id}

    found = _latest_ticket_for_chat(
        conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
    )
    if found is None:
        enqueue_text(
            conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
            text="当前没有待处理审批。",
        )
        return {"ignored": "no_ticket"}

    ticket_id = str(found["ticket_id"])
    thread_id = str(found["thread_id"] or "")
    allowed, creator = _approver_check(conn, row, ticket_id, actor)
    if not allowed:
        audit.record(
            conn, tenant_id=tenant_id, action="channel.approval_denied",
            result="denied", actor_id=actor, resource_type="ticket",
            resource_id=ticket_id,
            detail={"channelId": channel_id, "creator": creator},
        )
        enqueue_text(
            conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
            text="你没有审批权限：只有任务创建人或通道审批人可以处理该审批。",
            ticket_id=ticket_id, thread_id=thread_id or None,
        )
        return {"denied": "not_approver", "ticketId": ticket_id}
    pending = conn.execute(
        "SELECT attention_id, source_id, turn_id FROM attentions"
        " WHERE tenant_id = ? AND ticket_id = ? AND status = 'pending'"
        " AND source_type = 'approval' ORDER BY id DESC",
        (tenant_id, ticket_id),
    ).fetchall()
    attention = None
    if target:
        attention = next(
            (item for item in pending if str(item["attention_id"]) == target), None,
        )
    elif pending:
        attention = pending[0]
    if attention is None:
        enqueue_text(
            conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
            text=f"没有匹配的待处理审批{f'：{target}' if target else '。'}",
            ticket_id=ticket_id, thread_id=thread_id or None,
        )
        return {"ignored": "no_attention", "ticketId": ticket_id}

    from polyopus.domains.attention import service as attention_svc
    from polyopus.domains.tickets import service as tickets

    effective_decision = decision
    try:
        effective_decision = attention_svc.resolve(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            approval_id=str(attention["source_id"]), decision=decision,
            by=actor,
        )
        status = domain_runtime.resume_after_approval(
            conn, store, str(attention["turn_id"]), owner="channel",
            decision=effective_decision,
            config=domain_runtime.engine_config(_workspace()),
        )
        expired = effective_decision == "denied" and decision == "approved"
        if expired:
            ack = "审批已过期，已按拒绝处理。"
        elif effective_decision.startswith("approved") and status == "waiting_approval":
            ack = "已批准，还有一个审批待处理。"
        elif effective_decision.startswith("approved"):
            ack = "已批准，任务继续。"
        else:
            ack = "已拒绝，任务结束。"
        enqueue_text(
            conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
            text=ack, ticket_id=ticket_id, thread_id=thread_id or None,
        )
        if status != "waiting_approval":
            tickets.finish_after_attention(
                conn, store, ticket_id, decision=effective_decision,
                expired=expired,
                execution_failed=(status == "failed"),
            )
    except Exception as exc:  # noqa: BLE001 - reply with a readable failure
        enqueue_text(
            conn, tenant_id=tenant_id, channel_id=channel_id, chat_id=chat_id,
            text=f"审批处理失败：{exc}", ticket_id=ticket_id,
            thread_id=thread_id or None,
        )
    return {
        "ticketId": ticket_id,
        "attentionId": attention["attention_id"],
        "decision": effective_decision,
    }


def _resume_after_card(
    db_path: str | None, tenant_id: str, turn_id: str,
    decision: str, ticket_id: str, *, expired: bool = False,
) -> None:
    """Continue the paused turn after a card decision (runs post-response)."""
    from polyopus.config import load_settings
    from polyopus.domains.tickets import service as tickets
    from polyopus.platform.db.migrator import connect

    conn = None
    try:
        target = Path(db_path) if db_path else load_settings().resolved_db_path()
        conn = connect(target)
        store = EventStore(conn)
        status = domain_runtime.resume_after_approval(
            conn, store, turn_id, owner="channel-card", decision=decision,
            config=domain_runtime.engine_config(_workspace()),
        )
        if status != "waiting_approval":
            tickets.finish_after_attention(
                conn, store, ticket_id, decision=decision, expired=expired,
                execution_failed=(status == "failed"),
            )
    except Exception as exc:  # noqa: BLE001 - card ack already returned
        tlog.log(
            logger, 40, "channel.card_resume_failed",
            tenant_id=tenant_id, ticket_id=ticket_id, error=str(exc),
        )
    finally:
        if conn is not None:
            conn.close()


def _approval_state(
    conn: sqlite3.Connection, tenant_id: str, approval_id: str,
) -> str:
    """Terminal card state for an approval row: approved/denied/expired/closed."""
    row = conn.execute(
        "SELECT status FROM approvals WHERE tenant_id = ? AND approval_id = ?",
        (tenant_id, approval_id),
    ).fetchone()
    if row is None:
        return "closed"
    state = str(row["status"])
    if state in ("approved", "approved_session"):
        return state
    if state == "denied":
        return "denied"
    return "expired" if state == "expired" else "closed"


def _handle_retry_action(
    conn: sqlite3.Connection,
    store: EventStore,
    row: sqlite3.Row,
    *,
    tenant_id: str,
    channel_id: str,
    event: dict[str, Any],
    value: dict[str, Any],
) -> dict[str, Any]:
    """Re-queue a blocked/failed ticket from its result card."""
    operator = str(((event.get("operator") or {}).get("open_id")) or "unknown")
    ticket_id = str(value.get("ticketId") or "")
    if not ticket_id:
        return {"toast": {"type": "error", "content": "无法识别的任务操作"}}
    ticket = conn.execute(
        "SELECT title, state FROM tickets WHERE tenant_id = ? AND ticket_id = ?",
        (tenant_id, ticket_id),
    ).fetchone()
    if ticket is None:
        return {"toast": {"type": "error", "content": "任务不存在或已删除"}}
    ticket_title = str(ticket["title"] or "")
    if str(ticket["state"]) != "open":
        return {"toast": {"type": "info", "content": "任务已结束。"}}

    allowed, creator = _approver_check(conn, row, ticket_id, operator)
    if not allowed:
        audit.record(
            conn, tenant_id=tenant_id, action="channel.retry_denied",
            result="denied", actor_id=operator, resource_type="ticket",
            resource_id=ticket_id,
            detail={"channelId": channel_id, "creator": creator, "via": "card"},
        )
        return {"toast": {"type": "error", "content": "你没有权限重新运行该任务"}}

    from polyopus.domains.attention import service as attention
    from polyopus.domains.tickets import service as tickets

    try:
        thread_id = tickets.thread_of_ticket(conn, ticket_id)
        # reassign refuses while an attention is pending: the blocker that
        # produced this card must be closed first.
        attention.dismiss_for_ticket(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            ticket_id=ticket_id, by=operator,
        )
        tickets.reassign(conn, store, ticket_id, by=operator, tenant_id=tenant_id)
    except Exception as exc:  # noqa: BLE001 - report a readable toast
        tlog.log(
            logger, 30, "channel.retry_failed",
            ticket_id=ticket_id, error=str(exc),
        )
        return {"toast": {"type": "error", "content": "重新运行失败，请到任务页处理"}}

    return {
        "toast": {"type": "success", "content": "已重新排队，任务将继续执行。"},
        "card": {
            "type": "raw",
            "data": get_adapter(str(row["kind"])).result_card(
                state="queued",
                summary="已按你的操作重新排队。",
                ticket_title=ticket_title,
                ticket_url=_ticket_url(ticket_id),
            ),
        },
    }


def _handle_stop_action(
    conn: sqlite3.Connection,
    store: EventStore,
    row: sqlite3.Row,
    *,
    tenant_id: str,
    channel_id: str,
    event: dict[str, Any],
    value: dict[str, Any],
) -> dict[str, Any]:
    """Stop a blocked/failed ticket from its result card (confirm on client)."""
    operator = str(((event.get("operator") or {}).get("open_id")) or "unknown")
    ticket_id = str(value.get("ticketId") or "")
    if not ticket_id:
        return {"toast": {"type": "error", "content": "无法识别的任务操作"}}
    ticket = conn.execute(
        "SELECT title, state FROM tickets WHERE tenant_id = ? AND ticket_id = ?",
        (tenant_id, ticket_id),
    ).fetchone()
    if ticket is None:
        return {"toast": {"type": "error", "content": "任务不存在或已删除"}}
    ticket_title = str(ticket["title"] or "")
    if str(ticket["state"]) != "open":
        return {"toast": {"type": "info", "content": "任务已结束。"}}

    allowed, creator = _approver_check(conn, row, ticket_id, operator)
    if not allowed:
        audit.record(
            conn, tenant_id=tenant_id, action="channel.stop_denied",
            result="denied", actor_id=operator, resource_type="ticket",
            resource_id=ticket_id,
            detail={"channelId": channel_id, "creator": creator, "via": "card"},
        )
        return {"toast": {"type": "error", "content": "你没有权限停止该任务"}}

    from polyopus.domains.tickets import service as tickets

    try:
        tickets.stop(conn, store, ticket_id, by=operator, tenant_id=tenant_id)
    except Exception as exc:  # noqa: BLE001 - report a readable toast
        tlog.log(
            logger, 30, "channel.stop_failed",
            ticket_id=ticket_id, error=str(exc),
        )
        return {"toast": {"type": "error", "content": "停止任务失败"}}

    return {
        "toast": {"type": "success", "content": "任务已停止。"},
        "card": {
            "type": "raw",
            "data": get_adapter(str(row["kind"])).result_card(
                state="cancelled",
                summary="已按你的操作停止任务。",
                ticket_title=ticket_title,
                ticket_url=_ticket_url(ticket_id),
            ),
        },
    }


def _handle_card_action(
    conn: sqlite3.Connection,
    store: EventStore,
    row: sqlite3.Row,
    *,
    tenant_id: str,
    channel_id: str,
    event: dict[str, Any],
    schedule: Callable[..., None] | None,
) -> dict[str, Any]:
    """Approve/deny from an interactive card button."""
    operator = str(((event.get("operator") or {}).get("open_id")) or "unknown")
    raw_value = (event.get("action") or {}).get("value")
    value = raw_value if isinstance(raw_value, dict) else {}
    action = str(value.get("action") or "")
    if action == "stop":
        return _handle_stop_action(
            conn, store, row,
            tenant_id=tenant_id, channel_id=channel_id, event=event, value=value,
        )
    if action == "retry":
        return _handle_retry_action(
            conn, store, row,
            tenant_id=tenant_id, channel_id=channel_id, event=event, value=value,
        )
    decision = str(value.get("decision") or "")
    attention_id = str(value.get("attentionId") or "")
    if decision not in ("approved", "approved_session", "denied") or not attention_id:
        return {"toast": {"type": "error", "content": "无法识别的审批操作"}}

    attention = conn.execute(
        "SELECT attention_id, ticket_id, turn_id, source_id, status, payload_json"
        " FROM attentions WHERE tenant_id = ? AND attention_id = ?"
        " AND source_type = 'approval' ORDER BY id DESC LIMIT 1",
        (tenant_id, attention_id),
    ).fetchone()
    if attention is None:
        return {"toast": {"type": "error", "content": "无法识别的审批操作"}}

    ticket_id = str(attention["ticket_id"] or "")
    title_row = conn.execute(
        "SELECT title FROM tickets WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()
    ticket_title = str(title_row[0] if title_row is not None else "")
    try:
        payload_value = json.loads(str(attention["payload_json"] or "{}"))
    except ValueError:
        payload_value = {}
    label, tool_key, preview = _approval_parts(
        payload_value if isinstance(payload_value, dict) else {}
    )

    def response(state: str, toast_type: str, content: str) -> dict[str, Any]:
        return {
            "toast": {"type": toast_type, "content": content},
            # card.action.trigger must reply with {"type": "raw", "data": card},
            # otherwise Feishu reports 200673 and the card is never refreshed.
            "card": {
                "type": "raw",
                "data": get_adapter(str(row["kind"])).closed_card(
                    ticket_title=ticket_title, state=state,
                    tool_label=label, tool_key=tool_key, args_preview=preview,
                ),
            },
        }

    attention_status = str(attention["status"])
    if attention_status != "pending":
        ticket = conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = ?", (ticket_id,),
        ).fetchone()
        ended = ticket is not None and str(ticket["state"]) == "ended"
        if attention_status == "dismissed" and ended:
            # A human stop closed the ticket and dismissed the approval; the
            # card still shows buttons only when the click was late.
            return {
                "toast": {"type": "info", "content": "任务已停止。"},
                "card": {
                    "type": "raw",
                    "data": get_adapter(str(row["kind"])).result_card(
                        state="cancelled",
                        summary="任务已停止。",
                        ticket_title=ticket_title,
                        ticket_url=_ticket_url(ticket_id),
                    ),
                },
            }
        state = (
            "expired" if attention_status == "expired"
            else _approval_state(conn, tenant_id, str(attention["source_id"]))
        )
        if state == "expired":
            return response("expired", "warning", "该审批已过期，已按拒绝处理。")
        if ended:
            # The result card may already own this message; never downgrade it
            # back to a decision card, the toast is enough.
            return {"toast": {"type": "info", "content": "该审批已处理。"}}
        return response(state, "info", "该审批已处理。")

    inbound = _origin_inbound(conn, ticket_id) if ticket_id else None
    thread_id = str(inbound["thread_id"] or "") if inbound is not None else ""
    allowed, creator = _approver_check(conn, row, ticket_id, operator)
    if not allowed:
        audit.record(
            conn, tenant_id=tenant_id, action="channel.approval_denied",
            result="denied", actor_id=operator, resource_type="ticket",
            resource_id=ticket_id,
            detail={"channelId": channel_id, "creator": creator, "via": "card"},
        )
        return {"toast": {"type": "error", "content": "你没有审批权限"}}

    from polyopus.domains.attention import service as attention_svc

    try:
        effective = attention_svc.resolve(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            approval_id=str(attention["source_id"]), decision=decision,
            by=operator,
        )
    except AppError as exc:
        if exc.normalized_code() == "ATTENTION_ALREADY_RESOLVED":
            return response(
                _approval_state(conn, tenant_id, str(attention["source_id"])),
                "info", "该审批已处理。",
            )
        tlog.log(
            logger, 30, "channel.card_resolve_failed",
            attention_id=attention_id, error=str(exc),
        )
        return {"toast": {"type": "error", "content": "审批处理失败"}}
    except Exception as exc:  # noqa: BLE001 - report a readable toast
        tlog.log(
            logger, 30, "channel.card_resolve_failed",
            attention_id=attention_id, error=str(exc),
        )
        return {"toast": {"type": "error", "content": "审批处理失败"}}

    # A pending approval past its deadline resolves to `denied` even when the
    # button said approve; resume and report must follow the actual decision.
    expired = effective == "denied" and decision != "denied"
    db_path = _db_file(conn)
    if schedule is None:
        _resume_after_card(
            db_path, tenant_id, str(attention["turn_id"]), effective, ticket_id,
            expired=expired,
        )
    else:
        schedule(
            _resume_after_card,
            db_path, tenant_id, str(attention["turn_id"]), effective, ticket_id,
            expired=expired,
        )
    if expired:
        return response("expired", "warning", "审批已过期，已按拒绝处理。")
    if effective == "approved_session":
        return response(
            "approved_session", "success",
            "已允许本次操作；高风险工具不会加入本会话白名单。",
        )
    if effective.startswith("approved"):
        return response("approved", "success", "已批准，任务继续。")
    return response("denied", "success", "已拒绝，任务结束。")

"""Ticket budget gate: per-ticket, per-source/day and instance/day limits.

P1-09 split from ``tickets/service.py``; re-exported there for compatibility.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from dataclasses import dataclass
from typing import Any

from polyopus.domains.tickets.common import (
    TENANT,
    _now,
    _ticket,
    _usage_of_thread,
)
from polyopus.domains.tickets.lifecycle import thread_of_ticket
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore


@dataclass(frozen=True)
class Budget:
    max_total_tokens: int | None = None
    max_cost_micros: int | None = None

    @staticmethod
    def of(ticket_row: sqlite3.Row) -> Budget:
        raw = ticket_row["budget_json"]
        if not raw:
            return Budget()
        data: dict[str, Any] = json.loads(raw)
        tokens = data.get("max_total_tokens")
        cost = data.get("max_cost_micros")
        return Budget(
            max_total_tokens=int(tokens) if tokens else None,
            max_cost_micros=int(cost) if cost else None,
        )


def _budget_exceeded(
    conn: sqlite3.Connection, ticket: sqlite3.Row, budget: Budget
) -> tuple[bool, str]:
    """V05-18 three-layer budget check: ticket (tokens/cost), source/day,
    instance/day. Returns (exceeded, reason)."""
    from polyopus.config import load_settings
    from polyopus.domains.intake import service as intake
    from polyopus.domains.usage import service as usage_svc

    ticket_id = str(ticket["ticket_id"])
    tenant = str(ticket["tenant_id"] or TENANT)
    thread_id = thread_of_ticket(conn, ticket_id)
    total_tokens = _usage_of_thread(conn, thread_id)
    if (
        budget.max_total_tokens is not None
        and total_tokens > budget.max_total_tokens
    ):
        return True, "ticket_tokens"

    cost = usage_svc.ticket_cost_micros(conn, ticket_id, tenant_id=tenant)
    if budget.max_cost_micros is not None and cost > budget.max_cost_micros:
        return True, "ticket_cost"

    source_id = ticket["source_id"]
    if source_id:
        source = conn.execute(
            "SELECT * FROM sources WHERE tenant_id = ? AND source_id = ?",
            (tenant, str(source_id)),
        ).fetchone()
        if source is not None:
            cfg = intake.config_of(source)
            if cfg.max_cost_micros_per_day is not None:
                daily = usage_svc.source_day_cost_micros(conn, str(source_id), tenant_id=tenant)
                if daily > cfg.max_cost_micros_per_day:
                    return True, "source_daily_cost"

    instance_daily = int(load_settings().daily_cost_budget_micros)
    if instance_daily > 0:
        daily = usage_svc.tenant_day_cost_micros(conn, tenant_id=tenant)
        if daily > instance_daily:
            return True, "tenant_daily_cost"
    return False, ""


def _budget_summary(
    conn: sqlite3.Connection,
    ticket: sqlite3.Row,
    budget: Budget,
    reason: str,
    total_tokens: int,
) -> str:
    from polyopus.domains.usage import service as usage_svc

    ticket_id = str(ticket["ticket_id"])
    tenant = str(ticket["tenant_id"] or TENANT)
    if reason == "ticket_tokens":
        return f"预算超限：已用 {total_tokens} tokens > 上限 {budget.max_total_tokens}"
    if reason == "ticket_cost":
        cost = usage_svc.ticket_cost_micros(conn, ticket_id, tenant_id=tenant)
        return f"预算超限：ticket 已用 {cost} micros > 上限 {budget.max_cost_micros} micros"
    if reason == "source_daily_cost":
        cost = usage_svc.source_day_cost_micros(conn, str(ticket["source_id"]), tenant_id=tenant)
        return f"预算超限：source 今日已用 {cost} micros > 每日上限"
    if reason == "tenant_daily_cost":
        cost = usage_svc.tenant_day_cost_micros(conn, tenant_id=tenant)
        return f"预算超限：实例今日已用 {cost} micros > 每日上限"
    return f"预算超限：{reason or 'unknown'}"


# ---- card 4: assignment + run + report --------------------------------------


def add_budget(
    conn: sqlite3.Connection,
    store: EventStore,
    ticket_id: str,
    *,
    by: str,
    additional_cost_micros: int = 0,
    additional_tokens: int = 0,
    tenant_id: str | None = None,
) -> dict[str, int | None]:
    """Human "追加预算": raise the ticket ceiling by an increment.

    The mandate itself stays immutable; only the ticket budget changes, and
    the adjustment is written to the timeline + event log."""
    if additional_cost_micros <= 0 and additional_tokens <= 0:
        raise AppError(
            "VALIDATION_FAILED",
            details={"fields": {"amount": "must be positive"}},
        )
    ticket = _ticket(conn, ticket_id, tenant_id)
    tenant = str(ticket["tenant_id"] or TENANT)
    if str(ticket["state"]) != "open":
        raise AppError(
            "CONFLICT", details={"reason": "ticket_ended", "ticketId": ticket_id}
        )
    budget = Budget.of(ticket)
    max_cost = (budget.max_cost_micros or 0) + additional_cost_micros
    max_tokens = (budget.max_total_tokens or 0) + additional_tokens
    payload: dict[str, int] = {}
    if max_cost > 0:
        payload["max_cost_micros"] = max_cost
    if max_tokens > 0:
        payload["max_total_tokens"] = max_tokens
    thread_id = thread_of_ticket(conn, ticket_id)
    now = _now()
    conn.execute(
        "UPDATE tickets SET budget_json = ?, updated_at = ? WHERE ticket_id = ?",
        (json.dumps(payload), now, ticket_id),
    )
    conn.execute(
        """
        INSERT INTO timeline_events
          (event_id, tenant_id, ticket_id, kind, title, actor, payload_json,
           created_at)
        VALUES (?, ?, ?, 'budget_adjusted', '追加预算', ?, ?, ?)
        """,
        (
            "tl_" + secrets.token_hex(8), tenant, ticket_id, by,
            json.dumps(
                {"additional_cost_micros": additional_cost_micros,
                 "additional_tokens": additional_tokens,
                 "max_cost_micros": max_cost or None,
                 "max_total_tokens": max_tokens or None},
                ensure_ascii=False,
            ),
            now,
        ),
    )
    conn.commit()
    store.append(
        thread_id,
        "ticket.budget_adjusted",
        {"ticket_id": ticket_id, "by": by,
         "additional_cost_micros": additional_cost_micros,
         "additional_tokens": additional_tokens},
        tenant_id=tenant,
    )
    # The budget blocker is addressed: clear the blocked attention so the
    # ticket can be reassigned (reassign refuses while one is pending).
    from polyopus.domains.attention import service as attention

    attention.dismiss_for_ticket(
        conn, store, tenant_id=tenant, thread_id=thread_id,
        ticket_id=ticket_id, kinds=("blocked",), by=by,
    )
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=tenant, action="ticket.add_budget", result="ok",
        actor_id=by, resource_type="ticket", resource_id=ticket_id,
        ticket_id=ticket_id,
        detail={"additional_cost_micros": additional_cost_micros,
                "additional_tokens": additional_tokens},
    )
    from polyopus.domains.usage import budget_guard

    budget_guard.reset_breaker(
        conn, tenant_id=tenant, scope="ticket", scope_id=ticket_id,
        actor_id=by, reason="budget_adjusted",
    )
    return {
        "maxCostMicros": max_cost or None,
        "maxTotalTokens": max_tokens or None,
    }

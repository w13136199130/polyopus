"""Layered cost-budget circuit breaker (LV3-05).

Reuses `usage/quota` limits and ticket/source/tenant cost calculations and
persists breaker trips/resets as append-only audit rows (so the state is
shared across workers without a new table). A tripped breaker denies new
turns/assignments until the cooldown expires or a human adjusts the budget.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from polyopus.domains.audit import service as audit
from polyopus.platform.observability import metrics

TRIP_ACTION = "security.budget_breaker.tripped"
RESET_ACTION = "security.budget_breaker.reset"
DEFAULT_COOLDOWN_SECONDS = 300
COST_REASONS = frozenset({
    "ticket_cost", "source_daily_cost", "tenant_daily_cost", "cost",
})


def _resource_id(scope: str, scope_id: str, subject_id: str = "") -> str:
    base = f"{scope}:{scope_id}"
    return f"{base}:{subject_id}" if subject_id else base


def trip_breaker(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    scope: str,
    scope_id: str,
    reason: str,
    subject_id: str = "",
    cooldown_seconds: int = DEFAULT_COOLDOWN_SECONDS,
    details: dict[str, Any] | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    ts = int(now if now is not None else time.time())
    cooldown = max(1, int(cooldown_seconds))
    until = ts + cooldown
    resource_id = _resource_id(scope, scope_id, subject_id)
    audit_id = audit.record(
        conn, tenant_id=tenant_id, action=TRIP_ACTION, result="ok",
        actor_id="system", resource_type="budget_breaker",
        resource_id=resource_id,
        detail={
            "scope": scope, "scopeId": scope_id, "subjectId": subject_id,
            "reason": reason, "cooldownSeconds": cooldown,
            "cooldownUntil": until, "details": details or {},
        },
    )
    metrics.counter(
        "poly_budget_breaker_trips_total", scope=scope, reason=reason,
    )
    return {
        "open": True,
        "breakerId": audit_id,
        "scope": scope,
        "scopeId": scope_id,
        "subjectId": subject_id,
        "reason": reason,
        "cooldownSeconds": cooldown,
        "cooldownUntil": until,
        "trippedAt": ts,
    }


def reset_breaker(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    scope: str,
    scope_id: str,
    subject_id: str = "",
    actor_id: str | None = None,
    reason: str = "budget_adjusted",
) -> None:
    audit.record(
        conn, tenant_id=tenant_id, action=RESET_ACTION, result="ok",
        actor_id=actor_id, resource_type="budget_breaker",
        resource_id=_resource_id(scope, scope_id, subject_id),
        detail={
            "scope": scope, "scopeId": scope_id, "subjectId": subject_id,
            "reason": reason,
        },
    )


def active_breaker(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    scope: str,
    scope_id: str,
    subject_id: str = "",
    now: int | None = None,
) -> dict[str, Any] | None:
    ts = int(now if now is not None else time.time())
    resource_id = _resource_id(scope, scope_id, subject_id)
    try:
        row = conn.execute(
            "SELECT audit_id, action, detail_json FROM audit_log"
            " WHERE tenant_id = ? AND resource_type = 'budget_breaker'"
            " AND resource_id = ? AND action IN (?, ?)"
            " ORDER BY id DESC LIMIT 1",
            (tenant_id, resource_id, TRIP_ACTION, RESET_ACTION),
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None or str(row["action"]) != TRIP_ACTION:
        return None
    try:
        detail = json.loads(str(row["detail_json"] or "{}"))
    except ValueError:
        detail = {}
    until = int(detail.get("cooldownUntil") or 0)
    if until <= ts:
        return None
    return {
        "open": True,
        "breakerId": row["audit_id"],
        "scope": scope,
        "scopeId": scope_id,
        "subjectId": subject_id,
        "reason": str(detail.get("reason") or "budget_exceeded"),
        "cooldownSeconds": int(detail.get("cooldownSeconds") or 0),
        "cooldownUntil": until,
        "trippedAt": int(detail.get("cooldownUntil") or 0)
        - int(detail.get("cooldownSeconds") or 0),
    }


def active_for_turn(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    user_id: str | None = None,
    agent_id: str | None = None,
    now: int | None = None,
) -> dict[str, Any] | None:
    checks: list[tuple[str, str, str]] = [("tenant", tenant_id, "")]
    if user_id:
        checks.append(("user", user_id, ""))
    if user_id and agent_id:
        checks.append(("user_agent", agent_id, user_id))
    for scope, scope_id, subject_id in checks:
        found = active_breaker(
            conn, tenant_id=tenant_id, scope=scope, scope_id=scope_id,
            subject_id=subject_id, now=now,
        )
        if found is not None:
            return found
    return None


def active_for_assignment(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    ticket: sqlite3.Row,
    user_id: str | None = None,
    agent_id: str | None = None,
    now: int | None = None,
) -> dict[str, Any] | None:
    found = active_for_turn(
        conn, tenant_id=tenant_id, user_id=user_id, agent_id=agent_id, now=now,
    )
    if found is not None:
        return found
    ticket_id = str(ticket["ticket_id"])
    source_id = str(ticket["source_id"] or "")
    for scope, scope_id, subject_id in (
        ("ticket", ticket_id, ""),
        ("source", source_id, ""),
    ):
        if not scope_id:
            continue
        hit = active_breaker(
            conn, tenant_id=tenant_id, scope=scope, scope_id=scope_id,
            subject_id=subject_id, now=now,
        )
        if hit is not None:
            return hit
    return None


def trip_for_quota_violation(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    violation: Any,
    cooldown_seconds: int = DEFAULT_COOLDOWN_SECONDS,
    now: int | None = None,
) -> dict[str, Any] | None:
    """Trip only on cost-budget anomalies (token/request limits stay 402/403)."""
    if str(getattr(violation, "metric", "")) != "cost":
        return None
    return trip_breaker(
        conn, tenant_id=tenant_id, scope=str(violation.scope),
        scope_id=str(violation.scope_id),
        subject_id=str(getattr(violation, "subject_id", "") or ""),
        reason="cost_quota_exceeded", cooldown_seconds=cooldown_seconds,
        details={
            "limit": int(violation.limit),
            "used": int(violation.used),
            "window": str(violation.window),
        },
        now=now,
    )


def trip_for_budget_reason(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    ticket: sqlite3.Row,
    reason: str,
    cooldown_seconds: int = DEFAULT_COOLDOWN_SECONDS,
    now: int | None = None,
) -> dict[str, Any] | None:
    if reason == "ticket_cost":
        scope, scope_id = "ticket", str(ticket["ticket_id"])
    elif reason == "source_daily_cost":
        scope, scope_id = "source", str(ticket["source_id"] or "")
    elif reason == "tenant_daily_cost":
        scope, scope_id = "tenant", tenant_id
    else:
        return None
    if not scope_id:
        return None
    return trip_breaker(
        conn, tenant_id=tenant_id, scope=scope, scope_id=scope_id,
        reason=reason, cooldown_seconds=cooldown_seconds, now=now,
    )


def error_details(breaker: dict[str, Any]) -> dict[str, Any]:
    return {
        "reason": "budget_circuit_open",
        "scope": breaker.get("scope"),
        "scopeId": breaker.get("scopeId"),
        "subjectId": breaker.get("subjectId") or "",
        "breakerReason": breaker.get("reason"),
        "breakerId": breaker.get("breakerId"),
        "cooldownUntil": breaker.get("cooldownUntil"),
    }


__all__ = [
    "DEFAULT_COOLDOWN_SECONDS",
    "RESET_ACTION",
    "TRIP_ACTION",
    "active_breaker",
    "active_for_assignment",
    "active_for_turn",
    "error_details",
    "reset_breaker",
    "trip_breaker",
    "trip_for_budget_reason",
    "trip_for_quota_violation",
]

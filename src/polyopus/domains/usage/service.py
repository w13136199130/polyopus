"""Usage pricing + summary (W11 batch 3).

docs/02 §5.1: the gateway bills through the versioned model_prices table;
each upsert bumps the version, historical rows keep the price_version they
were charged under. Price unit is per million tokens; one micro of CNY per
token therefore equals price x tokens micros.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from dataclasses import dataclass

TENANT = "default"
UNPRICED = "unpriced"


@dataclass(frozen=True)
class Cost:
    cost_micros: int
    currency: str
    price_version: str


def upsert_price(
    conn: sqlite3.Connection,
    *,
    model: str,
    currency: str,
    input_per_mtok: float,
    output_per_mtok: float,
    cached_per_mtok: float = 0.0,
    effective_from: int | None = None,
) -> int:
    """Insert the next price version for a model; history is never mutated."""
    if currency not in ("CNY", "USD"):
        raise ValueError("currency must be CNY or USD")
    if input_per_mtok < 0 or output_per_mtok < 0 or cached_per_mtok < 0:
        raise ValueError("prices must be non-negative")
    row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) FROM model_prices WHERE model = ?",
        (model,),
    ).fetchone()
    version = int(row[0]) + 1
    now = int(time.time())
    effective = int(effective_from) if effective_from is not None else now
    conn.execute(
        """
        INSERT INTO model_prices
          (model, currency, input_per_mtok, output_per_mtok, cached_per_mtok,
           version, effective_from, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (model, currency, input_per_mtok, output_per_mtok, cached_per_mtok,
         version, effective, now),
    )
    conn.commit()
    return version


def price_for(conn: sqlite3.Connection, model: str) -> sqlite3.Row | None:
    row = conn.execute(
        "SELECT * FROM model_prices WHERE model = ? ORDER BY version DESC LIMIT 1",
        (model,),
    ).fetchone()
    return row  # type: ignore[no-any-return]


def price_usage(
    conn: sqlite3.Connection, *, model: str, input_tokens: int,
    output_tokens: int, cached_tokens: int = 0,
    cached_write_tokens: int = 0,
) -> Cost:
    """price x tokens = micros (per_mtok is per 1e6 tokens; 1 micro = 1e-6 CNY)."""
    row = price_for(conn, model)
    if row is None:
        return Cost(0, "CNY", UNPRICED)
    # Provider prompt_tokens includes cache reads/writes. Bill the uncached
    # remainder at input price, reads at the cached price, and writes at the
    # input price (there is no separate write tariff column yet).
    cached = max(0, int(cached_tokens or 0))
    cache_write = max(0, int(cached_write_tokens or 0))
    total_input = max(0, int(input_tokens or 0))
    uncached = max(0, total_input - cached - cache_write)
    micros = (
        round(row["input_per_mtok"] * uncached)
        + round(row["input_per_mtok"] * cache_write)
        + round(row["output_per_mtok"] * output_tokens)
        + round(row["cached_per_mtok"] * cached)
    )
    return Cost(micros, str(row["currency"]), f"v{row['version']}")


def list_prices(
    conn: sqlite3.Connection, *,
    currency: str | None = None, model: str | None = None,
) -> list[sqlite3.Row]:
    """Return the current (latest version) price row per model."""
    clauses = []
    params: list[object] = []
    if currency:
        clauses.append("mp.currency = ?")
        params.append(currency)
    if model:
        clauses.append("mp.model = ?")
        params.append(model)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return conn.execute(
        "SELECT mp.* FROM model_prices mp"
        " JOIN (SELECT model, MAX(version) AS version FROM model_prices"
        "       GROUP BY model) latest"
        " ON latest.model = mp.model AND latest.version = mp.version"
        f" {where} ORDER BY mp.model",
        tuple(params),
    ).fetchall()


def record_usage(
    conn: sqlite3.Connection,
    *,
    tenant_id: str = TENANT,
    model: str,
    provider: str = "",
    source: str = "chat",
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    cached_write_tokens: int = 0,
    user_id: str | None = None,
    agent_id: str | None = None,
    ticket_id: str | None = None,
    turn_id: str | None = None,
    latency_ms: int | None = None,
    run_id: str = "",
    round: int = 0,
    attempt: int = 1,
    requested_model: str = "",
    finish_reason: str = "stop",
    attempt_status: str = "completed",
    caps_json: str = "",
    duration_ms: int | None = None,
    commit: bool = True,
) -> Cost:
    """Record one billable call from any entry point (chat/embedding/decision)."""
    cost = price_usage(
        conn, model=model, input_tokens=input_tokens,
        output_tokens=output_tokens, cached_tokens=cached_tokens,
        cached_write_tokens=cached_write_tokens,
    )
    entry_id = "us_" + secrets.token_hex(8)
    conn.execute(
        """
        INSERT INTO usage_ledger
          (tenant_id, entry_id, user_id, agent_id, ticket_id, turn_id,
           model, provider, source, input_tokens, output_tokens,
           cache_read, cache_write, latency_ms, cost_micros, currency,
           price_version, created_at, run_id, round, attempt, requested_model,
           finish_reason, attempt_status, caps_json, duration_ms)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            tenant_id, entry_id, user_id, agent_id, ticket_id, turn_id,
            model, provider or None, source, max(0, int(input_tokens)),
            max(0, int(output_tokens)), max(0, int(cached_tokens)),
            max(0, int(cached_write_tokens)), latency_ms,
            cost.cost_micros, cost.currency, cost.price_version,
            int(time.time()),
            run_id, int(round), int(attempt), requested_model or model,
            finish_reason, attempt_status, caps_json,
            int(duration_ms if duration_ms is not None else (latency_ms or 0)),
        ),
    )
    if commit:
        conn.commit()
    return cost


def record_model_attempt(
    conn: sqlite3.Connection,
    *,
    gateway: object,
    request: object,
    source: str,
    tenant_id: str = TENANT,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    cached_write_tokens: int = 0,
    finish_reason: str = "stop",
    attempt_status: str = "completed",
    duration_ms: int | None = None,
    user_id: str | None = None,
    agent_id: str | None = None,
    ticket_id: str | None = None,
    turn_id: str | None = None,
    run_id: str = "",
    round: int = 0,
    attempt: int = 1,
    requested_model: str = "",
    provider: str = "",
    commit: bool = True,
) -> Cost:
    """Meter one auxiliary/model attempt using the actual routed candidate.

    P1-08: all callers share provider/model/caps/usage/cost semantics.  The
    effective model/provider comes from ``RoutingGateway.last_*`` when a
    fallback happened, never from the initially requested candidate.
    """
    from dataclasses import asdict

    requested = requested_model or str(
        getattr(request, "model", "") or "",
    )
    effective_model = str(
        getattr(gateway, "last_model", "")
        or getattr(request, "model", "")
        or requested
    )
    effective_provider = str(
        getattr(gateway, "last_provider_id", "") or provider or "",
    )
    caps_json = ""
    try:
        caps = gateway.capabilities(effective_model)  # type: ignore[attr-defined]
        caps_json = json.dumps(asdict(caps), ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001 - test doubles may omit capabilities
        caps_json = ""
    return record_usage(
        conn,
        tenant_id=tenant_id,
        model=effective_model,
        provider=effective_provider,
        source=source,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        cached_write_tokens=cached_write_tokens,
        user_id=user_id,
        agent_id=agent_id,
        ticket_id=ticket_id,
        turn_id=turn_id,
        latency_ms=duration_ms,
        run_id=run_id,
        round=round,
        attempt=attempt,
        requested_model=requested,
        finish_reason=finish_reason,
        attempt_status=attempt_status,
        caps_json=caps_json,
        duration_ms=duration_ms,
        commit=commit,
    )


def record_tool_usage(
    conn: sqlite3.Connection,
    *,
    tenant_id: str = TENANT,
    tool_key: str,
    cost_micros: int,
    thread_id: str | None = None,
    turn_id: str | None = None,
    cached: bool = False,
    commit: bool = True,
    now: int | None = None,
) -> Cost:
    """Record an external tool invocation's estimated cost in usage_ledger.

    G-CAP-02: tool calls that hit the TTL cache or have no configured cost do
    not add a ledger row. Non-zero rows feed tenant/ticket cost rollups and the
    per-tool daily cost cap.
    """
    amount = 0 if cached else max(0, int(cost_micros))
    version = "tool-v1"
    if amount <= 0:
        return Cost(0, "CNY", version)
    ticket_id: str | None = None
    if turn_id:
        row = conn.execute(
            "SELECT ticket_id FROM turns WHERE tenant_id = ? AND turn_id = ?",
            (tenant_id, turn_id),
        ).fetchone()
        if row is not None and row[0]:
            ticket_id = str(row[0])
    owner_id: str | None = None
    agent_id: str | None = None
    if thread_id:
        row = conn.execute(
            "SELECT owner_id, agent_id FROM threads"
            " WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        ).fetchone()
        if row is not None:
            raw_owner = str(row["owner_id"] or "")
            owner_id = raw_owner if raw_owner and raw_owner != "system" else None
            agent_id = str(row["agent_id"] or "") or None
    entry_id = "us_" + secrets.token_hex(8)
    conn.execute(
        """
        INSERT INTO usage_ledger
          (tenant_id, entry_id, user_id, agent_id, ticket_id, turn_id,
           model, provider, source, input_tokens, output_tokens,
           cache_read, cache_write, latency_ms, cost_micros, currency,
           price_version, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'tool', 'tool', 0, 0, 0, 0, NULL, ?, ?, ?, ?)
        """,
        (
            tenant_id, entry_id, owner_id, agent_id, ticket_id, turn_id,
            f"tool:{tool_key}", amount, "CNY", version,
            int(now if now is not None else time.time()),
        ),
    )
    if commit:
        conn.commit()
    if ticket_id and commit:
        refresh_ticket_cost(conn, ticket_id, tenant_id=tenant_id)
    return Cost(amount, "CNY", version)


# ---- cost rollups (V05-18) ----------------------------------------------------


def ticket_cost_micros(
    conn: sqlite3.Connection, ticket_id: str, *, tenant_id: str = TENANT
) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_micros), 0) FROM usage_ledger "
        "WHERE tenant_id = ? AND ticket_id = ?",
        (tenant_id, ticket_id),
    ).fetchone()
    return int(row[0] or 0)


def refresh_ticket_cost(
    conn: sqlite3.Connection, ticket_id: str, *, tenant_id: str = TENANT
) -> int:
    """Write the ledger rollup back to tickets.cost_micros (the tasks UI)."""
    total = ticket_cost_micros(conn, ticket_id, tenant_id=tenant_id)
    conn.execute(
        "UPDATE tickets SET cost_micros = ? WHERE tenant_id = ? AND ticket_id = ?",
        (total, tenant_id, ticket_id),
    )
    conn.commit()
    return total


def source_day_cost_micros(
    conn: sqlite3.Connection, source_id: str, *, now: int | None = None,
    tenant_id: str = TENANT,
) -> int:
    ts = now or int(time.time())
    start = _window_start("day", ts)
    row = conn.execute(
        "SELECT COALESCE(SUM(u.cost_micros), 0) FROM usage_ledger u "
        "JOIN tickets t ON t.tenant_id = u.tenant_id "
        "AND t.ticket_id = u.ticket_id "
        "WHERE u.tenant_id = ? AND t.source_id = ? "
        "AND u.created_at >= ? AND u.created_at < ?",
        (tenant_id, source_id, start, start + 86400),
    ).fetchone()
    return int(row[0] or 0)


def tenant_day_cost_micros(
    conn: sqlite3.Connection, *, now: int | None = None,
    tenant_id: str = TENANT,
) -> int:
    ts = now or int(time.time())
    start = _window_start("day", ts)
    row = conn.execute(
        "SELECT COALESCE(SUM(cost_micros), 0) FROM usage_ledger "
        "WHERE tenant_id = ? AND created_at >= ? AND created_at < ?",
        (tenant_id, start, start + 86400),
    ).fetchone()
    return int(row[0] or 0)


# ---- summary (USE-001/USE-002) -----------------------------------------------


def _window_start(window: str, now: int) -> int:
    day = 86400
    if window == "day":
        return now - now % day
    if window == "week":
        return now - now % (7 * day)
    if window == "month":
        import calendar
        import datetime

        current = datetime.datetime.fromtimestamp(now, tz=datetime.UTC)
        start = datetime.datetime(
            current.year, current.month, 1, tzinfo=datetime.UTC
        )
        return calendar.timegm(start.utctimetuple())
    raise ValueError(f"unknown window {window}")


GROUP_EXPR = {
    "model": "model",
    "agent": "COALESCE(agent_id, 'builtin')",
    "subagent": "subagent_id",
    "day": "strftime('%Y-%m-%d', created_at, 'unixepoch')",
}


def _group_rows(
    conn: sqlite3.Connection,
    *,
    where: str,
    args: list[object],
    group_by: str,
    bucket: str,
) -> list[dict[str, object]]:
    expr = GROUP_EXPR[group_by]
    rows = conn.execute(
        f"""
        SELECT {expr} AS group_key,
               count(DISTINCT turn_id) AS turns,
               SUM(input_tokens) AS input_tokens,
               SUM(output_tokens) AS output_tokens,
               SUM(cache_read) AS cached_tokens,
               SUM(cost_micros) AS cost_micros,
               MAX(currency) AS currency
        FROM usage_ledger WHERE {where}
        GROUP BY group_key ORDER BY cost_micros DESC
        """,
        args,
    ).fetchall()
    out: list[dict[str, object]] = []
    for row in rows:
        key = str(row["group_key"] or "unknown")
        out.append({
            "bucket": bucket,
            "group": key,
            "key": key,
            "model": key if group_by == "model" else None,
            "agentId": key if group_by == "agent" else None,
            "subagentId": key if group_by == "subagent" else None,
            "day": key if group_by == "day" else None,
            "turns": int(row["turns"] or 0),
            "inputTokens": int(row["input_tokens"] or 0),
            "outputTokens": int(row["output_tokens"] or 0),
            "cachedTokens": int(row["cached_tokens"] or 0),
            "costMicros": int(row["cost_micros"] or 0),
            "currency": row["currency"] or "CNY",
        })
    return out


def summary(
    conn: sqlite3.Connection,
    *,
    window: str = "day",
    as_user: str | None = None,
    agent_id: str | None = None,
    tenant_id: str = TENANT,
    now: int | None = None,
    group_by: str = "model",
    range_days: int | None = None,
) -> dict[str, object]:
    ts = now or int(time.time())
    if group_by not in GROUP_EXPR:
        raise ValueError(f"unknown groupBy {group_by}")
    if range_days is not None:
        if range_days < 1 or range_days > 365:
            raise ValueError("range must be 1..365")
        start = ts - range_days * 86400
        bucket = f"{range_days}d"
    else:
        start = _window_start(window, ts)
        bucket = window
    where = "tenant_id = ? AND created_at >= ? AND created_at < ?"
    args: list[object] = [tenant_id, start, ts + 86400]
    if as_user:
        where += " AND user_id = ?"
        args.append(as_user)
    if agent_id:
        where += " AND agent_id = ?"
        args.append(agent_id)

    items_where = where
    if group_by == "subagent":
        items_where += " AND subagent_id IS NOT NULL"
    items = _group_rows(
        conn, where=items_where, args=args, group_by=group_by, bucket=bucket,
    )
    by_day = _group_rows(conn, where=where, args=args, group_by="day", bucket=bucket)
    by_agent = _group_rows(conn, where=where, args=args, group_by="agent", bucket=bucket)
    by_model = _group_rows(conn, where=where, args=args, group_by="model", bucket=bucket)
    by_subagent = _group_rows(
        conn, where=where + " AND subagent_id IS NOT NULL", args=args,
        group_by="subagent", bucket=bucket,
    )
    totals = conn.execute(
        f"""
        SELECT count(DISTINCT turn_id) AS turns,
               COALESCE(SUM(input_tokens), 0) AS input_tokens,
               COALESCE(SUM(output_tokens), 0) AS output_tokens,
               COALESCE(SUM(cache_read), 0) AS cached_tokens,
               COALESCE(SUM(cost_micros), 0) AS cost_micros
        FROM usage_ledger WHERE {where}
        """,
        args,
    ).fetchone()
    return {
        "window": window,
        "groupBy": group_by,
        "rangeDays": range_days,
        "startTs": start,
        "endTs": ts,
        "items": items,
        "byDay": by_day,
        "byAgent": by_agent,
        "bySubagent": by_subagent,
        "byModel": by_model,
        "totals": {
            "turns": int(totals["turns"] or 0),
            "inputTokens": int(totals["input_tokens"] or 0),
            "outputTokens": int(totals["output_tokens"] or 0),
            "cachedTokens": int(totals["cached_tokens"] or 0),
            "costMicros": int(totals["cost_micros"] or 0),
        },
        "totalCostMicros": int(totals["cost_micros"] or 0),
    }


def export_csv(rows: list[dict[str, object]], group_by: str = "model") -> str:
    key = group_by if group_by in GROUP_EXPR else "group"
    header = ("bucket", key, "turns", "inputTokens", "outputTokens",
              "cachedTokens", "costMicros", "currency")
    lines = [",".join(header)]
    for item in rows:
        values = []
        for col in header:
            if col in ("agent", "group"):
                values.append(str(item.get("group", "")))
            elif col == "subagent":
                values.append(str(item.get("subagentId") or item.get("group", "")))
            elif col == "day":
                values.append(str(item.get("day") or item.get("group", "")))
            else:
                values.append(str(item.get(col, "")))
        lines.append(",".join(values))
    return "\n".join(lines) + "\n"

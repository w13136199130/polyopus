"""Quotas (V1-05 + CAP-22a): tenant / user / model / user×agent.

Limits live in `quota_limits`; usage is read from `usage_ledger` (tokens,
cost) and `turns` (requests, so queued work counts before it completes).
For tenant/user/model, `limit_value=0` means unlimited. For `user_agent`,
0 means the user may not call that expert at all (EXPERT_ACCESS_DENIED).
"""

from __future__ import annotations

import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from polyopus.platform.errors import AppError

TENANT = "default"
METRICS = ("tokens", "cost", "requests")
WINDOWS = ("day", "month", "absolute")
SCOPES = ("tenant", "user", "model", "user_agent", "agent")


@dataclass(frozen=True)
class QuotaViolation:
    scope: str
    scope_id: str
    metric: str
    limit: int
    used: int
    window: str
    subject_id: str = ""
    denied: bool = False

    @property
    def retry_at(self) -> int | None:
        if self.window == "absolute":
            return None
        return _retry_at(self.window, int(time.time()))

    def details(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "scope": self.scope,
            "quotaScope": self.scope,
            "scopeId": self.scope_id,
            "metric": self.metric,
            "limit": self.limit,
            "used": self.used,
            "window": self.window,
        }
        if self.subject_id:
            payload["subjectId"] = self.subject_id
        retry_at = self.retry_at
        if retry_at is not None:
            payload["retryAt"] = retry_at
        return payload


def _bounds(window: str, now: int) -> tuple[int, int]:
    day = 86400
    if window == "day":
        start = now - now % day
    elif window == "month":
        import calendar
        import datetime

        current = datetime.datetime.fromtimestamp(now, tz=datetime.UTC)
        start = calendar.timegm(
            datetime.datetime(current.year, current.month, 1, tzinfo=datetime.UTC)
            .utctimetuple()
        )
    elif window == "absolute":
        start = 0
    else:
        raise AppError("VALIDATION_FAILED", details={"window": window})
    return start, now + day


def _retry_at(window: str, now: int) -> int | None:
    start, _ = _bounds(window, now)
    if window == "day":
        return start + 86400
    if window == "absolute":
        return None
    import calendar
    import datetime

    current = datetime.datetime.fromtimestamp(start, tz=datetime.UTC)
    year = current.year + (1 if current.month == 12 else 0)
    month = 1 if current.month == 12 else current.month + 1
    return calendar.timegm(
        datetime.datetime(year, month, 1, tzinfo=datetime.UTC).utctimetuple()
    )


def _validated(
    *, scope: str, scope_id: str, subject_id: str, metric: str,
    limit_value: int, window: str,
) -> tuple[str, str]:
    if scope not in SCOPES:
        raise AppError("VALIDATION_FAILED", details={"scope": scope})
    if metric not in METRICS:
        raise AppError("VALIDATION_FAILED", details={"metric": metric})
    if window not in WINDOWS:
        raise AppError("VALIDATION_FAILED", details={"window": window})
    if limit_value < 0:
        raise AppError("VALIDATION_FAILED", details={"limit": limit_value})
    subject_id = subject_id.strip()
    if scope == "user_agent":
        if not subject_id:
            raise AppError("VALIDATION_FAILED", details={"subjectId": "required"})
        if not scope_id:
            raise AppError("VALIDATION_FAILED", details={"scopeId": "required"})
    elif scope == "agent":
        if not scope_id:
            raise AppError("VALIDATION_FAILED", details={"scopeId": "required"})
        if subject_id:
            raise AppError("VALIDATION_FAILED", details={"subjectId": "agent_only"})
    elif subject_id:
        raise AppError("VALIDATION_FAILED", details={"subjectId": "user_agent_only"})
    return subject_id, scope_id


def _upsert(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    scope: str,
    scope_id: str,
    subject_id: str,
    metric: str,
    limit_value: int,
    window: str,
    now: int,
) -> None:
    conn.execute(
        """
        INSERT INTO quota_limits
          (quota_id, tenant_id, scope, scope_id, subject_id, metric,
           limit_value, "window", updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(tenant_id, scope, scope_id, subject_id, metric, "window")
        DO UPDATE SET
          limit_value = excluded.limit_value,
          updated_at = excluded.updated_at
        """,
        ("ql_" + secrets.token_hex(8), tenant_id, scope, scope_id, subject_id,
         metric, limit_value, window, now),
    )


def set_limit(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    scope: str,
    scope_id: str,
    metric: str,
    limit_value: int,
    window: str,
    subject_id: str = "",
) -> dict[str, Any]:
    subject_id, scope_id = _validated(
        scope=scope, scope_id=scope_id, subject_id=subject_id,
        metric=metric, limit_value=limit_value, window=window,
    )
    now = int(time.time())
    _upsert(
        conn, tenant_id=tenant_id, scope=scope, scope_id=scope_id,
        subject_id=subject_id, metric=metric, limit_value=limit_value,
        window=window, now=now,
    )
    conn.commit()
    if metric == "cost":
        from polyopus.domains.usage import budget_guard

        budget_guard.reset_breaker(
            conn, tenant_id=tenant_id, scope=scope, scope_id=scope_id,
            subject_id=subject_id, reason="quota_limit_updated",
        )
    return {
        "scope": scope, "scopeId": scope_id, "subjectId": subject_id,
        "metric": metric, "limit": limit_value, "window": window,
    }


def set_limits(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    items: list[dict[str, Any]],
) -> dict[str, int]:
    """Validate every row first, then upsert in one transaction."""
    if not items:
        raise AppError("VALIDATION_FAILED", details={"items": "required"})
    if len(items) > 500:
        raise AppError("VALIDATION_FAILED", details={"items": "max_500"})
    now = int(time.time())
    clean: list[tuple[str, str, str, str, int, str]] = []
    for item in items:
        scope = str(item.get("scope") or "")
        scope_id = str(item.get("scopeId") or item.get("scope_id") or "")
        subject_id, scope_id = _validated(
            scope=scope, scope_id=scope_id,
            subject_id=str(item.get("subjectId") or item.get("subject_id") or ""),
            metric=str(item.get("metric") or ""),
            limit_value=int(item.get("limit") or 0),
            window=str(item.get("window") or ""),
        )
        clean.append((
            scope, scope_id, subject_id, str(item["metric"]),
            int(item.get("limit") or 0), str(item["window"]),
        ))
    for scope, scope_id, subject_id, metric, limit_value, window in clean:
        _upsert(
            conn, tenant_id=tenant_id, scope=scope, scope_id=scope_id,
            subject_id=subject_id, metric=metric, limit_value=limit_value,
            window=window, now=now,
        )
    conn.commit()
    from polyopus.domains.usage import budget_guard

    for scope, scope_id, subject_id, metric, _limit, _window in clean:
        if metric == "cost":
            budget_guard.reset_breaker(
                conn, tenant_id=tenant_id, scope=scope, scope_id=scope_id,
                subject_id=subject_id, reason="quota_limit_updated",
            )
    return {"updated": len(clean), "skipped": 0}


def update_limit(
    conn: sqlite3.Connection, tenant_id: str, quota_id: str, limit_value: int
) -> dict[str, Any]:
    if limit_value < 0:
        raise AppError("VALIDATION_FAILED", details={"limit": limit_value})
    cur = conn.execute(
        "UPDATE quota_limits SET limit_value = ?, updated_at = ? "
        "WHERE tenant_id = ? AND quota_id = ?",
        (limit_value, int(time.time()), tenant_id, quota_id),
    )
    conn.commit()
    if not cur.rowcount:
        raise AppError("NOT_FOUND", details={"quotaId": quota_id})
    row = conn.execute(
        "SELECT * FROM quota_limits WHERE tenant_id = ? AND quota_id = ?",
        (tenant_id, quota_id),
    ).fetchone()
    assert row is not None
    if str(row["metric"]) == "cost":
        from polyopus.domains.usage import budget_guard

        budget_guard.reset_breaker(
            conn, tenant_id=tenant_id, scope=str(row["scope"]),
            scope_id=str(row["scope_id"]),
            subject_id=str(row["subject_id"] or ""),
            reason="quota_limit_updated",
        )
    return {
        "quotaId": row["quota_id"], "scope": row["scope"],
        "scopeId": row["scope_id"], "subjectId": row["subject_id"],
        "metric": row["metric"], "limit": int(row["limit_value"]),
        "window": row["window"],
    }


def list_limits(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    scope: str | None = None,
    subject_id: str | None = None,
    limit: int = 500,
    offset: int = 0,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT quota_id, scope, scope_id, subject_id, metric, limit_value, \"window\""
        " FROM quota_limits WHERE tenant_id = ?"
    )
    params: list[object] = [tenant_id]
    if scope is not None:
        sql += " AND scope = ?"
        params.append(scope)
    if subject_id is not None:
        sql += " AND subject_id = ?"
        params.append(subject_id)
    params.extend([max(1, min(limit, 500)), max(0, offset)])
    rows = conn.execute(sql + " ORDER BY id LIMIT ? OFFSET ?", params).fetchall()
    return [
        {
            "quotaId": row["quota_id"],
            "scope": row["scope"],
            "scopeId": row["scope_id"],
            "subjectId": row["subject_id"],
            "metric": row["metric"],
            "limit": int(row["limit_value"]),
            "window": row["window"],
        }
        for row in rows
    ]


def used(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    scope: str,
    scope_id: str,
    metric: str,
    window: str,
    now: int | None = None,
    subject_id: str = "",
) -> int:
    ts = now or int(time.time())
    start, end = _bounds(window, ts)
    if metric == "requests":
        if scope == "user":
            row = conn.execute(
                "SELECT count(*) FROM turns t JOIN threads th "
                "ON th.thread_id = t.thread_id WHERE t.tenant_id = ? "
                "AND th.owner_id = ? AND t.created_at >= ? AND t.created_at < ?",
                (tenant_id, scope_id, start, end),
            ).fetchone()
        elif scope == "user_agent":
            # UI turns are visible before execution (thread owner); system
            # turns are attributed through the ledger once they run.
            row = conn.execute(
                "SELECT count(*) FROM ("
                "  SELECT t.turn_id FROM turns t JOIN threads th"
                "    ON th.thread_id = t.thread_id"
                "  WHERE t.tenant_id = ? AND th.agent_id = ?"
                "    AND th.owner_id = ? AND t.created_at >= ? AND t.created_at < ?"
                "  UNION"
                "  SELECT l.turn_id FROM usage_ledger l"
                "  WHERE l.tenant_id = ? AND l.agent_id = ? AND l.user_id = ?"
                "    AND l.turn_id IS NOT NULL"
                "    AND l.created_at >= ? AND l.created_at < ?"
                ")",
                (
                    tenant_id, scope_id, subject_id, start, end,
                    tenant_id, scope_id, subject_id, start, end,
                ),
            ).fetchone()
        elif scope == "agent":
            row = conn.execute(
                "SELECT count(*) FROM ("
                "  SELECT t.turn_id FROM turns t JOIN threads th"
                "    ON th.thread_id = t.thread_id"
                "  WHERE t.tenant_id = ? AND th.agent_id = ?"
                "    AND t.created_at >= ? AND t.created_at < ?"
                "  UNION"
                "  SELECT l.turn_id FROM usage_ledger l"
                "  WHERE l.tenant_id = ? AND l.agent_id = ?"
                "    AND l.turn_id IS NOT NULL"
                "    AND l.created_at >= ? AND l.created_at < ?"
                ")",
                (
                    tenant_id, scope_id, start, end,
                    tenant_id, scope_id, start, end,
                ),
            ).fetchone()
        elif scope == "model":
            # Turns can emit several ledger rows; one request per turn.
            row = conn.execute(
                "SELECT count(DISTINCT turn_id) FROM usage_ledger "
                "WHERE tenant_id = ? AND model = ? AND turn_id IS NOT NULL "
                "AND created_at >= ? AND created_at < ?",
                (tenant_id, scope_id, start, end),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT count(*) FROM turns WHERE tenant_id = ? "
                "AND created_at >= ? AND created_at < ?",
                (tenant_id, start, end),
            ).fetchone()
        return int(row[0] if row else 0)
    where = "tenant_id = ? AND created_at >= ? AND created_at < ?"
    params: list[object] = [tenant_id, start, end]
    if scope == "user":
        where += " AND user_id = ?"
        params.append(scope_id)
    elif scope == "user_agent":
        where += " AND user_id = ? AND agent_id = ?"
        params.extend([subject_id, scope_id])
    elif scope == "agent":
        where += " AND agent_id = ?"
        params.append(scope_id)
    elif scope == "model":
        where += " AND model = ?"
        params.append(scope_id)
    column = "SUM(cost_micros)" if metric == "cost" else "SUM(input_tokens + output_tokens)"
    if scope == "agent":
        # Prefer the ledger's explicit agent_id, and fall back to the turn's
        # thread agent for legacy/service rows recorded without agent_id.
        agent_column = (
            "SUM(l.cost_micros)" if metric == "cost"
            else "SUM(l.input_tokens + l.output_tokens)"
        )
        row = conn.execute(
            f"SELECT COALESCE({agent_column}, 0) FROM usage_ledger l"
            " LEFT JOIN turns t ON t.turn_id = l.turn_id"
            "   AND l.turn_id IS NOT NULL"
            " LEFT JOIN threads th ON th.thread_id = t.thread_id"
            " WHERE l.tenant_id = ? AND l.created_at >= ? AND l.created_at < ?"
            " AND (l.agent_id = ? OR ("
            "   COALESCE(l.agent_id, '') = '' AND th.agent_id = ?))",
            (tenant_id, start, end, scope_id, scope_id),
        ).fetchone()
        return int(row[0] if row else 0)
    row = conn.execute(
        f"SELECT COALESCE({column}, 0) FROM usage_ledger WHERE {where}", params
    ).fetchone()
    return int(row[0] if row else 0)


def default_model(conn: sqlite3.Connection, tenant_id: str = "default") -> str:
    """The model the engine will use when no hint is given.

    Resolving through the same registry keeps the pre-turn quota check and
    the actual `usage_ledger.model` row on the same name.
    """
    from polyopus.domains.agents import models as agents_registry

    return agents_registry.Registry(conn, tenant_id=tenant_id).resolve().model


_MATRIX_CTE = """
WITH combos AS (
  SELECT user_id, agent_id, MAX(created_at) AS last_used
  FROM usage_ledger
  WHERE tenant_id = ? AND user_id IS NOT NULL AND user_id != ''
    AND agent_id IS NOT NULL AND agent_id != '' AND created_at >= ?
  GROUP BY user_id, agent_id
  UNION ALL
  SELECT th.owner_id, th.agent_id, MAX(t.created_at)
  FROM turns t JOIN threads th ON th.thread_id = t.thread_id
  WHERE t.tenant_id = ? AND th.owner_id != 'system'
    AND th.agent_id IS NOT NULL AND t.created_at >= ?
  GROUP BY th.owner_id, th.agent_id
  UNION ALL
  SELECT subject_id, scope_id, NULL FROM quota_limits
  WHERE tenant_id = ? AND scope = 'user_agent' AND subject_id != ''
), merged AS (
  SELECT user_id, agent_id, MAX(last_used) AS last_used
  FROM combos GROUP BY user_id, agent_id
)
"""

_MATRIX_FROM = """
FROM merged m
LEFT JOIN users u
  ON u.tenant_id = ? AND u.user_id = m.user_id
LEFT JOIN agents a
  ON a.tenant_id = ? AND a.agent_id = m.agent_id
"""

_MATRIX_WHERE = """
WHERE (? = '' OR m.user_id LIKE ? OR COALESCE(u.username, '') LIKE ?
       OR COALESCE(u.display_name, '') LIKE ? OR m.agent_id LIKE ?
       OR COALESCE(a.name, '') LIKE ?)
"""


def _matrix_rows(
    conn: sqlite3.Connection, tenant_id: str, q: str, cutoff: int,
    page_limit: int, page_offset: int,
) -> tuple[list[sqlite3.Row], int]:
    like = f"%{q}%"
    base_params: list[object] = [
        tenant_id, cutoff, tenant_id, cutoff, tenant_id,
        tenant_id, tenant_id, q, like, like, like, like, like,
    ]
    count = conn.execute(
        _MATRIX_CTE + "SELECT COUNT(*) " + _MATRIX_FROM + _MATRIX_WHERE,
        base_params,
    ).fetchone()
    rows = conn.execute(
        _MATRIX_CTE
        + "SELECT m.user_id, m.agent_id, m.last_used, u.username,"
        " u.display_name, a.name AS agent_name "
        + _MATRIX_FROM
        + _MATRIX_WHERE
        + " ORDER BY (m.last_used IS NULL), m.last_used DESC,"
        " m.user_id, m.agent_id LIMIT ? OFFSET ?",
        base_params + [page_limit, page_offset],
    ).fetchall()
    return rows, int(count[0]) if count is not None else 0


def _matrix_limit_rows(
    conn: sqlite3.Connection, tenant_id: str,
) -> dict[tuple[str, str], dict[str, tuple[int, str]]]:
    """Configured user_agent limits keyed by (user, agent), one per metric."""
    rows = conn.execute(
        "SELECT subject_id, scope_id, metric, limit_value, \"window\""
        " FROM quota_limits WHERE tenant_id = ? AND scope = 'user_agent'"
        " ORDER BY id",
        (tenant_id,),
    ).fetchall()
    out: dict[tuple[str, str], dict[str, tuple[int, str]]] = {}
    for row in rows:
        pair = (str(row["subject_id"]), str(row["scope_id"]))
        metrics = out.setdefault(pair, {})
        metric = str(row["metric"])
        if metric in metrics:
            continue  # one window per metric in the matrix (first configured)
        metrics[metric] = (int(row["limit_value"]), str(row["window"]))
    return out


class _MatrixUsage:
    """Aggregated user×agent usage per (metric, window), not per row."""

    def __init__(self, conn: sqlite3.Connection, tenant_id: str, now: int) -> None:
        self._conn = conn
        self._tenant = tenant_id
        self._now = now
        self._tables: dict[tuple[str, str], dict[tuple[str, str], int]] = {}

    def get(self, user_id: str, agent_id: str, metric: str, window: str) -> int:
        key = (metric, window)
        table = self._tables.get(key)
        if table is None:
            table = self._compute(metric, window)
            self._tables[key] = table
        return table.get((user_id, agent_id), 0)

    def _compute(self, metric: str, window: str) -> dict[tuple[str, str], int]:
        start, end = _bounds(window, self._now)
        if metric == "requests":
            rows = self._conn.execute(
                "SELECT user_id, agent_id, COUNT(*) FROM ("
                "  SELECT t.turn_id, th.owner_id AS user_id,"
                "         th.agent_id AS agent_id"
                "  FROM turns t JOIN threads th ON th.thread_id = t.thread_id"
                "  WHERE t.tenant_id = ? AND th.agent_id IS NOT NULL"
                "    AND th.agent_id != '' AND th.owner_id != ''"
                "    AND t.created_at >= ? AND t.created_at < ?"
                "  UNION"
                "  SELECT l.turn_id, l.user_id, l.agent_id FROM usage_ledger l"
                "  WHERE l.tenant_id = ? AND l.turn_id IS NOT NULL"
                "    AND l.user_id IS NOT NULL AND l.user_id != ''"
                "    AND l.agent_id IS NOT NULL AND l.agent_id != ''"
                "    AND l.created_at >= ? AND l.created_at < ?"
                ") GROUP BY user_id, agent_id",
                (self._tenant, start, end, self._tenant, start, end),
            ).fetchall()
            return {
                (str(row[0]), str(row[1])): int(row[2]) for row in rows
            }
        column = (
            "COALESCE(SUM(cost_micros), 0)" if metric == "cost"
            else "COALESCE(SUM(input_tokens + output_tokens), 0)"
        )
        rows = self._conn.execute(
            f"SELECT user_id, agent_id, {column} FROM usage_ledger"
            " WHERE tenant_id = ? AND user_id IS NOT NULL AND user_id != ''"
            " AND agent_id IS NOT NULL AND agent_id != ''"
            " AND created_at >= ? AND created_at < ?"
            " GROUP BY user_id, agent_id",
            (self._tenant, start, end),
        ).fetchall()
        return {(str(row[0]), str(row[1])): int(row[2]) for row in rows}


def _matrix_item(
    row: sqlite3.Row,
    limits_map: dict[tuple[str, str], dict[str, tuple[int, str]]],
    usage: _MatrixUsage,
) -> dict[str, Any]:
    user_id = str(row["user_id"])
    agent_id = str(row["agent_id"])
    limits: dict[str, dict[str, Any]] = {}
    for metric, (limit, window) in limits_map.get((user_id, agent_id), {}).items():
        limits[metric] = {
            "limit": limit,
            "window": window,
            "used": usage.get(user_id, agent_id, metric, window),
        }
    return {
        "userId": user_id,
        "username": row["username"],
        "displayName": row["display_name"],
        "agentId": agent_id,
        "agentName": row["agent_name"],
        "lastUsedAt": (
            int(row["last_used"]) if row["last_used"] is not None else None
        ),
        "limits": limits,
    }


def matrix(
    conn: sqlite3.Connection,
    tenant_id: str,
    *,
    q: str = "",
    limit: int = 50,
    offset: int = 0,
    now: int | None = None,
) -> dict[str, Any]:
    """User × expert pairs that have a limit or usage in the last 30 days."""
    ts = now or int(time.time())
    page_limit = max(1, min(limit, 200))
    page_offset = max(0, offset)
    rows, total = _matrix_rows(
        conn, tenant_id, q.strip(), ts - 30 * 86400,
        page_limit, page_offset,
    )
    limits_map = _matrix_limit_rows(conn, tenant_id)
    usage = _MatrixUsage(conn, tenant_id, ts)
    return {
        "items": [_matrix_item(row, limits_map, usage) for row in rows],
        "total": total,
    }


def explain(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    user_id: str,
    agent_id: str,
    model: str | None = None,
    now: int | None = None,
) -> dict[str, Any]:
    """Every configured layer for one user×expert call, with the first hit."""
    ts = now or int(time.time())
    layers: list[dict[str, Any]] = []
    scopes: list[tuple[str, str, str]] = [
        ("tenant", tenant_id, ""),
        ("user", user_id, ""),
        ("user_agent", agent_id, user_id),
        ("agent", agent_id, ""),
    ]
    if model:
        scopes.append(("model", model, ""))
    code: str | None = None
    retry_at: int | None = None
    for scope, scope_id, subject_id in scopes:
        if scope == "user_agent":
            rows = conn.execute(
                "SELECT * FROM quota_limits WHERE tenant_id = ? AND scope = ?"
                " AND scope_id = ? AND subject_id = ? ORDER BY limit_value, id",
                (tenant_id, scope, scope_id, subject_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM quota_limits WHERE tenant_id = ? AND scope = ?"
                " AND scope_id = ? AND subject_id = '' AND limit_value > 0"
                " ORDER BY id",
                (tenant_id, scope, scope_id),
            ).fetchall()
        for row in rows:
            limit = int(row["limit_value"])
            metric = str(row["metric"])
            window = str(row["window"])
            denied = scope == "user_agent" and limit == 0
            current = (
                0 if denied else used(
                    conn, tenant_id=tenant_id, scope=scope,
                    scope_id=scope_id, subject_id=subject_id, metric=metric,
                    window=window, now=ts,
                )
            )
            violated = denied or current >= limit
            layer: dict[str, Any] = {
                "scope": scope, "scopeId": scope_id,
                "subjectId": subject_id, "metric": metric, "window": window,
                "limit": limit, "used": current, "denied": denied,
                "violated": violated,
            }
            if violated:
                layer["retryAt"] = QuotaViolation(
                    scope, scope_id, metric, limit, current, window,
                    subject_id=subject_id, denied=denied,
                ).retry_at
            layers.append(layer)
            if violated and code is None:
                code = "EXPERT_ACCESS_DENIED" if denied else "QUOTA_EXCEEDED"
                retry_at = layer["retryAt"]
    return {
        "userId": user_id,
        "agentId": agent_id,
        "allowed": code is None,
        "code": code,
        "retryAt": retry_at,
        "layers": layers,
    }


MATRIX_CSV_HEADER = [
    "userId", "username", "agentId", "agentName",
    "requestsLimit", "requestsWindow", "requestsUsed",
    "tokensLimit", "tokensWindow", "tokensUsed",
    "costLimit", "costWindow", "costUsed",
]


def matrix_csv(
    conn: sqlite3.Connection, tenant_id: str, *, q: str = "",
) -> dict[str, str]:
    import csv
    import io

    ts = int(time.time())
    rows, _ = _matrix_rows(
        conn, tenant_id, q.strip(), ts - 30 * 86400, 10_000, 0,
    )
    limits_map = _matrix_limit_rows(conn, tenant_id)
    usage = _MatrixUsage(conn, tenant_id, ts)
    items = [_matrix_item(row, limits_map, usage) for row in rows]
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(MATRIX_CSV_HEADER)
    for item in items:
        limits = item["limits"]
        row: list[Any] = [
            item["userId"], item["username"] or "", item["agentId"],
            item["agentName"] or "",
        ]
        for metric in ("requests", "tokens", "cost"):
            entry = limits.get(metric)
            row.extend([
                entry["limit"] if entry else "",
                entry["window"] if entry else "",
                entry["used"] if entry else "",
            ])
        writer.writerow(row)
    return {"filename": "quota-matrix.csv", "csv": buffer.getvalue()}


def import_csv(
    conn: sqlite3.Connection, tenant_id: str, *, text: str,
) -> dict[str, int]:
    """Upsert `userId,agentId,metric,limit,window` rows; bad rows are skipped."""
    import csv
    import io

    reader = csv.DictReader(io.StringIO(text))
    items: list[dict[str, Any]] = []
    skipped = 0
    for row in reader:
        user_id = str(row.get("userId") or row.get("user_id") or "").strip()
        agent_id = str(row.get("agentId") or row.get("agent_id") or "").strip()
        metric = str(row.get("metric") or "").strip()
        window = str(row.get("window") or "day").strip() or "day"
        try:
            limit_value = int(str(row.get("limit") or "0").strip())
            _validated(
                scope="user_agent", scope_id=agent_id, subject_id=user_id,
                metric=metric, limit_value=limit_value, window=window,
            )
        except (AppError, TypeError, ValueError):
            skipped += 1
            continue
        items.append({
            "scope": "user_agent", "scopeId": agent_id,
            "subjectId": user_id, "metric": metric,
            "limit": limit_value, "window": window,
        })
    if not items:
        return {"updated": 0, "skipped": skipped}
    result = set_limits(conn, tenant_id=tenant_id, items=items)
    return {"updated": result["updated"], "skipped": skipped}


def check(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    user_id: str | None = None,
    model: str | None = None,
    agent_id: str | None = None,
    now: int | None = None,
) -> QuotaViolation | None:
    """First violated limit in tenant -> user -> user_agent -> model order.

    A `user_agent` row with `limit_value=0` denies access (403); all other
    rows only trip once usage reaches the limit (402)."""
    scopes: list[tuple[str, str, str]] = [("tenant", tenant_id, "")]
    if user_id:
        scopes.append(("user", user_id, ""))
        if agent_id:
            scopes.append(("user_agent", agent_id, user_id))
    if agent_id:
        scopes.append(("agent", agent_id, ""))
    if model:
        scopes.append(("model", model, ""))
    for scope, scope_id, subject_id in scopes:
        if scope == "user_agent":
            rows = conn.execute(
                "SELECT * FROM quota_limits WHERE tenant_id = ? AND scope = ?"
                " AND scope_id = ? AND subject_id = ? ORDER BY limit_value, id",
                (tenant_id, scope, scope_id, subject_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM quota_limits WHERE tenant_id = ? AND scope = ? "
                "AND scope_id = ? AND subject_id = '' AND limit_value > 0"
                " ORDER BY id",
                (tenant_id, scope, scope_id),
            ).fetchall()
        for row in rows:
            limit = int(row["limit_value"])
            metric = str(row["metric"])
            window = str(row["window"])
            if scope == "user_agent" and limit == 0:
                return QuotaViolation(
                    scope, scope_id, metric, limit, 0, window,
                    subject_id=subject_id, denied=True,
                )
            current = used(
                conn, tenant_id=tenant_id, scope=scope, scope_id=scope_id,
                metric=metric, window=window, now=now,
                subject_id=subject_id,
            )
            if current >= limit:
                return QuotaViolation(
                    scope, scope_id, metric, limit, current, window,
                    subject_id=subject_id,
                )
        if scope == "user" and user_id:
            has_token_month = any(
                str(row["metric"]) == "tokens" and str(row["window"]) == "month"
                for row in rows
            )
            if not has_token_month:
                from polyopus.domains.identity import rbac

                role_limit = rbac.user_policy(
                    conn, tenant_id, user_id,
                )["monthlyTokenLimit"]
                if role_limit:
                    current = used(
                        conn, tenant_id=tenant_id, scope="user",
                        scope_id=user_id, metric="tokens", window="month",
                        now=now,
                    )
                    if current >= int(role_limit):
                        return QuotaViolation(
                            "user", user_id, "tokens", int(role_limit),
                            current, "month",
                        )
    return None


def subject_for_actor(
    conn: sqlite3.Connection, *, tenant_id: str, actor_id: str | None,
) -> str | None:
    """Resolve an inbound actor to a local user for quota admission.

    Returns None when the actor is unknown or not linked; callers must not
    invent a user in that case (tenant/user quotas still apply).
    """
    actor = (actor_id or "").strip()
    if not actor:
        return None
    row = conn.execute(
        "SELECT user_id FROM users WHERE tenant_id = ? AND user_id = ?"
        " AND status = 'active' AND deleted_at IS NULL",
        (tenant_id, actor),
    ).fetchone()
    if row is not None and row[0]:
        return str(row[0])
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table'"
        " AND name = 'source_actors'",
    ).fetchone()
    if has_table is None:
        return None
    row = conn.execute(
        "SELECT a.linked_user_id FROM source_actors a JOIN users u"
        " ON u.user_id = a.linked_user_id"
        " WHERE a.tenant_id = ? AND a.actor_id = ? AND a.status = 'active'"
        " AND u.status = 'active' AND u.deleted_at IS NULL",
        (tenant_id, actor),
    ).fetchone()
    if row is None or not row[0]:
        return None
    return str(row[0])


def agent_budget(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    now: int | None = None,
) -> dict[str, Any]:
    """Agent-level limits (scope=agent) plus live usage (G-EXP-03)."""
    ts = now or int(time.time())
    rows = conn.execute(
        "SELECT * FROM quota_limits WHERE tenant_id = ? AND scope = 'agent'"
        " AND scope_id = ? AND subject_id = '' ORDER BY metric, \"window\", id",
        (tenant_id, agent_id),
    ).fetchall()
    limits: list[dict[str, Any]] = []
    for row in rows:
        metric = str(row["metric"])
        window = str(row["window"])
        limit = int(row["limit_value"])
        current = used(
            conn, tenant_id=tenant_id, scope="agent", scope_id=agent_id,
            metric=metric, window=window, now=ts,
        )
        limits.append({
            "metric": metric,
            "window": window,
            "limit": limit,
            "used": current,
            "remaining": None if limit == 0 else max(0, limit - current),
            "violated": limit > 0 and current >= limit,
        })
    return {"agentId": agent_id, "limits": limits}


def set_agent_budget(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    limits: list[dict[str, Any]],
) -> dict[str, Any]:
    """Replace all agent-scope limits; an empty list clears the budget."""
    if len(limits) > 50:
        raise AppError("VALIDATION_FAILED", details={"limits": "max_50"})
    clean: list[tuple[str, str, int]] = []
    seen: set[tuple[str, str]] = set()
    for item in limits:
        metric = str(item.get("metric") or "")
        window = str(item.get("window") or "")
        raw_limit = item.get("limit")
        if raw_limit is None:
            raw_limit = item.get("limit_value")
        if raw_limit is None:
            raise AppError("VALIDATION_FAILED", details={"limit": "required"})
        try:
            limit_value = int(str(raw_limit))
        except (TypeError, ValueError):
            raise AppError(
                "VALIDATION_FAILED", details={"limit": raw_limit},
            ) from None
        _validated(
            scope="agent", scope_id=agent_id, subject_id="",
            metric=metric, limit_value=limit_value, window=window,
        )
        key = (metric, window)
        if key in seen:
            raise AppError(
                "VALIDATION_FAILED",
                details={"duplicate": f"{metric}:{window}"},
            )
        seen.add(key)
        clean.append((metric, window, limit_value))
    now = int(time.time())
    conn.execute(
        "DELETE FROM quota_limits WHERE tenant_id = ? AND scope = 'agent'"
        " AND scope_id = ? AND subject_id = ''",
        (tenant_id, agent_id),
    )
    for metric, window, limit_value in clean:
        _upsert(
            conn, tenant_id=tenant_id, scope="agent", scope_id=agent_id,
            subject_id="", metric=metric, limit_value=limit_value,
            window=window, now=now,
        )
    conn.commit()
    for metric, _window, _limit_value in clean:
        if metric == "cost":
            from polyopus.domains.usage import budget_guard

            budget_guard.reset_breaker(
                conn, tenant_id=tenant_id, scope="agent", scope_id=agent_id,
                subject_id="", reason="quota_limit_updated",
            )
    return agent_budget(conn, tenant_id=tenant_id, agent_id=agent_id)


__all__ = [
    "METRICS", "QuotaViolation", "SCOPES", "WINDOWS", "agent_budget",
    "check", "default_model", "explain", "import_csv", "list_limits",
    "matrix", "matrix_csv", "set_agent_budget", "set_limit", "set_limits",
    "subject_for_actor", "update_limit", "used",
]

"""SLO definitions, alert thresholds, and evaluation for LV2-07.

The evaluation is intentionally read-only against SQLite + in-process metrics
so scrapes (`GET /metrics`) and chaos tests can call the same logic. It never
raises on a missing/old table: infrastructure observability must not break the
endpoint it protects.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from typing import Any

from polyopus.platform.observability import metrics

_ACTIVE_ALERTS: set[str] = set()
_ACTIVE_ALERT_LOCK = threading.Lock()

SLO_TARGETS = metrics.SLO_TARGETS

SLO_DEFINITIONS: dict[str, dict[str, Any]] = {
    "turn_success": {
        "title": "Turn completion success",
        "metric": "poly_turn_finished_total",
        "unit": "ratio",
        "threshold": 0.995,
        "direction": "higher",
        "window": "30d",
        "alert": "PolyTurnErrorBudgetBurn",
    },
    "turn_latency_p95": {
        "title": "Turn latency p95 under 30s",
        "metric": "poly_turn_duration_seconds",
        "unit": "seconds",
        "threshold": 30.0,
        "direction": "higher",
        "window": "30d",
        "alert": "PolyTurnLatencyHigh",
    },
    "first_token_p95": {
        "title": "First token p95 under 5s",
        "metric": "poly_model_first_token_seconds",
        "unit": "seconds",
        "threshold": 5.0,
        "direction": "higher",
        "window": "30d",
        "alert": "PolyFirstTokenSlow",
    },
    "queue_backlog": {
        "title": "Queue backlog under 100 active/queued turns",
        "metric": "poly_queue_depth",
        "unit": "count",
        "threshold": 100.0,
        "direction": "higher",
        "window": "30d",
        "alert": "PolyQueueBacklog",
    },
    "queue_freshness": {
        "title": "Queued work picked up within 60s",
        "metric": "poly_queue_oldest_age_seconds",
        "unit": "seconds",
        "threshold": 60.0,
        "direction": "higher",
        "window": "30d",
        "alert": "PolyQueueAgeHigh",
    },
    "approval_wait_p95": {
        "title": "Approval wait p95 under 5m",
        "metric": "poly_approval_wait_seconds",
        "unit": "seconds",
        "threshold": 300.0,
        "direction": "higher",
        "window": "30d",
        "alert": "PolyApprovalWaitHigh",
    },
    "backup_rto": {
        "title": "Backup restore RTO under 30m",
        "metric": "poly_backup_duration_seconds",
        "unit": "seconds",
        "threshold": 1800.0,
        "direction": "higher",
        "window": "30d",
        "alert": "PolyBackupRtoHigh",
    },
    "tool_success": {
        "title": "Tool call success",
        "metric": "poly_tool_calls_total",
        "unit": "ratio",
        "threshold": 0.99,
        "direction": "higher",
        "window": "30d",
        "alert": "PolyToolFailureHigh",
    },
    "budget_compliance": {
        "title": "Requests allowed by quota/budget",
        "metric": "poly_usage_cost_micros_total",
        "unit": "ratio",
        "threshold": 0.99,
        "direction": "higher",
        "window": "30d",
        "alert": "PolyQuotaBudgetBurn",
    },
}

ALERT_THRESHOLDS: dict[str, dict[str, Any]] = {
    "PolyTurnErrorBudgetBurn": {
        "slo": "turn_success",
        "severity": "page",
        "threshold": 0.005,
        "comparison": "failed_rate_above",
        "summary": "Turn error budget is burning too fast",
    },
    "PolyTurnLatencyHigh": {
        "slo": "turn_latency_p95",
        "severity": "page",
        "threshold": 30.0,
        "comparison": "p95_seconds_above",
        "summary": "Turn p95 latency is above 30s",
    },
    "PolyFirstTokenSlow": {
        "slo": "first_token_p95",
        "severity": "page",
        "threshold": 5.0,
        "comparison": "p95_seconds_above",
        "summary": "First token p95 latency is above 5s",
    },
    "PolyQueueBacklog": {
        "slo": "queue_backlog",
        "severity": "warn",
        "threshold": 100.0,
        "comparison": "depth_above",
        "summary": "Turn queue has more than 100 active/queued items",
    },
    "PolyQueueAgeHigh": {
        "slo": "queue_freshness",
        "severity": "warn",
        "threshold": 60.0,
        "comparison": "oldest_age_seconds_above",
        "summary": "Oldest queued turn waited more than 60s",
    },
    "PolyApprovalWaitHigh": {
        "slo": "approval_wait_p95",
        "severity": "warn",
        "threshold": 300.0,
        "comparison": "p95_seconds_above",
        "summary": "Approval wait p95 is above 5 minutes",
    },
    "PolyBackupRtoHigh": {
        "slo": "backup_rto",
        "severity": "page",
        "threshold": 1800.0,
        "comparison": "restore_seconds_above_or_failed",
        "summary": "Backup restore RTO is above 30 minutes or latest backup failed",
    },
    "PolyToolFailureHigh": {
        "slo": "tool_success",
        "severity": "page",
        "threshold": 0.01,
        "comparison": "failure_rate_above",
        "summary": "Tool failure rate is above 1%",
    },
    "PolyQuotaBudgetBurn": {
        "slo": "budget_compliance",
        "severity": "warn",
        "threshold": 1.0,
        "comparison": "budget_exceeded",
        "summary": "Usage cost is accumulating; check quotas and daily budget",
    },
    "PolyBudgetCircuitOpen": {
        "slo": "budget_compliance",
        "severity": "warn",
        "threshold": 1.0,
        "comparison": "circuit_open",
        "summary": "A cost budget circuit breaker is open; new work is blocked",
    },
}


def _rows(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    try:
        return list(conn.execute(sql, params).fetchall())
    except sqlite3.Error:
        return []


def _percentile(values: list[float], quantile: float = 0.95) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, min(len(ordered), math.ceil(quantile * len(ordered))))
    return round(float(ordered[rank - 1]), 4)


def _ratio_under(values: list[float], threshold: float) -> float:
    if not values:
        return 1.0
    return round(
        sum(1 for value in values if value <= threshold) / len(values), 4,
    )


def _turn_stats(conn: sqlite3.Connection, now: int) -> dict[str, Any]:
    rows = _rows(
        conn,
        "SELECT status, created_at, finished_at FROM turns",
    )
    terminal = [
        row for row in rows
        if str(row["status"]) in ("completed", "failed", "cancelled")
    ]
    total = len(terminal)
    completed = sum(1 for row in terminal if str(row["status"]) == "completed")
    failed = total - completed
    durations: list[float] = []
    for row in terminal:
        created = row["created_at"]
        finished = row["finished_at"]
        if created is None or finished is None:
            continue
        durations.append(max(0.0, float(int(finished) - int(created))))
    active = [
        row for row in rows
        if str(row["status"]) in ("queued", "picking", "running", "waiting_approval")
    ]
    queued = [
        row for row in active
        if str(row["status"]) in ("queued", "picking")
    ]
    oldest_age = 0.0
    if queued:
        oldest_age = max(
            0.0, max(now - int(row["created_at"] or now) for row in queued),
        )
    if total == 0:
        # Workers may record turn metrics without a row update being visible
        # yet (or tests may drive metrics directly); fall back to counters.
        metric_total = metrics.counter_total("poly_turn_finished_total")
        if metric_total > 0:
            metric_completed = metrics.counter_value(
                "poly_turn_finished_total", result="completed",
            )
            completed = int(metric_completed)
            total = int(metric_total)
            failed = max(0, total - completed)
    if not durations:
        metric_ratio = metrics.histogram_ratio_le_any(
            "poly_turn_duration_seconds", 30.0,
        )
        if metric_ratio[1]:
            metric_p95 = metrics.histogram_quantile_any(
                "poly_turn_duration_seconds", 0.95,
            ) or 0.0
            return {
                "total": total,
                "completed": completed,
                "failed": failed,
                "success_ratio": round(completed / total, 4) if total else 1.0,
                "failure_rate": round(failed / total, 4) if total else 0.0,
                "durations": durations,
                "latencyRatio": round(metric_ratio[0] / metric_ratio[1], 4),
                "latencyP95": metric_p95,
                "queue_depth": len(active),
                "oldest_queue_age": round(oldest_age, 4),
            }
    return {
        "total": total,
        "completed": completed,
        "failed": failed,
        "success_ratio": round(completed / total, 4) if total else 1.0,
        "failure_rate": round(failed / total, 4) if total else 0.0,
        "durations": durations,
        "queue_depth": len(active),
        "oldest_queue_age": round(oldest_age, 4),
    }


def _first_token_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = _rows(
        conn,
        "SELECT latency_ms FROM usage_ledger"
        " WHERE latency_ms IS NOT NULL AND latency_ms >= 0",
    )
    values = [float(int(row["latency_ms"])) / 1000.0 for row in rows]
    if not values:
        ratio = metrics.histogram_ratio_le_any(
            "poly_model_first_token_seconds", 5.0,
        )
        if ratio[1]:
            return {
                "samples": ratio[1],
                "p95Seconds": metrics.histogram_quantile_any(
                    "poly_model_first_token_seconds", 0.95,
                ) or 0.0,
                "ratio": round(ratio[0] / ratio[1], 4),
            }
    return {
        "samples": len(values),
        "p95Seconds": _percentile(values),
        "ratio": _ratio_under(values, 5.0),
    }


def _approval_stats(conn: sqlite3.Connection, now: int) -> dict[str, Any]:
    rows = _rows(
        conn,
        "SELECT status, created_at, resolved_at FROM approvals",
    )
    waits: list[float] = []
    pending_oldest = 0.0
    for row in rows:
        created = int(row["created_at"] or now)
        resolved = row["resolved_at"]
        if resolved is not None:
            waits.append(max(0.0, float(int(resolved) - created)))
        elif str(row["status"]) == "pending":
            age = max(0.0, float(now - created))
            pending_oldest = max(pending_oldest, age)
            waits.append(age)
    if not waits:
        metric_ratio = metrics.histogram_ratio_le_any("poly_approval_wait_seconds", 300.0)
        if metric_ratio[1]:
            return {
                "samples": metric_ratio[1],
                "p95Seconds": metrics.histogram_quantile_any(
                    "poly_approval_wait_seconds", 0.95,
                ) or 0.0,
                "ratio": round(metric_ratio[0] / metric_ratio[1], 4),
                "oldestPendingSeconds": round(pending_oldest, 4),
            }
    return {
        "samples": len(waits),
        "p95Seconds": _percentile(waits),
        "ratio": _ratio_under(waits, 300.0),
        "oldestPendingSeconds": round(pending_oldest, 4),
    }


def _tool_stats() -> dict[str, Any]:
    failed = metrics.counter_value("poly_tool_calls_total", result="failed")
    ok = metrics.counter_value("poly_tool_calls_total", result="ok")
    denied = metrics.counter_value("poly_tool_calls_total", result="denied")
    total = failed + ok + denied
    # Denied by policy is an expected outcome, not a tool failure.
    failure_rate = round(failed / max(1.0, ok + failed), 4) if (ok + failed) else 0.0
    return {
        "samples": int(total),
        "failureRate": failure_rate,
        "ratio": round(1.0 - failure_rate, 4),
    }


def _backup_state(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = _rows(
        conn,
        "SELECT status, created_at, restored_at FROM backups"
        " ORDER BY id DESC LIMIT 10",
    )
    latest_failed = bool(rows and str(rows[0]["status"]) == "failed")
    rto_seconds = float(metrics.gauge_value("poly_backup_rto_seconds") or 0.0)
    return {
        "rtoSeconds": round(rto_seconds, 4),
        "latestStatus": str(rows[0]["status"]) if rows else None,
        "latestFailed": latest_failed,
        "ratio": 1.0 if (not latest_failed and rto_seconds <= 1800.0) else 0.0,
    }


def _active_budget_breakers(conn: sqlite3.Connection, now: int) -> int:
    """Count open cost circuit breakers from append-only audit rows."""
    rows = _rows(
        conn,
        "SELECT resource_id, action, detail_json FROM audit_log"
        " WHERE resource_type = 'budget_breaker' AND action IN"
        " ('security.budget_breaker.tripped',"
        "  'security.budget_breaker.reset') ORDER BY id",
    )
    latest: dict[str, tuple[str, dict[str, Any]]] = {}
    for row in rows:
        try:
            detail = json.loads(str(row["detail_json"] or "{}"))
        except ValueError:
            detail = {}
        latest[str(row["resource_id"])] = (str(row["action"]), detail)
    active = 0
    for action, detail in latest.values():
        if action != "security.budget_breaker.tripped":
            continue
        if int(detail.get("cooldownUntil") or 0) > now:
            active += 1
    return active


def evaluate(
    conn: sqlite3.Connection, *, now: int | None = None,
) -> dict[str, Any]:
    """Evaluate SLOs and active alerts from DB state + metrics."""
    ts = int(now if now is not None else time.time())
    turns = _turn_stats(conn, ts)
    first_token = _first_token_stats(conn)
    approvals = _approval_stats(conn, ts)
    tools = _tool_stats()
    backup = _backup_state(conn)

    turn_latency_ratio = turns.get("latencyRatio")
    if turn_latency_ratio is None:
        turn_latency_ratio = _ratio_under(turns["durations"], 30.0)
    turn_latency_p95 = turns.get("latencyP95")
    if turn_latency_p95 is None:
        turn_latency_p95 = _percentile(turns["durations"])

    budget_breakers = _active_budget_breakers(conn, ts)
    slos: dict[str, dict[str, Any]] = {
        "turn_success": {
            "value": turns["success_ratio"],
            "ratio": turns["success_ratio"],
            "samples": turns["total"],
            "ok": turns["total"] == 0 or turns["success_ratio"] >= SLO_TARGETS["turn_success"],
        },
        "turn_latency_p95": {
            "value": turn_latency_ratio,
            "ratio": turn_latency_ratio,
            "p95Seconds": turn_latency_p95,
            "samples": len(turns["durations"]),
            "ok": turn_latency_ratio >= SLO_TARGETS["turn_latency_p95"],
        },
        "first_token_p95": {
            "value": first_token["ratio"],
            "ratio": first_token["ratio"],
            "p95Seconds": first_token["p95Seconds"],
            "samples": first_token["samples"],
            "ok": first_token["ratio"] >= SLO_TARGETS["first_token_p95"],
        },
        "queue_backlog": {
            "value": 1.0 if turns["queue_depth"] <= 100 else 0.0,
            "queueDepth": turns["queue_depth"],
            "samples": turns["queue_depth"],
            "ok": turns["queue_depth"] <= 100,
        },
        "queue_freshness": {
            "value": 1.0 if turns["oldest_queue_age"] <= 60.0 else 0.0,
            "oldestAgeSeconds": turns["oldest_queue_age"],
            "samples": turns["queue_depth"],
            "ok": turns["oldest_queue_age"] <= 60.0,
        },
        "approval_wait_p95": {
            "value": approvals["ratio"],
            "ratio": approvals["ratio"],
            "p95Seconds": approvals["p95Seconds"],
            "oldestPendingSeconds": approvals["oldestPendingSeconds"],
            "samples": approvals["samples"],
            "ok": approvals["ratio"] >= SLO_TARGETS["approval_wait_p95"],
        },
        "backup_rto": {
            "value": backup["ratio"],
            "rtoSeconds": backup["rtoSeconds"],
            "latestStatus": backup["latestStatus"],
            "latestFailed": backup["latestFailed"],
            "samples": 1 if backup["rtoSeconds"] > 0 else 0,
            "ok": backup["ratio"] >= SLO_TARGETS["backup_rto"],
        },
        "tool_success": {
            "value": tools["ratio"],
            "failureRate": tools["failureRate"],
            "samples": tools["samples"],
            "ok": tools["ratio"] >= SLO_TARGETS["tool_success"],
        },
        "budget_compliance": {
            "value": 0.0 if budget_breakers else 1.0,
            "ratio": 0.0 if budget_breakers else 1.0,
            "openBreakers": budget_breakers,
            "samples": budget_breakers,
            "ok": budget_breakers == 0,
        },
    }

    alert_values: dict[str, tuple[bool, float, str]] = {
        "PolyTurnErrorBudgetBurn": (
            turns["total"] > 0
            and turns["failure_rate"] > ALERT_THRESHOLDS["PolyTurnErrorBudgetBurn"]["threshold"],
            turns["failure_rate"],
            f"failed_rate={turns['failure_rate']:.4f}",
        ),
        "PolyTurnLatencyHigh": (
            turn_latency_p95 > ALERT_THRESHOLDS["PolyTurnLatencyHigh"]["threshold"],
            turn_latency_p95,
            f"p95={turn_latency_p95:.3f}s",
        ),
        "PolyFirstTokenSlow": (
            first_token["p95Seconds"] > ALERT_THRESHOLDS["PolyFirstTokenSlow"]["threshold"],
            float(first_token["p95Seconds"]),
            f"p95={first_token['p95Seconds']:.3f}s",
        ),
        "PolyQueueBacklog": (
            turns["queue_depth"] > ALERT_THRESHOLDS["PolyQueueBacklog"]["threshold"],
            float(turns["queue_depth"]),
            f"depth={turns['queue_depth']}",
        ),
        "PolyQueueAgeHigh": (
            turns["oldest_queue_age"] > ALERT_THRESHOLDS["PolyQueueAgeHigh"]["threshold"],
            float(turns["oldest_queue_age"]),
            f"oldest_age={turns['oldest_queue_age']:.3f}s",
        ),
        "PolyApprovalWaitHigh": (
            approvals["p95Seconds"] > ALERT_THRESHOLDS["PolyApprovalWaitHigh"]["threshold"],
            float(approvals["p95Seconds"]),
            f"p95={approvals['p95Seconds']:.3f}s",
        ),
        "PolyBackupRtoHigh": (
            backup["latestFailed"] or backup["rtoSeconds"] > ALERT_THRESHOLDS["PolyBackupRtoHigh"]["threshold"],
            float(backup["rtoSeconds"]) if not backup["latestFailed"] else 1.0,
            "latest backup failed" if backup["latestFailed"]
            else f"rto={backup['rtoSeconds']:.3f}s",
        ),
        "PolyToolFailureHigh": (
            tools["samples"] > 0
            and tools["failureRate"] > ALERT_THRESHOLDS["PolyToolFailureHigh"]["threshold"],
            float(tools["failureRate"]),
            f"failure_rate={tools['failureRate']:.4f}",
        ),
        "PolyQuotaBudgetBurn": (False, 0.0, "budget ok"),
        "PolyBudgetCircuitOpen": (
            budget_breakers > 0, float(budget_breakers),
            f"open_breakers={budget_breakers}",
        ),
    }
    alerts: list[dict[str, Any]] = []
    for name, (active, value, observed) in alert_values.items():
        if not active:
            continue
        threshold = ALERT_THRESHOLDS[name]
        alerts.append({
            "alert": name,
            "slo": threshold["slo"],
            "severity": threshold["severity"],
            "value": round(float(value), 4),
            "threshold": threshold["threshold"],
            "observed": observed,
            "summary": threshold["summary"],
        })
    for slo_id, values in slos.items():
        definition = SLO_DEFINITIONS[slo_id]
        values["id"] = slo_id
        values["title"] = definition["title"]
        values["objective"] = SLO_TARGETS[slo_id]
        values["threshold"] = definition["threshold"]
        values["unit"] = definition["unit"]
        values["metric"] = definition["metric"]
        values["window"] = definition["window"]
        values["alert"] = definition["alert"]
    return {
        "generatedAt": ts,
        "window": "30d",
        "slos": slos,
        "alerts": alerts,
        "thresholds": ALERT_THRESHOLDS,
    }


def sync_prometheus(report: dict[str, Any] | None = None) -> dict[str, Any]:
    """Mirror an SLO report into Prometheus gauges (alert active 0/1)."""
    slos = (report or {}).get("slos") or {}
    alerts = (report or {}).get("alerts") or []
    for slo_id, values in slos.items():
        metrics.gauge(
            "poly_slo_ratio", float(values.get("value", 0.0)), slo=str(slo_id),
        )
    if "turn_latency_p95" in slos:
        metrics.gauge(
            "poly_turn_p95_seconds",
            float(slos["turn_latency_p95"].get("p95Seconds", 0.0)),
        )
    if "first_token_p95" in slos:
        metrics.gauge(
            "poly_first_token_p95_seconds",
            float(slos["first_token_p95"].get("p95Seconds", 0.0)),
        )
    if "approval_wait_p95" in slos:
        metrics.gauge(
            "poly_approval_wait_p95_seconds",
            float(slos["approval_wait_p95"].get("p95Seconds", 0.0)),
        )
    if "queue_freshness" in slos:
        metrics.gauge(
            "poly_queue_oldest_age_seconds",
            float(slos["queue_freshness"].get("oldestAgeSeconds", 0.0)),
            queue="turns",
        )
    if "backup_rto" in slos:
        metrics.gauge(
            "poly_backup_rto_seconds",
            float(slos["backup_rto"].get("rtoSeconds", 0.0)),
        )
    active_names = {str(item.get("alert")) for item in alerts}
    with _ACTIVE_ALERT_LOCK:
        newly_active = active_names - _ACTIVE_ALERTS
        _ACTIVE_ALERTS.clear()
        _ACTIVE_ALERTS.update(active_names)
    for name, threshold in ALERT_THRESHOLDS.items():
        active = 1.0 if name in active_names else 0.0
        metrics.gauge(
            "poly_slo_alert_active", active, alert=name,
            severity=str(threshold["severity"]), slo=str(threshold["slo"]),
        )
        if name in newly_active:
            metrics.counter(
                "poly_slo_alert_total", alert=name,
                severity=str(threshold["severity"]), slo=str(threshold["slo"]),
            )
    return report or {}


def evaluate_alerts(
    conn: sqlite3.Connection, *, now: int | None = None,
) -> list[dict[str, Any]]:
    """Return only active alerts (convenience for CLI/tests/chaos drills)."""
    return list(evaluate(conn, now=now).get("alerts") or [])


def slo_report(conn: sqlite3.Connection, *, now: int | None = None) -> dict[str, Any]:
    return evaluate(conn, now=now)


__all__ = [
    "ALERT_THRESHOLDS",
    "SLO_DEFINITIONS",
    "SLO_TARGETS",
    "evaluate",
    "evaluate_alerts",
    "slo_report",
    "sync_prometheus",
]

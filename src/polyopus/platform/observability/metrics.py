"""Prometheus metrics with a strict label whitelist (V1-08).

Prometheus text is rendered by hand instead of pulling a client library: the
set of metrics is small, and hand-rendering keeps label sets explicit (no
ticket ids, paths or user text can leak into labels).
"""

from __future__ import annotations

import math
import threading
from collections import defaultdict
from dataclasses import dataclass, field

from polyopus.kernel.models.gateway import ModelMetricsHooks

_LABEL_WHITELIST = {
    "result", "tool", "queue", "direction", "slo", "status", "model",
    "capability", "kind", "pid", "operation", "alert", "severity",
    "scope", "reason", "planner",
}
_BUCKETS = (0.1, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0, 120.0, 300.0, 600.0, 1800.0, 3600.0)

SLO_TARGETS = {
    "turn_success": 0.995,
    "turn_latency_p95": 0.95,
    "first_token_p95": 0.95,
    "queue_backlog": 0.99,
    "queue_freshness": 0.99,
    "approval_wait_p95": 0.95,
    "backup_rto": 0.99,
    "tool_success": 0.99,
    "budget_compliance": 0.99,
    "lease_stability": 0.999,
    "job_health": 0.99,
    "rate_limit_ratio": 0.95,
}

_KNOWN_COUNTERS = (
    "poly_turn_finished_total", "poly_tool_calls_total",
    "poly_usage_tokens_total", "poly_usage_cost_micros_total",
    "poly_capability_shadow_diff_total",
    "poly_capability_snapshot_missing_total",
    "poly_model_requests_total", "poly_model_retries_total",
    "poly_slo_alert_total", "poly_backup_operations_total",
    "poly_sse_streams_total", "poly_sse_slow_consumer_total",
    "poly_budget_breaker_trips_total",
    "poly_lease_renew_failures_total", "poly_lease_lost_total",
    "poly_duplicate_claim_total", "poly_recovery_total",
    "poly_tool_timeouts_total", "poly_tool_cancellations_total",
    "poly_team_fallback_total", "poly_subagent_runs_total",
    "poly_outbox_deliveries_total", "poly_intake_events_total",
    "poly_jobs_dead_total", "poly_rate_limited_total",
    "poly_http_requests_total", "poly_memory_extraction_failures_total",
    "poly_tool_cache_hits_total", "poly_tool_cache_misses_total",
    "poly_tool_cache_evictions_total", "poly_tool_rate_limited_total",
    "poly_tool_cost_micros_total", "poly_tool_cost_capped_total",
)
_KNOWN_HISTOGRAMS = (
    "poly_turn_duration_seconds",
    "poly_model_first_token_seconds", "poly_model_duration_seconds",
    "poly_approval_wait_seconds", "poly_backup_duration_seconds",
    "poly_planner_duration_seconds",
)
_KNOWN_GAUGES = (
    "poly_queue_depth", "poly_queue_oldest_age_seconds",
    "poly_queue_age_p95_seconds",
    "poly_slo_target_ratio", "poly_slo_ratio", "poly_slo_alert_active",
    "poly_turn_p95_seconds", "poly_first_token_p95_seconds",
    "poly_approval_wait_p95_seconds", "poly_backup_rto_seconds",
    "poly_sse_streams_active",
    "poly_memory_extraction_jobs",
    "poly_memory_extraction_oldest_failed_seconds",
    "poly_process_info", "poly_process_start_time_seconds",
)
_KNOWN_TOOLS = frozenset({
    "fs.read", "fs.write", "fs.edit", "fs.list", "fs.glob", "fs.grep",
    "time.now", "demo.sleep", "web.search", "web.fetch", "memory.search",
    "memory.get", "memory.save", "knowledge.search", "cron.list", "cron.get",
    "cron.create", "cron.update", "cron.delete", "cron.run_now",
    "agent.list", "skill.read", "artifact.read", "async.result",
    "subagent.delegate",
})


@dataclass
class _Histogram:
    counts: list[int] = field(default_factory=lambda: [0] * len(_BUCKETS))
    total: float = 0.0
    count: int = 0


_lock = threading.Lock()
_counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
_gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
_histograms: dict[tuple[str, tuple[tuple[str, str], ...]], _Histogram] = {}
_sse_active = 0


def _labels(labels: dict[str, str]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted(
        (key, str(value)) for key, value in labels.items()
        if key in _LABEL_WHITELIST
    ))


def counter(name: str, value: float = 1, **labels: str) -> None:
    with _lock:
        _counters[(name, _labels(labels))] += value


def set_counter(name: str, value: float, **labels: str) -> None:
    """Absolute counter value for DB-derived totals (usage)."""
    with _lock:
        _counters[(name, _labels(labels))] = value


def gauge(name: str, value: float, **labels: str) -> None:
    with _lock:
        _gauges[(name, _labels(labels))] = value


def observe(name: str, value: float, **labels: str) -> None:
    key = (name, _labels(labels))
    with _lock:
        hist = _histograms.setdefault(key, _Histogram())
        hist.count += 1
        hist.total += value
        for index, bound in enumerate(_BUCKETS):
            if value <= bound:
                hist.counts[index] += 1


def turn_finished(result: str, duration_seconds: float) -> None:
    counter("poly_turn_finished_total", result=result)
    observe("poly_turn_duration_seconds", duration_seconds)


def tool_call(tool: str, result: str) -> None:
    safe_tool = tool if tool in _KNOWN_TOOLS else "other"
    counter("poly_tool_calls_total", tool=safe_tool, result=result)


def _safe_tool(tool: str) -> str:
    return tool if tool in _KNOWN_TOOLS else "other"


def tool_timeout(tool: str) -> None:
    counter("poly_tool_timeouts_total", tool=_safe_tool(tool))


def tool_cancelled(tool: str) -> None:
    counter("poly_tool_cancellations_total", tool=_safe_tool(tool))


def tool_cache_event(tool: str, result: str) -> None:
    names = {
        "hit": "poly_tool_cache_hits_total",
        "miss": "poly_tool_cache_misses_total",
        "eviction": "poly_tool_cache_evictions_total",
    }
    name = names.get(result)
    if name is not None:
        counter(name, tool=_safe_tool(tool))


def tool_rate_limited(tool: str) -> None:
    counter("poly_tool_rate_limited_total", tool=_safe_tool(tool))


def tool_cost(tool: str, cost_micros: int) -> None:
    value = max(0, int(cost_micros))
    if value > 0:
        counter("poly_tool_cost_micros_total", value, tool=_safe_tool(tool))


def tool_cost_capped(tool: str) -> None:
    counter("poly_tool_cost_capped_total", tool=_safe_tool(tool))


def lease_event(scope: str, outcome: str, count: int = 1) -> None:
    safe_scope = scope if scope in ("run", "job", "delegation", "turn", "loop") else "other"
    value = max(0, int(count))
    if value <= 0:
        return
    if outcome == "lost":
        counter("poly_lease_lost_total", value, scope=safe_scope)
    elif outcome == "renew_failed":
        counter("poly_lease_renew_failures_total", value, scope=safe_scope)


def duplicate_claim(scope: str) -> None:
    safe_scope = scope if scope in (
        "turn", "job", "delegation", "assignment", "intake",
    ) else "other"
    counter("poly_duplicate_claim_total", scope=safe_scope)


def recovery(scope: str, count: int = 1) -> None:
    safe_scope = scope if scope in (
        "run", "turn", "async_tool", "delegation", "job", "team_run",
    ) else "other"
    counter("poly_recovery_total", scope=safe_scope, value=max(0, int(count)))


def team_fallback(reason: str) -> None:
    safe = (reason or "unknown")[:80]
    counter("poly_team_fallback_total", reason=safe)


def planner_duration(seconds: float, *, planner: str = "lead") -> None:
    observe(
        "poly_planner_duration_seconds", max(0.0, float(seconds)),
        planner=planner if planner in ("lead", "fallback") else "other",
    )


def subagent_run(result: str) -> None:
    safe = result if result in ("completed", "failed", "cancelled", "degraded") else "other"
    counter("poly_subagent_runs_total", result=safe)


def outbox_delivery(result: str) -> None:
    safe = result if result in ("sent", "retried", "dead", "redelivered") else "other"
    counter("poly_outbox_deliveries_total", result=safe)


def intake_event(result: str) -> None:
    safe = result if result in (
        "processed", "filtered", "retried", "dead", "failed",
    ) else "other"
    counter("poly_intake_events_total", result=safe)


def job_dead(queue: str) -> None:
    counter("poly_jobs_dead_total", queue=(queue or "unknown")[:80])


def rate_limited(reason: str) -> None:
    safe = reason if reason in (
        "api_rate_limited", "login_lockout", "queue_full",
        "tool_quota", "subagent_quota", "team_queue_full",
    ) else "other"
    counter("poly_rate_limited_total", reason=safe)


_MEMORY_EXTRACTION_REASONS = frozenset({
    "model_not_configured", "model_unavailable", "fake_model_unsupported",
    "provider_error", "invalid_json", "empty_output", "validation_failed",
})


def memory_extraction_failure(reason: str) -> None:
    safe = reason if reason in _MEMORY_EXTRACTION_REASONS else "other"
    counter("poly_memory_extraction_failures_total", reason=safe)


def http_request(result: str) -> None:
    safe = result if result in ("allowed", "rate_limited") else "other"
    counter("poly_http_requests_total", result=safe)


def model_request(
    model: str,
    result: str,
    duration_seconds: float,
    first_token_seconds: float | None = None,
) -> None:
    """Record one logical model stream (final result, no prompt content)."""
    safe_model = (model or "unknown")[:80]
    counter("poly_model_requests_total", result=result, model=safe_model)
    observe(
        "poly_model_duration_seconds", duration_seconds,
        model=safe_model, result=result,
    )
    if first_token_seconds is not None:
        observe(
            "poly_model_first_token_seconds", first_token_seconds,
            model=safe_model, result=result,
        )


def model_retry(model: str, result: str = "retry") -> None:
    counter("poly_model_retries_total", result=result, model=(model or "unknown")[:80])


def approval_wait(seconds: float, result: str = "resolved") -> None:
    """Record approval resolution wait time for the approval_wait_p95 SLO."""
    observe("poly_approval_wait_seconds", max(0.0, float(seconds)), result=result)


def backup_operation(
    operation: str, duration_seconds: float, result: str = "ok",
) -> None:
    """Record one backup create/restore duration for the backup_rto SLO."""
    op = operation if operation in ("create", "restore") else "other"
    elapsed = max(0.0, float(duration_seconds))
    counter("poly_backup_operations_total", operation=op, result=result)
    observe(
        "poly_backup_duration_seconds", elapsed, operation=op, result=result,
    )
    if op == "restore":
        gauge("poly_backup_rto_seconds", elapsed)


def gauge_value(name: str, **labels: str) -> float | None:
    with _lock:
        return _gauges.get((name, _labels(labels)))


def counter_value(name: str, **labels: str) -> float:
    with _lock:
        return float(_counters.get((name, _labels(labels)), 0.0))


def counter_total(name: str) -> float:
    with _lock:
        return sum(value for (metric, _labels), value in _counters.items()
                   if metric == name)


def histogram_ratio_le(name: str, bound: float, **labels: str) -> tuple[int, int]:
    """Return (samples <= bound, total samples) for an observed histogram."""
    key = (name, _labels(labels))
    with _lock:
        hist = _histograms.get(key)
        if hist is None or hist.count == 0:
            return 0, 0
        count = 0
        for limit, bucket in zip(_BUCKETS, hist.counts, strict=True):
            if limit <= bound:
                count = bucket
            else:
                break
        return count, hist.count


def histogram_quantile(name: str, quantile: float, **labels: str) -> float | None:
    """Upper-bound estimate from Prometheus buckets (no raw samples kept)."""
    key = (name, _labels(labels))
    with _lock:
        hist = _histograms.get(key)
        if hist is None or hist.count == 0:
            return None
        target = max(1, math.ceil(max(0.0, min(1.0, quantile)) * hist.count))
        for bound, bucket in zip(_BUCKETS, hist.counts, strict=True):
            if bucket >= target:
                return float(bound)
        return float(_BUCKETS[-1])


def histogram_ratio_le_any(name: str, bound: float) -> tuple[int, int]:
    """Aggregate (samples <= bound, total) across every label set."""
    count = 0
    total = 0
    with _lock:
        for (metric, _labels_key), hist in _histograms.items():
            if metric != name or hist.count == 0:
                continue
            total += hist.count
            for limit, bucket in zip(_BUCKETS, hist.counts, strict=True):
                if limit <= bound:
                    count += bucket
                else:
                    break
    return count, total


def histogram_quantile_any(name: str, quantile: float) -> float | None:
    with _lock:
        total = sum(
            hist.count for (metric, _), hist in _histograms.items()
            if metric == name
        )
        if total == 0:
            return None
        buckets = [0] * len(_BUCKETS)
        for (metric, _), hist in _histograms.items():
            if metric != name:
                continue
            for index, count in enumerate(hist.counts):
                buckets[index] += count
    target = max(1, math.ceil(max(0.0, min(1.0, quantile)) * total))
    for bound, count in zip(_BUCKETS, buckets, strict=True):
        if count >= target:
            return float(bound)
    return float(_BUCKETS[-1])


def sse_stream_opened() -> None:
    global _sse_active
    with _lock:
        _sse_active += 1
        _counters[("poly_sse_streams_total", _labels({"result": "opened"}))] += 1.0
        _gauges[("poly_sse_streams_active", ())] = float(_sse_active)


def sse_stream_closed(reason: str = "closed") -> None:
    global _sse_active
    with _lock:
        _sse_active = max(0, _sse_active - 1)
        _counters[("poly_sse_streams_total", _labels({"result": reason}))] += 1.0
        _gauges[("poly_sse_streams_active", ())] = float(_sse_active)


def sse_slow_consumer() -> None:
    counter("poly_sse_slow_consumer_total")


MODEL_METRICS = ModelMetricsHooks(on_request=model_request, on_retry=model_retry)


def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    inner = ",".join(
        f'{key}="{value.replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34))}"'
        for key, value in labels
    )
    return "{" + inner + "}"


def _sample(name: str, labels: tuple[tuple[str, str], ...], value: float) -> str:
    if math.isnan(value):
        rendered = "NaN"
    elif math.isinf(value):
        rendered = "+Inf" if value > 0 else "-Inf"
    else:
        rendered = f"{value:g}"
    return f"{name}{_format_labels(labels)} {rendered}"


def render() -> str:
    """Prometheus text format; stable ordering makes scraping diffable."""
    with _lock:
        counters = dict(_counters)
        gauges = dict(_gauges)
        histograms = {key: _Histogram(
            counts=list(value.counts), total=value.total, count=value.count,
        ) for key, value in _histograms.items()}

    lines: list[str] = []
    counter_names = sorted(
        set(_KNOWN_COUNTERS) | {name for name, _ in counters}
    )
    for name in counter_names:
        lines.append(f"# HELP {name} counter")
        lines.append(f"# TYPE {name} counter")
        samples = sorted(
            (labels, value) for (metric, labels), value in counters.items()
            if metric == name
        )
        if not samples:
            lines.append(f"{name} 0")
        for labels, value in samples:
            lines.append(_sample(name, labels, value))

    histogram_names = sorted(
        set(_KNOWN_HISTOGRAMS) | {name for name, _ in histograms}
    )
    for name in histogram_names:
        lines.append(f"# HELP {name} histogram")
        lines.append(f"# TYPE {name} histogram")
        hist_samples = sorted(
            (labels, value) for (metric, labels), value in histograms.items()
            if metric == name
        )
        if not hist_samples:
            for bound in _BUCKETS:
                lines.append(_sample(
                    f"{name}_bucket", (("le", f"{bound:g}"),), 0
                ))
            lines.append(_sample(f"{name}_bucket", (("le", "+Inf"),), 0))
            lines.append(_sample(f"{name}_sum", (), 0))
            lines.append(_sample(f"{name}_count", (), 0))
        for labels, hist in hist_samples:
            for bound, count in zip(_BUCKETS, hist.counts, strict=True):
                bucket_labels = (*labels, ("le", f"{bound:g}"))
                lines.append(_sample(f"{name}_bucket", bucket_labels, count))
            lines.append(_sample(
                f"{name}_bucket", (*labels, ("le", "+Inf")), hist.count
            ))
            lines.append(_sample(f"{name}_sum", labels, hist.total))
            lines.append(_sample(f"{name}_count", labels, hist.count))

    gauge_names = sorted(set(_KNOWN_GAUGES) | {name for name, _ in gauges})
    for name in gauge_names:
        lines.append(f"# HELP {name} gauge")
        lines.append(f"# TYPE {name} gauge")
        samples = sorted(
            (labels, value) for (metric, labels), value in gauges.items()
            if metric == name
        )
        for labels, value in samples:
            lines.append(_sample(name, labels, value))

    return "\n".join(lines) + "\n"


def reset() -> None:
    """Test helper: clear samples (SLO gauges are restored by `set_slo_targets`)."""
    global _sse_active
    with _lock:
        _counters.clear()
        _gauges.clear()
        _histograms.clear()
        _sse_active = 0
    set_slo_targets()


def set_slo_targets() -> None:
    for slo, target in SLO_TARGETS.items():
        gauge("poly_slo_target_ratio", target, slo=slo)
    gauge("poly_sse_streams_active", float(_sse_active))


set_slo_targets()

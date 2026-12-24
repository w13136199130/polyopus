"""D-18: dual-window burn-rate alert rules + trace sampling contract."""

from __future__ import annotations

from pathlib import Path

from polyopus.platform.db import migrator as m
from polyopus.platform.observability import slo
from polyopus.platform.telemetry import tracing

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def test_burn_rate_rules_encode_dual_windows_and_error_budgets() -> None:
    expected = {
        "PolyTurnBudgetBurnFast": ("turn_success", "5m", 14.4, 0.995),
        "PolyTurnBudgetBurnSlow": ("turn_success", "1h", 6.0, 0.995),
        "PolyFirstTokenBurnFast": ("first_token_p95", "5m", 6.0, 0.95),
        "PolyFirstTokenBurnSlow": ("first_token_p95", "1h", 3.0, 0.95),
        "PolyToolBudgetBurnFast": ("tool_success", "5m", 14.4, 0.99),
        "PolyToolBudgetBurnSlow": ("tool_success", "1h", 6.0, 0.99),
    }
    assert set(slo.BURN_RATE_RULES) == set(expected)
    for name, (slo_id, window, burn_rate, objective) in expected.items():
        rule = slo.BURN_RATE_RULES[name]
        assert rule["slo"] == slo_id
        assert rule["window"] == window
        assert rule["burnRate"] == burn_rate
        assert rule["objective"] == objective
        threshold = slo.ALERT_THRESHOLDS[name]
        assert threshold["window"] == window
        assert threshold["burnRate"] == burn_rate
        assert abs(threshold["threshold"] - burn_rate * (1 - objective)) < 1e-9


def test_alerts_yml_contains_fast_and_slow_rules() -> None:
    text = (ROOT / "docs/observability/alerts.yml").read_text(encoding="utf-8")
    for name in slo.BURN_RATE_RULES:
        assert f"alert: {name}" in text
    assert text.count("burn_rate:") >= 6
    assert text.count("[5m]") >= 4 and text.count("[1h]") >= 4
    assert "poly_turn_finished_total" in text
    assert 'poly_model_first_token_seconds_bucket{le="5"}' in text
    assert 'poly_tool_calls_total{result="failed"}' in text


def test_slo_evaluate_exposes_burn_rules_and_sampling_flags(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "slo-burn.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        report = slo.evaluate(conn)
        assert report["burnRateRules"] == slo.BURN_RATE_RULES
        assert report["thresholds"]["PolyTurnBudgetBurnFast"]["burnRate"] == 14.4
    finally:
        conn.close()
    # Four exception classes: error / approval / deny / slow spans.
    assert tracing.should_sample(error=True, random_value=0.99) is True
    assert tracing.should_sample(approval=True, random_value=0.99) is True
    assert tracing.should_sample(deny=True, random_value=0.99) is True
    assert tracing.should_sample(duration_ms=1500, random_value=0.99) is True
    assert tracing.should_sample(random_value=0.99, ratio=0.1) is False
    assert tracing.should_sample(random_value=0.01, ratio=0.1) is True

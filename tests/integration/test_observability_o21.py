"""O-21: queue/lease/recovery/tool/team/outbox/intake metrics and alerts."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.orchestration import supervisor
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.jobs import JobRuntime
from polyopus.platform.observability import metrics, slo
from polyopus.platform.queue import lease

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "o21-pw"


def _setup(tmp_path: Path) -> tuple[Path, int]:
    metrics.reset()
    db = tmp_path / "o21.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    now = int(time.time())
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, status, mode, seq,"
        " created_at, updated_at) VALUES ('default', 'tu_o21', 'th_o21',"
        " 'queued', 'act', 1, ?, ?)",
        (now - 300, now - 300),
    )
    conn.execute(
        "INSERT INTO outbox (tenant_id, event_id, topic, payload_json, status,"
        " attempts, next_retry_at, created_at) VALUES"
        " ('default', 'ev_o21', 'notify', '{}', 'pending', 0, ?, ?)",
        (now, now - 300),
    )
    conn.execute(
        "INSERT INTO jobs (job_id, tenant_id, queue, kind, status, created_at,"
        " updated_at, run_after) VALUES"
        " ('jb_wait', 'default', 'tool.call', 'web.fetch', 'pending', ?, ?, 0)",
        (now - 300, now - 300),
    )
    conn.execute(
        "INSERT INTO jobs (job_id, tenant_id, queue, kind, status, created_at,"
        " updated_at, finished_at, error_code) VALUES"
        " ('jb_dead', 'default', 'tool.call', 'web.fetch', 'dead', ?, ?, ?,"
        " 'JOB_FAILED')",
        (now - 10, now - 10, now - 5),
    )
    conn.commit()
    conn.close()
    return db, now


def test_metrics_expose_new_counters_queues_and_alerts(tmp_path: Path) -> None:
    db, now = _setup(tmp_path)
    metrics.tool_timeout("fs.read")
    metrics.tool_cancelled("fs.read")
    metrics.lease_event("run", "lost")
    metrics.lease_event("job", "renew_failed")
    metrics.duplicate_claim("turn")
    metrics.recovery("job", 2)
    metrics.team_fallback("planner_timeout")
    metrics.planner_duration(1.25, planner="lead")
    metrics.subagent_run("completed")
    metrics.outbox_delivery("sent")
    metrics.outbox_delivery("redelivered")
    metrics.intake_event("dead")
    metrics.job_dead("tool.call")
    metrics.http_request("allowed")
    metrics.http_request("rate_limited")
    metrics.rate_limited("queue_full")
    metrics.rate_limited("login_lockout")

    conn = m.connect(db)
    try:
        report = slo.evaluate(conn, now=now)
        assert {"turns", "outbox", "jobs:tool.call"} <= set(report["queues"])
        job_queue = report["queues"]["jobs:tool.call"]
        assert job_queue["depth"] == 1
        assert job_queue["oldestAgeSeconds"] >= 290
        for slo_id in ("lease_stability", "job_health", "rate_limit_ratio"):
            assert slo_id in report["slos"]
        alert_names = {item["alert"] for item in report["alerts"]}
        assert {
            "PolyLeaseLostDetected", "PolyQueueAgeP95High",
            "PolyJobDeadGrowth", "PolyRateLimitRatioHigh",
        } <= alert_names
        queue_alert = next(
            item for item in report["alerts"]
            if item["alert"] == "PolyQueueAgeP95High"
        )
        assert "jobs:tool.call" in queue_alert["observed"]
    finally:
        conn.close()

    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        }).status_code == 200
        response = client.get("/metrics")
        assert response.status_code == 200, response.text
        text = response.text
        for expected in (
            'poly_tool_timeouts_total{tool="fs.read"} 1',
            'poly_tool_cancellations_total{tool="fs.read"} 1',
            'poly_lease_lost_total{scope="run"} 1',
            'poly_lease_renew_failures_total{scope="job"} 1',
            'poly_duplicate_claim_total{scope="turn"} 1',
            'poly_recovery_total{scope="job"} 2',
            'poly_team_fallback_total{reason="planner_timeout"} 1',
            'poly_planner_duration_seconds_count{planner="lead"} 1',
            'poly_subagent_runs_total{result="completed"} 1',
            'poly_outbox_deliveries_total{result="redelivered"} 1',
            'poly_intake_events_total{result="dead"} 1',
            'poly_jobs_dead_total{queue="tool.call"} 1',
            'poly_rate_limited_total{reason="queue_full"} 1',
            'poly_http_requests_total{result="rate_limited"} 1',
            'poly_queue_depth{queue="jobs:tool.call"} 1',
            'poly_queue_oldest_age_seconds{queue="outbox"}',
            'poly_queue_age_p95_seconds{queue="jobs:tool.call"}',
            'poly_slo_alert_active{alert="PolyLeaseLostDetected"',
            'poly_slo_alert_active{alert="PolyJobDeadGrowth"',
            'poly_slo_alert_active{alert="PolyRateLimitRatioHigh"',
        ):
            assert expected in text, expected


def test_runtime_instrumentation_hooks_update_metrics(tmp_path: Path) -> None:
    metrics.reset()
    db = tmp_path / "o21-hooks.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        # Run lease lost + renew failure.
        assert lease.heartbeat(
            conn, "run_missing", "owner", token="tok",
        ) is False
        try:
            lease.assert_owned(conn, "run_missing", owner="owner")
        except lease.LeaseLost:
            pass
        else:  # pragma: no cover - assertion helper must raise
            raise AssertionError("expected LeaseLost")
        assert metrics.counter_value(
            "poly_lease_lost_total", scope="run",
        ) == 1
        assert metrics.counter_value(
            "poly_lease_renew_failures_total", scope="run",
        ) == 1

        # Job lease renewal failure + expired reconciliation metrics.
        runtime = JobRuntime(conn, owner="worker-o21")
        assert runtime.heartbeat("missing-job", lease_token="tok") is False
        now = int(time.time())
        conn.execute(
            "INSERT INTO jobs (job_id, tenant_id, queue, kind, status, attempts,"
            " max_attempts, lease_owner, lease_until, created_at, updated_at)"
            " VALUES ('jb_exp', 'default', 'tool.call', 'web.fetch', 'running',"
            " 3, 3, 'dead-worker', ?, ?, ?)",
            (now - 10, now - 30, now - 30),
        )
        conn.execute(
            "INSERT INTO jobs (job_id, tenant_id, queue, kind, status, attempts,"
            " max_attempts, lease_owner, lease_until, created_at, updated_at)"
            " VALUES ('jb_requeue', 'default', 'tool.call', 'web.fetch',"
            " 'running', 1, 3, 'dead-worker', ?, ?, ?)",
            (now - 10, now - 30, now - 30),
        )
        conn.commit()
        result = runtime.reconcile_expired(now=now)
        assert result == {"requeued": 1, "dead": 1}
        assert metrics.counter_value(
            "poly_jobs_dead_total", queue="tool.call",
        ) == 1
        assert metrics.counter_value(
            "poly_recovery_total", scope="job",
        ) == 2
        assert metrics.counter_value(
            "poly_lease_renew_failures_total", scope="job",
        ) == 1

        # Planner fallback reason + duration.
        supervisor.fallback_plan(
            worker_ids=["ag_1"], task="plan", reason="planner_timeout",
            usage={"elapsedSeconds": 1.5},
        )
        assert metrics.counter_value(
            "poly_team_fallback_total", reason="planner_timeout",
        ) == 1
        assert metrics.histogram_ratio_le(
            "poly_planner_duration_seconds", 2.0, planner="fallback",
        )[1] == 1
    finally:
        conn.close()

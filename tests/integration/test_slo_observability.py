"""LV2-07: SLO definitions, alert evaluation and /metrics visibility."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.attention import service as attention
from polyopus.domains.backup import service as backup
from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events.store import EventStore
from polyopus.platform.observability import metrics, slo

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _seed_turn(
    conn: object, turn_id: str, status: str, created: int,
    finished: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, status, mode, seq,"
        " created_at, updated_at, finished_at) VALUES"
        " ('default', ?, 'th_slo', ?, 'act', 1, ?, ?, ?)",
        (turn_id, status, created, finished or created, finished),  # type: ignore[attr-defined]
    )


def test_slo_report_and_metrics_expose_targets_alerts_and_thresholds(
    tmp_path: Path,
) -> None:
    metrics.reset()
    db = tmp_path / "slo.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    now = int(time.time())
    # turn success + latency alerts
    _seed_turn(conn, "tu_ok", "completed", now - 40, now)
    _seed_turn(conn, "tu_ok2", "completed", now - 2, now)
    _seed_turn(conn, "tu_fail", "failed", now - 5, now - 1)
    # queue backlog + age alerts
    for index in range(101):
        conn.execute(
            "INSERT INTO turns (tenant_id, turn_id, thread_id, status, mode, seq,"
            " created_at, updated_at) VALUES"
            " ('default', ?, 'th_slo', 'queued', 'act', 1, ?, ?)",
            (f"tu_q_{index}", now - 120, now - 120),
        )
    # slow first token
    conn.execute(
        "INSERT INTO usage_ledger (tenant_id, entry_id, turn_id, model,"
        " input_tokens, output_tokens, cost_micros, latency_ms, created_at)"
        " VALUES ('default', 'ul_slow', 'tu_ok', 'm', 10, 5, 1, 9000, ?)",
        (now,),
    )
    # long approval wait
    conn.execute(
        "INSERT INTO approvals (tenant_id, approval_id, turn_id, run_id,"
        " step_idx, request_json, status, expires_at, created_at, resolved_at)"
        " VALUES ('default', 'ap_slow', 'tu_ok', 'run_slow', 0, '{}',"
        " 'approved', ?, ?, ?)",
        (now + 300, now - 900, now - 100),
    )
    # failed latest backup
    conn.execute(
        "INSERT INTO backups (backup_id, tenant_id, kind, storage_ref,"
        " schema_version, manifest_json, checksum, size_bytes, auto, status,"
        " created_at) VALUES ('bk_fail', 'system', 'full', '/tmp/none', 103,"
        " '{}', '', 0, 0, 'failed', ?)",
        (now,),
    )
    conn.commit()
    metrics.backup_operation("restore", 2400.0, "ok")
    report = slo.evaluate(conn, now=now)
    for required in (
        "turn_success", "turn_latency_p95", "first_token_p95",
        "queue_backlog", "queue_freshness", "approval_wait_p95",
        "backup_rto",
    ):
        assert required in report["slos"]
        assert report["slos"][required]["objective"] == metrics.SLO_TARGETS[required]
    assert report["slos"]["turn_success"]["ok"] is False
    assert report["slos"]["first_token_p95"]["ok"] is False
    assert report["slos"]["backup_rto"]["ok"] is False
    active = {item["alert"] for item in report["alerts"]}
    assert {
        "PolyTurnErrorBudgetBurn", "PolyTurnLatencyHigh", "PolyFirstTokenSlow",
        "PolyQueueBacklog", "PolyQueueAgeHigh", "PolyApprovalWaitHigh",
        "PolyBackupRtoHigh",
    } <= active
    assert slo.ALERT_THRESHOLDS["PolyApprovalWaitHigh"]["threshold"] == 300.0
    assert slo.ALERT_THRESHOLDS["PolyBackupRtoHigh"]["threshold"] == 1800.0
    conn.close()

    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p",
        }).status_code == 200
        response = client.get("/metrics")
        assert response.status_code == 200, response.text
        text = response.text
        assert text.count('poly_slo_target_ratio{slo="') == len(metrics.SLO_TARGETS)
        assert 'poly_slo_ratio{slo="turn_success"} 0.6667' in text
        assert 'poly_first_token_p95_seconds 9' in text
        assert 'poly_approval_wait_p95_seconds 800' in text
        assert 'poly_queue_oldest_age_seconds{queue="turns"}' in text
        assert 'poly_backup_rto_seconds 2400' in text
        assert (
            'poly_slo_alert_active{alert="PolyTurnErrorBudgetBurn",'
            'severity="page",slo="turn_success"} 1'
        ) in text
        assert (
            'poly_slo_alert_active{alert="PolyApprovalWaitHigh",'
            'severity="warn",slo="approval_wait_p95"} 1'
        ) in text
        assert 'poly_slo_alert_total{alert="PolyBackupRtoHigh"' in text


def test_backup_operations_record_rto_metrics(tmp_path: Path) -> None:
    metrics.reset()
    db = tmp_path / "backup-metrics.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        made = backup.create_backup(
            conn, db_path=db, data_dir=tmp_path / "data",
            includes={"db": True, "workspace": False, "artifacts": False},
            secret_key="s",
        )
        assert made["status"] == "ready"
        rendered = metrics.render()
        assert 'poly_backup_operations_total{operation="create",result="ok"} 1' in rendered
        assert "poly_backup_duration_seconds" in rendered
        backup.restore_backup(
            conn, str(made["backupId"]), data_dir=tmp_path / "data",
            secret_key="s",
        )
        rendered = metrics.render()
        assert 'poly_backup_operations_total{operation="restore",result="ok"} 1' in rendered
        assert "poly_backup_rto_seconds" in rendered
    finally:
        conn.close()


def test_approval_resolution_records_wait_duration(tmp_path: Path) -> None:
    metrics.reset()
    conn = m.connect(tmp_path / "approval-wait.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id="u", title="approval",
        )
        turn_id, _ = conversations.post_turn(
            conn, EventStore(conn), tenant_id="default", owner_id="u",
            thread_id=thread.thread_id, content="needs approval",
        )
        store = EventStore(conn)
        approval_id, _attention_id = attention.request(
            conn, store, tenant_id="default", thread_id=thread.thread_id,
            turn_id=turn_id, run_id="run_wait", step_idx=0,
            req=attention.ApprovalRequest(
                tool="fs.write", args_preview="{}", summary="write",
            ),
            now=1_000,
        )
        attention.resolve(
            conn, store, tenant_id="default", thread_id=thread.thread_id,
            approval_id=approval_id, decision="approved", by="u", now=1_100,
        )
        rendered = metrics.render()
        assert 'poly_approval_wait_seconds_count{result="approved"} 1' in rendered
        assert 'poly_approval_wait_seconds_sum{result="approved"} 100' in rendered
    finally:
        conn.close()

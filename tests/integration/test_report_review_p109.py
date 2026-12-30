"""P1-09: human review actions, audit revisions and refreshed exports."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def env(tmp_path: Path):
    db = tmp_path / "review.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="review-pw")
    owner = str(conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()[0])
    settings = Settings(
        db_path=db, secret_key="s", data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "ws", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    now = 1798620000
    result = {
        "报告信息": {"文件名": "review.md"},
        "报告公共信息": [{
            "分组": "概述",
            "字段": [{
                "字段名": "项目名称",
                "值": "旧值",
                "单位": None,
                "依据页码": [1],
                "依据原文": "项目名称 旧值",
                "校验状态": "conflict",
                "status": "conflict",
                "value_raw": "旧值",
                "value_normalized": "旧值",
                "存在冲突": True,
                "冲突": [
                    {"值": "旧值", "依据页码": [1], "依据原文": "项目名称 旧值"},
                    {"值": "新值", "依据页码": [2], "依据原文": "项目名称 新值"},
                ],
            }],
        }],
        "大类内容": {},
        "风险提示": [],
        "警告": [],
    }
    conn.execute(
        "INSERT INTO report_extraction_runs"
        " (tenant_id, run_id, report_id, status, result_json, created_by,"
        "  params_json, created_at, updated_at)"
        " VALUES ('default', 'rx_review', 'rp_review', 'partial', ?, ?, '{}', ?, ?)",
        (json.dumps(result, ensure_ascii=False), owner, now, now),
    )
    conn.commit()
    conn.close()
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "review-pw",
        })
        assert login.status_code == 200, login.text
        yield client, db, owner


def test_review_resolves_conflict_corrects_value_and_persists_audit(
    env: tuple[TestClient, Path, str],
) -> None:
    client, db, _owner = env
    before = client.get("/api/v1/reports/extractions/rx_review/review")
    assert before.status_code == 200, before.text
    body = before.json()
    assert body["fields"][0]["fieldName"] == "项目名称"
    assert body["fields"][0]["conflict"] is True
    field_key = body["fields"][0]["fieldKey"]

    resolved = client.post(
        "/api/v1/reports/extractions/rx_review/review",
        json={
            "fieldKey": field_key,
            "action": "resolve_conflict",
            "value": "新值",
            "note": "采用第 2 页原文",
        },
    )
    assert resolved.status_code == 200, resolved.text
    reviewed = resolved.json()
    assert reviewed["fields"][0]["value"] == "新值"
    assert reviewed["fields"][0]["status"] == "verified"
    assert reviewed["edits"][0]["action"] == "resolve_conflict"
    assert reviewed["edits"][0]["before"]["值"] == "旧值"
    assert reviewed["edits"][0]["after"]["值"] == "新值"
    assert reviewed["review"]["editCount"] == 1

    corrected = client.post(
        "/api/v1/reports/extractions/rx_review/review",
        json={
            "fieldKey": field_key,
            "action": "correct",
            "value": "人工修正值",
            "note": "复核人确认",
        },
    )
    assert corrected.status_code == 200, corrected.text
    reviewed = corrected.json()
    assert reviewed["fields"][0]["value"] == "人工修正值"
    assert reviewed["fields"][0]["value_normalized"] == "人工修正值"
    assert reviewed["fields"][0]["status"] == "corrected"
    assert reviewed["review"]["editCount"] == 2
    assert len(reviewed["edits"]) == 2

    accepted = client.post(
        "/api/v1/reports/extractions/rx_review/review",
        json={"fieldKey": field_key, "action": "accept", "note": "接受"},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["fields"][0]["status"] == "accepted"
    not_applicable = client.post(
        "/api/v1/reports/extractions/rx_review/review",
        json={"fieldKey": field_key, "action": "not_applicable"},
    )
    assert not_applicable.status_code == 200, not_applicable.text
    assert not_applicable.json()["fields"][0]["status"] == "not_applicable"
    assert not_applicable.json()["review"]["editCount"] == 4
    rejected = client.post(
        "/api/v1/reports/extractions/rx_review/review",
        json={"fieldKey": field_key, "action": "correct", "value": " "},
    )
    assert rejected.status_code == 400, rejected.text

    conn = m.connect(db)
    try:
        rows = conn.execute(
            "SELECT field_key, action, before_json, after_json, actor_id"
            " FROM report_review_edits WHERE run_id = 'rx_review' ORDER BY id",
        ).fetchall()
        assert len(rows) == 4
        assert [row["action"] for row in rows] == [
            "resolve_conflict", "correct", "accept", "not_applicable",
        ]
        assert json.loads(str(rows[0]["before_json"]))["值"] == "旧值"
        assert json.loads(str(rows[1]["after_json"]))["值"] == "人工修正值"
        audits = conn.execute(
            "SELECT detail_json FROM audit_log"
            " WHERE action = 'report.review' ORDER BY id",
        ).fetchall()
        assert len(audits) == 4
        assert json.loads(str(audits[1]["detail_json"]))["afterValue"] == "人工修正值"
    finally:
        conn.close()

    downloaded = client.get(
        "/api/v1/reports/extractions/rx_review/download",
        params={"format": "json"},
    )
    assert downloaded.status_code == 200, downloaded.text
    payload = downloaded.json()
    assert payload["报告公共信息"][0]["字段"][0]["值"] == "人工修正值"
    markdown = client.get(
        "/api/v1/reports/extractions/rx_review/download",
        params={"format": "md"},
    )
    assert markdown.status_code == 200
    assert "人工修正值" in markdown.text

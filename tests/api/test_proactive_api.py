"""Proactive care HTTP surface: settings, manual run and event log."""

from __future__ import annotations

from collections.abc import Iterator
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
def client(tmp_path: Path) -> Iterator[TestClient]:
    db = tmp_path / "app.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="test-pass")
    conn.close()
    settings = Settings(
        db_path=db,
        secret_key="test-secret",
        access_ttl_seconds=3600,
        session_ttl_seconds=86400,
    )
    with TestClient(create_app(settings)) as test_client:
        test_client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "test-pass"},
        )
        yield test_client


def _agent(client: TestClient) -> str:
    response = client.post("/api/v1/agents", json={"name": "主动关怀专家"})
    assert response.status_code == 201, response.text
    return response.json()["agentId"]


def test_settings_manual_run_and_events(client: TestClient) -> None:
    agent_id = _agent(client)
    default = client.get(f"/api/v1/proactive/settings?agentId={agent_id}")
    assert default.status_code == 200
    assert default.json()["enabled"] is False
    assert default.json()["modelEnabled"] is True

    saved = client.put(
        "/api/v1/proactive/settings",
        json={
            "agentId": agent_id,
            "enabled": True,
            "scheduleEnabled": False,
            "dailyTime": "09:30",
            "idleHours": 6,
            "emotionTrigger": False,
            "conversationTrigger": True,
            "cooldownHours": 2,
            "modelEnabled": False,
        },
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["dailyTime"] == "09:30"
    assert saved.json()["idleHours"] == 6
    assert saved.json()["modelEnabled"] is False

    invalid = client.put(
        "/api/v1/proactive/settings",
        json={"agentId": agent_id, "dailyTime": "25:99"},
    )
    assert invalid.status_code == 400
    assert invalid.json()["error"]["details"]["field"] == "dailyTime"

    ran = client.post("/api/v1/proactive/run", json={"agentId": agent_id})
    assert ran.status_code == 200, ran.text
    event = ran.json()
    assert event["trigger"] == "manual"
    assert event["status"] == "sent"
    assert event["generationSource"] == "template"
    assert event["threadId"]

    events = client.get(f"/api/v1/proactive/events?agentId={agent_id}")
    assert events.status_code == 200
    assert events.json()["items"][0]["eventId"] == event["eventId"]

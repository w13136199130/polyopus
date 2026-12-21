"""P1-08: remaining growing lists expose bounded limit/offset pagination."""

from __future__ import annotations

import json
import time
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
TENANT = "default"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    db = tmp_path / "pagination.db"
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
    with TestClient(create_app(settings)) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "test-pass"},
        )
        assert login.status_code == 200, login.text
        yield db, client


def _owner_id(db: Path) -> str:
    conn = m.connect(db)
    try:
        row = conn.execute(
            "SELECT user_id FROM users WHERE tenant_id = ? AND is_owner = 1",
            (TENANT,),
        ).fetchone()
        assert row is not None
        return str(row[0])
    finally:
        conn.close()


def test_memory_events_and_emotions_pagination(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    for index in range(3):
        created = client.post(
            "/api/v1/memories",
            json={"kind": "preference", "text": f"偏好 {index}"},
        )
        assert created.status_code == 201, created.text

    first_page = client.get("/api/v1/memories/events", params={"limit": 2, "offset": 0})
    second_page = client.get("/api/v1/memories/events", params={"limit": 2, "offset": 1})
    assert first_page.status_code == 200
    assert second_page.status_code == 200
    assert len(first_page.json()["items"]) == 2
    assert len(second_page.json()["items"]) == 2
    assert first_page.json()["items"][0]["eventId"] != second_page.json()["items"][0]["eventId"]
    assert client.get(
        "/api/v1/memories/events", params={"limit": 2, "offset": 10},
    ).json()["items"] == []

    for index in range(3):
        created = client.post(
            "/api/v1/memories/emotions",
            json={"mood": "calm", "note": f"心情 {index}"},
        )
        assert created.status_code == 201, created.text

    emotions = client.get(
        "/api/v1/memories/emotions", params={"limit": 2, "offset": 1},
    )
    assert emotions.status_code == 200, emotions.text
    assert len(emotions.json()["items"]) == 2
    assert client.get(
        "/api/v1/memories/emotions", params={"limit": 2, "offset": 10},
    ).json()["items"] == []

    rejected = client.get("/api/v1/memories/emotions", params={"limit": 201})
    assert rejected.status_code == 422


def test_memory_topics_pagination(env: tuple[Path, TestClient]) -> None:
    _db, client = env
    for kind, text in [
        ("preference", "我喜欢先给结论"),
        ("preference", "我喜欢用中文"),
        ("fact", "项目周报每周五发送"),
    ]:
        created = client.post(
            "/api/v1/memories",
            json={"kind": kind, "text": text, "agentId": "agent:p"},
        )
        assert created.status_code == 201, created.text

    rebuilt = client.post(
        "/api/v1/memories/topics/rebuild", json={"agentId": "agent:p"},
    )
    assert rebuilt.status_code == 200, rebuilt.text
    assert len(rebuilt.json()["items"]) >= 1

    page = client.get(
        "/api/v1/memories/topics",
        params={"agentId": "agent:p", "limit": 1, "offset": 0},
    )
    assert page.status_code == 200, page.text
    assert len(page.json()["items"]) == 1
    beyond = client.get(
        "/api/v1/memories/topics",
        params={"agentId": "agent:p", "limit": 1, "offset": 100},
    )
    assert beyond.json()["items"] == []
    assert client.get(
        "/api/v1/memories/topics", params={"limit": 201},
    ).status_code == 422


def test_proactive_events_and_delegations_pagination(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    owner = _owner_id(db)
    now = int(time.time())
    conn = m.connect(db)
    try:
        conn.execute(
            "INSERT INTO teams (tenant_id, team_id, name, created_by,"
            " created_at, updated_at) VALUES (?, 'team_p', 'page', ?, ?, ?)",
            (TENANT, owner, now, now),
        )
        conn.execute(
            "INSERT INTO agents (tenant_id, agent_id, name, created_by,"
            " created_at, updated_at) VALUES (?, 'ag_a', 'a', ?, ?, ?)",
            (TENANT, owner, now, now),
        )
        for index in range(3):
            conn.execute(
                "INSERT INTO proactive_events"
                " (event_id, tenant_id, user_id, agent_id, trigger_kind,"
                "  trigger_key, status, message, created_at)"
                " VALUES (?, ?, ?, '', 'manual', ?, 'sent', ?, ?)",
                (f"pe_{index}", TENANT, owner, f"key-{index}", f"msg {index}",
                 now + index),
            )
            conn.execute(
                "INSERT INTO delegations"
                " (delegation_id, tenant_id, team_id, parent_run_id,"
                "  member_agent_id, dedupe_key, state, payload_json, created_at)"
                " VALUES (?, ?, 'team_p', 'run_p', 'ag_a', ?, 'pending', ?, ?)",
                (f"dg_{index}", TENANT, f"dedupe-{index}", "{}", now + index),
            )
        conn.commit()
    finally:
        conn.close()

    events = client.get(
        "/api/v1/proactive/events", params={"limit": 2, "offset": 1},
    )
    assert events.status_code == 200, events.text
    assert [item["eventId"] for item in events.json()["items"]] == ["pe_1", "pe_0"]
    assert client.get(
        "/api/v1/proactive/events", params={"limit": 2, "offset": 10},
    ).json()["items"] == []

    delegations = client.get(
        "/api/v1/delegations", params={"limit": 2, "offset": 1},
    )
    assert delegations.status_code == 200, delegations.text
    assert [item["delegationId"] for item in delegations.json()["items"]] == [
        "dg_1", "dg_0",
    ]
    assert client.get(
        "/api/v1/delegations", params={"limit": 2, "offset": 10},
    ).json()["items"] == []


def test_outbox_and_quotas_pagination(env: tuple[Path, TestClient]) -> None:
    db, client = env
    owner = _owner_id(db)
    now = int(time.time())
    conn = m.connect(db)
    try:
        conn.execute(
            "INSERT INTO sources"
            " (tenant_id, source_id, kind, name, config_json, status,"
            "  created_by, created_at, updated_at)"
            " VALUES (?, 'src_page', 'webhook', 'page', ?, 'active', ?, ?, ?)",
            (TENANT, json.dumps({"secret": "s", "allow_actors": []}),
             owner, now, now),
        )
        for index in range(3):
            conn.execute(
                "INSERT INTO outbox"
                " (tenant_id, event_id, topic, payload_json, status, attempts,"
                "  created_at) VALUES (?, ?, 'reply', ?, 'pending', 0, ?)",
                (TENANT, f"ob_{index}",
                 json.dumps({"sourceId": "src_page", "ticketId": f"tk_{index}"}),
                 now + index),
            )
        conn.commit()
    finally:
        conn.close()

    outbox = client.get("/api/v1/outbox", params={"limit": 2, "offset": 1})
    assert outbox.status_code == 200, outbox.text
    assert [item["eventId"] for item in outbox.json()["items"]] == ["ob_1", "ob_0"]
    assert client.get(
        "/api/v1/outbox", params={"limit": 2, "offset": 10},
    ).json()["items"] == []

    for index in range(3):
        created = client.post(
            "/api/v1/admin/quotas",
            json={
                "scope": "user", "scopeId": f"us_{index}", "subjectId": "",
                "metric": "tokens", "limit": 1000 + index, "window": "month",
            },
        )
        assert created.status_code == 201, created.text

    quotas = client.get(
        "/api/v1/admin/quotas", params={"limit": 2, "offset": 1},
    )
    assert quotas.status_code == 200, quotas.text
    assert len(quotas.json()["items"]) == 2
    assert client.get(
        "/api/v1/admin/quotas", params={"limit": 2, "offset": 10},
    ).json()["items"] == []

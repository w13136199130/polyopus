"""G-EXP-03: agent-scoped budget/quota API, usage and enforcement.

covers: T-EXP-12
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import service as conversations
from polyopus.domains.usage import quota
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"
PASSWORD = "budget-pw"


@pytest.fixture()
def world(
    tmp_path: Path,
) -> Iterator[tuple[TestClient, sqlite3.Connection, str, str]]:
    db = tmp_path / "budget.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    admin_id = str(conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()[0])
    workspace = tmp_path / "ws"
    workspace.mkdir()
    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by=admin_id,
        name="预算专家", workspace_root=workspace,
    )
    agent_id = str(agent["agentId"])
    settings = Settings(
        db_path=db, workspace_dir=workspace, secret_key="s",
        access_ttl_seconds=3600, session_ttl_seconds=86400,
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield client, conn, admin_id, agent_id


def test_agent_budget_put_get_usage_and_clear(
    world: tuple[TestClient, sqlite3.Connection, str, str],
) -> None:
    client, conn, admin_id, agent_id = world
    empty = client.get(f"/api/v1/agents/{agent_id}/budget")
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"agentId": agent_id, "limits": []}

    now = int(time.time())
    conn.execute(
        "INSERT INTO usage_ledger"
        " (tenant_id, entry_id, user_id, agent_id, input_tokens,"
        "  output_tokens, cost_micros, created_at)"
        " VALUES (?, 'ul_budget_1', ?, ?, 30, 10, 300, ?)",
        (TENANT, admin_id, agent_id, now),
    )
    conn.commit()

    saved = client.put(f"/api/v1/agents/{agent_id}/budget", json={
        "limits": [
            {"metric": "tokens", "window": "day", "limit": 100},
            {"metric": "cost", "window": "month", "limit": 1000},
            {"metric": "requests", "window": "day", "limit": 5},
        ],
    })
    assert saved.status_code == 200, saved.text
    limits = {item["metric"]: item for item in saved.json()["limits"]}
    assert limits["tokens"] == {
        "metric": "tokens", "window": "day", "limit": 100,
        "used": 40, "remaining": 60, "violated": False,
    }
    assert limits["cost"]["used"] == 300
    assert limits["cost"]["remaining"] == 700
    assert limits["requests"]["used"] == 0

    read = client.get(f"/api/v1/agents/{agent_id}/budget")
    assert read.status_code == 200, read.text
    assert {item["metric"] for item in read.json()["limits"]} == {
        "tokens", "cost", "requests",
    }
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE action = 'agent.budget.update'"
        " AND resource_id = ?", (agent_id,),
    ).fetchone()[0] == 1
    assert {
        item["metric"] for item in quota.agent_budget(
            conn, tenant_id=TENANT, agent_id=agent_id,
        )["limits"]
    } == {"tokens", "cost", "requests"}

    cleared = client.put(f"/api/v1/agents/{agent_id}/budget", json={"limits": []})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["limits"] == []
    assert conn.execute(
        "SELECT COUNT(*) FROM quota_limits WHERE tenant_id = ? AND scope = 'agent'"
        " AND scope_id = ?", (TENANT, agent_id),
    ).fetchone()[0] == 0


def test_agent_budget_validation_duplicates_and_auth(
    world: tuple[TestClient, sqlite3.Connection, str, str],
) -> None:
    client, _conn, _admin_id, agent_id = world
    dup = client.put(f"/api/v1/agents/{agent_id}/budget", json={
        "limits": [
            {"metric": "tokens", "window": "day", "limit": 1},
            {"metric": "tokens", "window": "day", "limit": 2},
        ],
    })
    assert dup.status_code == 400
    assert dup.json()["error"]["code"] == "VALIDATION_FAILED"

    negative = client.put(f"/api/v1/agents/{agent_id}/budget", json={
        "limits": [{"metric": "tokens", "window": "day", "limit": -1}],
    })
    assert negative.status_code == 422

    bad_metric = client.put(f"/api/v1/agents/{agent_id}/budget", json={
        "limits": [{"metric": "gpu", "window": "day", "limit": 1}],
    })
    assert bad_metric.status_code == 422

    client.cookies.clear()
    assert client.get(f"/api/v1/agents/{agent_id}/budget").status_code == 401
    assert client.put(f"/api/v1/agents/{agent_id}/budget", json={
        "limits": [],
    }).status_code == 401


def test_agent_budget_enforced_on_post_turn_and_visible_in_explain(
    world: tuple[TestClient, sqlite3.Connection, str, str],
) -> None:
    client, conn, admin_id, agent_id = world
    saved = client.put(f"/api/v1/agents/{agent_id}/budget", json={
        "limits": [{"metric": "requests", "window": "day", "limit": 1}],
    })
    assert saved.status_code == 200, saved.text

    explain = client.get("/api/v1/admin/quotas/explain", params={
        "userId": admin_id, "agentId": agent_id,
    })
    assert explain.status_code == 200, explain.text
    layers = explain.json()["layers"]
    agent_layers = [layer for layer in layers if layer["scope"] == "agent"]
    assert len(agent_layers) == 1
    assert agent_layers[0]["scopeId"] == agent_id
    assert agent_layers[0]["metric"] == "requests"

    thread = conversations.create_thread(
        conn, tenant_id=TENANT, owner_id=admin_id, title="预算会话",
        agent_id=agent_id,
    )
    first = client.post(
        f"/api/v1/threads/{thread.thread_id}/turns",
        json={"content": "第一条"},
    )
    assert first.status_code == 202, first.text

    second = client.post(
        f"/api/v1/threads/{thread.thread_id}/turns",
        json={"content": "第二条"},
    )
    assert second.status_code == 402, second.text
    error = second.json()["error"]
    assert error["code"] == "QUOTA_EXCEEDED"
    assert error["details"]["scope"] == "agent"
    assert error["details"]["scopeId"] == agent_id
    assert error["details"]["limit"] == 1
    assert error["details"]["used"] >= 1

    budget = client.get(f"/api/v1/agents/{agent_id}/budget").json()["limits"][0]
    assert budget["used"] >= 1
    assert budget["violated"] is True
    assert budget["remaining"] == 0


def test_agent_budget_attributes_legacy_rows_via_thread_agent(
    world: tuple[TestClient, sqlite3.Connection, str, str],
) -> None:
    client, conn, admin_id, agent_id = world
    now = int(time.time())
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, agent_id, title,"
        " status, created_at, updated_at)"
        " VALUES ('default', 'th_legacy', ?, ?, 'legacy', 'active', ?, ?)",
        (admin_id, agent_id, now, now),
    )
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, status, mode, seq,"
        " created_at, updated_at)"
        " VALUES ('default', 'tu_legacy', 'th_legacy', 'completed', 'act', 1,"
        " ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO usage_ledger"
        " (tenant_id, entry_id, user_id, agent_id, turn_id, model, source,"
        "  input_tokens, output_tokens, cost_micros, created_at)"
        " VALUES ('default', 'ul_legacy', ?, NULL, 'tu_legacy', 'm', 'chat',"
        " 3, 2, 70, ?)",
        (admin_id, now),
    )
    conn.commit()
    saved = client.put(f"/api/v1/agents/{agent_id}/budget", json={
        "limits": [
            {"metric": "tokens", "window": "day", "limit": 10},
            {"metric": "cost", "window": "day", "limit": 100},
        ],
    })
    assert saved.status_code == 200, saved.text
    limits = {item["metric"]: item for item in saved.json()["limits"]}
    assert limits["tokens"]["used"] == 5
    assert limits["tokens"]["remaining"] == 5
    assert limits["cost"]["used"] == 70
    assert limits["cost"]["remaining"] == 30

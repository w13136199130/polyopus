"""HTTP surface for per-expert subagent definitions and the catalog."""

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
        workspace_dir=tmp_path / "workspace",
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


def _agent(client: TestClient, name: str) -> str:
    response = client.post("/api/v1/agents", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["agentId"]


def test_definition_crud(client: TestClient) -> None:
    agent_id = _agent(client, "子智能体 HTTP 专家")
    body = {
        "slug": "research-assistant",
        "name": "研究助手",
        "description": "收集资料并给结论。",
        "instructions": "先列问题，再给依据。",
        "emoji": "🔎",
        "color": "#2563EB",
        "capabilities": {"tools": ["fs.read"], "memoryScope": "user"},
    }
    created = client.post(f"/api/v1/agents/{agent_id}/subagents", json=body)
    assert created.status_code == 201, created.text
    assert created.json()["subagentId"] == "research-assistant"
    assert created.json()["capabilities"]["tools"] == ["fs.read"]
    assert created.json()["capabilities"]["memoryScope"] == "user"

    listed = client.get(f"/api/v1/agents/{agent_id}/subagents")
    assert listed.status_code == 200
    assert {item["name"] for item in listed.json()["items"]} == {
        "研究助手", "通用子智能体",
    }

    patched = client.patch(
        f"/api/v1/agents/{agent_id}/subagents/research-assistant",
        json={"name": "研究助手 v2"},
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "研究助手 v2"

    duplicate = client.post(
        f"/api/v1/agents/{agent_id}/subagents", json=body,
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["details"]["reason"] == "slug_taken"

    invalid = client.post(
        f"/api/v1/agents/{agent_id}/subagents",
        json={**body, "slug": "Bad Slug"},
    )
    assert invalid.status_code == 400

    deleted = client.delete(
        f"/api/v1/agents/{agent_id}/subagents/research-assistant",
    )
    assert deleted.status_code == 200
    assert [item["subagentId"] for item in client.get(
        f"/api/v1/agents/{agent_id}/subagents",
    ).json()["items"]] == ["general-purpose"]
    missing = client.patch(
        f"/api/v1/agents/{agent_id}/subagents/research-assistant",
        json={"name": "不存在"},
    )
    assert missing.status_code == 404


def test_catalog_listing_and_install(client: TestClient) -> None:
    catalog = client.get("/api/v1/subagent-catalog")
    assert catalog.status_code == 200
    payload = catalog.json()
    assert len(payload["items"]) == 70
    assert sum(item["count"] for item in payload["categories"]) == 70

    filtered = client.get("/api/v1/subagent-catalog?category=engineering")
    assert len(filtered.json()["items"]) == 12
    searched = client.get("/api/v1/subagent-catalog?q=审查")
    assert searched.json()["items"]

    agent_id = _agent(client, "目录 HTTP 专家")
    installed = client.post(
        f"/api/v1/agents/{agent_id}/subagents/install",
        json={"catalogId": "code-reviewer"},
    )
    assert installed.status_code == 201
    assert installed.json()["catalogId"] == "code-reviewer"
    again = client.post(
        f"/api/v1/agents/{agent_id}/subagents/install",
        json={"catalogId": "code-reviewer"},
    )
    assert again.status_code == 201
    assert again.json()["subagentId"] == installed.json()["subagentId"]
    assert len(client.get(
        f"/api/v1/agents/{agent_id}/subagents",
    ).json()["items"]) == 2  # 通用子智能体 + code-reviewer

    unknown = client.post(
        f"/api/v1/agents/{agent_id}/subagents/install",
        json={"catalogId": "missing"},
    )
    assert unknown.status_code == 404

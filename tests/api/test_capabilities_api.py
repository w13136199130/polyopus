"""CAP-04: effective capabilities and explain endpoints."""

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


def _published_agent(client: TestClient, name: str) -> str:
    created = client.post("/api/v1/agents", json={"name": name, "model": "fake"})
    assert created.status_code == 201, created.text
    agent_id = str(created.json()["agentId"])
    published = client.post(f"/api/v1/agents/{agent_id}/publish")
    assert published.status_code == 200, published.text
    return agent_id


def test_effective_returns_the_resolved_capabilities(client: TestClient) -> None:
    agent_id = _published_agent(client, "能力专家")
    response = client.get(f"/api/v1/agents/{agent_id}/effective")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["agentId"] == agent_id
    assert body["model"] == "fake"
    assert len(body["promptHash"]) == 64
    assert "fs.read" in body["tools"]
    assert body["subagents"] == ["general-purpose"]
    assert body["provenance"]["tools"] == "expert"


def test_effective_honours_thread_overrides(client: TestClient) -> None:
    agent_id = _published_agent(client, "会话覆盖专家")
    created_kb = client.post(
        "/api/v1/knowledge-bases", json={"name": "会话覆盖知识库"},
    )
    assert created_kb.status_code == 201, created_kb.text
    kb_id = str(created_kb.json()["kbId"])
    thread = client.post(
        "/api/v1/threads", json={"agentId": agent_id},
    )
    assert thread.status_code == 201, thread.text
    thread_id = str(thread.json()["threadId"])

    patched = client.patch(
        f"/api/v1/threads/{thread_id}",
        json={"settings": {"model": "session-model", "kbIds": [kb_id]}},
    )
    assert patched.status_code == 200, patched.text

    response = client.get(
        f"/api/v1/agents/{agent_id}/effective",
        params={"threadId": thread_id},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["model"] == "session-model"
    assert body["knowledge"] == [kb_id]
    assert body["provenance"]["model"] == "session"


def test_explain_tool_reports_explicit_disable(client: TestClient) -> None:
    agent_id = _published_agent(client, "工具解释专家")
    default = client.get(
        f"/api/v1/agents/{agent_id}/explain",
        params={"capability": "tools", "item": "fs.write"},
    )
    assert default.status_code == 200, default.text
    assert default.json()["enabled"] is True
    assert default.json()["reason"] == "expert_allowlist"

    disabled = client.patch(
        f"/api/v1/agents/{agent_id}/tools",
        json={"items": [{"toolKey": "fs.write", "enabled": False}]},
    )
    assert disabled.status_code == 200, disabled.text

    explained = client.get(
        f"/api/v1/agents/{agent_id}/explain",
        params={"capability": "tools", "item": "fs.write"},
    )
    assert explained.status_code == 200, explained.text
    body = explained.json()
    assert body["enabled"] is False
    assert body["source"] == "expert"
    assert body["reason"] == "expert_disabled"

    effective = client.get(f"/api/v1/agents/{agent_id}/effective")
    assert "fs.write" not in effective.json()["tools"]
    assert effective.json()["provenance"]["tools"] == "expert"


def test_explain_unknown_capability_is_rejected(client: TestClient) -> None:
    agent_id = _published_agent(client, "非法能力专家")
    response = client.get(
        f"/api/v1/agents/{agent_id}/explain",
        params={"capability": "nope"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["details"]["field"] == "capability"


def test_publish_diff_reports_draft_changes(client: TestClient) -> None:
    agent_id = _published_agent(client, "差异专家")
    patched = client.patch(
        f"/api/v1/agents/{agent_id}", json={"model": "model-v2"},
    )
    assert patched.status_code == 200, patched.text

    response = client.get(f"/api/v1/agents/{agent_id}/publish-diff")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["published"]["source"] == "snapshot"
    assert {"key": "model", "kind": "changed"} in [
        {"key": item["key"], "kind": item["kind"]}
        for item in body["diffs"]
    ]


def test_thread_capabilities_export_is_pinned(client: TestClient) -> None:
    agent_id = _published_agent(client, "导出专家")
    thread = client.post("/api/v1/threads", json={"agentId": agent_id})
    assert thread.status_code == 201, thread.text
    thread_id = str(thread.json()["threadId"])

    first = client.get(f"/api/v1/threads/{thread_id}/capabilities")
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["source"] == "snapshot"
    assert first_body["capabilitiesHash"]
    assert first_body["manifest"]["model"] == "fake"

    client.patch(f"/api/v1/agents/{agent_id}", json={"model": "model-v2"})
    published = client.post(f"/api/v1/agents/{agent_id}/publish")
    assert published.status_code == 200, published.text

    again = client.get(f"/api/v1/threads/{thread_id}/capabilities")
    assert again.status_code == 200, again.text
    assert again.json()["capabilitiesHash"] == first_body["capabilitiesHash"]

    missing = client.get("/api/v1/threads/th_missing/capabilities")
    assert missing.status_code == 404


def test_effective_unknown_expert_is_404(client: TestClient) -> None:
    response = client.get("/api/v1/agents/ag_missing/effective")
    assert response.status_code == 404

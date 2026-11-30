"""Expert skills: config/skills CRUD, publish snapshot and prompt injection."""

# covers: T-EXP-04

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
        yield test_client


def login(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": "test-pass"}
    )
    assert response.status_code == 200, response.text


def test_skill_crud_and_publish_snapshot(client: TestClient, tmp_path: Path) -> None:
    login(client)
    agent = client.post("/api/v1/agents", json={"name": "技能专家"}).json()
    agent_id = agent["agentId"]

    created = client.post(
        f"/api/v1/agents/{agent_id}/skills",
        json={
            "slug": "log-triage", "name": "日志排查",
            "description": "排障流程", "content": "先看错误日志，再查最近变更。",
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["enabled"] is True

    listing = client.get(f"/api/v1/agents/{agent_id}/skills")
    assert listing.status_code == 200
    assert listing.json()["items"][0]["slug"] == "log-triage"

    catalog = client.get("/api/v1/skills")
    assert catalog.status_code == 200
    item = catalog.json()["items"][0]
    assert item["agentId"] == agent_id
    assert item["agentName"] == "技能专家"
    assert item["slug"] == "log-triage"
    one = client.get(f"/api/v1/agents/{agent_id}/skills/log-triage")
    assert one.json()["content"].startswith("先看错误日志")

    updated = client.put(
        f"/api/v1/agents/{agent_id}/skills/log-triage",
        json={"name": "日志排查 v2", "content": "先备份，再看日志。"},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "日志排查 v2"

    disabled = client.patch(
        f"/api/v1/agents/{agent_id}/skills/log-triage",
        json={"enabled": False},
    )
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False

    published = client.post(f"/api/v1/agents/{agent_id}/publish")
    assert published.status_code == 200
    snapshot = client.get(f"/api/v1/agents/{agent_id}/versions/1").json()
    assert snapshot["files"]["skills/log-triage/SKILL.md"] == "先备份，再看日志。"
    assert "日志排查 v2" in snapshot["files"]["skills/log-triage/manifest.json"]

    root = tmp_path / "workspace" / "tenants" / "default" / "agents" / agent_id
    assert (root / "config" / "skills" / "log-triage" / "SKILL.md").is_file()
    assert (root / "versions" / "v1" / "skills" / "log-triage" / "SKILL.md").is_file()

    assert client.delete(
        f"/api/v1/agents/{agent_id}/skills/log-triage"
    ).status_code == 200
    assert client.get(
        f"/api/v1/agents/{agent_id}/skills/log-triage"
    ).status_code == 404
    assert client.post(
        f"/api/v1/agents/{agent_id}/rollback", json={"version": 1},
    ).status_code == 200
    restored = client.get(f"/api/v1/agents/{agent_id}/skills/log-triage")
    assert restored.status_code == 200
    assert restored.json()["content"] == "先备份，再看日志。"


def test_skills_are_injected_and_respect_publish_pins(
    client: TestClient, tmp_path: Path,
) -> None:
    from polyopus.domains.conversations import context
    from polyopus.domains.conversations import service as conversations

    login(client)
    agent = client.post("/api/v1/agents", json={"name": "注入专家"}).json()
    agent_id = agent["agentId"]
    assert client.post(
        f"/api/v1/agents/{agent_id}/skills",
        json={
            "slug": "runbook", "name": "发布手册",
            "content": "发布前先跑回归测试。",
        },
    ).status_code == 201
    assert client.post(f"/api/v1/agents/{agent_id}/publish").status_code == 200

    with m.connect(tmp_path / "app.db") as conn:
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id="us_test",
            title="技能会话", agent_id=agent_id,
        )
        ctx = context.agent_context(
            conn, tenant_id="default", thread_id=thread.thread_id,
            workspace_root=tmp_path / "workspace",
        )
    assert "## Skills" in ctx.system_prompt
    assert "发布前先跑回归测试。" in ctx.system_prompt

    # Disabling the draft must not affect a thread pinned to v1.
    client.patch(
        f"/api/v1/agents/{agent_id}/skills/runbook", json={"enabled": False},
    )
    with m.connect(tmp_path / "app.db") as conn:
        pinned = conversations.create_thread(
            conn, tenant_id="default", owner_id="us_test",
            title="固定 v1", agent_id=agent_id,
        )
        pinned_ctx = context.agent_context(
            conn, tenant_id="default", thread_id=pinned.thread_id,
            workspace_root=tmp_path / "workspace",
        )
    assert "发布前先跑回归测试。" in pinned_ctx.system_prompt

    # A draft expert (version 0) sees the disabled manifest and skips the skill.
    draft_agent = client.post("/api/v1/agents", json={"name": "草稿技能专家"}).json()
    draft_id = draft_agent["agentId"]
    assert client.post(
        f"/api/v1/agents/{draft_id}/skills",
        json={
            "slug": "runbook", "name": "发布手册",
            "content": "发布前先跑回归测试。",
        },
    ).status_code == 201
    client.patch(
        f"/api/v1/agents/{draft_id}/skills/runbook", json={"enabled": False},
    )
    with m.connect(tmp_path / "app.db") as conn:
        draft = conversations.create_thread(
            conn, tenant_id="default", owner_id="us_test",
            title="草稿", agent_id=draft_id,
        )
        draft_ctx = context.agent_context(
            conn, tenant_id="default", thread_id=draft.thread_id,
            workspace_root=tmp_path / "workspace",
        )
    assert "发布前先跑回归测试。" not in draft_ctx.system_prompt

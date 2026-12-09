"""HTTP surface for copy / reset expert configuration."""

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


def test_copy_and_reset_mbti(client: TestClient) -> None:
    source = _agent(client, "配置源专家")
    target = _agent(client, "配置目标专家")
    patched = client.patch(f"/api/v1/agents/{source}", json={"mbti": "INTJ"})
    assert patched.status_code == 200, patched.text

    copied = client.post(
        f"/api/v1/agents/{target}/config/copy",
        json={"sourceAgentId": source, "modules": ["mbti"]},
    )
    assert copied.status_code == 200, copied.text
    body = copied.json()
    assert body["copied"]["mbti"] == 1
    assert body["warnings"] == []
    assert client.get(f"/api/v1/agents/{target}").json()["mbti"] == "INTJ"

    reset = client.post(
        f"/api/v1/agents/{target}/config/reset",
        json={"module": "mbti"},
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["cleared"] == 1
    assert (client.get(f"/api/v1/agents/{target}").json().get("mbti") or "") == ""


def test_copy_validates_source_and_modules(client: TestClient) -> None:
    agent = _agent(client, "配置校验专家")
    same = client.post(
        f"/api/v1/agents/{agent}/config/copy",
        json={"sourceAgentId": agent, "modules": ["mbti"]},
    )
    assert same.status_code == 400
    assert same.json()["error"]["details"]["reason"] == "same_agent"

    unknown = client.post(
        f"/api/v1/agents/{agent}/config/reset",
        json={"module": "unknown"},
    )
    assert unknown.status_code == 400
    assert unknown.json()["error"]["details"]["unknown"] == "unknown"

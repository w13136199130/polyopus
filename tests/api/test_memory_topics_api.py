"""Memory tree HTTP surface: list/rebuild/rename/delete."""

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


def _atom(client: TestClient, agent: str, text: str) -> None:
    response = client.post(
        "/api/v1/memories",
        json={"kind": "preference", "text": text, "agentId": agent},
    )
    assert response.status_code == 201, response.text


def test_rebuild_list_rename_delete(client: TestClient) -> None:
    _atom(client, "agent:a", "我喜欢先给结论")
    _atom(client, "agent:a", "我喜欢用中文")

    empty = client.get("/api/v1/memories/topics?agentId=agent:a")
    assert empty.status_code == 200
    assert empty.json()["items"] == []

    rebuilt = client.post(
        "/api/v1/memories/topics/rebuild", json={"agentId": "agent:a"},
    )
    assert rebuilt.status_code == 200, rebuilt.text
    items = rebuilt.json()["items"]
    assert len(items) == 1
    topic = items[0]
    assert topic["atomCount"] == 2
    assert topic["title"] == "偏好与沟通"

    listed = client.get("/api/v1/memories/topics?agentId=agent:a")
    assert listed.json()["items"][0]["topicId"] == topic["topicId"]

    patched = client.patch(
        f"/api/v1/memories/topics/{topic['topicId']}",
        json={"title": "回答风格", "summary": "先结论"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["title"] == "回答风格"

    deleted = client.delete(f"/api/v1/memories/topics/{topic['topicId']}")
    assert deleted.status_code == 200
    assert client.get(
        "/api/v1/memories/topics?agentId=agent:a",
    ).json()["items"] == []

    missing = client.patch(
        "/api/v1/memories/topics/mt_missing", json={"title": "x"},
    )
    assert missing.status_code == 404

"""Conversation management: archive/unarchive and bulk multi-select actions."""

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
    db = tmp_path / "thread-bulk.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db,
        secret_key="s",
        access_ttl_seconds=3600,
        session_ttl_seconds=86400,
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as test_client:
        test_client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "p"}
        )
        yield test_client


def _thread(client: TestClient, title: str) -> str:
    response = client.post("/api/v1/threads", json={"title": title})
    assert response.status_code == 201, response.text
    return str(response.json()["threadId"])


def _by_id(client: TestClient) -> dict[str, dict]:
    items = client.get("/api/v1/threads").json()["items"]
    return {str(item["threadId"]): item for item in items}


def test_archive_bulk_archive_restore_and_delete(client: TestClient) -> None:
    first = _thread(client, "会话一")
    second = _thread(client, "会话二")
    third = _thread(client, "会话三")

    archived = client.patch(
        f"/api/v1/threads/{first}", json={"status": "archived"},
    )
    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "archived"

    response = client.post("/api/v1/threads/bulk", json={
        "action": "archive",
        "threadIds": [second, third, "th_missing"],
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["action"] == "archive"
    assert sorted(body["affected"]) == sorted([second, third])
    assert body["failed"] == [{"threadId": "th_missing", "reason": "NOT_FOUND"}]
    listed = _by_id(client)
    assert listed[first]["status"] == "archived"
    assert listed[second]["status"] == "archived"
    assert listed[third]["status"] == "archived"

    restored = client.post("/api/v1/threads/bulk", json={
        "action": "unarchive",
        "thread_ids": [first, second],
    })
    assert restored.status_code == 200, restored.text
    assert restored.json()["affected"] == [first, second]
    listed = _by_id(client)
    assert listed[first]["status"] == "active"
    assert listed[second]["status"] == "active"
    assert listed[third]["status"] == "archived"

    deleted = client.post("/api/v1/threads/bulk", json={
        "action": "delete",
        "threadIds": [second, third],
    })
    assert deleted.status_code == 200, deleted.text
    assert sorted(deleted.json()["affected"]) == sorted([second, third])
    listed = _by_id(client)
    assert set(listed) == {first}

    # The archived conversation remains addressed by id until deleted, and
    # invalid status / empty ids are rejected.
    invalid = client.post("/api/v1/threads/bulk", json={
        "action": "archive", "threadIds": [],
    })
    assert invalid.status_code in (400, 422)
    bad_status = client.patch(
        f"/api/v1/threads/{first}", json={"status": "deleted"},
    )
    assert bad_status.status_code in (400, 422)

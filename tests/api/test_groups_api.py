"""Admin user groups: CRUD, membership and permission boundaries."""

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
PASSWORD = "groups-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, dict[str, str]]]:
    db = tmp_path / "groups.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert login(client, "admin", PASSWORD).status_code == 200
        ids: dict[str, str] = {}
        for name, role in (("alice", "member"), ("bob", "member"),
                           ("auditor", "auditor")):
            created = client.post("/api/v1/users", json={
                "username": name, "password": f"{name}-password", "roles": [role],
            })
            assert created.status_code == 201, created.text
            ids[name] = str(created.json()["userId"])
        yield client, ids


def login(client: TestClient, username: str, password: str):
    client.post("/api/v1/auth/logout")
    return client.post("/api/v1/auth/login", json={
        "username": username, "password": password,
    })


def as_user(client: TestClient, name: str) -> None:
    assert login(client, name, f"{name}-password").status_code == 200


def test_group_crud_and_members(env: tuple[TestClient, dict[str, str]]) -> None:
    client, ids = env
    created = client.post("/api/v1/groups", json={
        "name": "研发组",
        "description": "产品与研发",
        "userIds": [ids["alice"]],
    })
    assert created.status_code == 201, created.text
    group = created.json()
    group_id = group["groupId"]
    assert group["memberCount"] == 1
    assert group["memberIds"] == [ids["alice"]]

    listed = client.get("/api/v1/groups")
    assert listed.status_code == 200
    assert group_id in {row["groupId"] for row in listed.json()["items"]}

    members = client.get(f"/api/v1/groups/{group_id}/members")
    assert members.status_code == 200, members.text
    assert [row["username"] for row in members.json()["items"]] == ["alice"]

    updated = client.patch(f"/api/v1/groups/{group_id}", json={
        "name": "研发与设计",
        "description": "合并后的组",
        "userIds": [ids["bob"]],
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "研发与设计"
    assert updated.json()["memberIds"] == [ids["bob"]]

    duplicate = client.post("/api/v1/groups", json={"name": "研发与设计"})
    assert duplicate.status_code == 409, duplicate.text

    unknown = client.post("/api/v1/groups", json={
        "name": "未知成员组", "userIds": ["us_missing"],
    })
    assert unknown.status_code == 404, unknown.text

    deleted = client.delete(f"/api/v1/groups/{group_id}")
    assert deleted.status_code == 200, deleted.text
    assert client.get(f"/api/v1/groups/{group_id}").status_code == 404


def test_group_permissions(env: tuple[TestClient, dict[str, str]]) -> None:
    client, ids = env
    assert client.post("/api/v1/groups", json={
        "name": "管理员组", "userIds": [ids["alice"]],
    }).status_code == 201

    as_user(client, "alice")
    assert client.get("/api/v1/groups").status_code == 403
    assert client.post("/api/v1/groups", json={"name": "越权组"}).status_code == 403

    as_user(client, "auditor")
    assert client.get("/api/v1/groups").status_code == 200
    assert client.post("/api/v1/groups", json={"name": "审计越权组"}).status_code == 403

"""Role-level resource policy: limits, fallbacks and admin lock."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.usage import quota
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "role-policy-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, Path, str]]:
    db = tmp_path / "role-policy.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
        workspace_dir=tmp_path / "ws",
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield client, db, PASSWORD


def _login(client: TestClient, username: str, password: str):
    client.post("/api/v1/auth/logout")
    return client.post("/api/v1/auth/login", json={
        "username": username, "password": password,
    })


def _role(client: TestClient, name: str, **policy: object) -> dict:
    created = client.post("/api/v1/roles", json={
        "name": name,
        "permissions": ["agent:read", "agent:write"],
        **policy,
    })
    assert created.status_code == 201, created.text
    return created.json()


def _user(client: TestClient, username: str, role: str) -> str:
    created = client.post("/api/v1/users", json={
        "username": username, "password": f"{username}-password",
        "roles": [role],
    })
    assert created.status_code == 201, created.text
    return str(created.json()["userId"])


def test_role_policy_fields_and_admin_lock(
    env: tuple[TestClient, Path, str],
) -> None:
    client, _db, _password = env
    root = str(Path("/tmp/role-data").resolve())
    role = _role(
        client, "策略角色", maxAgents=2, monthlyTokenLimit=3_000_000,
        allowedBackendTypes=["s3"], storageRoots=[root],
    )
    assert role["maxAgents"] == 2
    assert role["monthlyTokenLimit"] == 3_000_000
    assert role["allowedBackendTypes"] == ["s3"]
    assert role["storageRoots"] == [root]

    updated = client.patch(f"/api/v1/roles/{role['id']}", json={
        "maxAgents": 5,
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["maxAgents"] == 5

    roles = client.get("/api/v1/roles").json()["items"]
    admin = next(item for item in roles if item["name"] == "admin")
    locked = client.patch(f"/api/v1/roles/{admin['id']}", json={
        "maxAgents": 1,
    })
    assert locked.status_code == 409, locked.text


def test_role_agent_limit_and_required_backend(
    env: tuple[TestClient, Path, str],
) -> None:
    client, _db, _password = env
    role = _role(
        client, "受限角色", maxAgents=1, allowedBackendTypes=["local"],
    )
    _user(client, "limited", role["name"])
    backends = client.get("/api/v1/admin/storage/backends").json()["items"]
    local = next(item for item in backends if item["kind"] == "local")

    assert _login(client, "limited", "limited-password").status_code == 200
    missing = client.post("/api/v1/agents", json={"name": "缺少后端"})
    assert missing.status_code == 400, missing.text

    first = client.post("/api/v1/agents", json={
        "name": "第一个专家",
        "storageBackendId": local["backendId"],
    })
    assert first.status_code == 201, first.text

    second = client.post("/api/v1/agents", json={
        "name": "第二个专家",
        "storageBackendId": local["backendId"],
    })
    assert second.status_code == 409, second.text
    assert second.json()["error"]["details"]["reason"] == "agent_limit_reached"


def test_role_token_limit_falls_back_and_user_quota_wins(
    env: tuple[TestClient, Path, str],
) -> None:
    client, db, _password = env
    role = _role(client, "Token 限制角色", monthlyTokenLimit=100)
    user_id = _user(client, "tokenuser", role["name"])

    conn = m.connect(db)
    now = int(time.time())
    conn.execute(
        "INSERT INTO usage_ledger (tenant_id, entry_id, user_id, input_tokens,"
        " output_tokens, cost_micros, created_at)"
        " VALUES ('default', 'usage-role-1', ?, 60, 0, 0, ?)",
        (user_id, now),
    )
    conn.commit()
    assert quota.check(conn, tenant_id="default", user_id=user_id) is None

    conn.execute(
        "INSERT INTO usage_ledger (tenant_id, entry_id, user_id, input_tokens,"
        " output_tokens, cost_micros, created_at)"
        " VALUES ('default', 'usage-role-2', ?, 40, 0, 0, ?)",
        (user_id, now),
    )
    conn.commit()
    violated = quota.check(conn, tenant_id="default", user_id=user_id)
    assert violated is not None
    assert violated.scope == "user"
    assert violated.metric == "tokens"
    assert violated.limit == 100

    quota.set_limit(
        conn, tenant_id="default", scope="user", scope_id=user_id,
        metric="tokens", limit_value=1000, window="month",
    )
    conn.commit()
    assert quota.check(conn, tenant_id="default", user_id=user_id) is None
    conn.close()

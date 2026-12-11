"""P0 resource isolation: agents, tasks, attentions and MEMORY.md.

Two members of the same tenant must not see each other's private resources;
explicit sharing (agents.visibility=all) and task assignment are the only
cross-user paths.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents import docs as agent_docs
from polyopus.domains.memory import api as memory_api
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "admin-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient, dict[str, str]]]:
    db = tmp_path / "isolation.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(db_path=db, secret_key="s", access_ttl_seconds=3600,
                        session_ttl_seconds=86400, embedded_worker=False)
    with TestClient(create_app(settings)) as client:
        assert login(client, "admin", PASSWORD).status_code == 200
        ids: dict[str, str] = {}
        for name in ("alice", "bob"):
            created = client.post("/api/v1/users", json={
                "username": name, "password": f"{name}-password",
                "roles": ["member"],
            })
            assert created.status_code == 201, created.text
            ids[name] = created.json()["userId"]
        yield db, client, ids


def login(client: TestClient, username: str, password: str):
    client.post("/api/v1/auth/logout")
    return client.post("/api/v1/auth/login", json={
        "username": username, "password": password,
    })


def as_user(client: TestClient, name: str) -> None:
    assert login(client, name, f"{name}-password").status_code == 200


def test_agents_private_hidden_and_shared_read_only(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/agents", json={
        "name": "Alice 私有专家", "description": "private",
    })
    assert created.status_code == 201, created.text
    agent_id = created.json()["agentId"]

    as_user(client, "bob")
    listed = client.get("/api/v1/agents").json()["items"]
    assert agent_id not in {row["agentId"] for row in listed}
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 404
    assert client.patch(f"/api/v1/agents/{agent_id}", json={
        "description": "hacked",
    }).status_code == 404
    assert client.delete(f"/api/v1/agents/{agent_id}").status_code == 404

    as_user(client, "alice")
    shared = client.patch(f"/api/v1/agents/{agent_id}", json={
        "visibility": "all",
    })
    assert shared.status_code == 200, shared.text

    as_user(client, "bob")
    listed = client.get("/api/v1/agents").json()["items"]
    assert agent_id in {row["agentId"] for row in listed}
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 200
    assert client.patch(f"/api/v1/agents/{agent_id}", json={
        "description": "still not yours",
    }).status_code == 404
    assert client.delete(f"/api/v1/agents/{agent_id}").status_code == 404


def test_tickets_owner_only_until_assigned(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/tickets", json={"title": "Alice 的任务"})
    assert created.status_code == 201, created.text
    ticket_id = created.json()["ticketId"]

    as_user(client, "bob")
    listed = client.get("/api/v1/tickets").json()["items"]
    assert ticket_id not in {row["ticketId"] for row in listed}
    assert client.get(f"/api/v1/tickets/{ticket_id}").status_code == 404
    assert client.patch(f"/api/v1/tickets/{ticket_id}", json={
        "title": "hijacked",
    }).status_code == 404
    assert client.post(f"/api/v1/tickets/{ticket_id}/stop").status_code == 404
    assert client.delete(f"/api/v1/tickets/{ticket_id}").status_code == 404

    as_user(client, "alice")
    assigned = client.patch(f"/api/v1/tickets/{ticket_id}", json={
        "assigneeId": ids["bob"],
    })
    assert assigned.status_code == 200, assigned.text

    as_user(client, "bob")
    listed = client.get("/api/v1/tickets").json()["items"]
    assert ticket_id in {row["ticketId"] for row in listed}
    detail = client.get(f"/api/v1/tickets/{ticket_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["assigneeId"] == ids["bob"]


def test_attentions_are_scoped_to_the_turn_owner(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    db, client, ids = env
    conn = m.connect(db)
    now = int(time.time())
    attention_ids: dict[str, str] = {}
    for name in ("alice", "bob"):
        thread_id = f"th_{name}"
        turn_id = f"tu_{name}"
        attention_id = f"at_{name}"
        attention_ids[name] = attention_id
        conn.execute(
            "INSERT INTO threads (tenant_id, thread_id, owner_id, title,"
            " created_at, updated_at) VALUES ('default', ?, ?, 't', ?, ?)",
            (thread_id, ids[name], now, now),
        )
        conn.execute(
            "INSERT INTO turns (tenant_id, turn_id, thread_id, status, mode,"
            " seq, created_at, updated_at)"
            " VALUES ('default', ?, ?, 'waiting_input', 'act', 1, ?, ?)",
            (turn_id, thread_id, now, now),
        )
        conn.execute(
            "INSERT INTO attentions (tenant_id, attention_id, turn_id, kind,"
            " source_type, source_id, payload_json, status, created_at)"
            " VALUES ('default', ?, ?, 'question', 'run', 'run_x', ?, 'pending', ?)",
            (attention_id, turn_id, json.dumps({"question": "ok?"}), now),
        )
    conn.commit()

    as_user(client, "bob")
    listed = client.get("/api/v1/attentions").json()["items"]
    assert {row["attentionId"] for row in listed} == {attention_ids["bob"]}
    assert client.post(
        f"/api/v1/attentions/{attention_ids['alice']}/read"
    ).status_code == 404
    assert client.post(
        f"/api/v1/attentions/{attention_ids['alice']}/snooze",
        json={"until": now + 3600},
    ).status_code == 404

    read_all = client.post("/api/v1/attentions/read-all")
    assert read_all.status_code == 200
    assert read_all.json()["updated"] == 1
    alice_read = conn.execute(
        "SELECT read_at FROM attentions WHERE attention_id = ?",
        (attention_ids["alice"],),
    ).fetchone()[0]
    bob_read = conn.execute(
        "SELECT read_at FROM attentions WHERE attention_id = ?",
        (attention_ids["bob"],),
    ).fetchone()[0]
    assert alice_read is None
    assert bob_read is not None

    as_user(client, "alice")
    listed = client.get("/api/v1/attentions").json()["items"]
    assert attention_ids["alice"] in {row["attentionId"] for row in listed}
    conn.close()


def test_memory_doc_uses_current_user_owner(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    db, _client, ids = env
    conn = m.connect(db)
    memory_api.create_atom(
        conn, "default", kind="fact", text="Alice 的私密记忆",
        owner_id=ids["alice"], by=ids["alice"],
    )
    memory_api.create_atom(
        conn, "default", kind="fact", text="Bob 的私密记忆",
        owner_id=ids["bob"], by=ids["bob"],
    )
    doc = agent_docs._memory_doc(conn, "default", ids["alice"])
    assert "Alice 的私密记忆" in doc["content"]
    assert "Bob 的私密记忆" not in doc["content"]
    conn.close()

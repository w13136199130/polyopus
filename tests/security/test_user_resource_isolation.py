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
from polyopus.domains.memory import topics as memory_topics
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
                        session_ttl_seconds=86400, embedded_worker=False,
                        workspace_dir=tmp_path / "ws")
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


def test_conversations_private_then_shared_read_only(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/threads", json={"title": "Alice 私密会话"})
    assert created.status_code == 201, created.text
    thread_id = str(created.json()["threadId"])
    assert created.json()["ownerId"] == ids["alice"]
    assert created.json()["readOnly"] is False

    as_user(client, "bob")
    listed = client.get("/api/v1/threads").json()["items"]
    assert thread_id not in {row["threadId"] for row in listed}
    assert client.get(f"/api/v1/threads/{thread_id}/messages").status_code == 404
    assert client.get(f"/api/v1/threads/{thread_id}/trace").status_code == 404
    assert client.get(f"/api/v1/threads/{thread_id}/capabilities").status_code == 404

    as_user(client, "alice")
    shared = client.put("/api/v1/resource-grants", json={
        "resourceType": "thread",
        "resourceKey": thread_id,
        "visibility": "groups",
        "userIds": [ids["bob"]],
        "groupIds": [],
    })
    assert shared.status_code == 200, shared.text

    as_user(client, "bob")
    listed = client.get("/api/v1/threads").json()["items"]
    row = next(item for item in listed if item["threadId"] == thread_id)
    assert row["ownerId"] == ids["alice"]
    assert row["readOnly"] is True
    assert row["visibility"] == "groups"
    assert client.get(f"/api/v1/threads/{thread_id}/messages").status_code == 200
    assert client.get(f"/api/v1/threads/{thread_id}/trace").status_code == 200
    assert client.get(f"/api/v1/threads/{thread_id}/capabilities").status_code == 200
    assert client.patch(f"/api/v1/threads/{thread_id}", json={
        "title": "hijacked",
    }).status_code == 404
    assert client.delete(f"/api/v1/threads/{thread_id}").status_code == 404
    assert client.post(f"/api/v1/threads/{thread_id}/branch", json={}).status_code == 404
    assert client.post(f"/api/v1/threads/{thread_id}/turns", json={
        "content": "hi",
    }).status_code == 404

    as_user(client, "alice")
    owner_only = client.put("/api/v1/resource-grants", json={
        "resourceType": "thread",
        "resourceKey": thread_id,
        "visibility": "owner",
    })
    assert owner_only.status_code == 200, owner_only.text
    as_user(client, "bob")
    listed = client.get("/api/v1/threads").json()["items"]
    assert thread_id not in {row["threadId"] for row in listed}
    assert client.get(f"/api/v1/threads/{thread_id}/messages").status_code == 404


def test_tasks_share_read_only_and_inbox_follows_task_access(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    db, client, ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/tickets", json={"title": "Alice 的共享任务"})
    assert created.status_code == 201, created.text
    ticket_id = str(created.json()["ticketId"])

    conn = m.connect(db)
    now = int(time.time())
    conn.execute(
        "INSERT INTO attentions (tenant_id, attention_id, ticket_id, turn_id,"
        " kind, source_type, source_id, payload_json, status, expires_at,"
        " created_at) VALUES ('default', 'at_shared_task', ?, NULL, 'question',"
        " 'run', 'run_x', ?, 'pending', ?, ?)",
        (ticket_id, json.dumps({"question": "继续吗？"}), now + 600, now),
    )
    conn.commit()
    conn.close()

    as_user(client, "bob")
    assert ticket_id not in {
        row["ticketId"] for row in client.get("/api/v1/tickets").json()["items"]
    }
    assert client.get(f"/api/v1/tickets/{ticket_id}").status_code == 404
    assert "at_shared_task" not in {
        row["attentionId"] for row in client.get("/api/v1/attentions").json()["items"]
    }

    as_user(client, "alice")
    shared = client.put("/api/v1/resource-grants", json={
        "resourceType": "ticket",
        "resourceKey": ticket_id,
        "visibility": "groups",
        "userIds": [ids["bob"]],
        "groupIds": [],
    })
    assert shared.status_code == 200, shared.text

    as_user(client, "bob")
    listed = client.get("/api/v1/tickets").json()["items"]
    row = next(item for item in listed if item["ticketId"] == ticket_id)
    assert row["ownerId"] == ids["alice"]
    assert row["visibility"] == "groups"
    assert client.get(f"/api/v1/tickets/{ticket_id}").status_code == 200
    assert client.get(f"/api/v1/tickets/{ticket_id}/timeline").status_code == 200
    counts = client.get("/api/v1/tickets/counts").json()
    assert counts["queued"] >= 1
    inbox = client.get("/api/v1/attentions").json()["items"]
    attention = next(item for item in inbox if item["attentionId"] == "at_shared_task")
    assert attention["readOnly"] is True

    assert client.patch(f"/api/v1/tickets/{ticket_id}", json={
        "title": "hijacked",
    }).status_code == 404
    assert client.post(f"/api/v1/tickets/{ticket_id}/stop").status_code == 404
    assert client.delete(f"/api/v1/tickets/{ticket_id}").status_code == 404
    assert client.post("/api/v1/attentions/at_shared_task/answer", json={
        "answer": "x",
    }).status_code == 404
    assert client.post("/api/v1/attentions/at_shared_task/read").status_code == 404
    assert client.post("/api/v1/attentions/at_shared_task/snooze", json={
        "until": now + 3600,
    }).status_code == 404
    # Shared viewers cannot re-share either.
    assert client.put("/api/v1/resource-grants", json={
        "resourceType": "ticket",
        "resourceKey": ticket_id,
        "visibility": "all",
    }).status_code == 404

    as_user(client, "alice")
    owner_only = client.put("/api/v1/resource-grants", json={
        "resourceType": "ticket",
        "resourceKey": ticket_id,
        "visibility": "owner",
    })
    assert owner_only.status_code == 200, owner_only.text
    as_user(client, "bob")
    assert client.get(f"/api/v1/tickets/{ticket_id}").status_code == 404
    assert "at_shared_task" not in {
        row["attentionId"] for row in client.get("/api/v1/attentions").json()["items"]
    }


def test_admin_keeps_personal_conversations_and_tasks_isolated(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, _ids = env
    as_user(client, "alice")
    thread = client.post("/api/v1/threads", json={"title": "Alice 管理隔离"})
    assert thread.status_code == 201, thread.text
    thread_id = str(thread.json()["threadId"])
    ticket = client.post("/api/v1/tickets", json={"title": "Alice 管理隔离任务"})
    assert ticket.status_code == 201, ticket.text
    ticket_id = str(ticket.json()["ticketId"])

    assert login(client, "admin", PASSWORD).status_code == 200
    assert thread_id not in {
        row["threadId"] for row in client.get("/api/v1/threads").json()["items"]
    }
    assert client.get(f"/api/v1/threads/{thread_id}/messages").status_code == 404
    assert ticket_id not in {
        row["ticketId"] for row in client.get("/api/v1/tickets").json()["items"]
    }
    assert client.get(f"/api/v1/tickets/{ticket_id}").status_code == 404


def test_expired_grant_stops_access_and_is_marked_expired(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    db, client, ids = env
    as_user(client, "alice")
    agent = client.post("/api/v1/agents", json={"name": "到期测试专家"})
    assert agent.status_code == 201, agent.text
    agent_id = str(agent.json()["agentId"])
    future = int(time.time()) + 3600
    granted = client.put("/api/v1/resource-grants", json={
        "resourceType": "agent",
        "resourceKey": agent_id,
        "visibility": "groups",
        "userIds": [ids["bob"]],
        "expiresAt": future,
    })
    assert granted.status_code == 200, granted.text

    as_user(client, "bob")
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 200

    conn = m.connect(db)
    conn.execute(
        "UPDATE resource_grants SET expires_at = 1"
        " WHERE resource_type = 'agent' AND resource_key = ?",
        (agent_id,),
    )
    conn.commit()
    conn.close()

    as_user(client, "bob")
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 404
    assert agent_id not in {
        row["agentId"] for row in client.get("/api/v1/agents").json()["items"]
    }

    as_user(client, "alice")
    diagnostics = client.get("/api/v1/resource-grants/access", params={
        "resourceType": "agent", "resourceKey": agent_id,
    })
    assert diagnostics.status_code == 200, diagnostics.text
    body = diagnostics.json()
    assert body["items"][0]["expired"] is True
    assert all(item["userId"] != ids["bob"] for item in body["users"])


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


def test_knowledge_bases_owner_and_tenant_visibility(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, _ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/knowledge-bases", json={
        "name": "Alice 的私有知识库",
    })
    assert created.status_code == 201, created.text
    kb_id = created.json()["kbId"]

    as_user(client, "bob")
    listed = client.get("/api/v1/knowledge-bases").json()["items"]
    assert kb_id not in {row["kbId"] for row in listed}
    assert client.get(
        f"/api/v1/knowledge-bases/{kb_id}/docs"
    ).status_code == 404
    assert client.post(
        f"/api/v1/knowledge-bases/{kb_id}/search", json={"query": "x"},
    ).status_code == 404

    as_user(client, "alice")
    shared = client.patch(f"/api/v1/knowledge-bases/{kb_id}", json={
        "visibility": "tenant",
    })
    assert shared.status_code == 200, shared.text

    as_user(client, "bob")
    listed = client.get("/api/v1/knowledge-bases").json()["items"]
    assert kb_id in {row["kbId"] for row in listed}
    assert client.get(
        f"/api/v1/knowledge-bases/{kb_id}/docs"
    ).status_code == 200
    assert client.patch(f"/api/v1/knowledge-bases/{kb_id}", json={
        "name": "hijacked",
    }).status_code == 404
    assert client.delete(
        f"/api/v1/knowledge-bases/{kb_id}"
    ).status_code == 404


def test_connectors_owner_and_shared_read_only(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, _ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/connectors/instances", json={
        "kind": "webhook", "displayName": "Alice 的 Webhook",
        "config": {"url": "https://example.test/hook"},
    })
    assert created.status_code == 201, created.text
    instance_id = created.json()["instanceId"]

    as_user(client, "bob")
    listed = client.get("/api/v1/connectors/instances").json()["items"]
    assert instance_id not in {row["instanceId"] for row in listed}
    assert client.get(
        f"/api/v1/connectors/instances/{instance_id}/tools"
    ).status_code == 404
    assert client.patch(
        f"/api/v1/connectors/instances/{instance_id}",
        json={"displayName": "hijacked"},
    ).status_code == 404
    assert client.delete(
        f"/api/v1/connectors/instances/{instance_id}"
    ).status_code == 404

    as_user(client, "alice")
    shared = client.patch(
        f"/api/v1/connectors/instances/{instance_id}",
        json={"shared": True},
    )
    assert shared.status_code == 200, shared.text

    as_user(client, "bob")
    listed = client.get("/api/v1/connectors/instances").json()["items"]
    assert instance_id in {row["instanceId"] for row in listed}
    assert client.get(
        f"/api/v1/connectors/instances/{instance_id}/tools"
    ).status_code == 200
    assert client.patch(
        f"/api/v1/connectors/instances/{instance_id}",
        json={"displayName": "still not yours"},
    ).status_code == 404


def test_teams_are_owner_only(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, _ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/teams", json={"name": "Alice 的团队"})
    assert created.status_code == 201, created.text
    team_id = created.json()["teamId"]

    as_user(client, "bob")
    listed = client.get("/api/v1/teams").json()["items"]
    assert team_id not in {row["teamId"] for row in listed}
    assert client.get(f"/api/v1/teams/{team_id}").status_code == 404
    assert client.patch(f"/api/v1/teams/{team_id}", json={
        "name": "hijacked",
    }).status_code == 404
    assert client.delete(f"/api/v1/teams/{team_id}").status_code == 404


def test_skill_packs_owner_and_shared_read_only(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, _ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/skill-packs", json={
        "name": "Alice 的技能包",
    })
    assert created.status_code == 201, created.text
    pack_id = created.json()["packId"]

    as_user(client, "bob")
    listed = client.get("/api/v1/skill-packs").json()["items"]
    assert pack_id not in {row["packId"] for row in listed}
    assert client.get(f"/api/v1/skill-packs/{pack_id}").status_code == 404

    as_user(client, "alice")
    shared = client.patch(f"/api/v1/skill-packs/{pack_id}", json={
        "shared": True,
    })
    assert shared.status_code == 200, shared.text

    as_user(client, "bob")
    listed = client.get("/api/v1/skill-packs").json()["items"]
    assert pack_id in {row["packId"] for row in listed}
    assert client.get(f"/api/v1/skill-packs/{pack_id}").status_code == 200
    assert client.patch(f"/api/v1/skill-packs/{pack_id}", json={
        "name": "hijacked",
    }).status_code == 404
    assert client.delete(f"/api/v1/skill-packs/{pack_id}").status_code == 404


def test_usage_members_only_see_their_own_and_admin_settings_are_redacted(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    db, client, ids = env
    now = int(time.time())
    conn = m.connect(db)
    for name, tokens in (("alice", 10), ("bob", 20)):
        conn.execute(
            "INSERT INTO usage_ledger (tenant_id, entry_id, user_id,"
            " input_tokens, output_tokens, cost_micros, created_at)"
            " VALUES ('default', ?, ?, ?, 0, 0, ?)",
            (f"u_{name}", ids[name], tokens, now),
        )
    conn.commit()
    conn.close()

    as_user(client, "alice")
    summary = client.get("/api/v1/usage/summary", params={
        "range": 7, "groupBy": "model",
    })
    assert summary.status_code == 200, summary.text
    assert summary.json()["totals"]["inputTokens"] == 10
    assert client.get("/api/v1/usage/summary", params={
        "asUser": ids["bob"],
    }).status_code == 403

    settings = client.get("/api/v1/admin/settings")
    assert settings.status_code == 200
    assert settings.json()["dataDir"] is None
    assert settings.json()["workspaceDir"] is None

    assert login(client, "admin", PASSWORD).status_code == 200
    admin_settings = client.get("/api/v1/admin/settings").json()
    assert isinstance(admin_settings["dataDir"], str)


def test_memory_topics_are_owner_scoped(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    db, _client, ids = env
    conn = m.connect(db)
    memory_api.create_atom(
        conn, "default", kind="fact", text="Alice 的报销流程",
        agent_id="agent:a", owner_id=ids["alice"], by=ids["alice"],
    )
    memory_api.create_atom(
        conn, "default", kind="fact", text="Bob 的报销流程",
        agent_id="agent:a", owner_id=ids["bob"], by=ids["bob"],
    )
    alice_topics = memory_topics.rebuild_topics(
        conn, "default", owner_id=ids["alice"], agent_id="agent:a",
    )
    bob_topics = memory_topics.list_topics(
        conn, "default", owner_id=ids["bob"], agent_id="agent:a",
    )
    assert alice_topics
    assert bob_topics == []
    conn.close()


def test_sources_are_owner_scoped_and_external_tickets_follow_owner(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/sources", json={
        "name": "Alice 的 Webhook 来源",
        "allowActors": ["external-user"],
        "explicitPatterns": ["/polyopus"],
        "generateSecret": False,
    })
    assert created.status_code == 201, created.text
    source_id = created.json()["sourceId"]

    as_user(client, "bob")
    listed = client.get("/api/v1/sources").json()["items"]
    assert source_id not in {row["sourceId"] for row in listed}
    assert client.post(f"/api/v1/sources/{source_id}/pause").status_code == 404
    assert client.post(f"/api/v1/sources/{source_id}/resume").status_code == 404
    assert client.delete(f"/api/v1/sources/{source_id}").status_code == 404

    as_user(client, "alice")
    accepted = client.post(f"/api/v1/webhooks/{source_id}", json={
        "external_id": f"external-{time.time_ns()}",
        "thread_key": f"external-{time.time_ns()}",
        "actor": {"id": "external-user", "kind": "user"},
        "text": "/polyopus 来自外部来源的任务",
    })
    assert accepted.status_code == 202, accepted.text
    ticket_id = accepted.json()["ticketId"]
    assert ticket_id
    assert client.get(f"/api/v1/tickets/{ticket_id}").status_code == 200
    assert ticket_id in {
        row["ticketId"] for row in client.get("/api/v1/tickets").json()["items"]
    }

    as_user(client, "bob")
    assert ticket_id not in {
        row["ticketId"] for row in client.get("/api/v1/tickets").json()["items"]
    }
    assert client.get(f"/api/v1/tickets/{ticket_id}").status_code == 404


def test_cron_jobs_are_owner_scoped(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, _ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/cron-jobs", json={
        "name": "Alice 的定时任务",
        "schedule": "interval:3600",
        "timezone": "UTC",
        "text": "/polyopus 每小时检查",
    })
    assert created.status_code == 201, created.text
    job_id = created.json()["cronJobId"]

    as_user(client, "bob")
    listed = client.get("/api/v1/cron-jobs").json()["items"]
    assert job_id not in {row["cronJobId"] for row in listed}
    assert client.get(f"/api/v1/cron-jobs/{job_id}").status_code == 404
    assert client.patch(f"/api/v1/cron-jobs/{job_id}", json={
        "enabled": False,
    }).status_code == 404
    assert client.post(f"/api/v1/cron-jobs/{job_id}/run").status_code == 404
    assert client.get(f"/api/v1/cron-jobs/{job_id}/runs").status_code == 404
    assert client.delete(f"/api/v1/cron-jobs/{job_id}").status_code == 404

    as_user(client, "alice")
    detail = client.get(f"/api/v1/cron-jobs/{job_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["createdBy"] == _ids["alice"]
    assert client.patch(f"/api/v1/cron-jobs/{job_id}", json={
        "enabled": False,
    }).status_code == 200


def test_sources_share_explicitly_read_only(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/sources", json={
        "name": "Alice 的共享来源",
        "allowActors": ["external-user"],
        "explicitPatterns": ["/polyopus"],
        "generateSecret": False,
    })
    assert created.status_code == 201, created.text
    source_id = created.json()["sourceId"]

    as_user(client, "bob")
    assert source_id not in {
        row["sourceId"] for row in client.get("/api/v1/sources").json()["items"]
    }
    assert client.post(f"/api/v1/sources/{source_id}/pause").status_code == 404
    assert client.post(f"/api/v1/sources/{source_id}/test-reply").status_code == 404

    as_user(client, "alice")
    shared = client.put("/api/v1/resource-grants", json={
        "resourceType": "source",
        "resourceKey": source_id,
        "visibility": "groups",
        "userIds": [ids["bob"]],
        "groupIds": [],
    })
    assert shared.status_code == 200, shared.text

    as_user(client, "bob")
    listed = client.get("/api/v1/sources").json()["items"]
    row = next(item for item in listed if item["sourceId"] == source_id)
    assert row["createdBy"] == ids["alice"]
    assert row["visibility"] == "groups"
    assert client.post(f"/api/v1/sources/{source_id}/pause").status_code == 404
    assert client.post(f"/api/v1/sources/{source_id}/resume").status_code == 404
    assert client.delete(f"/api/v1/sources/{source_id}").status_code == 404
    assert client.put("/api/v1/resource-grants", json={
        "resourceType": "source",
        "resourceKey": source_id,
        "visibility": "all",
    }).status_code == 404

    as_user(client, "alice")
    owner_only = client.put("/api/v1/resource-grants", json={
        "resourceType": "source",
        "resourceKey": source_id,
        "visibility": "owner",
    })
    assert owner_only.status_code == 200, owner_only.text
    as_user(client, "bob")
    assert source_id not in {
        row["sourceId"] for row in client.get("/api/v1/sources").json()["items"]
    }


def test_cron_jobs_share_explicitly_read_only(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/cron-jobs", json={
        "name": "Alice 的共享定时任务",
        "schedule": "interval:3600",
        "timezone": "UTC",
        "text": "/polyopus 每小时检查",
    })
    assert created.status_code == 201, created.text
    job_id = created.json()["cronJobId"]

    as_user(client, "bob")
    assert job_id not in {
        row["cronJobId"] for row in client.get("/api/v1/cron-jobs").json()["items"]
    }
    assert client.get(f"/api/v1/cron-jobs/{job_id}").status_code == 404
    assert client.get(f"/api/v1/cron-jobs/{job_id}/runs").status_code == 404

    as_user(client, "alice")
    shared = client.put("/api/v1/resource-grants", json={
        "resourceType": "cron_job",
        "resourceKey": job_id,
        "visibility": "groups",
        "userIds": [ids["bob"]],
        "groupIds": [],
    })
    assert shared.status_code == 200, shared.text

    as_user(client, "bob")
    listed = client.get("/api/v1/cron-jobs").json()["items"]
    row = next(item for item in listed if item["cronJobId"] == job_id)
    assert row["createdBy"] == ids["alice"]
    assert row["visibility"] == "groups"
    assert client.get(f"/api/v1/cron-jobs/{job_id}").status_code == 200
    assert client.get(f"/api/v1/cron-jobs/{job_id}/runs").status_code == 200
    assert client.patch(f"/api/v1/cron-jobs/{job_id}", json={
        "enabled": False,
    }).status_code == 404
    assert client.post(f"/api/v1/cron-jobs/{job_id}/run").status_code == 404
    assert client.delete(f"/api/v1/cron-jobs/{job_id}").status_code == 404
    assert client.put("/api/v1/resource-grants", json={
        "resourceType": "cron_job",
        "resourceKey": job_id,
        "visibility": "all",
    }).status_code == 404

    as_user(client, "alice")
    owner_only = client.put("/api/v1/resource-grants", json={
        "resourceType": "cron_job",
        "resourceKey": job_id,
        "visibility": "owner",
    })
    assert owner_only.status_code == 200, owner_only.text
    as_user(client, "bob")
    assert job_id not in {
        row["cronJobId"] for row in client.get("/api/v1/cron-jobs").json()["items"]
    }
    assert client.get(f"/api/v1/cron-jobs/{job_id}").status_code == 404


def test_channels_are_owned_and_shared_explicitly(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, ids = env
    as_user(client, "alice")
    me = client.get("/api/v1/auth/me").json()["user"]
    assert "channel:read" in me["permissions"]
    created = client.post("/api/v1/channels", json={
        "kind": "feishu",
        "displayName": "Alice 的通道",
        "appId": "cli_alice",
        "appSecret": "secret",
    })
    assert created.status_code == 201, created.text
    channel_id = created.json()["channelId"]

    as_user(client, "bob")
    listed = client.get("/api/v1/channels").json()["items"]
    assert channel_id not in {row["channelId"] for row in listed}
    assert client.patch(f"/api/v1/channels/{channel_id}", json={
        "displayName": "hijacked",
    }).status_code == 404
    assert client.post(f"/api/v1/channels/{channel_id}/probe").status_code == 404
    assert client.delete(f"/api/v1/channels/{channel_id}").status_code == 404
    assert client.get(f"/api/v1/channels/{channel_id}/routes").status_code == 404

    as_user(client, "alice")
    shared = client.put("/api/v1/resource-grants", json={
        "resourceType": "channel",
        "resourceKey": channel_id,
        "visibility": "groups",
        "userIds": [ids["bob"]],
    })
    assert shared.status_code == 200, shared.text

    as_user(client, "bob")
    listed = client.get("/api/v1/channels").json()["items"]
    assert channel_id in {row["channelId"] for row in listed}
    assert client.get(f"/api/v1/channels/{channel_id}/routes").status_code == 200
    assert client.patch(f"/api/v1/channels/{channel_id}", json={
        "displayName": "still not yours",
    }).status_code == 404
    assert client.delete(f"/api/v1/channels/{channel_id}").status_code == 404


def test_subagents_and_agent_tools_follow_expert_owner(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, _ids = env
    as_user(client, "alice")
    created = client.post("/api/v1/agents", json={
        "name": "Alice 的子智能体专家",
    })
    assert created.status_code == 201, created.text
    agent_id = created.json()["agentId"]

    assert client.get(f"/api/v1/agents/{agent_id}/subagents").status_code == 200
    subagent = client.post(f"/api/v1/agents/{agent_id}/subagents", json={
        "slug": "reviewer",
        "name": "审查员",
        "description": "review",
        "instructions": "review carefully",
    })
    assert subagent.status_code == 201, subagent.text
    assert client.get(f"/api/v1/agents/{agent_id}/tools").status_code == 200
    assert client.patch(f"/api/v1/agents/{agent_id}/tools", json={
        "items": [],
    }).status_code == 200

    as_user(client, "bob")
    assert client.get(f"/api/v1/agents/{agent_id}/subagents").status_code == 404
    assert client.post(f"/api/v1/agents/{agent_id}/subagents", json={
        "slug": "hacked",
        "name": "hacked",
        "description": "",
        "instructions": "",
    }).status_code == 404
    assert client.get(f"/api/v1/agents/{agent_id}/tools").status_code == 404
    assert client.patch(f"/api/v1/agents/{agent_id}/tools", json={
        "items": [],
    }).status_code == 404

    as_user(client, "alice")
    shared = client.patch(f"/api/v1/agents/{agent_id}", json={
        "visibility": "all",
    })
    assert shared.status_code == 200, shared.text

    as_user(client, "bob")
    assert client.get(f"/api/v1/agents/{agent_id}/subagents").status_code == 200
    assert client.get(f"/api/v1/agents/{agent_id}/tools").status_code == 200
    assert client.post(f"/api/v1/agents/{agent_id}/subagents", json={
        "slug": "still-hacked",
        "name": "still-hacked",
        "description": "",
        "instructions": "",
    }).status_code == 404
    assert client.patch(f"/api/v1/agents/{agent_id}/tools", json={
        "items": [],
    }).status_code == 404


def test_global_tools_and_plugins_are_admin_only(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, _ids = env
    as_user(client, "bob")
    assert client.get("/api/v1/tools").status_code == 200
    assert client.patch("/api/v1/tools/fs.read", json={
        "enabledGlobal": False,
    }).status_code == 403
    assert client.get("/api/v1/plugins").status_code == 200
    assert client.post("/api/v1/plugins/examples/install").status_code == 403
    assert client.delete("/api/v1/plugins/example.echo").status_code == 403

    assert login(client, "admin", PASSWORD).status_code == 200
    assert client.patch("/api/v1/tools/fs.read", json={
        "enabledGlobal": False,
    }).status_code == 200
    assert client.post("/api/v1/plugins/examples/install").status_code == 200


def test_threads_cannot_bind_another_users_resources(
    env: tuple[Path, TestClient, dict[str, str]],
) -> None:
    _db, client, _ids = env
    as_user(client, "alice")
    agent = client.post("/api/v1/agents", json={"name": "Alice 的私有专家"})
    assert agent.status_code == 201, agent.text
    agent_id = agent.json()["agentId"]
    subagent = client.post(f"/api/v1/agents/{agent_id}/subagents", json={
        "slug": "helper",
        "name": "助手",
        "description": "helper",
        "instructions": "help",
    })
    assert subagent.status_code == 201, subagent.text
    subagent_id = subagent.json()["subagentId"]
    kb = client.post("/api/v1/knowledge-bases", json={"name": "Alice 私有知识库"})
    assert kb.status_code == 201, kb.text
    kb_id = kb.json()["kbId"]
    connector = client.post("/api/v1/connectors/instances", json={
        "kind": "webhook", "displayName": "Alice 私有连接器",
        "config": {"url": "https://example.test/hook"},
    })
    assert connector.status_code == 201, connector.text
    connector_id = connector.json()["instanceId"]

    as_user(client, "bob")
    denied = client.post("/api/v1/threads", json={"agentId": agent_id})
    assert denied.status_code == 404, denied.text
    own = client.post("/api/v1/threads", json={"title": "Bob 的会话"})
    assert own.status_code == 201, own.text
    thread_id = own.json()["threadId"]
    assert client.patch(f"/api/v1/threads/{thread_id}", json={
        "settings": {"kbIds": [kb_id]},
    }).status_code == 404
    assert client.patch(f"/api/v1/threads/{thread_id}", json={
        "settings": {"connectorIds": [connector_id]},
    }).status_code == 404
    assert client.patch(f"/api/v1/threads/{thread_id}", json={
        "settings": {"subagentIds": [subagent_id]},
    }).status_code == 404

    as_user(client, "alice")
    shared = client.patch(f"/api/v1/agents/{agent_id}", json={
        "visibility": "all",
    })
    assert shared.status_code == 200, shared.text
    as_user(client, "bob")
    shared_thread = client.post("/api/v1/threads", json={"agentId": agent_id})
    assert shared_thread.status_code == 201, shared_thread.text
    assert client.patch(
        f"/api/v1/threads/{shared_thread.json()['threadId']}",
        json={"settings": {"subagentIds": [subagent_id]}},
    ).status_code == 200

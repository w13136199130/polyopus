"""Group grants widen read visibility for agents/connectors/KBs/skill packs."""

from __future__ import annotations

import time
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
PASSWORD = "grant-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, dict[str, str], str]]:
    db = tmp_path / "grants.db"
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
        assert _login(client, "admin", PASSWORD).status_code == 200
        ids: dict[str, str] = {}
        for name in ("alice", "bob", "charlie"):
            created = client.post("/api/v1/users", json={
                "username": name, "password": f"{name}-password",
                "roles": ["member"],
            })
            assert created.status_code == 201, created.text
            ids[name] = str(created.json()["userId"])
        group = client.post("/api/v1/groups", json={
            "name": "共享组", "userIds": [ids["bob"]],
        })
        assert group.status_code == 201, group.text
        yield client, ids, str(group.json()["groupId"])


def _login(client: TestClient, username: str, password: str):
    client.post("/api/v1/auth/logout")
    return client.post("/api/v1/auth/login", json={
        "username": username, "password": password,
    })


def _as(client: TestClient, name: str) -> None:
    assert _login(client, name, f"{name}-password").status_code == 200


def _grant(
    client: TestClient, resource_type: str, resource_key: str, group_id: str,
):
    return client.put("/api/v1/resource-grants", json={
        "resourceType": resource_type,
        "resourceKey": resource_key,
        "groupIds": [group_id],
    })


def test_group_grants_all_resource_kinds(
    env: tuple[TestClient, dict[str, str], str],
) -> None:
    client, _ids, group_id = env
    _as(client, "alice")

    agent = client.post("/api/v1/agents", json={"name": "分组专家"})
    assert agent.status_code == 201, agent.text
    agent_id = str(agent.json()["agentId"])

    connector = client.post("/api/v1/connectors/instances", json={
        "kind": "webhook", "displayName": "分组连接器",
        "config": {"url": "https://example.test/hook"},
    })
    assert connector.status_code == 201, connector.text
    connector_id = str(connector.json()["instanceId"])

    kb = client.post("/api/v1/knowledge-bases", json={"name": "分组知识库"})
    assert kb.status_code == 201, kb.text
    kb_id = str(kb.json()["kbId"])

    pack = client.post("/api/v1/skill-packs", json={"name": "分组技能包"})
    assert pack.status_code == 201, pack.text
    pack_id = str(pack.json()["packId"])

    for kind, key in (
        ("agent", agent_id),
        ("connector", connector_id),
        ("knowledge_base", kb_id),
        ("skill_pack", pack_id),
    ):
        granted = _grant(client, kind, key, group_id)
        assert granted.status_code == 200, granted.text
        assert [item["groupId"] for item in granted.json()["items"]] == [group_id]

    _as(client, "bob")
    assert client.get("/api/v1/groups/options").status_code == 200

    assert agent_id in {
        row["agentId"] for row in client.get("/api/v1/agents").json()["items"]
    }
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 200
    assert client.patch(f"/api/v1/agents/{agent_id}", json={
        "description": "hijacked",
    }).status_code == 404

    assert connector_id in {
        row["instanceId"]
        for row in client.get("/api/v1/connectors/instances").json()["items"]
    }
    assert client.get(
        f"/api/v1/connectors/instances/{connector_id}/tools"
    ).status_code == 200
    assert client.patch(
        f"/api/v1/connectors/instances/{connector_id}",
        json={"displayName": "hijacked"},
    ).status_code == 404

    assert kb_id in {
        row["kbId"] for row in client.get("/api/v1/knowledge-bases").json()["items"]
    }
    assert client.get(f"/api/v1/knowledge-bases/{kb_id}/docs").status_code == 200
    assert client.patch(f"/api/v1/knowledge-bases/{kb_id}", json={
        "name": "hijacked",
    }).status_code == 404

    assert pack_id in {
        row["packId"] for row in client.get("/api/v1/skill-packs").json()["items"]
    }
    assert client.get(f"/api/v1/skill-packs/{pack_id}").status_code == 200
    assert client.patch(f"/api/v1/skill-packs/{pack_id}", json={
        "name": "hijacked",
    }).status_code == 404

    # A granted reader cannot re-grant the resource.
    assert _grant(client, "agent", agent_id, group_id).status_code == 404

    _as(client, "alice")
    revoked = _grant(client, "agent", agent_id, "")
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["items"] == []

    _as(client, "bob")
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 404


def test_group_grants_cover_conversations_and_tasks(
    env: tuple[TestClient, dict[str, str], str],
) -> None:
    client, _ids, group_id = env
    _as(client, "alice")
    thread = client.post("/api/v1/threads", json={"title": "分组会话"})
    assert thread.status_code == 201, thread.text
    thread_id = str(thread.json()["threadId"])
    ticket = client.post("/api/v1/tickets", json={"title": "分组任务"})
    assert ticket.status_code == 201, ticket.text
    ticket_id = str(ticket.json()["ticketId"])

    for kind, key in (("thread", thread_id), ("ticket", ticket_id)):
        granted = _grant(client, kind, key, group_id)
        assert granted.status_code == 200, granted.text
        assert [item["groupId"] for item in granted.json()["items"]] == [group_id]

    _as(client, "bob")
    assert thread_id in {
        row["threadId"] for row in client.get("/api/v1/threads").json()["items"]
    }
    assert client.get(f"/api/v1/threads/{thread_id}/messages").status_code == 200
    assert client.patch(f"/api/v1/threads/{thread_id}", json={
        "title": "hijacked",
    }).status_code == 404
    assert ticket_id in {
        row["ticketId"] for row in client.get("/api/v1/tickets").json()["items"]
    }
    assert client.get(f"/api/v1/tickets/{ticket_id}").status_code == 200
    assert client.patch(f"/api/v1/tickets/{ticket_id}", json={
        "title": "hijacked",
    }).status_code == 404
    assert _grant(client, "ticket", ticket_id, group_id).status_code == 404

    _as(client, "alice")
    for kind, key in (("thread", thread_id), ("ticket", ticket_id)):
        revoked = _grant(client, kind, key, "")
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["items"] == []
    _as(client, "bob")
    assert thread_id not in {
        row["threadId"] for row in client.get("/api/v1/threads").json()["items"]
    }
    assert ticket_id not in {
        row["ticketId"] for row in client.get("/api/v1/tickets").json()["items"]
    }


def test_group_grants_cover_sources_and_cron_jobs(
    env: tuple[TestClient, dict[str, str], str],
) -> None:
    client, _ids, group_id = env
    _as(client, "alice")
    source = client.post("/api/v1/sources", json={
        "name": "分组来源",
        "allowActors": ["external-user"],
        "explicitPatterns": ["/polyopus"],
        "generateSecret": False,
    })
    assert source.status_code == 201, source.text
    source_id = str(source.json()["sourceId"])
    cron = client.post("/api/v1/cron-jobs", json={
        "name": "分组定时任务",
        "schedule": "interval:3600",
        "timezone": "UTC",
        "text": "/polyopus 检查",
    })
    assert cron.status_code == 201, cron.text
    job_id = str(cron.json()["cronJobId"])

    for kind, key in (("source", source_id), ("cron_job", job_id)):
        granted = _grant(client, kind, key, group_id)
        assert granted.status_code == 200, granted.text
        assert [item["groupId"] for item in granted.json()["items"]] == [group_id]

    _as(client, "bob")
    assert source_id in {
        row["sourceId"] for row in client.get("/api/v1/sources").json()["items"]
    }
    assert client.post(f"/api/v1/sources/{source_id}/pause").status_code == 404
    assert job_id in {
        row["cronJobId"] for row in client.get("/api/v1/cron-jobs").json()["items"]
    }
    assert client.get(f"/api/v1/cron-jobs/{job_id}").status_code == 200
    assert client.post(f"/api/v1/cron-jobs/{job_id}/run").status_code == 404
    assert _grant(client, "cron_job", job_id, group_id).status_code == 404

    _as(client, "alice")
    for kind, key in (("source", source_id), ("cron_job", job_id)):
        revoked = _grant(client, kind, key, "")
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["items"] == []
    _as(client, "bob")
    assert source_id not in {
        row["sourceId"] for row in client.get("/api/v1/sources").json()["items"]
    }
    assert job_id not in {
        row["cronJobId"] for row in client.get("/api/v1/cron-jobs").json()["items"]
    }


def test_grant_expiry_diagnostics_summary_and_batch_revoke(
    env: tuple[TestClient, dict[str, str], str],
) -> None:
    client, ids, group_id = env
    _as(client, "alice")
    agent = client.post("/api/v1/agents", json={"name": "治理测试专家"})
    assert agent.status_code == 201, agent.text
    agent_id = str(agent.json()["agentId"])

    past = int(time.time()) - 60
    rejected = client.put("/api/v1/resource-grants", json={
        "resourceType": "agent",
        "resourceKey": agent_id,
        "visibility": "groups",
        "userIds": [ids["charlie"]],
        "groupIds": [group_id],
        "expiresAt": past,
    })
    assert rejected.status_code == 400, rejected.text

    future = int(time.time()) + 3600
    granted = client.put("/api/v1/resource-grants", json={
        "resourceType": "agent",
        "resourceKey": agent_id,
        "visibility": "groups",
        "userIds": [ids["charlie"]],
        "groupIds": [group_id],
        "expiresAt": future,
    })
    assert granted.status_code == 200, granted.text
    items = granted.json()["items"]
    assert len(items) == 2
    assert all(item["expiresAt"] == future and item["expired"] is False for item in items)

    diagnostics = client.get("/api/v1/resource-grants/access", params={
        "resourceType": "agent", "resourceKey": agent_id,
    })
    assert diagnostics.status_code == 200, diagnostics.text
    body = diagnostics.json()
    assert body["ownerId"] == ids["alice"]
    by_user = {item["userId"]: item for item in body["users"]}
    assert by_user[ids["alice"]]["access"] == "owner"
    assert by_user[ids["alice"]]["reasons"][0]["kind"] == "owner"
    assert by_user[ids["bob"]]["access"] == "read"
    assert any(
        reason["kind"] == "group_grant" and reason["groupName"] == "共享组"
        for reason in by_user[ids["bob"]]["reasons"]
    )
    assert by_user[ids["charlie"]]["access"] == "read"
    assert any(
        reason["kind"] == "user_grant"
        for reason in by_user[ids["charlie"]]["reasons"]
    )

    assert _login(client, "admin", PASSWORD).status_code == 200
    summary = client.get("/api/v1/groups/access-summary")
    assert summary.status_code == 200, summary.text
    group_row = next(
        item for item in summary.json()["items"] if item["groupId"] == group_id
    )
    assert group_row["memberCount"] == 1
    assert group_row["grantCount"] == 1
    assert group_row["activeGrantCount"] == 1
    assert group_row["grants"][0]["resourceType"] == "agent"
    assert group_row["grants"][0]["resourceKey"] == agent_id
    assert group_row["grants"][0]["expiresAt"] == future

    # A non-owner member cannot revoke someone else's grant.
    _as(client, "bob")
    denied = client.post("/api/v1/resource-grants/revoke", json={
        "grantIds": [items[0]["grantId"]],
    })
    assert denied.status_code == 404, denied.text

    # Admin governance can batch revoke; the resource drops back to owner-only.
    assert _login(client, "admin", PASSWORD).status_code == 200
    revoked = client.post("/api/v1/resource-grants/revoke", json={
        "grantIds": [item["grantId"] for item in items],
    })
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked"] == 2

    _as(client, "alice")
    after = client.get("/api/v1/resource-grants", params={
        "resourceType": "agent", "resourceKey": agent_id,
    })
    assert after.status_code == 200, after.text
    assert after.json()["visibility"] == "owner"
    assert after.json()["items"] == []

    _as(client, "bob")
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 404


def test_group_grants_validate_group_and_resource(
    env: tuple[TestClient, dict[str, str], str],
) -> None:
    client, _ids, group_id = env
    _as(client, "alice")
    agent = client.post("/api/v1/agents", json={"name": "校验专家"})
    agent_id = str(agent.json()["agentId"])

    assert _grant(client, "agent", agent_id, "grp_missing").status_code == 404
    assert _grant(client, "agent", "ag_missing", group_id).status_code == 404
    assert _grant(client, "unknown", agent_id, group_id).status_code == 400


def test_user_principal_and_visibility_modes(
    env: tuple[TestClient, dict[str, str], str],
) -> None:
    client, ids, group_id = env
    _as(client, "alice")
    agent = client.post("/api/v1/agents", json={"name": "可见性模式专家"})
    assert agent.status_code == 201, agent.text
    agent_id = str(agent.json()["agentId"])

    initial = client.get("/api/v1/resource-grants", params={
        "resourceType": "agent", "resourceKey": agent_id,
    })
    assert initial.status_code == 200, initial.text
    assert initial.json()["visibility"] == "owner"
    assert initial.json()["items"] == []

    granted = client.put("/api/v1/resource-grants", json={
        "resourceType": "agent",
        "resourceKey": agent_id,
        "visibility": "groups",
        "userIds": [ids["charlie"]],
        "groupIds": [],
    })
    assert granted.status_code == 200, granted.text
    assert granted.json()["visibility"] == "groups"
    assert granted.json()["items"][0]["principalType"] == "user"
    assert granted.json()["items"][0]["principalId"] == ids["charlie"]

    _as(client, "charlie")
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 200
    # Bob is in the group, but the group was not granted: membership alone
    # must not expose the resource.
    _as(client, "bob")
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 404

    _as(client, "alice")
    all_users = client.put("/api/v1/resource-grants", json={
        "resourceType": "agent",
        "resourceKey": agent_id,
        "visibility": "all",
        "userIds": [],
        "groupIds": [],
    })
    assert all_users.status_code == 200, all_users.text
    assert all_users.json()["visibility"] == "all"
    assert all_users.json()["items"] == []
    _as(client, "bob")
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 200
    _as(client, "charlie")
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 200

    _as(client, "alice")
    owner_only = client.put("/api/v1/resource-grants", json={
        "resourceType": "agent",
        "resourceKey": agent_id,
        "visibility": "owner",
    })
    assert owner_only.status_code == 200, owner_only.text
    assert owner_only.json()["visibility"] == "owner"
    _as(client, "bob")
    assert client.get(f"/api/v1/agents/{agent_id}").status_code == 404

    _as(client, "alice")
    missing = client.put("/api/v1/resource-grants", json={
        "resourceType": "agent",
        "resourceKey": agent_id,
        "visibility": "groups",
        "userIds": [],
        "groupIds": [],
    })
    assert missing.status_code == 400, missing.text

    principals = client.get("/api/v1/resource-grants/principals")
    assert principals.status_code == 200
    assert ids["charlie"] in {
        row["userId"] for row in principals.json()["users"]
    }
    assert group_id in {
        row["groupId"] for row in principals.json()["groups"]
    }


def test_shared_expert_does_not_expose_owner_private_kb(
    env: tuple[TestClient, dict[str, str], str],
) -> None:
    client, _ids, _group_id = env
    _as(client, "alice")
    kb = client.post("/api/v1/knowledge-bases", json={"name": "Alice 私有绑定"})
    assert kb.status_code == 201, kb.text
    kb_id = str(kb.json()["kbId"])
    agent = client.post("/api/v1/agents", json={"name": "共享能力专家"})
    assert agent.status_code == 201, agent.text
    agent_id = str(agent.json()["agentId"])
    updated = client.patch(f"/api/v1/agents/{agent_id}", json={
        "knowledge": [kb_id],
    })
    assert updated.status_code == 200, updated.text
    shared = client.put("/api/v1/resource-grants", json={
        "resourceType": "agent",
        "resourceKey": agent_id,
        "visibility": "all",
    })
    assert shared.status_code == 200, shared.text

    owner_effective = client.get(f"/api/v1/agents/{agent_id}/effective")
    assert owner_effective.status_code == 200, owner_effective.text
    assert kb_id in owner_effective.json()["knowledge"]

    _as(client, "bob")
    member_effective = client.get(f"/api/v1/agents/{agent_id}/effective")
    assert member_effective.status_code == 200, member_effective.text
    assert kb_id not in member_effective.json()["knowledge"]

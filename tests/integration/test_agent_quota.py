"""CAP-22a: a user's quota to call one expert (scope=user_agent)."""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents import service as agents
from polyopus.domains.channels import service as channels
from polyopus.domains.conversations import service as conversations
from polyopus.domains.intake import service as intake
from polyopus.domains.tickets import service as tickets
from polyopus.domains.usage import quota
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"
PASSWORD = "pw"


@dataclass(frozen=True)
class World:
    db: Path
    conn: sqlite3.Connection
    owner: str
    other: str
    agent_id: str
    owner_thread: str
    other_thread: str


@pytest.fixture()
def world(tmp_path: Path) -> Iterator[World]:
    db = tmp_path / "agent-quota.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    owner = str(conn.execute(
        "SELECT user_id FROM users WHERE is_owner = 1",
    ).fetchone()[0])
    now = int(time.time())
    conn.execute(
        "INSERT INTO users (tenant_id, user_id, username, password_hash, status,"
        " is_owner, created_at, updated_at) VALUES (?, 'us_other', 'other',"
        " 'x', 'active', 0, ?, ?)",
        (TENANT, now, now),
    )
    conn.commit()

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by=owner, name="配额专家",
        model="fake", system_prompt="x", workspace_root=workspace,
    )
    agent_id = str(agent["agentId"])
    agents.publish_agent(
        conn, tenant_id=TENANT, agent_id=agent_id, by=owner,
        workspace_root=workspace,
    )
    owner_thread = conversations.create_thread(
        conn, tenant_id=TENANT, owner_id=owner, title="A 的会话",
        agent_id=agent_id,
    ).thread_id
    other_thread = conversations.create_thread(
        conn, tenant_id=TENANT, owner_id="us_other", title="B 的会话",
        agent_id=agent_id,
    ).thread_id
    try:
        yield World(
            db=db, conn=conn, owner=owner, other="us_other",
            agent_id=agent_id, owner_thread=owner_thread,
            other_thread=other_thread,
        )
    finally:
        conn.close()


def _turn_count(conn: sqlite3.Connection, thread_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM turns WHERE thread_id = ?", (thread_id,),
    ).fetchone()
    assert row is not None
    return int(row[0])


def test_zero_limit_denies_only_that_user_and_expert(world: World) -> None:
    quota.set_limit(
        world.conn, tenant_id=TENANT, scope="user_agent",
        scope_id=world.agent_id, subject_id=world.owner,
        metric="requests", limit_value=0, window="day",
    )
    with pytest.raises(AppError) as denied:
        conversations.post_turn(
            world.conn, EventStore(world.conn), tenant_id=TENANT,
            owner_id=world.owner, thread_id=world.owner_thread, content="hi",
        )
    assert denied.value.code == "EXPERT_ACCESS_DENIED"
    assert denied.value.status() == 403
    assert denied.value.details["quotaScope"] == "user_agent"
    assert denied.value.details["subjectId"] == world.owner
    assert _turn_count(world.conn, world.owner_thread) == 0

    conversations.post_turn(
        world.conn, EventStore(world.conn), tenant_id=TENANT,
        owner_id=world.other, thread_id=world.other_thread, content="hi",
    )
    assert _turn_count(world.conn, world.other_thread) == 1


def test_request_limit_returns_402_with_retry_at(world: World) -> None:
    quota.set_limit(
        world.conn, tenant_id=TENANT, scope="user_agent",
        scope_id=world.agent_id, subject_id=world.owner,
        metric="requests", limit_value=1, window="day",
    )
    conversations.post_turn(
        world.conn, EventStore(world.conn), tenant_id=TENANT,
        owner_id=world.owner, thread_id=world.owner_thread, content="one",
    )
    assert quota.used(
        world.conn, tenant_id=TENANT, scope="user_agent",
        scope_id=world.agent_id, subject_id=world.owner,
        metric="requests", window="day",
    ) == 1
    with pytest.raises(AppError) as exceeded:
        conversations.post_turn(
            world.conn, EventStore(world.conn), tenant_id=TENANT,
            owner_id=world.owner, thread_id=world.owner_thread, content="two",
        )
    assert exceeded.value.code == "QUOTA_EXCEEDED"
    assert exceeded.value.status() == 402
    assert exceeded.value.details["used"] == 1
    assert exceeded.value.details["limit"] == 1
    assert exceeded.value.details["quotaScope"] == "user_agent"
    assert int(exceeded.value.details["retryAt"]) > int(time.time())

    # The other user is unaffected by A's exhausted quota.
    conversations.post_turn(
        world.conn, EventStore(world.conn), tenant_id=TENANT,
        owner_id=world.other, thread_id=world.other_thread, content="fine",
    )


def test_token_usage_is_scoped_by_user_and_expert(world: World) -> None:
    now = int(time.time())
    rows = [
        ("us_a_agent", world.owner, world.agent_id, 60, 40),
        ("us_b_agent", world.other, world.agent_id, 100, 100),
        ("us_a_other_agent", world.owner, "ag_other", 500, 500),
    ]
    for entry_id, user_id, agent_id, input_tokens, output_tokens in rows:
        world.conn.execute(
            "INSERT INTO usage_ledger (tenant_id, entry_id, user_id, agent_id,"
            " model, input_tokens, output_tokens, cost_micros, created_at)"
            " VALUES (?, ?, ?, ?, 'fake', ?, ?, 10, ?)",
            (TENANT, entry_id, user_id, agent_id, input_tokens, output_tokens, now),
        )
    world.conn.commit()

    assert quota.used(
        world.conn, tenant_id=TENANT, scope="user_agent",
        scope_id=world.agent_id, subject_id=world.owner,
        metric="tokens", window="day",
    ) == 100


def test_api_denies_with_403_before_creating_a_turn(world: World) -> None:
    settings = Settings(
        db_path=world.db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        created = client.post("/api/v1/admin/quotas", json={
            "scope": "user_agent", "scopeId": world.agent_id,
            "subjectId": world.owner, "metric": "requests",
            "limit": 0, "window": "day",
        })
        assert created.status_code == 201, created.text
        assert created.json()["subjectId"] == world.owner

        thread = client.post("/api/v1/threads", json={
            "title": "API 配额", "agentId": world.agent_id,
        })
        assert thread.status_code == 201, thread.text
        denied = client.post(
            f"/api/v1/threads/{thread.json()['threadId']}/turns",
            json={"content": "hi"},
        )
    assert denied.status_code == 403, denied.text
    error = denied.json()["error"]
    assert error["code"] == "EXPERT_ACCESS_DENIED"
    assert error["details"]["quotaScope"] == "user_agent"
    assert error["details"]["subjectId"] == world.owner
    conn = m.connect(world.db)
    try:
        assert _turn_count(conn, str(thread.json()["threadId"])) == 0
    finally:
        conn.close()


def test_matrix_lists_and_filters_user_expert_pairs(world: World) -> None:
    quota.set_limit(
        world.conn, tenant_id=TENANT, scope="user_agent",
        scope_id=world.agent_id, subject_id=world.owner,
        metric="requests", limit_value=0, window="day",
    )
    quota.set_limit(
        world.conn, tenant_id=TENANT, scope="user_agent",
        scope_id=world.agent_id, subject_id=world.other,
        metric="requests", limit_value=5, window="day",
    )
    data = quota.matrix(world.conn, TENANT)
    assert data["total"] == 2
    by_user = {row["userId"]: row for row in data["items"]}
    assert by_user[world.owner]["agentName"] == "配额专家"
    assert by_user[world.owner]["limits"]["requests"]["limit"] == 0
    assert by_user[world.other]["limits"]["requests"]["limit"] == 5

    filtered = quota.matrix(world.conn, TENANT, q="other")
    assert [row["userId"] for row in filtered["items"]] == [world.other]
    page = quota.matrix(world.conn, TENANT, limit=1, offset=1)
    assert len(page["items"]) == 1 and page["total"] == 2


def test_matrix_usage_is_batched_across_rows(world: World) -> None:
    quota.set_limit(
        world.conn, tenant_id=TENANT, scope="user_agent",
        scope_id=world.agent_id, subject_id=world.owner,
        metric="requests", limit_value=10, window="day",
    )
    quota.set_limit(
        world.conn, tenant_id=TENANT, scope="user_agent",
        scope_id=world.agent_id, subject_id=world.owner,
        metric="tokens", limit_value=10, window="month",
    )
    quota.set_limit(
        world.conn, tenant_id=TENANT, scope="user_agent",
        scope_id=world.agent_id, subject_id=world.owner,
        metric="cost", limit_value=10, window="day",
    )
    for index in range(6):
        quota.set_limit(
            world.conn, tenant_id=TENANT, scope="user_agent",
            scope_id=world.agent_id, subject_id=f"us_bulk_{index}",
            metric="requests", limit_value=5, window="day",
        )

    class CountingConn:
        def __init__(self, conn: sqlite3.Connection) -> None:
            self.conn = conn
            self.queries: list[str] = []

        def execute(self, sql: str, params: object = ()) -> sqlite3.Cursor:
            self.queries.append(sql)
            return self.conn.execute(sql, params)

    proxy = CountingConn(world.conn)
    data = quota.matrix(proxy, TENANT)  # type: ignore[arg-type]
    assert data["total"] == 7
    owner_row = next(row for row in data["items"] if row["userId"] == world.owner)
    assert owner_row["limits"]["requests"]["used"] == 0
    assert owner_row["limits"]["tokens"]["used"] == 0
    assert len(proxy.queries) <= 8


def test_explain_reports_the_hit_layer_and_retry_at(world: World) -> None:
    quota.set_limit(
        world.conn, tenant_id=TENANT, scope="user_agent",
        scope_id=world.agent_id, subject_id=world.owner,
        metric="requests", limit_value=0, window="day",
    )
    explained = quota.explain(
        world.conn, tenant_id=TENANT, user_id=world.owner,
        agent_id=world.agent_id,
    )
    assert explained["allowed"] is False
    assert explained["code"] == "EXPERT_ACCESS_DENIED"
    assert int(explained["retryAt"]) > int(time.time())
    layer = next(
        item for item in explained["layers"]
        if item["scope"] == "user_agent"
    )
    assert layer["denied"] is True and layer["violated"] is True


def test_batch_set_and_csv_roundtrip(world: World) -> None:
    result = quota.set_limits(world.conn, tenant_id=TENANT, items=[{
        "scope": "user_agent", "scopeId": world.agent_id,
        "subjectId": world.owner, "metric": "requests",
        "limit": 3, "window": "day",
    }, {
        "scope": "user_agent", "scopeId": world.agent_id,
        "subjectId": world.other, "metric": "tokens",
        "limit": 1000, "window": "month",
    }])
    assert result == {"updated": 2, "skipped": 0}

    exported = quota.matrix_csv(world.conn, TENANT)
    assert "userId,username,agentId" in exported["csv"]
    assert world.agent_id in exported["csv"]

    imported = quota.import_csv(
        world.conn, TENANT,
        text=(
            "userId,agentId,metric,limit,window\n"
            f"{world.owner},{world.agent_id},requests,7,day\n"
            "broken-row\n"
        ),
    )
    assert imported == {"updated": 1, "skipped": 1}
    row = world.conn.execute(
        "SELECT limit_value FROM quota_limits WHERE scope = 'user_agent'"
        " AND scope_id = ? AND subject_id = ? AND metric = 'requests'",
        (world.agent_id, world.owner),
    ).fetchone()
    assert row is not None and int(row[0]) == 7


def test_api_quota_matrix_batch_and_explain(world: World) -> None:
    settings = Settings(
        db_path=world.db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        batch = client.post("/api/v1/admin/quotas/batch", json={"items": [{
            "scope": "user_agent", "scopeId": world.agent_id,
            "subjectId": world.owner, "metric": "requests",
            "limit": 0, "window": "day",
        }]})
        assert batch.status_code == 200, batch.text
        assert batch.json() == {"updated": 1, "skipped": 0}

        listed = client.get(
            "/api/v1/admin/quotas/matrix",
            params={"q": world.owner},
        )
        assert listed.status_code == 200, listed.text
        assert listed.json()["total"] == 1
        row = listed.json()["items"][0]
        assert row["agentId"] == world.agent_id
        assert row["limits"]["requests"]["limit"] == 0

        explained = client.get(
            "/api/v1/admin/quotas/explain",
            params={"userId": world.owner, "agentId": world.agent_id},
        )
        assert explained.status_code == 200, explained.text
        assert explained.json()["code"] == "EXPERT_ACCESS_DENIED"

        exported = client.get("/api/v1/admin/quotas/matrix/export")
        assert exported.status_code == 200, exported.text
        assert exported.json()["filename"] == "quota-matrix.csv"


def test_unlinked_channel_actor_is_not_treated_as_the_owner(
    world: World, tmp_path: Path,
) -> None:
    """No linked user means tenant quotas only; never borrow another user."""
    quota.set_limit(
        world.conn, tenant_id=TENANT, scope="user_agent",
        scope_id=world.agent_id, subject_id=world.owner,
        metric="requests", limit_value=0, window="day",
    )
    now = int(time.time())
    world.conn.execute(
        "INSERT INTO channels (channel_id, tenant_id, kind, display_name,"
        " config_json, credential_ref, status, created_by, created_at, updated_at)"
        " VALUES ('ch_q', ?, 'feishu', 'q', '{}', NULL, 'active', ?, ?, ?)",
        (TENANT, world.owner, now, now),
    )
    channels.set_agent_channels(
        world.conn, tenant_id=TENANT, agent_id=world.agent_id,
        channel_ids=["ch_q"], by=world.owner,
    )
    thread = conversations.create_thread(
        world.conn, tenant_id=TENANT, owner_id="system",
        title="通道任务", agent_id=world.agent_id,
    )
    world.conn.execute(
        "INSERT INTO sources (tenant_id, source_id, kind, name, config_json,"
        " status, created_at, updated_at) VALUES (?, 'src_q', 'webhook', 'q',"
        " ?, 'active', ?, ?)",
        (TENANT, json.dumps({"channel_id": "ch_q"}), now, now),
    )
    world.conn.execute(
        "INSERT INTO tickets (tenant_id, ticket_id, title, state, bucket,"
        " source_id, actor_json, strength, policy_version, scope_json,"
        " created_at, updated_at) VALUES (?, 'tk_q', 'q', 'open', 'queued',"
        " 'src_q', ?, 'explicit', 1, '[]', ?, ?)",
        (TENANT, json.dumps({"id": "feishu:unknown"}), now, now),
    )
    tickets.link_thread(world.conn, "tk_q", thread.thread_id)
    world.conn.execute(
        "INSERT INTO subscriptions (tenant_id, subscription_id, ticket_id,"
        " event_thread_id, created_at) VALUES (?, 'sub_q', 'tk_q', 'ci:q', ?)",
        (TENANT, now),
    )
    world.conn.execute(
        "INSERT INTO triggers (tenant_id, trigger_id, source_id, dedupe_key,"
        " thread_key, actor_id, actor_kind, payload_json, disposition,"
        " received_at) VALUES (?, 'trg_q', 'src_q', 'd1', 'ci:q',"
        " 'feishu:unknown', 'user', ?, 'accepted', ?)",
        (TENANT, json.dumps({"text": "再次失败"}), now),
    )
    world.conn.commit()
    source = world.conn.execute(
        "SELECT * FROM sources WHERE source_id = 'src_q'",
    ).fetchone()
    trigger = world.conn.execute(
        "SELECT * FROM triggers WHERE trigger_id = 'trg_q'",
    ).fetchone()
    assert source is not None and trigger is not None

    assert intake.fan_out(
        world.conn, EventStore(world.conn), source, trigger,
    ) == "tk_q"
    assert _turn_count(world.conn, thread.thread_id) == 1

# T-CAP-EXP-08

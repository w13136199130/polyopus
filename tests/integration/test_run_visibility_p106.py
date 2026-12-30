"""P1-06: SSE run/task/plan links, replay and visibility boundaries."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import service as conversations
from polyopus.domains.orchestration import service as orchestration
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events.store import EventStore

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[TestClient, str, str]]:
    db = tmp_path / "p106.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p106-pw")
    owner = str(conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()[0])
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id=owner, title="运行可见性",
    )
    conn.close()
    settings = Settings(
        db_path=db, secret_key="p106-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p106-pw",
        }).status_code == 200
        created = client.post("/api/v1/users", json={
            "username": "bob", "password": "bob-password", "roles": ["member"],
        })
        assert created.status_code == 201, created.text
        yield client, str(thread.thread_id), owner


def _event_frames(text: str) -> list[dict[str, object]]:
    frames: list[dict[str, object]] = []
    for line in text.splitlines():
        if line.startswith("data: "):
            frames.append(json.loads(line[6:]))
    return frames


def test_sse_frames_carry_run_task_plan_links_and_resume_by_seq(
    env: tuple[TestClient, str, str],
) -> None:
    client, thread_id, _owner = env
    conn = m.connect(Path(client.app.state.settings.db_path))
    try:
        store = EventStore(conn)
        store.append(
            thread_id, "subagent.started",
            {"tool_call_id": "tc_1", "task_id": "tc_1", "agent_id": "ag_a"},
            tenant_id="default", run_id="run_a", task_id="tc_1",
            plan_id="pl_a",
        )
        store.append(
            thread_id, "plan.updated",
            {"planId": "pl_a", "revision": 1, "status": "executing"},
            tenant_id="default", plan_id="pl_a",
        )
    finally:
        conn.close()
    first = client.get(f"/api/v1/threads/{thread_id}/events?after_seq=0")
    assert first.status_code == 200, first.text
    assert "id: 1" in first.text and "id: 2" in first.text
    frames = _event_frames(first.text)
    assert frames[0]["runId"] == "run_a"
    assert frames[0]["taskId"] == "tc_1"
    assert frames[0]["planId"] == "pl_a"
    assert frames[1]["planId"] == "pl_a"
    assert frames[1]["type"] == "plan.updated"
    resumed = client.get(
        f"/api/v1/threads/{thread_id}/events?after_seq=0",
        headers={"Last-Event-ID": "1"},
    )
    assert resumed.status_code == 200
    assert "id: 2" in resumed.text
    assert "id: 1" not in resumed.text
    assert len(_event_frames(resumed.text)) == 1

    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.post("/api/v1/auth/login", json={
        "username": "bob", "password": "bob-password",
    }).status_code == 200
    denied = client.get(f"/api/v1/threads/{thread_id}/events?after_seq=0")
    assert denied.status_code == 404


def test_team_events_link_plan_and_delegation_tasks(
    env: tuple[TestClient, str, str],
) -> None:
    client, _thread_id, owner = env
    conn = m.connect(Path(client.app.state.settings.db_path))
    try:
        lead = agents.create_agent(
            conn, tenant_id="default", created_by=owner, name="Lead",
            system_prompt="lead", model="fake",
        )
        member = agents.create_agent(
            conn, tenant_id="default", created_by=owner, name="Member",
            system_prompt="member", model="fake",
        )
        agents.publish_agent(
            conn, tenant_id="default", agent_id=lead["agentId"], by=owner,
        )
        agents.publish_agent(
            conn, tenant_id="default", agent_id=member["agentId"], by=owner,
        )
        team = orchestration.create_team(
            conn, tenant_id="default", created_by=owner, name="可见性团队",
            lead_id=str(lead["agentId"]), member_ids=[str(member["agentId"])],
        )
        started = orchestration.start_team_run(
            conn, EventStore(conn), tenant_id="default",
            team_id=str(team["teamId"]), task="检查", by=owner,
            plan=[{"id": "t1", "memberAgentId": str(member["agentId"]),
                   "task": "检查发布"}],
        )
        room = str(started["roomThreadId"])
        plan_event = conn.execute(
            "SELECT run_id, plan_id, task_id FROM events"
            " WHERE thread_id = ? AND type = 'team.plan' LIMIT 1", (room,),
        ).fetchone()
        assert plan_event is not None
        assert str(plan_event["plan_id"]) == str(started["runId"])
        assert str(plan_event["run_id"]) == str(started["runId"])
    finally:
        conn.close()
    # The room is readable by its owner through the same SSE contract.
    room_id = str(started["roomThreadId"])
    events = client.get(f"/api/v1/threads/{room_id}/events?after_seq=0")
    assert events.status_code == 200, events.text
    assert any(
        frame.get("type") == "team.plan" and frame.get("planId")
        for frame in _event_frames(events.text)
    )

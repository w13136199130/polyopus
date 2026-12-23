"""O-14: team member progress stream, DAG metadata and supervisor launch."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine
from polyopus.workers.delegations_loop import process_once

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "o14-pw"


class _ChildGateway:
    """First round calls fs.read; second round returns a summary."""

    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if len(self.requests) == 1:
            yield gt.ToolCallDelta(
                id="tc_child_read", name="fs_read",
                arguments_json=json.dumps({"path": "notes.txt"}),
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="子结论：notes.txt 已核对")
        yield gt.FinishDelta(reason="stop")


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    db = tmp_path / "o14.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="o14-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield db, client


def _agent(client: TestClient, name: str) -> str:
    response = client.post("/api/v1/agents", json={"name": name})
    assert response.status_code == 201, response.text
    return str(response.json()["agentId"])


def test_team_progress_events_api_dag_and_supervisor_launch(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    lead = _agent(client, "协调者")
    member = _agent(client, "执行者")
    created = client.post("/api/v1/teams", json={
        "name": "O14 发布组", "leadId": lead, "memberIds": [member],
    })
    assert created.status_code == 201, created.text
    team_id = str(created.json()["teamId"])

    plan = [{
        "id": "t1", "memberAgentId": member,
        "task": "检查发布说明", "dependsOn": [], "priority": 3,
    }]
    started = client.post(f"/api/v1/teams/{team_id}/runs", json={
        "task": "发布检查",
        "mode": "supervisor",
        "plan": plan,
        "budget": {"maxTasks": 4, "maxTotalSeconds": 120},
    })
    assert started.status_code == 201, started.text
    run = started.json()
    assert run["mode"] == "supervisor"
    assert run["planner"] == "caller"
    assert run["budget"]["maxTasks"] == 4
    assert run["budget"]["maxTotalSeconds"] == 120
    assert run["plan"]["tasks"][0]["dependsOn"] == []
    assert run["plan"]["tasks"][0]["priority"] == 3
    delegation = run["delegations"][0]
    room = str(run["roomThreadId"])

    conn = m.connect(db)
    store = EventStore(conn)
    try:
        assert process_once(conn)["started"] == 1
        row = conn.execute(
            "SELECT * FROM delegations WHERE delegation_id = ?",
            (delegation["delegationId"],),
        ).fetchone()
        assert row is not None and row["state"] == "running"
        payload = json.loads(str(row["payload_json"]))
        turn_id = str(payload["child_turn_id"])
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / "notes.txt").write_text("alpha\n", encoding="utf-8")
        status = asyncio.run(engine.run_turn(
            conn, store, turn_id, model=_ChildGateway(),
            config=engine.EngineConfig(workspace=workspace),
        ))
        assert status == "completed"
        assert process_once(conn)["finished"] == 1

        rows = conn.execute(
            "SELECT type, payload_json FROM events WHERE thread_id = ?"
            " ORDER BY seq", (room,),
        ).fetchall()
        events = [(str(row["type"]), json.loads(str(row["payload_json"])))
                  for row in rows]
        types = [event_type for event_type, _ in events]
        for expected in (
            "team.plan", "delegation.started", "delegation.progress",
            "delegation.delta", "delegation.tool", "delegation.summary",
            "delegation.ended",
        ):
            assert expected in types, expected

        started_events = [
            payload for event_type, payload in events
            if event_type == "delegation.started"
        ]
        assert started_events[0]["speaker"] == "执行者"
        delta_event = next(
            payload for event_type, payload in events
            if event_type == "delegation.delta"
        )
        assert delta_event["speaker"] == "执行者"
        assert delta_event["delegation_id"] == delegation["delegationId"]
        assert delta_event["parent_run_id"] == run["runId"]
        assert delta_event["room_thread_id"] == room
        tool_events = [
            payload for event_type, payload in events
            if event_type == "delegation.tool"
        ]
        assert any(item["phase"] == "started" for item in tool_events)
        assert any(item["phase"] == "completed" for item in tool_events)
        assert all(item["speaker"] == "执行者" for item in tool_events)
        summary_event = next(
            payload for event_type, payload in events
            if event_type == "delegation.summary"
        )
        assert summary_event["status"] == "completed"
        assert "notes.txt" in str(summary_event["summary"])
        progress_states = [
            payload["state"] for event_type, payload in events
            if event_type == "delegation.progress"
        ]
        assert "running" in progress_states and "ended" in progress_states

        detail = client.get(f"/api/v1/teams/{team_id}")
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert body["latestRun"]["planner"] == "caller"
        assert body["latestRun"]["plan"]["tasks"][0]["id"] == "t1"
        assert body["latestRun"]["budget"]["maxTasks"] == 4
        latest_delegations = body["latestDelegations"]
        assert latest_delegations[0]["taskId"] == "t1"
        assert latest_delegations[0]["state"] == "ended"
        assert latest_delegations[0]["speaker"] == "执行者"
        assert "notes.txt" in str(latest_delegations[0]["result"]["summary"])

        # Room SSE replay exposes the same progress events to the team page.
        replay = client.get(
            f"/api/v1/threads/{room}/events", params={"follow": False},
        )
        assert replay.status_code == 200, replay.text
        assert "delegation.delta" in replay.text
        assert "delegation.summary" in replay.text
        assert "team.plan" in replay.text
    finally:
        conn.close()

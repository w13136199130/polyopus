"""O-06: team result handoff, event-sourced summary, stop/deadline/lease semantics."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.orchestration import service as orchestration
from polyopus.kernel.models.fake import FakeModel
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine
from polyopus.workers.delegations_loop import process_once

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "collab-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    db = tmp_path / "collab.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="collab-secret", access_ttl_seconds=3600,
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


def _team(
    client: TestClient, lead: str, members: list[str], *,
    mode: str | None = None,
) -> str:
    body: dict[str, Any] = {
        "name": f"协作组-{lead[-4:]}-{len(members)}",
        "leadId": lead, "memberIds": members,
    }
    if mode:
        body["mode"] = mode
    response = client.post("/api/v1/teams", json=body)
    assert response.status_code == 201, response.text
    return str(response.json()["teamId"])


def _owner(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT user_id FROM users WHERE is_owner = 1").fetchone()
    assert row is not None
    return str(row[0])


def _row(conn: sqlite3.Connection, delegation_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM delegations WHERE delegation_id = ?", (delegation_id,),
    ).fetchone()
    assert row is not None
    return row


def _run_child_turn(
    conn: sqlite3.Connection, store: EventStore, row: sqlite3.Row,
    workspace: Path, *, status: str | None = None,
) -> str:
    payload = json.loads(str(row["payload_json"]))
    turn_id = str(payload["child_turn_id"])
    if status is not None:
        conn.execute(
            "UPDATE turns SET status = ? WHERE turn_id = ?", (status, turn_id),
        )
        conn.commit()
        return status
    return str(asyncio.run(engine.run_turn(
        conn, store, turn_id, model=FakeModel(),
        config=engine.EngineConfig(
            model_hint="deepseek-flash", workspace=workspace,
        ),
    )))


def _dag_run(
    conn: sqlite3.Connection, store: EventStore, client: TestClient,
    tmp_path: Path, *, budget: dict[str, Any] | None = None,
) -> dict[str, Any]:
    lead = _agent(client, "协调者")
    researcher = _agent(client, "调研员")
    writer = _agent(client, "汇总员")
    team_id = _team(client, lead, [researcher, writer], mode="supervisor")
    plan = [
        {"id": "t1", "memberAgentId": researcher,
         "task": "调研发布要点", "dependsOn": [], "priority": 5},
        {"id": "t2", "memberAgentId": writer,
         "task": "整理结论", "dependsOn": ["t1"], "priority": 1},
    ]
    return orchestration.start_team_run(
        conn, store, tenant_id="default", team_id=team_id,
        task="发布准备总任务", by=_owner(conn), mode="supervisor",
        plan=plan, budget=budget,
    )


def test_downstream_receives_upstream_summary_and_artifacts(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        run = _dag_run(conn, store, client, tmp_path)
        delegations = {item["taskId"]: item for item in run["delegations"]}
        workspace = tmp_path / "ws"
        workspace.mkdir()

        assert process_once(conn)["started"] == 1
        t1_row = _row(conn, delegations["t1"]["delegationId"])
        t1_thread = str(t1_row["child_thread_id"])
        conn.execute(
            "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, turn_id,"
            " run_id, kind, ref, mime, size, sha256, created_at)"
            " VALUES ('ar_up', 'default', ?, '', '', 'report', 'r.txt',"
            " 'text/plain', 3, 'x', ?)",
            (t1_thread, int(time.time())),
        )
        conn.commit()
        assert _run_child_turn(conn, store, t1_row, workspace) == "completed"

        second = process_once(conn)
        assert second["finished"] == 1
        assert second["started"] == 1  # t2 starts after t1 ended

        t1_final = _row(conn, delegations["t1"]["delegationId"])
        payload = json.loads(str(t1_final["payload_json"]))
        result = payload["result"]
        assert result["status"] == "completed"
        assert result["summary"]
        assert any(
            item["artifactId"] == "ar_up" for item in result["artifacts"]
        )
        assert {"facts", "citations", "openIssues"} <= set(result)

        t2_row = _row(conn, delegations["t2"]["delegationId"])
        assert t2_row["state"] == "running"
        t2_thread = str(t2_row["child_thread_id"])
        user_msg = conn.execute(
            "SELECT content FROM messages WHERE thread_id = ? AND role = 'user'"
            " ORDER BY seq LIMIT 1", (t2_thread,),
        ).fetchone()
        assert user_msg is not None
        content = str(user_msg[0])
        assert "【上游任务结果】" in content
        assert "t1" in content
        assert "ar_up" in content
        assert str(result["summary"])[:20] in content
    finally:
        conn.close()


def test_stopped_upstream_cascades_dependency_cancelled(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        run = _dag_run(conn, store, client, tmp_path)
        delegations = {item["taskId"]: item for item in run["delegations"]}
        workspace = tmp_path / "ws"
        workspace.mkdir()
        assert process_once(conn)["started"] == 1

        t1_row = _row(conn, delegations["t1"]["delegationId"])
        # Mark upstream as stopped (same shape stop_team coordinator produces).
        payload = json.loads(str(t1_row["payload_json"]))
        payload["reason"] = "stopped_coordinator"
        conn.execute(
            "UPDATE delegations SET state = 'ended', ended_at = ?,"
            " payload_json = ? WHERE delegation_id = ?",
            (int(time.time()), json.dumps(payload, ensure_ascii=False),
             t1_row["delegation_id"]),
        )
        conn.commit()

        stats = process_once(conn)
        assert stats["started"] == 0  # downstream must not start
        t2_row = _row(conn, delegations["t2"]["delegationId"])
        assert t2_row["state"] == "dead"
        t2_payload = json.loads(str(t2_row["payload_json"]))
        assert t2_payload["reason"] == "dependency_cancelled"
        assert t2_row["child_thread_id"] is None
    finally:
        conn.close()


def test_summary_is_event_sourced_uses_run_task_and_lead(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        run = _dag_run(conn, store, client, tmp_path)
        workspace = tmp_path / "ws"
        workspace.mkdir()
        assert process_once(conn)["started"] == 1
        t1 = run["delegations"][0]
        assert _run_child_turn(
            conn, store, _row(conn, t1["delegationId"]), workspace,
        ) == "completed"
        second = process_once(conn)
        assert second["finished"] == 1 and second["started"] == 1
        t2 = run["delegations"][1]
        assert _run_child_turn(
            conn, store, _row(conn, t2["delegationId"]), workspace,
        ) == "completed"
        third = process_once(conn)
        assert third["finished"] == 1

        room = run["roomThreadId"]
        summary_events = conn.execute(
            "SELECT payload_json FROM events WHERE thread_id = ?"
            " AND type = 'message.completed' AND turn_id IS NULL ORDER BY id",
            (room,),
        ).fetchall()
        assert len(summary_events) == 1
        payload = json.loads(str(summary_events[0][0]))
        text = "".join(
            block.get("text", "")
            for block in payload.get("blocks", [])
            if isinstance(block, dict)
        )
        assert text.startswith("【总结】发布准备总任务")
        assert "调研员" in text
        message = conn.execute(
            "SELECT content FROM messages WHERE message_id = ?",
            (payload["message_id"],),
        ).fetchone()
        assert message is not None and str(message[0]) == text
    finally:
        conn.close()


def test_max_total_seconds_expires_run_and_stops_pending(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        run = _dag_run(
            conn, store, client, tmp_path, budget={"maxTotalSeconds": 1},
        )
        old = int(time.time()) - 60
        conn.execute(
            "UPDATE team_runs SET updated_at = ?, created_at = ? WHERE run_id = ?",
            (old, old, run["runId"]),
        )
        conn.commit()
        stats = process_once(conn)
        assert stats["expired_runs"] == 1
        assert stats["started"] == 0
        states = {
            str(row["task_id"]): str(row["state"])
            for row in conn.execute(
                "SELECT task_id, state FROM delegations WHERE parent_run_id = ?",
                (run["runId"],),
            ).fetchall()
        }
        assert states == {"t1": "dead", "t2": "dead"}
        row = conn.execute(
            "SELECT state FROM team_runs WHERE run_id = ?", (run["runId"],),
        ).fetchone()
        assert row is not None and str(row[0]) == "failed"
    finally:
        conn.close()


def test_expired_running_delegation_is_reclaimed(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        run = _dag_run(conn, store, client, tmp_path)
        workspace = tmp_path / "ws"
        workspace.mkdir()
        process_once(conn)
        t1 = run["delegations"][0]
        row = _row(conn, t1["delegationId"])
        payload = json.loads(str(row["payload_json"]))
        conn.execute(
            "UPDATE delegations SET lease_until = ? WHERE delegation_id = ?",
            (int(time.time()) - 10, t1["delegationId"]),
        )
        conn.commit()
        stats = process_once(conn)
        assert stats["reclaimed"] == 1
        row = _row(conn, t1["delegationId"])
        assert row["state"] == "dead"
        assert json.loads(str(row["payload_json"]))["reason"] == "lease_expired"
        turn = conn.execute(
            "SELECT status FROM turns WHERE turn_id = ?",
            (str(payload["child_turn_id"]),),
        ).fetchone()
        assert turn is not None and str(turn[0]) in (
            "cancel_requested", "cancelled",
        )
    finally:
        conn.close()


def test_observe_running_not_starved_by_active_rows(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        lead = _agent(client, "观察协调")
        members = [_agent(client, f"观察成员{i}") for i in range(3)]
        team_id = _team(client, lead, members, mode="supervisor")
        plan = [
            {"id": f"t{i}", "memberAgentId": members[i % 3], "task": f"任务{i}"}
            for i in range(25)
        ]
        run = orchestration.start_team_run(
            conn, store, tenant_id="default", team_id=team_id,
            task="公平观察", by=_owner(conn), mode="supervisor", plan=plan,
            budget={"maxTasks": 32},
        )
        started = 0
        for _ in range(5):
            started += process_once(conn)["started"]
        assert started == 25
        # Set child turns: first 20 active, last 5 completed.
        rows = conn.execute(
            "SELECT delegation_id, payload_json, child_thread_id FROM delegations"
            " WHERE parent_run_id = ? ORDER BY id", (run["runId"],),
        ).fetchall()
        for index, row in enumerate(rows):
            payload = json.loads(str(row["payload_json"]))
            turn_id = str(payload.get("child_turn_id") or "")
            assert turn_id
            conn.execute(
                "UPDATE turns SET status = ? WHERE turn_id = ?",
                ("running" if index < 20 else "completed", turn_id),
            )
        conn.commit()
        finished = orchestration.observe_running(conn, store, limit=20)
        assert finished == 5  # terminal rows are not hidden behind active ones
    finally:
        conn.close()


def test_claim_pending_tenant_filter_and_cursor(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        run = _dag_run(conn, store, client, tmp_path)
        first, second = run["delegations"]
        conn.execute(
            "UPDATE delegations SET tenant_id = 'other' WHERE delegation_id = ?",
            (second["delegationId"],),
        )
        conn.commit()
        # default tenant claims only its own row
        claimed = orchestration.claim_pending(
            conn, limit=5, store=store, tenant_id="default",
        )
        assert [str(row["delegation_id"]) for row in claimed] == [
            first["delegationId"],
        ]
        # pagination cursor skips earlier rows
        conn.execute(
            "UPDATE delegations SET state = 'pending' WHERE delegation_id = ?",
            (first["delegationId"],),
        )
        conn.commit()
        paged = orchestration.claim_pending(
            conn, limit=5, store=store, tenant_id="default", after_id=999999,
        )
        assert paged == []
    finally:
        conn.close()

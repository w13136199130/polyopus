"""LV4-01 / D-08: supervisor planning, dependency DAGs, fallback and budgets."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.orchestration import service as orchestration
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.models.fake import FakeModel
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine
from polyopus.workers.delegations_loop import process_once

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "supervisor-pw"


class _Planner:
    """Fake lead model returning scripted plan responses."""

    model = "test-planner"

    def __init__(
        self, responses: list[str] | None = None,
        *, usage_tokens: int = 20, fail: bool = False,
    ) -> None:
        self.responses = list(responses or [])
        self.usage_tokens = usage_tokens
        self.fail = fail
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(
        self, req: gt.ModelRequest,
    ) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if self.fail:
            raise RuntimeError("planner offline")
        text = self.responses.pop(0) if self.responses else "{}"
        yield gt.TextDelta(text=text)
        yield gt.UsageDelta(
            input_tokens=max(1, self.usage_tokens // 2),
            output_tokens=max(1, self.usage_tokens - self.usage_tokens // 2),
        )
        yield gt.FinishDelta(reason="stop")


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    db = tmp_path / "supervisor.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="supervisor-secret", access_ttl_seconds=3600,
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
        "name": f"监督组-{lead[-4:]}-{len(members)}",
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


def _run_child_turn(
    conn: sqlite3.Connection, store: EventStore, delegation_id: str,
    workspace: Path,
) -> str:
    row = conn.execute(
        "SELECT * FROM delegations WHERE delegation_id = ?", (delegation_id,),
    ).fetchone()
    assert row is not None
    payload = json.loads(str(row["payload_json"]))
    turn_id = str(payload["child_turn_id"])
    return str(asyncio.run(engine.run_turn(
        conn, store, turn_id, model=FakeModel(),
        config=engine.EngineConfig(model_hint="deepseek-flash", workspace=workspace),
    )))


def test_single_member_supervisor_plan_persists_and_completes(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    lead = _agent(client, "协调者")
    member = _agent(client, "执行者")
    team_id = _team(client, lead, [member])
    plan_json = json.dumps({
        "summary": "单成员执行",
        "tasks": [
            {"id": "t1", "memberAgentId": member,
             "task": "整理发布要点", "dependsOn": [], "priority": 2},
        ],
    }, ensure_ascii=False)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        run = orchestration.start_team_run(
            conn, store, tenant_id="default", team_id=team_id,
            task="整理发布要点", by=_owner(conn), mode="supervisor",
            planner_gateway=_Planner([plan_json]),
        )
        assert run["mode"] == "supervisor"
        assert run["planner"] == "lead"
        assert run["fallbackReason"] == ""
        assert run["plan"]["summary"] == "单成员执行"
        assert run["plan"]["usage"]["tokens"] == 20
        assert len(run["delegations"]) == 1
        delegation = run["delegations"][0]
        assert delegation["taskId"] == "t1"
        assert delegation["dependsOn"] == []
        assert delegation["priority"] == 2

        run_row = conn.execute(
            "SELECT * FROM team_runs WHERE run_id = ?", (run["runId"],),
        ).fetchone()
        assert run_row is not None
        assert run_row["state"] == "planned"
        assert run_row["planner"] == "lead"
        stored_plan = json.loads(str(run_row["plan_json"]))
        assert stored_plan["tasks"][0]["task"] == "整理发布要点"
        assert json.loads(str(run_row["budget_json"]))["maxTasks"] == 8
        drow = conn.execute(
            "SELECT task_id, depends_on_json, priority FROM delegations"
            " WHERE delegation_id = ?", (delegation["delegationId"],),
        ).fetchone()
        assert drow is not None
        assert drow["task_id"] == "t1"
        assert json.loads(str(drow["depends_on_json"])) == []
        assert int(drow["priority"]) == 2

        workspace = tmp_path / "ws-single"
        first = process_once(conn)
        assert first["started"] == 1
        assert _run_child_turn(conn, store, delegation["delegationId"], workspace)
        second = process_once(conn)
        assert second["finished"] == 1

        final_row = conn.execute(
            "SELECT * FROM delegations WHERE delegation_id = ?",
            (delegation["delegationId"],),
        ).fetchone()
        assert final_row is not None and final_row["state"] == "ended"
        run_final = conn.execute(
            "SELECT state, ended_at FROM team_runs WHERE run_id = ?",
            (run["runId"],),
        ).fetchone()
        assert run_final is not None
        assert run_final["state"] == "completed"
        assert run_final["ended_at"] is not None
        event_types = [
            str(row[0]) for row in conn.execute(
                "SELECT type FROM events WHERE thread_id = ? ORDER BY seq",
                (run["roomThreadId"],),
            ).fetchall()
        ]
        assert "team.plan" in event_types
        assert "delegation.started" in event_types
        assert "delegation.ended" in event_types
        summary = conn.execute(
            "SELECT content FROM messages WHERE thread_id = ? AND role = 'assistant'"
            " AND turn_id IS NULL ORDER BY seq DESC LIMIT 1",
            (run["roomThreadId"],),
        ).fetchone()
        assert summary is not None and str(summary[0]).startswith("【总结】")
    finally:
        conn.close()


def test_dependency_graph_runs_root_then_dependent(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    lead = _agent(client, "总协调")
    researcher = _agent(client, "调研员")
    writer = _agent(client, "汇总员")
    team_id = _team(client, lead, [researcher, writer])
    plan_json = json.dumps({
        "summary": "先调研后汇总",
        "tasks": [
            {"id": "t1", "memberAgentId": researcher,
             "task": "调研发布要点", "dependsOn": [], "priority": 5},
            {"id": "t2", "memberAgentId": writer,
             "task": "根据调研整理结论", "dependsOn": ["t1"], "priority": 1},
        ],
    }, ensure_ascii=False)
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        run = orchestration.start_team_run(
            conn, store, tenant_id="default", team_id=team_id,
            task="发布准备", by=_owner(conn), mode="supervisor",
            planner_gateway=_Planner([plan_json]),
        )
        delegations = {item["taskId"]: item for item in run["delegations"]}
        assert delegations["t2"]["dependsOn"] == ["t1"]
        workspace = tmp_path / "ws-deps"

        first = process_once(conn)
        assert first["started"] == 1
        states = {
            str(row["task_id"]): str(row["state"])
            for row in conn.execute(
                "SELECT task_id, state FROM delegations WHERE parent_run_id = ?",
                (run["runId"],),
            ).fetchall()
        }
        assert states == {"t1": "running", "t2": "pending"}
        assert _run_child_turn(
            conn, store, delegations["t1"]["delegationId"], workspace,
        )

        second = process_once(conn)
        assert second["finished"] == 1
        assert second["started"] == 1
        states = {
            str(row["task_id"]): str(row["state"])
            for row in conn.execute(
                "SELECT task_id, state FROM delegations WHERE parent_run_id = ?",
                (run["runId"],),
            ).fetchall()
        }
        assert states == {"t1": "ended", "t2": "running"}
        # Summary is withheld until every task is terminal.
        early_summary = conn.execute(
            "SELECT 1 FROM messages WHERE thread_id = ? AND role = 'assistant'"
            " AND turn_id IS NULL", (run["roomThreadId"],),
        ).fetchone()
        assert early_summary is None

        assert _run_child_turn(
            conn, store, delegations["t2"]["delegationId"], workspace,
        )
        third = process_once(conn)
        assert third["finished"] == 1
        final = conn.execute(
            "SELECT state FROM team_runs WHERE run_id = ?", (run["runId"],),
        ).fetchone()
        assert final is not None and final["state"] == "completed"
        summary = conn.execute(
            "SELECT content FROM messages WHERE thread_id = ? AND role = 'assistant'"
            " AND turn_id IS NULL ORDER BY seq DESC LIMIT 1",
            (run["roomThreadId"],),
        ).fetchone()
        assert summary is not None
        assert "调研员" in str(summary[0]) and "汇总员" in str(summary[0])
    finally:
        conn.close()


def test_planning_failure_degrades_to_deterministic_fallback(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    lead = _agent(client, "失败协调")
    first = _agent(client, "成员甲")
    second = _agent(client, "成员乙")
    team_id = _team(client, lead, [first, second])
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        run = orchestration.start_team_run(
            conn, store, tenant_id="default", team_id=team_id,
            task="并行梳理", by=_owner(conn), mode="supervisor",
            planner_gateway=_Planner(
                ["not-json", "still not json"],
                usage_tokens=40,
            ),
        )
        assert run["mode"] == "supervisor"
        assert run["planner"] == "fallback"
        assert run["fallbackReason"] == "planner_invalid_plan"
        assert [item["memberAgentId"] for item in run["delegations"]] == [
            first, second,
        ]
        assert all(item["task"] == "并行梳理" for item in run["delegations"])
        assert run["plan"]["usage"]["rounds"] == 2
        assert run["plan"]["usage"]["tokens"] == 80

        workspace = tmp_path / "ws-fallback"
        first_pass = process_once(conn)
        assert first_pass["started"] == 2
        for item in run["delegations"]:
            assert _run_child_turn(
                conn, store, item["delegationId"], workspace,
            )
        done = process_once(conn)
        assert done["finished"] == 2
        final = conn.execute(
            "SELECT state, planner, fallback_reason FROM team_runs"
            " WHERE run_id = ?", (run["runId"],),
        ).fetchone()
        assert final is not None
        assert final["state"] == "degraded"
        assert final["planner"] == "fallback"
        assert final["fallback_reason"] == "planner_invalid_plan"
    finally:
        conn.close()


def test_task_limit_token_budget_dependency_failure_and_retry(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    lead = _agent(client, "预算协调")
    first = _agent(client, "预算甲")
    second = _agent(client, "预算乙")
    team_id = _team(client, lead, [first, second])
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        too_many = json.dumps({"tasks": [
            {"id": f"t{i}", "memberAgentId": first, "task": f"任务{i}"}
            for i in range(1, 4)
        ]})
        limited = orchestration.start_team_run(
            conn, store, tenant_id="default", team_id=team_id,
            task="超限计划", by=_owner(conn), mode="supervisor",
            budget={"maxTasks": 2},
            planner_gateway=_Planner([too_many, too_many]),
        )
        assert limited["planner"] == "fallback"
        assert limited["fallbackReason"] == "planner_invalid_plan"
        assert len(limited["delegations"]) == 2

        budgeted = orchestration.start_team_run(
            conn, store, tenant_id="default", team_id=team_id,
            task="token 超限", by=_owner(conn), mode="supervisor",
            budget={"maxPlannerTokens": 5},
            planner_gateway=_Planner([json.dumps({"tasks": [
                {"id": "t1", "memberAgentId": first, "task": "x"},
            ]})], usage_tokens=50),
        )
        assert budgeted["planner"] == "fallback"
        assert budgeted["fallbackReason"] == "planner_budget_exceeded"
        # Close the earlier fallback runs so this test only drives the new DAG.
        conn.execute(
            "UPDATE delegations SET state = 'ended', ended_at = 1"
            " WHERE parent_run_id IN (?, ?)",
            (limited["runId"], budgeted["runId"]),
        )
        conn.commit()

        plan_json = json.dumps({"tasks": [
            {"id": "t1", "memberAgentId": first, "task": "前置任务"},
            {"id": "t2", "memberAgentId": second, "task": "后续任务",
             "dependsOn": ["t1"]},
        ]})
        run = orchestration.start_team_run(
            conn, store, tenant_id="default", team_id=team_id,
            task="失败传播", by=_owner(conn), mode="supervisor",
            planner_gateway=_Planner([plan_json]),
        )
        delegations = {item["taskId"]: item for item in run["delegations"]}
        assert process_once(conn)["started"] == 1
        root_row = conn.execute(
            "SELECT payload_json FROM delegations WHERE delegation_id = ?",
            (delegations["t1"]["delegationId"],),
        ).fetchone()
        assert root_row is not None
        root_turn = str(json.loads(str(root_row["payload_json"]))["child_turn_id"])
        conn.execute(
            "UPDATE turns SET status = 'failed' WHERE turn_id = ?", (root_turn,),
        )
        conn.commit()
        process_once(conn)
        reasons = {
            str(row["task_id"]): (
                str(row["state"]),
                str(json.loads(str(row["payload_json"])).get("reason") or ""),
            )
            for row in conn.execute(
                "SELECT task_id, state, payload_json FROM delegations"
                " WHERE parent_run_id = ?", (run["runId"],),
            ).fetchall()
        }
        assert reasons["t1"] == ("dead", "turn_failed")
        assert reasons["t2"] == ("dead", "dependency_failed")
        failed_run = conn.execute(
            "SELECT state FROM team_runs WHERE run_id = ?", (run["runId"],),
        ).fetchone()
        assert failed_run is not None and failed_run["state"] == "failed"

        retried = orchestration.retry_delegation(
            conn, tenant_id="default",
            delegation_id=delegations["t1"]["delegationId"],
        )
        assert retried["state"] == "pending"
        dependent = conn.execute(
            "SELECT state, payload_json FROM delegations WHERE delegation_id = ?",
            (delegations["t2"]["delegationId"],),
        ).fetchone()
        assert dependent is not None
        assert dependent["state"] == "pending"
        assert "reason" not in json.loads(str(dependent["payload_json"]))
        reopened = conn.execute(
            "SELECT state, ended_at FROM team_runs WHERE run_id = ?",
            (run["runId"],),
        ).fetchone()
        assert reopened is not None and reopened["state"] == "planned"
        assert reopened["ended_at"] is None
        # Only the root restarts; the dependent still waits for it.
        assert process_once(conn)["started"] == 1
    finally:
        conn.close()


def test_stale_planning_run_recovers_deterministically(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    lead = _agent(client, "恢复协调")
    member = _agent(client, "恢复成员")
    team_id = _team(client, lead, [member])
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        run = orchestration.start_team_run(
            conn, store, tenant_id="default", team_id=team_id,
            task="崩溃恢复", by=_owner(conn), mode="supervisor",
            budget={"maxPlanningRounds": 0},
        )
        conn.execute(
            "UPDATE team_runs SET state = 'planning', ended_at = NULL,"
            " plan_json = '{}', created_at = 1, updated_at = 1 WHERE run_id = ?",
            (run["runId"],),
        )
        conn.execute(
            "DELETE FROM delegations WHERE parent_run_id = ?", (run["runId"],),
        )
        conn.commit()
        recovered = orchestration.recover_stale_runs(
            conn, store, tenant_id="default", stale_seconds=0,
        )
        assert len(recovered) == 1
        assert recovered[0]["run"]["state"] == "planned"
        assert recovered[0]["run"]["planner"] == "fallback"
        assert recovered[0]["run"]["fallbackReason"] == "recovered_stale_planning"
        assert len(recovered[0]["delegations"]) == 1
        task_id = recovered[0]["delegations"][0]["id"]
        first = process_once(conn)
        assert first["started"] == 1
        row = conn.execute(
            "SELECT id FROM delegations WHERE delegation_id = ?", (task_id,),
        ).fetchone()
        assert row is not None
    finally:
        conn.close()


def test_supervisor_api_mode_budget_and_fallback(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    lead = _agent(client, "接口协调")
    member = _agent(client, "接口成员")
    team_id = _team(client, lead, [member], mode="supervisor")
    detail = client.get(f"/api/v1/teams/{team_id}")
    assert detail.status_code == 200
    assert detail.json()["mode"] == "supervisor"
    assert detail.json()["planner"] == "lead"

    response = client.post(f"/api/v1/teams/{team_id}/runs", json={
        "task": "规划器关闭时降级",
        "mode": "supervisor",
        "budget": {"maxPlanningRounds": 0},
    })
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["mode"] == "supervisor"
    assert body["planner"] == "fallback"
    assert body["fallbackReason"] == "planner_disabled"
    assert body["runId"].startswith("rn_")
    assert len(body["delegations"]) == 1

    conn = m.connect(db)
    try:
        conn.execute(
            "UPDATE delegations SET state = 'ended', ended_at = 1"
            " WHERE parent_run_id = ?", (body["runId"],),
        )
        conn.commit()
    finally:
        conn.close()
    # Latest run metadata is surfaced on the team detail endpoint.
    latest = client.get(f"/api/v1/teams/{team_id}").json()["latestRun"]
    assert latest["id"] == body["runId"]
    assert latest["planner"] == "fallback"
    assert latest["fallbackReason"] == "planner_disabled"
    assert latest["plan"]["tasks"][0]["memberAgentId"] == member

    bad = client.post(f"/api/v1/teams/{team_id}/runs", json={
        "task": "非法模式", "mode": "unknown",
    })
    assert bad.status_code == 400
    patched = client.patch(f"/api/v1/teams/{team_id}", json={"mode": "parallel_fanout"})
    assert patched.status_code == 200
    assert patched.json()["mode"] == "parallel_fanout"


def test_manual_plan_rejects_dependency_cycle_and_unknown_dep(
    env: tuple[Path, TestClient],
) -> None:
    _db, client = env
    lead = _agent(client, "校验协调")
    member = _agent(client, "校验成员")
    team_id = _team(client, lead, [member])
    cyclic = client.post(f"/api/v1/teams/{team_id}/runs", json={
        "task": "循环依赖",
        "plan": [
            {"id": "t1", "memberAgentId": member, "task": "甲",
             "dependsOn": ["t2"]},
            {"id": "t2", "memberAgentId": member, "task": "乙",
             "dependsOn": ["t1"]},
        ],
    })
    assert cyclic.status_code == 400, cyclic.text
    assert "cycle" in cyclic.text
    unknown = client.post(f"/api/v1/teams/{team_id}/runs", json={
        "task": "未知依赖",
        "plan": [
            {"id": "t1", "memberAgentId": member, "task": "甲",
             "dependsOn": ["missing"]},
        ],
    })
    assert unknown.status_code == 400, unknown.text
    assert "unknown task" in unknown.text


def test_supervised_high_risk_write_still_requires_approval(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    lead = _agent(client, "审批协调")
    member = _agent(client, "审批成员")
    team_id = _team(client, lead, [member])
    plan_json = json.dumps({"tasks": [
        {"id": "t1", "memberAgentId": member, "task": "写文件 report.txt"},
    ]})
    conn = m.connect(db)
    store = EventStore(conn)
    try:
        run = orchestration.start_team_run(
            conn, store, tenant_id="default", team_id=team_id,
            task="写文件 report.txt", by=_owner(conn), mode="supervisor",
            planner_gateway=_Planner([plan_json]),
        )
        assert process_once(conn)["started"] == 1
        workspace = tmp_path / "ws-approval"
        status = _run_child_turn(
            conn, store, run["delegations"][0]["delegationId"], workspace,
        )
        assert status == "waiting_approval"
        # The delegation stays running; it is not silently marked done.
        assert process_once(conn)["finished"] == 0
        row = conn.execute(
            "SELECT state FROM delegations WHERE delegation_id = ?",
            (run["delegations"][0]["delegationId"],),
        ).fetchone()
        assert row is not None and row["state"] == "running"
        approvals = conn.execute(
            "SELECT COUNT(*) FROM approvals WHERE tenant_id = 'default'"
        ).fetchone()
        assert approvals is not None and int(approvals[0]) >= 1
    finally:
        conn.close()

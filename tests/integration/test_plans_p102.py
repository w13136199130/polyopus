"""P1-02: structured Plan mode, revision confirmation and task execution."""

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
from polyopus.domains.agents.models import Registry
from polyopus.domains.conversations import service as conversations
from polyopus.domains.plans import service as plans
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "p102-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient]]:
    db = tmp_path / "p102.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, secret_key="p102-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert _login(client, "admin", PASSWORD).status_code == 200
        created = client.post("/api/v1/users", json={
            "username": "bob", "password": "bob-password",
            "roles": ["member"],
        })
        assert created.status_code == 201, created.text
        yield db, client


def _login(client: TestClient, username: str, password: str):
    client.post("/api/v1/auth/logout")
    return client.post("/api/v1/auth/login", json={
        "username": username, "password": password,
    })


def _admin_id(conn: sqlite3.Connection) -> str:
    row = conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()
    assert row is not None
    return str(row[0])


def _thread(client: TestClient, title: str = "P1-02") -> str:
    response = client.post("/api/v1/threads", json={"title": title})
    assert response.status_code == 201, response.text
    return str(response.json()["threadId"])


def _payload(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "title": "发布检查计划",
        "summary": "先检查发布说明，再整理结果。",
        "budget": {"maxTotalSeconds": 120},
        "tasks": [
            {
                "id": "t1",
                "task": "检查发布说明",
                "dependsOn": [],
                "assignee": "lead",
                "acceptance": ["引用具体文件行号"],
                "budget": {"maxSeconds": 60},
                "expectedArtifacts": ["release-check.md"],
            },
            {
                "id": "t2",
                "task": "整理检查结果",
                "dependsOn": ["t1"],
            },
        ],
    }
    body.update(overrides)
    return body


def _submit(client: TestClient, thread_id: str, **overrides: Any) -> dict[str, Any]:
    response = client.post(
        f"/api/v1/threads/{thread_id}/plans", json=_payload(**overrides),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _execute(
    client: TestClient, plan_id: str, revision: int,
) -> tuple[int, dict[str, Any]]:
    response = client.post(
        f"/api/v1/plans/{plan_id}/execute", json={"revision": revision},
    )
    return response.status_code, response.json()


class EchoModel:
    def __init__(self, text: str) -> None:
        self.text = text

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        yield gt.TextDelta(text=self.text)
        yield gt.UsageDelta(input_tokens=5, output_tokens=3)
        yield gt.FinishDelta(reason="stop")


class SubmitPlanModel:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if not any(message.role == "tool" for message in req.messages):
            yield gt.ToolCallDelta(
                id="tc_plan_submit", name="plan_submit",
                arguments_json=json.dumps(self.payload, ensure_ascii=False),
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="计划已提交，等待用户确认。")
        yield gt.FinishDelta(reason="stop")


class ToolCallModel:
    def __init__(self, name: str, arguments: dict[str, Any], call_id: str) -> None:
        self.name = name
        self.arguments = arguments
        self.call_id = call_id

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        if not any(message.role == "tool" for message in req.messages):
            yield gt.ToolCallDelta(
                id=self.call_id, name=self.name,
                arguments_json=json.dumps(self.arguments, ensure_ascii=False),
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="已停止。")
        yield gt.FinishDelta(reason="stop")


def _run(
    conn: sqlite3.Connection,
    turn_id: str,
    model: Any,
    workspace: Path,
) -> str:
    return asyncio.run(engine.run_turn(
        conn, EventStore(conn), turn_id, owner="p102-test",
        model=model,
        registry=Registry(conn, env_base_url="", env_api_key="", env_model=""),
        config=engine.EngineConfig(
            workspace=workspace, workspace_scoped=True,
        ),
    ))


def _advance(conn: sqlite3.Connection, turn_id: str) -> None:
    row = conn.execute(
        "SELECT tenant_id FROM turns WHERE turn_id = ?", (turn_id,),
    ).fetchone()
    assert row is not None
    plans.advance_after_turn(
        conn, EventStore(conn), tenant_id=str(row[0]), turn_id=turn_id,
    )


def _plan(
    client: TestClient, plan_id: str, revision: int | None = None,
) -> dict[str, Any]:
    params = {"revision": revision} if revision is not None else None
    response = client.get(f"/api/v1/plans/{plan_id}", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _task(plan: dict[str, Any], task_id: str) -> dict[str, Any]:
    return next(task for task in plan["tasks"] if task["taskId"] == task_id)


def test_plan_mode_uses_readonly_tools_and_plan_submit(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    workspace = tmp_path / "ws"
    workspace.mkdir()
    thread_id = _thread(client, "计划模式")
    conn = m.connect(db)
    try:
        owner = _admin_id(conn)
        store = EventStore(conn)
        # Plan mode denies writes even when the model tries one.
        blocked_turn, _ = conversations.post_turn(
            conn, store, tenant_id="default", owner_id=owner,
            thread_id=thread_id, content="写入一个文件", mode="plan",
        )
        result = _run(
            conn, blocked_turn,
            ToolCallModel(
                "fs_write", {"path": "blocked.txt", "content": "x"}, "tc_blocked",
            ),
            workspace,
        )
        assert result == "completed"
        assert not (workspace / "blocked.txt").exists()
        denied_rows = conn.execute(
            "SELECT payload_json FROM events WHERE turn_id = ?"
            " AND type = 'tool.failed'", (blocked_turn,),
        ).fetchall()
        denied_codes = {
            str(json.loads(str(row["payload_json"])).get("code") or "")
            for row in denied_rows
        }
        assert denied_codes & {"tool_not_found", "policy_denied", "tool_disabled"}

        # Plan mode can submit a structured plan to the server.
        submitted_turn, _ = conversations.post_turn(
            conn, store, tenant_id="default", owner_id=owner,
            thread_id=thread_id, content="请给出发布检查计划", mode="plan",
        )
        submit_model = SubmitPlanModel(_payload())
        result = _run(conn, submitted_turn, submit_model, workspace)
        assert result == "completed"
        tool_names = {tool.name for tool in submit_model.requests[0].tools}
        assert "plan.submit" in tool_names
        assert "fs.write" not in tool_names
        assert "web.search" not in tool_names
        assert "subagent.delegate" not in tool_names

        listed = client.get(f"/api/v1/threads/{thread_id}/plans")
        assert listed.status_code == 200, listed.text
        items = listed.json()["items"]
        assert len(items) == 1
        plan = items[0]
        assert plan["revision"] == 1
        assert plan["status"] == "pending_confirmation"
        assert plan["sourceTurnId"] == submitted_turn
        task = _task(plan, "t1")
        assert task["status"] == "pending"
        assert task["deps"] == []
        assert task["assignee"] == "lead"
        assert task["acceptance"] == ["引用具体文件行号"]
        assert task["budget"] == {"maxSeconds": 60}
        assert task["expectedArtifacts"] == ["release-check.md"]
        assert _task(plan, "t2")["deps"] == ["t1"]
        # Unconfirmed plans created no Act execution turns.
        assert conn.execute(
            "SELECT count(*) FROM turns WHERE plan_id = ?",
            (plan["planId"],),
        ).fetchone()[0] == 0
        event = conn.execute(
            "SELECT plan_id, payload_json FROM events"
            " WHERE type = 'plan.updated' ORDER BY seq DESC LIMIT 1",
        ).fetchone()
        assert event is not None and str(event["plan_id"]) == plan["planId"]
        assert "pending_confirmation" in str(event["payload_json"])
        # The plan-mode turn itself is not an execution turn.
        row = conn.execute(
            "SELECT plan_id, plan_task_id FROM turns WHERE turn_id = ?",
            (submitted_turn,),
        ).fetchone()
        assert row is not None and row["plan_id"] is None
    finally:
        conn.close()


def test_plan_execute_advances_tasks_from_real_turns(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    workspace = tmp_path / "ws"
    workspace.mkdir()
    thread_id = _thread(client, "执行计划")
    plan = _submit(client, thread_id)
    plan_id = plan["planId"]
    assert _execute(client, plan_id, 2)[0] == 409
    assert client.get(f"/api/v1/threads/{thread_id}/plans").json()[
        "items"
    ][0]["executions"] == []

    status, started = _execute(client, plan_id, 1)
    assert status == 200, started
    execution_id = started["execution"]["executionId"]
    assert started["execution"]["status"] == "running"
    running = _plan(client, plan_id)
    assert _task(running, "t1")["status"] == "running"
    assert _task(running, "t2")["status"] == "pending"
    t1_turn = _task(running, "t1")["turnId"]
    assert t1_turn
    conn = m.connect(db)
    try:
        assert conn.execute(
            "SELECT count(*) FROM turns WHERE plan_id = ?", (plan_id,),
        ).fetchone()[0] == 1
        # Calling execute again for the same revision is idempotent.
        status, again = _execute(client, plan_id, 1)
        assert status == 200
        assert again["execution"]["executionId"] == execution_id
        assert conn.execute(
            "SELECT count(*) FROM turns WHERE plan_id = ?", (plan_id,),
        ).fetchone()[0] == 1
        row = conn.execute(
            "SELECT mode, plan_task_id, plan_revision FROM turns"
            " WHERE turn_id = ?", (t1_turn,),
        ).fetchone()
        assert row is not None
        assert str(row["mode"]) == "act"
        assert str(row["plan_task_id"]) == "t1"
        assert int(row["plan_revision"]) == 1

        # Real turn completion marks t1 done and schedules dependent t2.
        assert _run(conn, t1_turn, EchoModel("任务 t1 完成"), workspace) == "completed"
        _advance(conn, t1_turn)
        middle = _plan(client, plan_id)
        done = _task(middle, "t1")
        assert done["status"] == "done"
        assert done["result"]["summary"] == "任务 t1 完成"
        assert done["runId"]
        assert done["usage"]["inputTokens"] == 5
        assert done["usage"]["outputTokens"] == 3
        running_t2 = _task(middle, "t2")
        assert running_t2["status"] == "running"
        t2_turn = running_t2["turnId"]
        assert t2_turn and t2_turn != t1_turn
        assert _run(conn, t2_turn, EchoModel("任务 t2 完成"), workspace) == "completed"
        _advance(conn, t2_turn)
        done_plan = _plan(client, plan_id)
        assert done_plan["status"] == "completed"
        assert done_plan["planStatus"] == "completed"
        assert _task(done_plan, "t2")["status"] == "done"
        assert done_plan["executions"][0]["status"] == "completed"
        # Every task run is a real AgentRun linked to the plan revision.
        for task_id in ("t1", "t2"):
            task = _task(done_plan, task_id)
            response = client.get(f"/api/v1/agent-runs/{task['runId']}")
            assert response.status_code == 200, response.text
            run = response.json()
            assert run["planId"] == plan_id
            assert run["taskId"] == task_id
    finally:
        conn.close()


def test_plan_task_failure_skips_dependents_and_marks_execution_failed(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    workspace = tmp_path / "ws"
    workspace.mkdir()
    thread_id = _thread(client, "失败计划")
    plan = _submit(client, thread_id)
    plan_id = plan["planId"]
    status, _ = _execute(client, plan_id, 1)
    assert status == 200
    running = _plan(client, plan_id)
    t1_turn = _task(running, "t1")["turnId"]
    conn = m.connect(db)
    try:
        class FailingModel:
            def capabilities(self, model: str) -> gt.ModelCaps:
                return gt.ModelCaps()

            async def stream(
                self, req: gt.ModelRequest,
            ) -> AsyncIterator[gt.ModelDelta]:
                raise RuntimeError("model exploded")
                yield gt.FinishDelta(reason="stop")  # pragma: no cover

        with pytest.raises(RuntimeError, match="model exploded"):
            _run(conn, t1_turn, FailingModel(), workspace)
        _advance(conn, t1_turn)
        failed = _plan(client, plan_id)
        assert _task(failed, "t1")["status"] == "failed"
        assert _task(failed, "t1")["error"]["code"]
        t2 = _task(failed, "t2")
        assert t2["status"] == "skipped"
        assert t2["error"]["code"] == "dependency_failed"
        assert failed["status"] == "failed"
        assert failed["executions"][0]["status"] == "failed"
        assert conn.execute(
            "SELECT count(*) FROM turns WHERE plan_id = ?", (plan_id,),
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_plan_task_waiting_approval_is_persisted(
    env: tuple[Path, TestClient], tmp_path: Path,
) -> None:
    db, client = env
    workspace = tmp_path / "ws"
    workspace.mkdir()
    thread_id = _thread(client, "审批计划")
    plan = _submit(client, thread_id, tasks=[{
        "id": "t1", "task": "写入报告文件", "assignee": "lead",
    }])
    plan_id = plan["planId"]
    status, _ = _execute(client, plan_id, 1)
    assert status == 200
    t1_turn = _task(_plan(client, plan_id), "t1")["turnId"]
    conn = m.connect(db)
    try:
        result = _run(
            conn, t1_turn,
            ToolCallModel(
                "fs_write", {"path": "report.txt", "content": "x"}, "tc_plan_write",
            ),
            workspace,
        )
        assert result == "waiting_approval"
        _advance(conn, t1_turn)
        waiting = _plan(client, plan_id)
        assert _task(waiting, "t1")["status"] == "needs_approval"
        assert not (workspace / "report.txt").exists()
    finally:
        conn.close()


def test_plan_revision_cancel_and_access_boundaries(
    env: tuple[Path, TestClient],
) -> None:
    db, client = env
    thread_id = _thread(client, "修订计划")
    plan = _submit(client, thread_id)
    plan_id = plan["planId"]
    status, _ = _execute(client, plan_id, 1)
    assert status == 200
    revised = client.post(f"/api/v1/plans/{plan_id}/revisions", json={
        "baseRevision": 1,
        "title": "修订后的计划",
        "summary": "先做 t1'。",
        "tasks": [{"id": "t1", "task": "修订后的检查"}],
    })
    assert revised.status_code == 201, revised.text
    new_plan = revised.json()
    assert new_plan["revision"] == 2
    assert new_plan["status"] == "pending_confirmation"
    assert new_plan["tasks"][0]["description"] == "修订后的检查"
    old = _plan(client, plan_id, revision=1)
    assert old["status"] == "executing"
    assert old["executions"][0]["revision"] == 1
    assert len(new_plan["revisions"]) == 2
    assert _execute(client, plan_id, 1)[0] == 409
    status, conflict = _execute(client, plan_id, 2)
    assert status == 409
    assert conflict["error"]["details"]["reason"] == "plan_executing"
    conn = m.connect(db)
    try:
        row = conn.execute(
            "SELECT plan_revision FROM turns WHERE plan_id = ? ORDER BY id LIMIT 1",
            (plan_id,),
        ).fetchone()
        assert row is not None and int(row[0]) == 1
    finally:
        conn.close()
    cancelled = client.post(f"/api/v1/plans/{plan_id}/cancel", json={})
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["planStatus"] == "cancelled"
    old_after = _plan(client, plan_id, revision=1)
    assert old_after["status"] == "cancelled"
    assert old_after["executions"][0]["status"] == "cancelled"
    assert _task(old_after, "t1")["status"] == "skipped"

    assert _login(client, "bob", "bob-password").status_code == 200
    assert client.get(f"/api/v1/plans/{plan_id}").status_code == 404
    assert client.post(
        f"/api/v1/plans/{plan_id}/execute", json={"revision": 2},
    ).status_code == 404
    assert client.get(f"/api/v1/threads/{thread_id}/plans").status_code == 404

"""P1-04: opt-in auto dispatch decisions, Plan scheduling and stop controls."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import service as conversations
from polyopus.domains.orchestration import auto_dispatch
from polyopus.domains.plans import service as plans
from polyopus.domains.subagents import service as subagents
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers import subagent_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _env(tmp_path: Path, *, mode: str | None = None):
    db = tmp_path / "p104.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    parent = agents.create_agent(
        conn, tenant_id="default", created_by="u", name="自动派发专家",
        system_prompt="你负责拆解任务。", model="fake",
    )
    parent_id = str(parent["agentId"])
    child_ids: list[str] = []
    for index in range(3):
        created = subagents.create_subagent(
            conn, tenant_id="default", agent_id=parent_id,
            slug=f"p104-child-{index}", name=f"候选成员{index}",
            description="候选项", instructions="完成分派任务。", model="fake",
            capabilities={"tools": ["fs.read"], "knowledge": [], "memoryScope": "parent"},
            by="u",
        )
        child_ids.append(str(created["subagentId"]))
        agents.publish_agent(
            conn, tenant_id="default", agent_id=parent_id, by="u",
        )
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="自动派发",
        agent_id=parent_id,
    )
    thread_id = str(thread.thread_id)
    settings: dict[str, Any] = {"subagentIds": child_ids}
    if mode is not None:
        settings["orchestrationMode"] = mode
    conversations.update_thread(
        conn, tenant_id="default", owner_id="u", thread_id=thread_id,
        settings=settings,
    )
    return db, conn, EventStore(conn), thread_id, child_ids, parent_id


def _completed_turn(
    conn: sqlite3.Connection, store: EventStore, thread_id: str, content: str,
    *, owner_id: str = "u",
) -> tuple[str, str]:
    turn_id, _ = conversations.post_turn(
        conn, store, tenant_id="default", owner_id=owner_id,
        thread_id=thread_id, content=content, mode="act",
    )
    run_id = "run_p104_" + turn_id[-6:]
    now = int(time.time())
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " started_at, finished_at) VALUES ('default', ?, ?, 1, 'completed', ?, ?)",
        (run_id, turn_id, now, now),
    )
    conn.execute(
        "UPDATE turns SET status = 'completed', finished_at = ?,"
        " updated_at = ? WHERE turn_id = ?",
        (now, now, turn_id),
    )
    conn.commit()
    return turn_id, run_id


class SlowChild:
    def __init__(self, delay: float = 0.01) -> None:
        self.delay = delay

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(
        self, req: gt.ModelRequest,
    ) -> AsyncIterator[gt.ModelDelta]:
        await asyncio.sleep(self.delay)
        yield gt.TextDelta(text="候选成员完成")
        yield gt.FinishDelta(reason="stop")


def test_explicit_off_and_ask_never_dispatch(tmp_path: Path) -> None:
    db, conn, store, thread_id, _children, _parent = _env(tmp_path)
    try:
        for mode, expected in (
            ("off", "disabled"), ("ask", "approval_required"),
        ):
            settings: dict[str, Any] = {
                "subagentIds": _children,
                "orchestrationMode": mode,
            }
            conversations.update_thread(
                conn, tenant_id="default", owner_id="u",
                thread_id=thread_id, settings=settings,
            )
            turn_id, run_id = _completed_turn(
                conn, store, thread_id, "请并行调研三个方向并汇总结论",
            )
            decision = auto_dispatch.maybe_dispatch(
                conn, store, tenant_id="default", thread_id=thread_id,
                turn_id=turn_id, run_id=run_id, owner_id="u",
                content="请并行调研三个方向并汇总结论",
                workspace=tmp_path / "ws",
            )
            assert decision is not None
            assert decision["decision"] in ("no_dispatch", "needs_confirmation")
            assert decision["reason"] == expected
            assert conn.execute(
                "SELECT count(*) FROM subagent_runs WHERE parent_turn_id = ?",
                (turn_id,),
            ).fetchone()[0] == 0
            assert conn.execute(
                "SELECT count(*) FROM plans WHERE thread_id = ?", (thread_id,),
            ).fetchone()[0] == 0
    finally:
        conn.close()


def test_default_mode_is_auto_and_routes(tmp_path: Path) -> None:
    db, conn, store, thread_id, _children, _parent = _env(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        content = "请并行调研两个方向并汇总结论"
        turn_id, run_id = _completed_turn(conn, store, thread_id, content)
        decision = auto_dispatch.maybe_dispatch(
            conn, store, tenant_id="default", thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, owner_id="u", content=content,
            workspace=workspace,
        )
        assert decision is not None
        assert decision["mode"] == "auto"
        assert decision["decision"] == "dispatch"
        assert decision["reason"] == "rule_complex_task"
        assert conn.execute(
            "SELECT count(*) FROM subagent_runs WHERE parent_turn_id = ?",
            (turn_id,),
        ).fetchone()[0] == 1
    finally:
        conn.close()


def test_auto_dispatch_filters_candidates_budgets_and_executes_plan(
    tmp_path: Path, monkeypatch,
) -> None:
    db, conn, store, thread_id, children, _parent = _env(tmp_path, mode="auto")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        settings = {
            "subagentIds": [children[0], children[1], "sg_not_authorized"],
            "orchestrationMode": "auto",
            "orchestrationBudget": {
                "maxTasks": 2, "maxTokens": 2000, "maxTotalSeconds": 60,
            },
        }
        conversations.update_thread(
            conn, tenant_id="default", owner_id="u",
            thread_id=thread_id, settings=settings,
        )
        content = "请并行调研两个方向并汇总结论"
        turn_id, run_id = _completed_turn(
            conn, store, thread_id, content,
        )
        decision = auto_dispatch.maybe_dispatch(
            conn, store, tenant_id="default", thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, owner_id="u", content=content,
            workspace=workspace,
        )
        assert decision is not None
        assert decision["decision"] == "dispatch"
        assert decision["reason"] == "rule_complex_task"
        assert decision["planId"]
        assert decision["executionId"]
        assert {item["subagentId"] for item in decision["kept"]} == {
            children[0], children[1],
        }
        assert any(
            item["subagentId"] == "sg_not_authorized"
            and item["reason"] == "not_authorized"
            for item in decision["dropped"]
        )
        plan = plans.get_plan(
            conn, tenant_id="default", plan_id=str(decision["planId"]),
        )
        assert plan["origin"] == "auto"
        assert [task["executor"] for task in plan["tasks"]] == [
            "subagent", "subagent",
        ]
        assert {task["subagentId"] for task in plan["tasks"]} == {
            children[0], children[1],
        }
        assert plan["tasks"][0]["budget"]["maxTokens"] == 1000
        assert plan["budget"]["maxTasks"] == 2
        first = conn.execute(
            "SELECT delegation_id, status, budget_json FROM subagent_runs"
            " WHERE parent_turn_id = ?", (turn_id,),
        ).fetchall()
        assert len(first) == 1 and str(first[0]["status"]) == "queued"
        assert json.loads(str(first[0]["budget_json"]))["maxTokens"] == 1000

        # The durable worker finishes task 1 and the plan scheduler starts task 2.
        stats = subagent_loop.process_once(
            conn, child_model=SlowChild(), workspace=workspace,
        )
        assert stats["completed"] == 1
        second = conn.execute(
            "SELECT status FROM subagent_runs WHERE parent_turn_id = ?"
            " ORDER BY id", (turn_id,),
        ).fetchall()
        assert [str(row["status"]) for row in second] == ["completed", "queued"]
        subagent_loop.process_once(
            conn, child_model=SlowChild(), workspace=workspace,
        )
        final = plans.get_plan(
            conn, tenant_id="default", plan_id=str(decision["planId"]),
        )
        assert final["status"] == "completed"
        assert [task["status"] for task in final["tasks"]] == [
            "done", "done",
        ]
        decisions, next_cursor = auto_dispatch.list_decisions(
            conn, tenant_id="default", thread_id=thread_id,
        )
        assert next_cursor is None
        assert any(
            item["decisionId"] == decision["decisionId"]
            and item["planId"] == decision["planId"]
            for item in decisions
        )
        events = conn.execute(
            "SELECT count(*) FROM events WHERE type = 'orchestration.decision'"
            " AND thread_id = ?", (thread_id,),
        ).fetchone()[0]
        assert events >= 1
    finally:
        conn.close()


def test_simple_question_no_dispatch_and_concurrency_budget_rejections(
    tmp_path: Path, monkeypatch,
) -> None:
    db, conn, store, thread_id, children, _parent = _env(tmp_path, mode="auto")
    try:
        settings = {
            "subagentIds": children,
            "orchestrationMode": "auto",
            "orchestrationBudget": {
                "maxTasks": 0, "maxTokens": 1000, "maxTotalSeconds": 30,
            },
        }
        conversations.update_thread(
            conn, tenant_id="default", owner_id="u",
            thread_id=thread_id, settings=settings,
        )
        simple_turn, simple_run = _completed_turn(
            conn, store, thread_id, "你好",
        )
        simple = auto_dispatch.maybe_dispatch(
            conn, store, tenant_id="default", thread_id=thread_id,
            turn_id=simple_turn, run_id=simple_run, owner_id="u",
            content="你好", workspace=tmp_path / "ws",
        )
        assert simple is not None and simple["reason"] == "simple_task"
        budget_turn, budget_run = _completed_turn(
            conn, store, thread_id, "请并行调研多个方向并汇总",
        )
        over_budget = auto_dispatch.maybe_dispatch(
            conn, store, tenant_id="default", thread_id=thread_id,
            turn_id=budget_turn, run_id=budget_run, owner_id="u",
            content="请并行调研多个方向并汇总", workspace=tmp_path / "ws",
        )
        assert over_budget is not None
        assert over_budget["reason"] == "budget_exhausted"

        # Concurrency limit is an explicit no-dispatch reason as well.
        settings["orchestrationBudget"]["maxTasks"] = 2
        conversations.update_thread(
            conn, tenant_id="default", owner_id="u",
            thread_id=thread_id, settings=settings,
        )
        conn.execute(
            "INSERT INTO subagent_runs (delegation_id, tenant_id, thread_id,"
            " parent_turn_id, parent_run_id, parent_call_id, parent_args_json,"
            " agent_id, agent_name, child_model, task, parent_user,"
            " messages_json, usage_json, tools_json, rounds, status,"
            " created_at, updated_at, durable) VALUES (?, 'default', ?,"
            " 'turn_busy', 'run_busy', 'tc_busy', '{}', 'ag_busy', '占用',"
            " 'fake', 'busy', 'u', '[]', '{}', '[]', 0, 'running', ?, ?, 1)",
            ("sg_busy", thread_id, int(time.time()), int(time.time())),
        )
        conn.commit()
        concurrency_turn, concurrency_run = _completed_turn(
            conn, store, thread_id, "请并行调研多个方向并汇总",
        )
        # Make the pre-existing child count the only tenant capacity.
        import polyopus.config as config_module

        real_settings = config_module.load_settings

        class _Limited:
            subagent_max_concurrent_per_tenant = 1
            subagent_max_concurrent_per_parent = 3

            def __getattr__(self, name: str) -> Any:
                return getattr(real_settings(), name)

        monkeypatch.setattr(config_module, "load_settings", lambda: _Limited())
        concurrency = auto_dispatch.maybe_dispatch(
            conn, store, tenant_id="default", thread_id=thread_id,
            turn_id=concurrency_turn, run_id=concurrency_run, owner_id="u",
            content="请并行调研多个方向并汇总", workspace=tmp_path / "ws",
        )
        assert concurrency is not None
        assert concurrency["reason"] == "concurrency_limited"
        assert concurrency["decision"] == "no_dispatch"
    finally:
        conn.close()


def test_ask_confirm_and_dismiss_control_dispatch(tmp_path: Path) -> None:
    db, conn, store, thread_id, children, _parent = _env(tmp_path, mode="ask")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        conversations.update_thread(
            conn, tenant_id="default", owner_id="u", thread_id=thread_id,
            settings={
                "subagentIds": children[:2], "orchestrationMode": "ask",
                "orchestrationBudget": {"maxTasks": 2},
            },
        )
        content = "请并行调研两个方向并汇总结论"
        turn_id, run_id = _completed_turn(conn, store, thread_id, content)
        pending = auto_dispatch.maybe_dispatch(
            conn, store, tenant_id="default", thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, owner_id="u", content=content,
            workspace=workspace,
        )
        assert pending is not None
        assert pending["decision"] == "needs_confirmation"
        assert len(pending["detail"]["previewTasks"]) == 2
        assert conn.execute(
            "SELECT count(*) FROM plans WHERE thread_id = ?", (thread_id,),
        ).fetchone()[0] == 0

        confirmed = auto_dispatch.confirm_decision(
            conn, store, tenant_id="default", thread_id=thread_id,
            decision_id=str(pending["decisionId"]), by="u",
            workspace=workspace,
        )
        assert confirmed["decision"] == "confirmed"
        dispatch = confirmed["dispatch"]
        assert dispatch["decision"] == "dispatch"
        assert dispatch["reason"] == "user_confirmed"
        assert dispatch["mode"] == "ask"
        assert dispatch["planId"]
        assert conn.execute(
            "SELECT count(*) FROM subagent_runs WHERE parent_turn_id = ?",
            (turn_id,),
        ).fetchone()[0] == 1
        decisions, _ = auto_dispatch.list_decisions(
            conn, tenant_id="default", thread_id=thread_id,
        )
        by_id = {item["decisionId"]: item for item in decisions}
        assert by_id[str(pending["decisionId"])]["decision"] == "confirmed"
        assert str(pending["decisionId"]) in json.dumps(
            dispatch["detail"], ensure_ascii=False,
        )

        # A second confirmation of the same proposal cannot dispatch twice.
        with pytest.raises(AppError) as duplicated:
            auto_dispatch.confirm_decision(
                conn, store, tenant_id="default", thread_id=thread_id,
                decision_id=str(pending["decisionId"]), by="u",
                workspace=workspace,
            )
        assert duplicated.value.details.get("reason") == "decision_not_pending"
        plans_after_confirm = conn.execute(
            "SELECT count(*) FROM plans WHERE thread_id = ?", (thread_id,),
        ).fetchone()[0]

        # Dismissing a later proposal records the choice without side effects.
        second_turn, second_run = _completed_turn(
            conn, store, thread_id, content,
        )
        second_pending = auto_dispatch.maybe_dispatch(
            conn, store, tenant_id="default", thread_id=thread_id,
            turn_id=second_turn, run_id=second_run, owner_id="u",
            content=content, workspace=workspace,
        )
        assert second_pending is not None
        assert second_pending["decision"] == "needs_confirmation"
        dismissed = auto_dispatch.dismiss_decision(
            conn, store, tenant_id="default", thread_id=thread_id,
            decision_id=str(second_pending["decisionId"]), by="u",
        )
        assert dismissed["decision"] == "dismissed"
        assert conn.execute(
            "SELECT count(*) FROM plans WHERE thread_id = ?", (thread_id,),
        ).fetchone()[0] == plans_after_confirm
        assert conn.execute(
            "SELECT count(*) FROM subagent_runs WHERE parent_turn_id = ?",
            (second_turn,),
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_ask_confirm_requires_current_act_mode(tmp_path: Path) -> None:
    db, conn, store, thread_id, children, _parent = _env(tmp_path, mode="ask")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        conversations.update_thread(
            conn, tenant_id="default", owner_id="u", thread_id=thread_id,
            settings={
                "subagentIds": children[:1], "orchestrationMode": "ask",
                "orchestrationBudget": {"maxTasks": 1},
            },
        )
        content = "请并行调研并汇总结论"
        turn_id, run_id = _completed_turn(conn, store, thread_id, content)
        pending = auto_dispatch.maybe_dispatch(
            conn, store, tenant_id="default", thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, owner_id="u", content=content,
            workspace=workspace,
        )
        assert pending is not None and pending["decision"] == "needs_confirmation"
        conversations.update_thread(
            conn, tenant_id="default", owner_id="u", thread_id=thread_id,
            settings={"mode": "plan"},
        )
        with pytest.raises(AppError) as blocked:
            auto_dispatch.confirm_decision(
                conn, store, tenant_id="default", thread_id=thread_id,
                decision_id=str(pending["decisionId"]), by="u",
                workspace=workspace,
            )
        assert blocked.value.details.get("reason") == "needs_act_mode"
        assert conn.execute(
            "SELECT count(*) FROM plans WHERE thread_id = ?", (thread_id,),
        ).fetchone()[0] == 0
        # The proposal remains pending, so returning to Act can still confirm it.
        conversations.update_thread(
            conn, tenant_id="default", owner_id="u", thread_id=thread_id,
            settings={"mode": "act"},
        )
        confirmed = auto_dispatch.confirm_decision(
            conn, store, tenant_id="default", thread_id=thread_id,
            decision_id=str(pending["decisionId"]), by="u",
            workspace=workspace,
        )
        assert confirmed["decision"] == "confirmed"
    finally:
        conn.close()


def test_stop_cancels_active_auto_plan_and_children(
    tmp_path: Path, monkeypatch,
) -> None:
    db, conn, store, thread_id, children, _parent = _env(tmp_path, mode="auto")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        conversations.update_thread(
            conn, tenant_id="default", owner_id="u", thread_id=thread_id,
            settings={
                "subagentIds": children[:2], "orchestrationMode": "auto",
                "orchestrationBudget": {"maxTasks": 2},
            },
        )
        content = "请并行调研两个方向并汇总结论"
        turn_id, run_id = _completed_turn(conn, store, thread_id, content)
        decision = auto_dispatch.maybe_dispatch(
            conn, store, tenant_id="default", thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, owner_id="u", content=content,
            workspace=workspace,
        )
        assert decision is not None and decision["decision"] == "dispatch"
        before = conn.execute(
            "SELECT count(*) FROM subagent_runs WHERE parent_turn_id = ?",
            (turn_id,),
        ).fetchone()[0]
        stopped = auto_dispatch.stop_thread_orchestration(
            conn, store, tenant_id="default", thread_id=thread_id, by="u",
        )
        assert stopped["stopped"] >= 1
        assert conn.execute(
            "SELECT status FROM plans WHERE plan_id = ?",
            (str(decision["planId"]),),
        ).fetchone()[0] == "cancelled"
        assert conn.execute(
            "SELECT status FROM subagent_runs WHERE parent_turn_id = ?",
            (turn_id,),
        ).fetchone()[0] == "cancelled"
        subagent_loop.process_once(
            conn, child_model=SlowChild(), workspace=workspace,
        )
        after = conn.execute(
            "SELECT count(*) FROM subagent_runs WHERE parent_turn_id = ?",
            (turn_id,),
        ).fetchone()[0]
        assert after == before
    finally:
        conn.close()


def test_orchestration_policy_decisions_and_stop_api(tmp_path: Path) -> None:
    db = tmp_path / "p104_api.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p104-pw")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="p104-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p104-pw",
        })
        assert login.status_code == 200, login.text
        created = client.post("/api/v1/threads", json={"title": "自动派发 API"})
        assert created.status_code == 201, created.text
        thread_id = str(created.json()["threadId"])
        conn = m.connect(db)
        try:
            auto_dispatch.record_decision(
                conn, EventStore(conn), tenant_id="default",
                thread_id=thread_id, turn_id="tu_p104", run_id="run_p104",
                mode="auto", decision="no_dispatch", reason="simple_task",
                candidates=[{"subagentId": "sg_a"}],
                kept=[{"subagentId": "sg_a"}], dropped=[], budget={},
                detail={"router": "rules"},
            )
        finally:
            conn.close()
        policy = client.get(
            f"/api/v1/threads/{thread_id}/orchestration/policy",
        )
        assert policy.status_code == 200, policy.text
        assert policy.json()["mode"] == "auto"
        decisions = client.get(
            f"/api/v1/threads/{thread_id}/orchestration/decisions",
        )
        assert decisions.status_code == 200, decisions.text
        assert decisions.json()["items"][0]["reason"] == "simple_task"
        stopped = client.post(
            f"/api/v1/threads/{thread_id}/orchestration/stop",
        )
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["stopped"] == 0
        missing_confirm = client.post(
            f"/api/v1/threads/{thread_id}/orchestration/decisions/"
            "od_missing/confirm",
        )
        assert missing_confirm.status_code == 404, missing_confirm.text
        missing_dismiss = client.post(
            f"/api/v1/threads/{thread_id}/orchestration/decisions/"
            "od_missing/dismiss",
        )
        assert missing_dismiss.status_code == 404, missing_dismiss.text


def test_orchestration_confirm_and_dismiss_api(tmp_path: Path) -> None:
    db, conn, _store, thread_id, children, _parent = _env(tmp_path, mode="ask")
    ensure_admin(conn, password="p104-confirm")
    admin_id = str(conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()[0])
    conn.execute(
        "UPDATE threads SET owner_id = ? WHERE thread_id = ?",
        (admin_id, thread_id),
    )
    conversations.update_thread(
        conn, tenant_id="default", owner_id=admin_id, thread_id=thread_id,
        settings={
            "subagentIds": children[:1], "orchestrationMode": "ask",
            "orchestrationBudget": {"maxTasks": 1},
        },
    )
    conn.close()
    settings = Settings(
        db_path=db, secret_key="p104-confirm-secret",
        access_ttl_seconds=3600, session_ttl_seconds=86400,
        embedded_worker=False, workspace_dir=tmp_path / "ws",
    )
    content = "请并行调研并汇总结论"
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p104-confirm",
        })
        assert login.status_code == 200, login.text
        conn = m.connect(db)
        try:
            turn_id, run_id = _completed_turn(
                conn, EventStore(conn), thread_id, content, owner_id=admin_id,
            )
            pending = auto_dispatch.maybe_dispatch(
                conn, EventStore(conn), tenant_id="default",
                thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                owner_id=admin_id, content=content, workspace=tmp_path / "ws",
            )
            assert pending is not None
        finally:
            conn.close()
        confirmed = client.post(
            f"/api/v1/threads/{thread_id}/orchestration/decisions/"
            f"{pending['decisionId']}/confirm",
        )
        assert confirmed.status_code == 200, confirmed.text
        body = confirmed.json()
        assert body["decision"] == "confirmed"
        assert body["dispatch"]["decision"] == "dispatch"
        assert body["dispatch"]["planId"]

        conn = m.connect(db)
        try:
            plans_before = int(conn.execute(
                "SELECT count(*) FROM plans WHERE thread_id = ?", (thread_id,),
            ).fetchone()[0])
            second_turn, second_run = _completed_turn(
                conn, EventStore(conn), thread_id, content, owner_id=admin_id,
            )
            second = auto_dispatch.maybe_dispatch(
                conn, EventStore(conn), tenant_id="default",
                thread_id=thread_id, turn_id=second_turn, run_id=second_run,
                owner_id=admin_id, content=content, workspace=tmp_path / "ws",
            )
            assert second is not None
        finally:
            conn.close()
        dismissed = client.post(
            f"/api/v1/threads/{thread_id}/orchestration/decisions/"
            f"{second['decisionId']}/dismiss",
        )
        assert dismissed.status_code == 200, dismissed.text
        assert dismissed.json()["decision"] == "dismissed"
        conn = m.connect(db)
        try:
            assert conn.execute(
                "SELECT count(*) FROM plans WHERE thread_id = ?", (thread_id,),
            ).fetchone()[0] == plans_before
            assert conn.execute(
                "SELECT count(*) FROM subagent_runs WHERE parent_turn_id = ?",
                (second_turn,),
            ).fetchone()[0] == 0
        finally:
            conn.close()

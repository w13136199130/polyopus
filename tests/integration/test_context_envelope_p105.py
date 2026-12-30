"""P1-05: ContextEnvelope, task-scoped refs and manifest contract."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from polyopus.domains.agents import service as agents
from polyopus.domains.agents.models import Registry
from polyopus.domains.conversations import context_envelope, context_manifest, context_usage
from polyopus.domains.conversations import service as conversations
from polyopus.domains.orchestration import service as orchestration
from polyopus.domains.subagents import service as subagents
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class EchoModel:
    def __init__(self, text: str = "回答") -> None:
        self.text = text
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(
        self, req: gt.ModelRequest,
    ) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        yield gt.TextDelta(text=self.text)
        yield gt.UsageDelta(input_tokens=9, output_tokens=4)
        yield gt.FinishDelta(reason="stop")


def _thread(conn: sqlite3.Connection, *, agent_id: str | None = None) -> str:
    row = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="上下文信封",
        agent_id=agent_id,
    )
    return str(row.thread_id)


def _run(
    conn: sqlite3.Connection, store: EventStore, turn_id: str,
    model: Any, workspace: Path, child_model: Any = None,
) -> str:
    return asyncio.run(engine.run_turn(
        conn, store, turn_id, owner="p105-test", model=model,
        registry=Registry(conn, env_base_url="", env_api_key="", env_model=""),
        config=engine.EngineConfig(
            workspace=workspace, workspace_scoped=False, durable_subagents=False,
            subagent_model=child_model,
        ),
    ))


def test_main_manifest_has_envelope_refs_policy_usage_and_replacement_chain(
    tmp_path: Path,
) -> None:
    conn = m.connect(tmp_path / "p105_main.db")
    m.apply(conn, m.discover(MIGRATIONS))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        thread_id = _thread(conn)
        store = EventStore(conn)
        turn_id, _ = conversations.post_turn(
            conn, store, tenant_id="default", owner_id="u",
            thread_id=thread_id, content="请给我一份有依据的结论", mode="act",
        )
        model = EchoModel("结论")
        assert _run(conn, store, turn_id, model, workspace) == "completed"
        row = conn.execute(
            "SELECT * FROM context_manifests WHERE turn_id = ?"
            " ORDER BY id DESC LIMIT 1", (turn_id,),
        ).fetchone()
        assert row is not None
        manifest = context_manifest.latest_manifest(
            conn, tenant_id="default", thread_id=thread_id, turn_id=turn_id,
        )
        assert manifest is not None
        assert manifest["scopeKind"] == "main"
        assert manifest["scopeId"] == manifest["runId"]
        assert manifest["parentScopeId"] == thread_id
        assert manifest["policyHash"]
        assert manifest["envelope"]["kind"] == "main"
        assert manifest["envelope"]["goal"] == "请给我一份有依据的结论"
        assert manifest["retrieval"]["mode"] == "thread_recent"
        for key in ("skills", "knowledge", "memory", "artifacts", "summary"):
            assert key in manifest["refs"]
        assert manifest["usage"]["inputTokens"] == 9
        assert manifest["usage"]["outputTokens"] == 4
        usage = context_usage.context_usage(
            conn, tenant_id="default", thread_id=thread_id,
            turn_id=turn_id, workspace_root=workspace,
        )
        assert usage["manifest"]["envelope"]["kind"] == "main"
        assert usage["manifest"]["scopeId"] == manifest["scopeId"]
    finally:
        conn.close()


def test_child_manifest_has_parent_scope_and_task_scoped_context(
    tmp_path: Path,
) -> None:
    conn = m.connect(tmp_path / "p105_child.db")
    m.apply(conn, m.discover(MIGRATIONS))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        parent = agents.create_agent(
            conn, tenant_id="default", created_by="u", name="上下文父专家",
            system_prompt="你是父专家。", model="fake",
        )
        parent_id = str(parent["agentId"])
        child = subagents.create_subagent(
            conn, tenant_id="default", agent_id=parent_id,
            slug="p105-child", name="上下文子代理",
            description="只做调查", instructions="独立调查。", model="fake",
            capabilities={"tools": ["fs.read"], "knowledge": [], "memoryScope": "parent"},
            by="u",
        )
        child_id = str(child["subagentId"])
        agents.publish_agent(
            conn, tenant_id="default", agent_id=parent_id, by="u",
        )
        thread_id = _thread(conn, agent_id=parent_id)
        conversations.update_thread(
            conn, tenant_id="default", owner_id="u", thread_id=thread_id,
            settings={"subagentIds": [child_id]},
        )
        store = EventStore(conn)
        long_task = "调查任务：" + ("长上下文" * 350) + "【末尾标记】"
        turn_id, _ = conversations.post_turn(
            conn, store, tenant_id="default", owner_id="u",
            thread_id=thread_id, content="请委派子代理调查", mode="act",
        )
        child_model = EchoModel("子结论")

        class ParentModel:
            def __init__(self) -> None:
                self.requests: list[gt.ModelRequest] = []

            def capabilities(self, model: str) -> gt.ModelCaps:
                return gt.ModelCaps()

            async def stream(
                self, req: gt.ModelRequest,
            ) -> AsyncIterator[gt.ModelDelta]:
                self.requests.append(req)
                if len(self.requests) == 1:
                    yield gt.ToolCallDelta(
                        id="tc_p105", name="subagent_delegate",
                        arguments_json=json.dumps({
                            "agent_id": child_id, "task": long_task,
                        }, ensure_ascii=False),
                    )
                    yield gt.FinishDelta(reason="tool_calls")
                    return
                yield gt.TextDelta(text="父结论")
                yield gt.FinishDelta(reason="stop")

        parent_model = ParentModel()
        assert _run(
            conn, store, turn_id, parent_model, workspace,
            child_model=child_model,
        ) == "completed"
        child_req = child_model.requests[0]
        user_message = next(
            message.content for message in child_req.messages
            if message.role == "user"
        )
        assert "【末尾标记】" in user_message
        manifest = conn.execute(
            "SELECT * FROM context_manifests WHERE kind = 'child'"
            " ORDER BY id DESC LIMIT 1",
        ).fetchone()
        assert manifest is not None
        converted = context_manifest.latest_manifest(
            conn, tenant_id="default", thread_id=thread_id,
            turn_id=turn_id, kinds=("child",),
        )
        assert converted is not None
        assert converted["scopeKind"] == "subagent"
        assert converted["scopeId"].startswith("sg_")
        assert converted["parentScopeId"] == converted["runId"]
        assert converted["parentManifestId"]
        assert converted["retrieval"]["mode"] == "task_scoped"
        assert converted["envelope"]["kind"] == "subagent"
        assert converted["envelope"]["scopeId"] == converted["scopeId"]
        assert converted["envelope"]["parentScopeId"] == converted["parentScopeId"]
        assert converted["envelope"]["retrieval"]["mode"] == "task_scoped"
    finally:
        conn.close()


def test_team_member_envelope_uses_task_dependencies_not_room_history(
    tmp_path: Path,
) -> None:
    conn = m.connect(tmp_path / "p105_team.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        agents_ids = []
        for name in ("TeamLead", "TeamMember"):
            row = agents.create_agent(
                conn, tenant_id="default", created_by="u", name=name,
                system_prompt="团队成员。", model="fake",
            )
            agents.publish_agent(
                conn, tenant_id="default", agent_id=row["agentId"], by="u",
            )
            agents_ids.append(str(row["agentId"]))
        team = orchestration.create_team(
            conn, tenant_id="default", created_by="u", name="上下文团队",
            lead_id=agents_ids[0], member_ids=[agents_ids[1]],
        )
        team_id = str(team["teamId"])
        started = orchestration.start_team_run(
            conn, EventStore(conn), tenant_id="default", team_id=team_id,
            task="团队任务汇总", by="u",
            plan=[
                {"id": "t1", "memberAgentId": agents_ids[1], "task": "先调查"},
                {
                    "id": "t2", "memberAgentId": agents_ids[1],
                    "task": "基于 t1 汇总", "dependsOn": ["t1"],
                },
            ],
        )
        run_id = str(started["runId"])
        room = str(started["roomThreadId"])
        conn.execute(
            "UPDATE threads SET title = 'SECRET_ROOM_HISTORY' WHERE thread_id = ?",
            (room,),
        )
        conn.commit()
        rows = conn.execute(
            "SELECT * FROM delegations WHERE parent_run_id = ? ORDER BY id",
            (run_id,),
        ).fetchall()
        by_task = {str(row["task_id"]): row for row in rows}
        t1 = by_task["t1"]
        payload = json.loads(str(t1["payload_json"]))
        payload["result"] = {
            "status": "completed", "summary": "t1 的关键结论",
            "artifacts": [{
                "artifactId": "ar_p105", "kind": "report",
                "ref": "reports/p105.md", "mime": "text/markdown",
            }],
        }
        conn.execute(
            "UPDATE delegations SET state = 'ended', ended_at = ?,"
            " payload_json = ? WHERE delegation_id = ?",
            (int(__import__("time").time()), json.dumps(payload), t1["delegation_id"]),
        )
        conn.commit()
        t2 = by_task["t2"]
        envelope = context_envelope.build_envelope(
            conn, tenant_id="default", thread_id=room,
            kind="team_member", scope_id=str(t2["delegation_id"]),
            parent_scope_id=run_id, goal="基于 t1 汇总", task_id="t2",
            query="基于 t1 汇总", include_thread_history=False,
        )
        assert envelope["retrieval"]["mode"] == "task_scoped"
        assert envelope["approvedPlan"]["planId"] == run_id
        assert envelope["parentGoal"] == "团队任务汇总"
        assert envelope["dependencies"][0]["taskId"] == "t1"
        assert envelope["dependencies"][0]["summary"] == "t1 的关键结论"
        assert envelope["artifacts"][0]["artifactId"] == "ar_p105"
        rendered = context_envelope.render_envelope(envelope, max_tokens=3000)
        assert "t1 的关键结论" in rendered
        assert "ar_p105" in rendered
        # No room transcript is rendered; only plan/task/decision fields.
        assert "SECRET_ROOM_HISTORY" not in rendered
    finally:
        conn.close()


def test_envelope_render_uses_explicit_budget_drops(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "p105_budget.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        envelope = context_envelope.build_envelope(
            conn, tenant_id="default", thread_id="th_budget", kind="main",
            scope_id="run_budget", goal="目标：" + ("内容" * 800),
            budget={"maxInputTokens": 3000},
        )
        dropped: list[dict[str, Any]] = []
        rendered = context_envelope.render_envelope(
            envelope, max_tokens=200, dropped=dropped,
        )
        assert "【上下文信封】" in rendered
        assert "目标" in rendered
        assert dropped
        assert any(item["reason"] == "handoff_budget" for item in dropped)
    finally:
        conn.close()

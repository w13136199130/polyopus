"""O-07: request-scoped resource briefings for subagents and team members."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

from polyopus.domains import knowledge as kb
from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import service as conversations
from polyopus.domains.memory import api as memory_api
from polyopus.domains.orchestration import service as orchestration
from polyopus.domains.skills import service as skill_service
from polyopus.domains.subagents import service as subagents
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine
from polyopus.workers.delegations_loop import process_once

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _env(tmp_path: Path) -> tuple[sqlite3.Connection, Path]:
    conn = m.connect(tmp_path / "resources.db")
    m.apply(conn, m.discover(MIGRATIONS))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return conn, workspace


def _skill(workspace: Path, *, name: str, description: str, content: str):
    pack = skill_service.create_pack(
        workspace, tenant_id="default", name=f"{name}包", description="",
        shared=True, owner_id="u", owner_name="U",
    )
    return skill_service.create_skill(
        workspace, tenant_id="default", pack_id=str(pack["packId"]),
        name=name, description=description, emoji="", content=content,
    )


class DelegatingParent:
    def __init__(self, child_id: str) -> None:
        self.child_id = child_id
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if len(self.requests) == 1:
            yield gt.ToolCallDelta(
                id="tc_parent", name="subagent_delegate",
                arguments_json=json.dumps({
                    "agent_id": self.child_id,
                    "task": "查询 zebra 资料",
                }, ensure_ascii=False),
            )
            yield gt.UsageDelta(input_tokens=4, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="父回答")
        yield gt.UsageDelta(input_tokens=2, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


class RecordingChild:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        yield gt.TextDelta(text="子结论")
        yield gt.UsageDelta(input_tokens=3, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


def test_subagent_briefing_respects_parent_intersection(
    tmp_path: Path,
) -> None:
    conn, workspace = _env(tmp_path)
    try:
        alpha = _skill(
            workspace, name="AlphaSkill", description="alpha 技能",
            content="# AlphaSkill\n\nALPHA_SKILL_CONTENT\n",
        )
        beta = _skill(
            workspace, name="BetaSkill", description="beta 技能",
            content="# BetaSkill\n\nBETA_SKILL_CONTENT\n",
        )
        alpha_id = str(alpha["skillId"])
        beta_id = str(beta["skillId"])
        allowed_kb = kb.create_kb(conn, "Zebra手册", tenant_id="default")
        kb.ingest_markdown(
            conn, allowed_kb, "zebra.md",
            "# 手册\n\n## zebra\nzebra 知识库条目 MINT-42。\n",
        )
        parent = agents.create_agent(
            conn, tenant_id="default", created_by="u", name="父专家",
            system_prompt="父系统提示词", model="parent-model",
            workspace_root=workspace,
        )
        parent_id = str(parent["agentId"])
        agents.update_agent(
            conn, tenant_id="default", agent_id=parent_id,
            knowledge=[allowed_kb], by="u",
        )
        skill_service.set_agent_bindings(
            conn, tenant_id="default", agent_id=parent_id,
            skill_ids=[alpha_id, beta_id], by="u",
            workspace_root=workspace,
        )
        child = subagents.create_subagent(
            conn, tenant_id="default", agent_id=parent_id, slug="researcher",
            name="资源子智能体", description="只读调查",
            instructions="你负责调查。", model="child-model",
            capabilities={
                "tools": ["fs.read"],
                "skills": [alpha_id, "sk_not_granted"],
                "knowledge": [allowed_kb, "kb_not_granted"],
                "memoryScope": "parent",
            },
            by="u",
        )
        child_id = str(child["subagentId"])
        agents.publish_agent(
            conn, tenant_id="default", agent_id=parent_id, by="u",
            workspace_root=workspace,
        )
        memory_api.create_atom(
            conn, "default", kind="preference",
            text="zebra 相关记忆：MINT-42 需要复核",
            confidence=0.9, agent_id=parent_id, owner_id="u", by="u",
        )
        memory_api.create_atom(
            conn, "default", kind="preference",
            text="zebra 其他用户机密 OTHER-USER-SECRET",
            confidence=0.9, agent_id=parent_id, owner_id="other", by="u",
        )
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id="u", title="资源会话",
            agent_id=parent_id,
        )
        conversations.update_thread(
            conn, tenant_id="default", owner_id="u",
            thread_id=thread.thread_id,
            settings={"subagentIds": [child_id]},
        )
        store = EventStore(conn)
        turn_id, _ = conversations.post_turn(
            conn, store, tenant_id="default", owner_id="u",
            thread_id=thread.thread_id, content="请委派子智能体查询 zebra 资料",
        )
        child_model = RecordingChild()
        status = asyncio.run(engine.run_turn(
            conn, store, turn_id, owner="test",
            model=DelegatingParent(child_id),
            config=engine.EngineConfig(
                workspace=workspace, subagent_model=child_model,
            ),
        ))
        assert status == "completed"
        assert child_model.requests
        system = child_model.requests[0].messages[0]
        assert system.role == "system"
        prompt = system.content
        assert "【子智能体资源" in prompt
        assert "AlphaSkill" in prompt and "ALPHA_SKILL_CONTENT" in prompt
        assert "BetaSkill" not in prompt and "BETA_SKILL_CONTENT" not in prompt
        assert "未授权技能" in prompt and "sk_not_granted" in prompt
        assert "未授权知识库" in prompt and "kb_not_granted" in prompt
        all_contents = "\n".join(
            message.content for message in child_model.requests[0].messages
        )
        assert "MINT-42" in all_contents  # KB evidence for the child task
        assert "zebra 相关记忆" in all_contents
        assert "OTHER-USER-SECRET" not in all_contents
        untrusted = [
            message for message in child_model.requests[0].messages
            if "<untrusted_tool_output" in message.content
        ]
        assert untrusted and all(message.role == "user" for message in untrusted)
        assert any("MINT-42" in message.content for message in untrusted)
        assert any("zebra 相关记忆" in message.content for message in untrusted)

        # Briefing is request-scoped: persisted child history/config stays clean.
        stored = conn.execute(
            "SELECT messages_json FROM subagent_runs WHERE parent_turn_id = ?",
            (turn_id,),
        ).fetchone()
        assert stored is not None
        messages_json = str(stored[0])
        assert "【子智能体资源" not in messages_json
        assert "ALPHA_SKILL_CONTENT" not in messages_json
        assert "MINT-42" not in messages_json
    finally:
        conn.close()


class QuietModel:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        yield gt.TextDelta(text="成员完成")
        yield gt.UsageDelta(input_tokens=2, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


def test_team_member_dispatch_briefing_is_request_scoped(
    tmp_path: Path,
) -> None:
    conn, workspace = _env(tmp_path)
    try:
        lead = agents.create_agent(
            conn, tenant_id="default", created_by="u", name="协调者",
            system_prompt="你是协调者。", model="parent-model",
            workspace_root=workspace,
        )
        member = agents.create_agent(
            conn, tenant_id="default", created_by="u", name="成员甲",
            system_prompt="你是成员甲。", model="member-model",
            workspace_root=workspace,
        )
        lead_id = str(lead["agentId"])
        member_id = str(member["agentId"])
        workers = [
            agents.create_agent(
                conn, tenant_id="default", created_by="u", name="成员乙",
                system_prompt="你是成员乙。", model="member-model",
                workspace_root=workspace,
            )
        ]
        worker_ids = [member_id, str(workers[0]["agentId"])]
        for agent_id in [lead_id, *worker_ids]:
            agents.publish_agent(
                conn, tenant_id="default", agent_id=agent_id, by="u",
                workspace_root=workspace,
            )
        team = orchestration.create_team(
            conn, tenant_id="default", created_by="u", name="资源组",
            lead_id=lead_id, member_ids=worker_ids, mode="parallel_fanout",
        )
        store = EventStore(conn)
        run = orchestration.start_team_run(
            conn, store, tenant_id="default", team_id=str(team["teamId"]),
            task="联合发布准备", by="u",
        )
        assert process_once(conn)["started"] == 2
        delegation = run["delegations"][0]
        row = conn.execute(
            "SELECT * FROM delegations WHERE delegation_id = ?",
            (delegation["delegationId"],),
        ).fetchone()
        assert row is not None
        payload = json.loads(str(row["payload_json"]))
        turn_id = str(payload["child_turn_id"])
        child_thread = str(row["child_thread_id"])
        settings_row = conn.execute(
            "SELECT settings_json FROM threads WHERE thread_id = ?",
            (child_thread,),
        ).fetchone()
        settings = json.loads(str(settings_row[0]))
        assert "联合发布准备" in settings["dispatchBriefing"]
        assert "你的子任务" in settings["dispatchBriefing"]

        model = QuietModel()
        status = asyncio.run(engine.run_turn(
            conn, store, turn_id, model=model,
            config=engine.EngineConfig(
                model_hint="deepseek-flash", workspace=workspace,
            ),
        ))
        assert status == "completed"
        assert model.requests
        system = model.requests[0].messages[0]
        assert system.role == "system"
        assert "联合发布准备" in system.content
        assert "你是团队成员" in system.content

        # The briefing is not persisted as a chat message in the child thread.
        rows = conn.execute(
            "SELECT content FROM messages WHERE thread_id = ?",
            (child_thread,),
        ).fetchall()
        assert rows
        assert all("你是团队成员" not in str(item[0]) for item in rows)
    finally:
        conn.close()

"""v1.1 subagent delegation: one read-only child, parent integrates the result."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

from polyopus.domains.agents import service as agents
from polyopus.domains.attention import service as attention
from polyopus.domains.conversations import service as conversations
from polyopus.domains.subagents import service as subagents
from polyopus.domains.tools import service as tools
from polyopus.domains.usage import service as usage
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _env(tmp_path: Path):
    conn = m.connect(tmp_path / "subagents.db")
    m.apply(conn, m.discover(MIGRATIONS))
    return conn


def _agent(conn, *, name: str, prompt: str, model: str, publish: bool) -> str:
    row = agents.create_agent(
        conn, tenant_id="default", created_by="u", name=name,
        system_prompt=prompt, model=model,
    )
    if publish:
        agents.publish_agent(conn, tenant_id="default", agent_id=row["agentId"], by="u")
    return str(row["agentId"])


def _subagent(
    conn, parent_id: str, *, name: str, instructions: str,
    model: str | None = None,
    capabilities: dict | None = None,
) -> str:
    row = subagents.create_subagent(
        conn, tenant_id="default", agent_id=parent_id,
        slug="sa-" + str(abs(hash(name)) % 10_000_000),
        name=name, description=f"{name} 的说明", instructions=instructions,
        model=model, capabilities=capabilities, by="u",
    )
    # CAP-10: a thread pins the published capability snapshot, so a subagent
    # added after v1 must be published before it can be delegated to.
    agents.publish_agent(conn, tenant_id="default", agent_id=parent_id, by="u")
    return str(row["subagentId"])


def _thread(
    conn, parent_id: str, subagent_ids: list[str] | None = None,
) -> str:
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="委派会话",
        agent_id=parent_id,
    )
    if subagent_ids is not None:
        conversations.update_thread(
            conn, tenant_id="default", owner_id="u",
            thread_id=thread.thread_id,
            settings={"subagentIds": subagent_ids},
        )
    return str(thread.thread_id)


class DelegatingParent:
    """First round delegates; second round answers from the tool result."""

    def __init__(self, child_id: str) -> None:
        self.child_id = child_id
        self.requests: list[gt.ModelRequest] = []
        self.tool_output = ""

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if len(self.requests) == 1:
            assert any(tool.name == "subagent.delegate" for tool in req.tools)
            yield gt.ToolCallDelta(
                id="tc_parent", name="subagent_delegate",
                arguments_json=json.dumps(
                    {"agent_id": self.child_id, "task": "读取 notes.txt 并总结"},
                    ensure_ascii=False,
                ),
            )
            yield gt.UsageDelta(input_tokens=10, output_tokens=2)
            yield gt.FinishDelta(reason="tool_calls")
            return
        for message in reversed(req.messages):
            if message.role == "tool":
                self.tool_output = message.content
                break
        yield gt.TextDelta(text="父回答：已收到子结论")
        yield gt.UsageDelta(input_tokens=5, output_tokens=3)
        yield gt.FinishDelta(reason="stop")


class Recorder:
    """Records the request and answers normally (negative-path checks)."""

    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        yield gt.TextDelta(text="好的")
        yield gt.UsageDelta(input_tokens=1, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


class ReadingChild:
    """First round reads notes.txt; second round summarizes it."""

    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []
        self.read_output = ""

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if len(self.requests) == 1:
            assert any(tool.name == "fs.read" for tool in req.tools)
            assert not any(tool.name == "subagent.delegate" for tool in req.tools)
            yield gt.ToolCallDelta(
                id="tc_child", name="fs_read",
                arguments_json=json.dumps({"path": "notes.txt"}),
            )
            yield gt.UsageDelta(input_tokens=8, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        for message in reversed(req.messages):
            if message.role == "tool":
                self.read_output = message.content
                break
        yield gt.TextDelta(text="子结论：notes.txt 写着 alpha")
        yield gt.UsageDelta(input_tokens=12, output_tokens=4)
        yield gt.FinishDelta(reason="stop")


def test_parent_delegates_to_subagent(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    parent_id = _agent(
        conn, name="主专家", prompt="你负责拆解任务。", model="parent-model",
        publish=True,
    )
    child_id = _subagent(
        conn, parent_id, name="分析员",
        instructions="你负责只读调查并给结论。", model="child-model",
    )
    thread_id = _thread(conn, parent_id, [child_id])
    store = EventStore(conn)
    turn_id, _ = conversations.post_turn(
        conn, store, tenant_id="default", owner_id="u",
        thread_id=thread_id, content="请委派子智能体读一下说明",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.txt").write_text("alpha\nbeta\n", encoding="utf-8")

    parent = DelegatingParent(child_id)
    child = ReadingChild()
    status = asyncio.run(engine.run_turn(
        conn, store, turn_id, owner="test", model=parent,
        config=engine.EngineConfig(
            workspace=ws, subagent_model=child, max_tool_rounds=2,
        ),
    ))
    assert status == "completed"

    # parent saw the child summary as its tool result
    assert "子结论：notes.txt 写着 alpha" in parent.tool_output
    # child actually read the file through the jailed tool
    assert "alpha" in child.read_output or "alpha" in parent.tool_output

    types = {
        row[0] for row in conn.execute(
            "SELECT type FROM events WHERE turn_id = ?", (turn_id,)
        ).fetchall()
    }
    assert {
        "subagent.started", "subagent.completed", "subagent.round",
        "subagent.tool",
    } <= types
    assert "tool.started" in types and "tool.completed" in types

    names = [
        json.loads(row[0]).get("name")
        for row in conn.execute(
            "SELECT payload_json FROM events WHERE turn_id = ? AND type = 'tool.started'",
            (turn_id,),
        ).fetchall()
    ]
    assert "子智能体 · 分析员" in names
    assert "子智能体 · fs.read" in names

    # Regression: the assistant tool-call ids must match the tool results.
    # Real OpenAI-compatible providers reject the next round otherwise.
    saved = conn.execute(
        "SELECT messages_json FROM subagent_runs WHERE parent_turn_id = ?",
        (turn_id,),
    ).fetchone()
    assert saved is not None
    child_messages = json.loads(saved[0])
    call_ids = [
        call["id"]
        for message in child_messages if message["role"] == "assistant"
        for call in message.get("tool_calls") or []
    ]
    tool_ids = [
        message["tool_call_id"]
        for message in child_messages if message["role"] == "tool"
    ]
    assert call_ids == tool_ids

    usage = conn.execute(
        "SELECT model, input_tokens, output_tokens, finish_reason, round"
        " FROM usage_ledger"
        " WHERE turn_id = ? ORDER BY id", (turn_id,),
    ).fetchall()
    # Per-attempt rows: parent delegate, two child rounds, parent final.
    assert len(usage) == 4
    assert any(row[0] == "child-model" for row in usage)
    assert any(row[0] == "parent-model" for row in usage)
    assert all(row["finish_reason"] for row in usage)
    assert sorted(row["round"] for row in usage if row[0] == "child-model") == [1, 2]
    conn.close()


def test_pinned_thread_uses_frozen_subagent_instructions(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    parent_id = _agent(
        conn, name="快照专家", prompt="负责委派。", model="parent-model",
        publish=True,
    )
    child_id = _subagent(
        conn, parent_id, name="冻结子智能体",
        instructions="v1 指令：只读调查。", model="child-model",
    )
    thread_id = _thread(conn, parent_id, [child_id])

    # Live edit without republishing must not affect the pinned thread.
    subagents.update_subagent(
        conn, tenant_id="default", agent_id=parent_id,
        subagent_id=child_id, instructions="v2 指令：不要执行。", by="u",
    )

    ws = tmp_path / "ws"
    ws.mkdir()
    child = ReadingChild()
    status = asyncio.run(engine.run_turn(
        conn, EventStore(conn), _post(conn, thread_id), owner="test",
        model=DelegatingParent(child_id),
        config=engine.EngineConfig(
            workspace=ws, subagent_model=child, max_tool_rounds=2,
        ),
    ))
    assert status == "completed"
    system = str(child.requests[0].messages[0].content)
    assert "v1 指令" in system
    assert "v2 指令" not in system


def _post(conn, thread_id: str) -> str:
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread_id, content="请委派子智能体",
    )
    return turn_id


def test_child_usage_is_attributed_to_subagent(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    parent_id = _agent(
        conn, name="用量父专家", prompt="负责委派。", model="parent-model",
        publish=True,
    )
    child_id = _subagent(
        conn, parent_id, name="用量子智能体",
        instructions="只读。", model="child-model",
    )
    thread_id = _thread(conn, parent_id, [child_id])
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.txt").write_text("alpha\n", encoding="utf-8")
    child = ReadingChild()
    status = asyncio.run(engine.run_turn(
        conn, EventStore(conn), _post(conn, thread_id), owner="test",
        model=DelegatingParent(child_id),
        config=engine.EngineConfig(
            workspace=ws, subagent_model=child, max_tool_rounds=2,
        ),
    ))
    assert status == "completed"

    row = conn.execute(
        "SELECT agent_id, delegation_id, input_tokens, output_tokens"
        " FROM usage_ledger WHERE subagent_id = ?",
        (child_id,),
    ).fetchone()
    assert row is not None
    assert str(row["agent_id"]) == parent_id
    assert row["delegation_id"]
    assert int(row["input_tokens"]) > 0
    assert int(row["output_tokens"]) > 0

    child_run = conn.execute(
        "SELECT capabilities_hash FROM subagent_runs"
        " WHERE delegation_id = ?",
        (str(row["delegation_id"]),),
    ).fetchone()
    assert child_run is not None and child_run["capabilities_hash"]

    summary = usage.summary(
        conn, tenant_id="default", group_by="subagent", window="day",
    )
    assert any(
        item["subagentId"] == child_id for item in summary["items"]
    )
    assert summary["bySubagent"]


def test_child_default_profile_cannot_write(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    parent_id = _agent(
        conn, name="默认只读父专家", prompt="负责委派。", model="parent-model",
        publish=True,
    )
    child_id = _subagent(
        conn, parent_id, name="默认只读子智能体",
        instructions="只读。", model="child-model",
    )
    thread_id = _thread(conn, parent_id, [child_id])
    ws = tmp_path / "ws"
    ws.mkdir()
    child = Recorder()
    status = asyncio.run(engine.run_turn(
        conn, EventStore(conn), _post(conn, thread_id), owner="test",
        model=DelegatingParent(child_id),
        config=engine.EngineConfig(workspace=ws, subagent_model=child),
    ))
    assert status == "completed"
    names = {tool.name for tool in child.requests[0].tools}
    assert "fs.read" in names
    assert "fs.write" not in names


def test_child_grant_cannot_exceed_parent_tools(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    parent_id = _agent(
        conn, name="禁用写入父专家", prompt="负责委派。", model="parent-model",
        publish=False,
    )
    child_id = _subagent(
        conn, parent_id, name="申请写入子智能体",
        instructions="申请写入。", model="child-model",
        capabilities={"tools": ["fs.read", "fs.write"]},
    )
    # Parent publishes again with fs.write disabled; the child grant remains
    # in its profile but cannot exceed the parent snapshot.
    items = tools.agent_bindings(
        conn, tenant_id="default", agent_id=parent_id,
    )["items"]
    tools.set_agent_bindings(
        conn, tenant_id="default", agent_id=parent_id,
        items=[
            {**item, "enabled": False if item["toolKey"] == "fs.write"
             else item["enabled"]}
            for item in items
        ],
    )
    agents.publish_agent(conn, tenant_id="default", agent_id=parent_id, by="u")
    thread_id = _thread(conn, parent_id, [child_id])
    ws = tmp_path / "ws"
    ws.mkdir()
    child = Recorder()
    status = asyncio.run(engine.run_turn(
        conn, EventStore(conn), _post(conn, thread_id), owner="test",
        model=DelegatingParent(child_id),
        config=engine.EngineConfig(workspace=ws, subagent_model=child),
    ))
    assert status == "completed"
    names = {tool.name for tool in child.requests[0].tools}
    assert "fs.read" in names
    assert "fs.write" not in names


def test_unselected_or_deleted_subagents_are_not_delegatable(
    tmp_path: Path,
) -> None:
    conn = _env(tmp_path)
    parent_id = _agent(
        conn, name="主专家", prompt="你负责拆解任务。", model="parent-model",
        publish=True,
    )
    child_id = _subagent(
        conn, parent_id, name="分析员",
        instructions="你负责只读调查。", model="child-model",
    )
    store = EventStore(conn)

    # Explicit empty selection: the tool is not advertised at all.
    empty_thread = _thread(conn, parent_id, [])
    empty_turn, _ = conversations.post_turn(
        conn, store, tenant_id="default", owner_id="u",
        thread_id=empty_thread, content="你好",
    )
    parent = Recorder()
    asyncio.run(engine.run_turn(
        conn, store, empty_turn, owner="test", model=parent,
        config=engine.EngineConfig(),
    ))
    assert parent.requests and not any(
        tool.name == "subagent.delegate" for tool in parent.requests[0].tools
    )

    # Deleted definition: republish so new threads no longer snapshot it.
    subagents.delete_subagent(
        conn, tenant_id="default", agent_id=parent_id,
        subagent_id=child_id, by="u",
    )
    agents.publish_agent(
        conn, tenant_id="default", agent_id=parent_id, by="u",
    )
    stale_thread = _thread(conn, parent_id, [child_id])
    stale_turn, _ = conversations.post_turn(
        conn, store, tenant_id="default", owner_id="u",
        thread_id=stale_thread, content="你好",
    )
    stale_parent = Recorder()
    asyncio.run(engine.run_turn(
        conn, store, stale_turn, owner="test", model=stale_parent,
        config=engine.EngineConfig(),
    ))
    assert stale_parent.requests and not any(
        tool.name == "subagent.delegate"
        for tool in stale_parent.requests[0].tools
    )
    conn.close()


def test_installed_subagents_inherit_into_new_thread(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    parent_id = _agent(
        conn, name="主专家", prompt="你负责拆解任务。", model="parent-model",
        publish=True,
    )
    other_id = _agent(
        conn, name="另一个专家", prompt="另一个。", model="parent-model",
        publish=True,
    )
    child_id = _subagent(
        conn, parent_id, name="分析员",
        instructions="你负责只读调查。", model="child-model",
    )

    rows = {
        row["subagentId"]: row for row in subagents.list_subagents(
            conn, tenant_id="default", agent_id=parent_id,
        )
    }
    assert set(rows) == {child_id, "general-purpose"}
    assert rows[child_id]["model"] == "child-model"
    assert [row["subagentId"] for row in subagents.list_subagents(
        conn, tenant_id="default", agent_id=other_id,
    )] == ["general-purpose"]

    inherited = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", agent_id=parent_id,
    )
    assert set(inherited.settings["subagentIds"]) == {
        child_id, "general-purpose",
    }

    explicit = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", agent_id=parent_id,
        settings={"subagentIds": []},
    )
    assert explicit.settings.get("subagentIds") == []
    conn.close()


class CancellingChild:
    """Emits enough deltas for the engine to observe a human stop."""

    def __init__(self, conn, turn_id: str) -> None:
        self.conn = conn
        self.turn_id = turn_id

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        for index in range(24):
            if index == 8:
                self.conn.execute(
                    "UPDATE turns SET status = 'cancel_requested' WHERE turn_id = ?",
                    (self.turn_id,),
                )
                self.conn.commit()
            yield gt.TextDelta(text=f"child-{index} ")
            await asyncio.sleep(0)
        yield gt.UsageDelta(input_tokens=4, output_tokens=24)
        yield gt.FinishDelta(reason="stop")


def test_parent_stop_cancels_a_running_child(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    parent_id = _agent(
        conn, name="主专家", prompt="你负责拆解任务。", model="parent-model",
        publish=True,
    )
    child_id = _subagent(
        conn, parent_id, name="慢分析员",
        instructions="你负责只读调查。", model="child-model",
    )
    thread_id = _thread(conn, parent_id, [child_id])
    store = EventStore(conn)
    turn_id, _ = conversations.post_turn(
        conn, store, tenant_id="default", owner_id="u",
        thread_id=thread_id, content="请委派子智能体调查",
    )
    parent = DelegatingParent(child_id)
    status = asyncio.run(engine.run_turn(
        conn, store, turn_id, owner="test", model=parent,
        config=engine.EngineConfig(subagent_model=CancellingChild(conn, turn_id)),
    ))
    assert status == "cancelled"
    row = conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    assert row[0] == "cancelled"
    types = {
        row[0] for row in conn.execute(
            "SELECT type FROM events WHERE turn_id = ?", (turn_id,)
        ).fetchall()
    }
    assert "subagent.cancelled" in types
    conn.close()


class WritingChild:
    """Calls fs.write once; after the tool result it summarizes."""

    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []
        self.tool_output = ""

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        has_tool_result = any(message.role == "tool" for message in req.messages)
        if not has_tool_result:
            assert any(tool.name == "fs.write" for tool in req.tools)
            yield gt.ToolCallDelta(
                id="tc_child_write", name="fs_write",
                arguments_json=json.dumps(
                    {"path": "out.txt", "content": "alpha"}
                ),
            )
            yield gt.UsageDelta(input_tokens=6, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        for message in reversed(req.messages):
            if message.role == "tool":
                self.tool_output = message.content
                break
        yield gt.TextDelta(text="子结论：写入流程结束")
        yield gt.UsageDelta(input_tokens=8, output_tokens=3)
        yield gt.FinishDelta(reason="stop")


def _pending_approval(conn, turn_id: str) -> str:
    row = conn.execute(
        "SELECT approval_id FROM approvals WHERE turn_id = ? AND status = 'pending'"
        " ORDER BY id DESC LIMIT 1", (turn_id,),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _write_flow(tmp_path: Path) -> tuple[Path, sqlite3.Connection, str, str]:
    conn = _env(tmp_path)
    parent_id = _agent(
        conn, name="主专家", prompt="你负责拆解任务。", model="parent-model",
        publish=True,
    )
    child_id = _subagent(
        conn, parent_id, name="写入专家",
        instructions="你负责写文件。", model="child-model",
        capabilities={"tools": ["fs.read", "fs.write"]},
    )
    thread_id = _thread(conn, parent_id, [child_id])
    store = EventStore(conn)
    turn_id, _ = conversations.post_turn(
        conn, store, tenant_id="default", owner_id="u",
        thread_id=thread_id, content="请委派子智能体写一个文件",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = engine.EngineConfig(
        workspace=ws, subagent_model=WritingChild(), subagent_max_rounds=3,
    )
    status = asyncio.run(engine.run_turn(
        conn, store, turn_id, owner="test",
        model=DelegatingParent(child_id), config=cfg,
    ))
    assert status == "waiting_approval"
    approval_id = _pending_approval(conn, turn_id)
    return ws, conn, turn_id, approval_id


def test_child_write_waits_then_executes_after_approval(tmp_path: Path) -> None:
    ws, conn, turn_id, approval_id = _write_flow(tmp_path)
    assert not (ws / "out.txt").exists()
    row = conn.execute(
        "SELECT status, approval_id, pending_json FROM subagent_runs"
        " WHERE parent_turn_id = ?", (turn_id,),
    ).fetchone()
    assert row is not None
    assert row["status"] == "waiting_approval"
    assert row["approval_id"] == approval_id
    assert row["pending_json"]
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()[0] == "waiting_approval"

    thread_id = str(conn.execute(
        "SELECT thread_id FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()[0])
    store = EventStore(conn)
    attention.resolve(
        conn, store, tenant_id="default", thread_id=thread_id,
        approval_id=approval_id, decision="approved", by="u",
    )
    status = engine.resume_after_approval(
        conn, store, turn_id, owner="test", decision="approved",
        config=engine.EngineConfig(
            workspace=ws, subagent_model=WritingChild(), subagent_max_rounds=3,
        ),
    )
    assert status == "completed"
    assert (ws / "out.txt").read_text(encoding="utf-8") == "alpha"
    assert conn.execute(
        "SELECT status FROM subagent_runs WHERE parent_turn_id = ?", (turn_id,)
    ).fetchone()[0] == "completed"
    types = {
        row[0] for row in conn.execute(
            "SELECT type FROM events WHERE turn_id = ?", (turn_id,)
        ).fetchall()
    }
    assert {"subagent.waiting", "subagent.completed"} <= types
    conn.close()


def test_child_write_denial_lets_the_child_finish(tmp_path: Path) -> None:
    ws, conn, turn_id, approval_id = _write_flow(tmp_path)
    thread_id = str(conn.execute(
        "SELECT thread_id FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()[0])
    store = EventStore(conn)
    attention.resolve(
        conn, store, tenant_id="default", thread_id=thread_id,
        approval_id=approval_id, decision="denied", by="u",
    )
    status = engine.resume_after_approval(
        conn, store, turn_id, owner="test", decision="denied",
        config=engine.EngineConfig(
            workspace=ws, subagent_model=WritingChild(), subagent_max_rounds=3,
        ),
    )
    assert status == "completed"
    assert not (ws / "out.txt").exists()
    failed = conn.execute(
        "SELECT payload_json FROM events WHERE turn_id = ? AND type = 'tool.failed'",
        (turn_id,),
    ).fetchall()
    assert any("approval_denied" in row[0] for row in failed)
    conn.close()


class TwoWriteChild:
    """Writes two files in separate rounds; each write parks for approval."""

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        tool_count = sum(1 for message in req.messages if message.role == "tool")
        if tool_count == 0:
            yield gt.ToolCallDelta(
                id="tc_w1", name="fs_write",
                arguments_json=json.dumps({"path": "one.txt", "content": "1"}),
            )
            yield gt.UsageDelta(input_tokens=4, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        if tool_count == 1:
            yield gt.ToolCallDelta(
                id="tc_w2", name="fs_write",
                arguments_json=json.dumps({"path": "two.txt", "content": "2"}),
            )
            yield gt.UsageDelta(input_tokens=6, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="两次写入都完成了")
        yield gt.UsageDelta(input_tokens=8, output_tokens=4)
        yield gt.FinishDelta(reason="stop")


def test_child_can_pause_twice_without_finishing_the_parent(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    parent_id = _agent(
        conn, name="主专家", prompt="你负责拆解任务。", model="parent-model",
        publish=True,
    )
    child_id = _subagent(
        conn, parent_id, name="双写专家",
        instructions="你负责写两个文件。", model="child-model",
        capabilities={"tools": ["fs.read", "fs.write"]},
    )
    thread_id = _thread(conn, parent_id, [child_id])
    store = EventStore(conn)
    turn_id, _ = conversations.post_turn(
        conn, store, tenant_id="default", owner_id="u",
        thread_id=thread_id, content="请委派子智能体写两个文件",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = engine.EngineConfig(
        workspace=ws, subagent_model=TwoWriteChild(), subagent_max_rounds=4,
    )
    assert asyncio.run(engine.run_turn(
        conn, store, turn_id, owner="test",
        model=DelegatingParent(child_id), config=cfg,
    )) == "waiting_approval"
    first = _pending_approval(conn, turn_id)
    attention.resolve(
        conn, store, tenant_id="default", thread_id=thread_id,
        approval_id=first, decision="approved", by="u",
    )
    assert engine.resume_after_approval(
        conn, store, turn_id, owner="test", decision="approved",
        config=engine.EngineConfig(
            workspace=ws, subagent_model=TwoWriteChild(), subagent_max_rounds=4,
        ),
    ) == "waiting_approval"
    assert (ws / "one.txt").is_file()
    assert not (ws / "two.txt").exists()
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()[0] == "waiting_approval"

    second = _pending_approval(conn, turn_id)
    assert second != first
    attention.resolve(
        conn, store, tenant_id="default", thread_id=thread_id,
        approval_id=second, decision="approved", by="u",
    )
    assert engine.resume_after_approval(
        conn, store, turn_id, owner="test", decision="approved",
        config=engine.EngineConfig(
            workspace=ws, subagent_model=TwoWriteChild(), subagent_max_rounds=4,
        ),
    ) == "completed"
    assert (ws / "two.txt").read_text(encoding="utf-8") == "2"
    conn.close()

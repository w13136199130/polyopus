"""O-05: subagent budgets, failure settlement, per-round persistence, resume hash."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import AsyncIterator
from pathlib import Path

from polyopus.domains.agents import service as agents
from polyopus.domains.attention import service as attention
from polyopus.domains.conversations import service as conversations
from polyopus.domains.subagents import service as subagents
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _env(tmp_path: Path) -> sqlite3.Connection:
    conn = m.connect(tmp_path / "subagent-rel.db")
    m.apply(conn, m.discover(MIGRATIONS))
    return conn


def _agent(conn: sqlite3.Connection, name: str) -> str:
    row = agents.create_agent(
        conn, tenant_id="default", created_by="u", name=name,
        system_prompt="你负责拆解任务。", model="parent-model",
    )
    agents.publish_agent(
        conn, tenant_id="default", agent_id=row["agentId"], by="u",
    )
    return str(row["agentId"])


def _subagent(
    conn: sqlite3.Connection, parent_id: str, name: str,
    capabilities: dict | None = None,
) -> str:
    row = subagents.create_subagent(
        conn, tenant_id="default", agent_id=parent_id,
        slug="sa-" + str(abs(hash(name)) % 10_000_000),
        name=name, description=f"{name} 的说明",
        instructions="你负责只读调查。", model="child-model",
        capabilities=capabilities, by="u",
    )
    agents.publish_agent(conn, tenant_id="default", agent_id=parent_id, by="u")
    return str(row["subagentId"])


def _thread(
    conn: sqlite3.Connection, parent_id: str, child_id: str,
) -> str:
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="委派会话",
        agent_id=parent_id,
    )
    conversations.update_thread(
        conn, tenant_id="default", owner_id="u",
        thread_id=thread.thread_id,
        settings={"subagentIds": [child_id]},
    )
    return str(thread.thread_id)


def _post(conn: sqlite3.Connection, thread_id: str) -> str:
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread_id, content="请委派子智能体",
    )
    return turn_id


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
                arguments_json=json.dumps(
                    {"agent_id": self.child_id, "task": "调查一下"},
                    ensure_ascii=False,
                ),
            )
            yield gt.UsageDelta(input_tokens=5, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="父回答")
        yield gt.UsageDelta(input_tokens=2, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


class LoopingChild:
    def __init__(self) -> None:
        self.calls = 0

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.calls += 1
        yield gt.ToolCallDelta(
            id=f"tc_loop_{self.calls}", name="fs_read",
            arguments_json=json.dumps({"path": f"missing_{self.calls}.txt"}),
        )
        yield gt.UsageDelta(input_tokens=3, output_tokens=1)
        yield gt.FinishDelta(reason="tool_calls")


class BudgetChild:
    def __init__(self) -> None:
        self.calls = 0

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.calls += 1
        yield gt.UsageDelta(input_tokens=60, output_tokens=5)
        yield gt.TextDelta(text="不应到达")


class TimeoutChild:
    def __init__(self) -> None:
        self.calls = 0

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.calls += 1
        yield gt.UsageDelta(input_tokens=7, output_tokens=2)
        await asyncio.sleep(5)
        yield gt.TextDelta(text="迟到")


class WritingChild:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if not any(message.role == "tool" for message in req.messages):
            yield gt.ToolCallDelta(
                id="tc_write", name="fs_write",
                arguments_json=json.dumps({"path": "out.txt", "content": "alpha"}),
            )
            yield gt.UsageDelta(input_tokens=4, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="写好了")
        yield gt.UsageDelta(input_tokens=3, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


def _setup(tmp_path: Path) -> tuple[sqlite3.Connection, str, str, str]:
    conn = _env(tmp_path)
    parent_id = _agent(conn, "父专家")
    child_id = _subagent(conn, parent_id, "子专家")
    thread_id = _thread(conn, parent_id, child_id)
    return conn, parent_id, child_id, thread_id


def _latest_turn(conn: sqlite3.Connection) -> tuple[str, str]:
    row = conn.execute(
        "SELECT turn_id, thread_id FROM turns ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return str(row["turn_id"]), str(row["thread_id"])


def test_child_round_limit_fails_without_fake_completion(tmp_path: Path) -> None:
    conn, _parent_id, child_id, thread_id = _setup(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    child = LoopingChild()
    status = asyncio.run(engine.run_turn(
        conn, EventStore(conn), _post(conn, thread_id), owner="test",
        model=DelegatingParent(child_id),
        config=engine.EngineConfig(
            workspace=ws, subagent_model=child, subagent_max_rounds=2,
        ),
    ))
    assert status == "completed"
    assert child.calls == 2  # strictly max_rounds, not max_rounds + 1
    turn_id, _ = _latest_turn(conn)
    row = conn.execute(
        "SELECT status, rounds, usage_json, messages_json FROM subagent_runs"
        " WHERE parent_turn_id = ?",
        (turn_id,),
    ).fetchone()
    assert row is not None
    assert row["status"] == "failed"
    assert int(row["rounds"]) == 2
    usage_row = json.loads(str(row["usage_json"]))
    assert (usage_row["input_tokens"], usage_row["output_tokens"]) == (6, 2)
    messages = json.loads(str(row["messages_json"]))
    assert sum(1 for item in messages if item["role"] == "tool") == 2
    failed = conn.execute(
        "SELECT payload_json FROM events WHERE type = 'tool.failed'"
        " ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert failed is not None and "SUBAGENT_MAX_ROUNDS" in failed[0]
    ledger = conn.execute(
        "SELECT COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0)"
        " FROM usage_ledger WHERE subagent_id = ?",
        (child_id,),
    ).fetchone()
    assert (int(ledger[0]), int(ledger[1])) == (6, 2)
    conn.close()


def test_child_token_budget_fails_and_settles_usage(tmp_path: Path) -> None:
    conn, _parent_id, child_id, thread_id = _setup(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    child = BudgetChild()
    status = asyncio.run(engine.run_turn(
        conn, EventStore(conn), _post(conn, thread_id), owner="test",
        model=DelegatingParent(child_id),
        config=engine.EngineConfig(
            workspace=ws, subagent_model=child, subagent_max_tokens=50,
        ),
    ))
    assert status == "completed"
    assert child.calls == 1
    turn_id, _ = _latest_turn(conn)
    row = conn.execute(
        "SELECT status, usage_json FROM subagent_runs WHERE parent_turn_id = ?",
        (turn_id,),
    ).fetchone()
    assert row["status"] == "failed"
    assert json.loads(str(row["usage_json"]))["input_tokens"] == 60
    failed = conn.execute(
        "SELECT payload_json FROM events WHERE type = 'tool.failed'"
        " ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert failed is not None and "SUBAGENT_BUDGET_EXCEEDED" in failed[0]
    ledger = conn.execute(
        "SELECT COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0)"
        " FROM usage_ledger WHERE subagent_id = ?",
        (child_id,),
    ).fetchone()
    assert (int(ledger[0]), int(ledger[1])) == (60, 5)
    conn.close()


def test_child_timeout_fails_fast_and_settles_usage(tmp_path: Path) -> None:
    conn, _parent_id, _child_id, thread_id = _setup(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    child = TimeoutChild()
    started = time.monotonic()
    status = asyncio.run(engine.run_turn(
        conn, EventStore(conn), _post(conn, thread_id), owner="test",
        model=DelegatingParent(_child_id),
        config=engine.EngineConfig(
            workspace=ws, subagent_model=child, subagent_timeout_seconds=0.1,
        ),
    ))
    assert status == "completed"
    assert time.monotonic() - started < 3
    assert child.calls == 1
    turn_id, _ = _latest_turn(conn)
    row = conn.execute(
        "SELECT status, usage_json FROM subagent_runs WHERE parent_turn_id = ?",
        (turn_id,),
    ).fetchone()
    assert row["status"] == "failed"
    assert json.loads(str(row["usage_json"]))["input_tokens"] == 7
    failed = conn.execute(
        "SELECT payload_json FROM events WHERE type = 'tool.failed'"
        " ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert failed is not None and "SUBAGENT_TIMEOUT" in failed[0]
    conn.close()


class CancellingChild:
    def __init__(self, conn: sqlite3.Connection, turn_id: str) -> None:
        self.conn = conn
        self.turn_id = turn_id

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        yield gt.UsageDelta(input_tokens=4, output_tokens=2)
        self.conn.execute(
            "UPDATE turns SET status = 'cancel_requested' WHERE turn_id = ?",
            (self.turn_id,),
        )
        self.conn.commit()
        for index in range(6):
            yield gt.TextDelta(text=f"x{index}")
            await asyncio.sleep(0)
        yield gt.FinishDelta(reason="stop")


def test_child_cancel_persists_cancelled_status_and_usage(tmp_path: Path) -> None:
    conn, _parent_id, child_id, thread_id = _setup(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    turn_id = _post(conn, thread_id)
    status = asyncio.run(engine.run_turn(
        conn, EventStore(conn), turn_id, owner="test",
        model=DelegatingParent(child_id),
        config=engine.EngineConfig(
            workspace=ws, subagent_model=CancellingChild(conn, turn_id),
        ),
    ))
    assert status == "cancelled"
    row = conn.execute(
        "SELECT status, usage_json FROM subagent_runs WHERE parent_turn_id = ?",
        (turn_id,),
    ).fetchone()
    assert row["status"] == "cancelled"
    usage_row = json.loads(str(row["usage_json"]))
    assert (usage_row["input_tokens"], usage_row["output_tokens"]) == (4, 2)
    ledger = conn.execute(
        "SELECT COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0)"
        " FROM usage_ledger WHERE subagent_id = ?",
        (child_id,),
    ).fetchone()
    assert (int(ledger[0]), int(ledger[1])) == (4, 2)
    types = {
        row[0] for row in conn.execute(
            "SELECT type FROM events WHERE turn_id = ?", (turn_id,),
        ).fetchall()
    }
    assert "subagent.cancelled" in types
    conn.close()


def test_resume_rejects_changed_subagent_capabilities(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    parent_id = _agent(conn, "写入父专家")
    child_id = _subagent(
        conn, parent_id, "写入子专家",
        capabilities={"tools": ["fs.read", "fs.write"]},
    )
    thread_id = _thread(conn, parent_id, child_id)
    turn_id = _post(conn, thread_id)
    ws = tmp_path / "ws"
    ws.mkdir()
    status = asyncio.run(engine.run_turn(
        conn, EventStore(conn), turn_id, owner="test",
        model=DelegatingParent(child_id),
        config=engine.EngineConfig(
            workspace=ws, subagent_model=WritingChild(), subagent_max_rounds=3,
        ),
    ))
    assert status == "waiting_approval"
    approval_id = str(conn.execute(
        "SELECT approval_id FROM approvals WHERE turn_id = ? AND status = 'pending'"
        " ORDER BY id DESC LIMIT 1", (turn_id,),
    ).fetchone()[0])
    conn.execute(
        "UPDATE subagent_runs SET capabilities_hash = 'tampered'"
        " WHERE parent_turn_id = ?",
        (turn_id,),
    )
    conn.commit()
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
    assert not (ws / "out.txt").exists()
    assert conn.execute(
        "SELECT status FROM subagent_runs WHERE parent_turn_id = ?", (turn_id,),
    ).fetchone()[0] == "failed"
    failed = conn.execute(
        "SELECT payload_json FROM events WHERE turn_id = ? AND type = 'tool.failed'",
        (turn_id,),
    ).fetchall()
    assert any("SUBAGENT_CAPABILITIES_CHANGED" in row[0] for row in failed)
    conn.close()

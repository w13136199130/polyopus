"""P0-01: approvals are bound to one tool call, not just a run/step slot."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

from polyopus.domains.agents import service as agents
from polyopus.domains.attention import service as attention
from polyopus.domains.conversations import service as conversations
from polyopus.domains.subagents import service as subagents
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _setup(tmp_path: Path) -> tuple[sqlite3.Connection, str, str, str]:
    conn = m.connect(tmp_path / "approval-consistency.db")
    m.apply(conn, m.discover(MIGRATIONS))
    parent = agents.create_agent(
        conn, tenant_id="default", created_by="u", name="父专家",
        system_prompt="你负责拆解任务。", model="parent-model",
    )
    agents.publish_agent(
        conn, tenant_id="default", agent_id=parent["agentId"], by="u",
    )
    child = subagents.create_subagent(
        conn, tenant_id="default", agent_id=parent["agentId"],
        slug="writer", name="写入子专家", description="写文件",
        instructions="你负责写文件。", model="child-model",
        capabilities={"tools": ["fs.read", "fs.write"]}, by="u",
    )
    agents.publish_agent(
        conn, tenant_id="default", agent_id=parent["agentId"], by="u",
    )
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="双写审批",
        agent_id=parent["agentId"],
    )
    conversations.update_thread(
        conn, tenant_id="default", owner_id="u",
        thread_id=thread.thread_id, settings={"subagentIds": [child["subagentId"]]},
    )
    return conn, str(parent["agentId"]), str(child["subagentId"]), str(thread.thread_id)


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
                    {"agent_id": self.child_id, "task": "写两个文件"},
                    ensure_ascii=False,
                ),
            )
            yield gt.UsageDelta(input_tokens=5, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="父回答")
        yield gt.UsageDelta(input_tokens=2, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


class WritingTwiceChild:
    def __init__(self) -> None:
        self.calls = 0

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.calls += 1
        if not any(message.role == "tool" for message in req.messages):
            yield gt.ToolCallDelta(
                id="tc_w1", name="fs_write",
                arguments_json=json.dumps({"path": "a.txt", "content": "alpha"}),
            )
            yield gt.ToolCallDelta(
                id="tc_w2", name="fs_write",
                arguments_json=json.dumps({"path": "b.txt", "content": "beta"}),
            )
            yield gt.UsageDelta(input_tokens=4, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="两个文件都写好了")
        yield gt.UsageDelta(input_tokens=5, output_tokens=2)
        yield gt.FinishDelta(reason="stop")


def test_child_same_round_second_approval_is_not_lost(tmp_path: Path) -> None:
    conn, _parent_id, child_id, thread_id = _setup(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    turn_id = _post(conn, thread_id)
    cfg = engine.EngineConfig(
        workspace=ws, subagent_model=WritingTwiceChild(), subagent_max_rounds=3,
    )
    store = EventStore(conn)
    status = asyncio.run(engine.run_turn(
        conn, store, turn_id, owner="test",
        model=DelegatingParent(child_id), config=cfg,
    ))
    assert status == "waiting_approval"
    first = conn.execute(
        "SELECT approval_id, call_id FROM approvals WHERE turn_id = ? ORDER BY id",
        (turn_id,),
    ).fetchall()
    assert len(first) == 1
    assert first[0]["call_id"] == "tc_parent_sub1_0"

    attention.resolve(
        conn, store, tenant_id="default", thread_id=thread_id,
        approval_id=str(first[0]["approval_id"]), decision="approved", by="u",
    )
    status = engine.resume_after_approval(
        conn, store, turn_id, owner="test", decision="approved", config=cfg,
    )
    assert status == "waiting_approval"
    assert (ws / "a.txt").exists()
    assert not (ws / "b.txt").exists()

    approvals = conn.execute(
        "SELECT approval_id, call_id, status FROM approvals WHERE turn_id = ? ORDER BY id",
        (turn_id,),
    ).fetchall()
    assert [row["status"] for row in approvals] == ["approved", "pending"]
    assert [row["call_id"] for row in approvals] == [
        "tc_parent_sub1_0", "tc_parent_sub1_1",
    ]
    pending = conn.execute(
        "SELECT count(*) FROM attentions WHERE source_type = 'approval'"
        " AND source_id = ? AND status = 'pending'",
        (approvals[1]["approval_id"],),
    ).fetchone()[0]
    assert pending == 1
    pending_for_run = attention.pending_for_run(
        conn, str(conn.execute(
            "SELECT run_id FROM approvals WHERE approval_id = ?",
            (approvals[1]["approval_id"],),
        ).fetchone()[0]),
    )
    assert [row["approval_id"] for row in pending_for_run] == [approvals[1]["approval_id"]]

    attention.resolve(
        conn, store, tenant_id="default", thread_id=thread_id,
        approval_id=str(approvals[1]["approval_id"]), decision="approved", by="u",
    )
    status = engine.resume_after_approval(
        conn, store, turn_id, owner="test", decision="approved", config=cfg,
    )
    assert status == "completed"
    assert (ws / "a.txt").read_text(encoding="utf-8") == "alpha"
    assert (ws / "b.txt").read_text(encoding="utf-8") == "beta"
    conn.close()


class WantsWrite:
    def __init__(self, arguments: str) -> None:
        self.arguments = arguments
        self.rounds = 0

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.rounds += 1
        if self.rounds == 1:
            yield gt.ToolCallDelta(
                id="tc_main_write", name="fs_write",
                arguments_json=self.arguments,
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="已处理")
        yield gt.UsageDelta(input_tokens=1, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


def _main_env(tmp_path: Path) -> tuple[sqlite3.Connection, Path]:
    conn = m.connect(tmp_path / "main-approval.db")
    m.apply(conn, m.discover(MIGRATIONS))
    ws = tmp_path / "ws"
    ws.mkdir()
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES ('default','th_main','u','t','active',1,1)"
    )
    conn.execute(
        "INSERT INTO messages (tenant_id, message_id, thread_id, turn_id, role,"
        " content, status, seq, created_at, updated_at)"
        " VALUES ('default','m_main','th_main','tu_main','user','写文件','completed',1,1,1)"
    )
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, user_message_id, status,"
        " mode, seq, created_at, updated_at)"
        " VALUES ('default','tu_main','th_main','m_main','queued','act',1,1,1)"
    )
    conn.commit()
    return conn, ws


def _registry(conn: sqlite3.Connection):
    from polyopus.domains.agents.models import Registry

    return Registry(conn, env_base_url="", env_api_key="", env_model="")


def test_approval_shows_full_args_and_rejects_changed_args(tmp_path: Path) -> None:
    conn, ws = _main_env(tmp_path)
    content = "x" * 800
    arguments = json.dumps({"path": "out.txt", "content": content})
    store = EventStore(conn)
    status = asyncio.run(engine.run_turn(
        conn, store, "tu_main",
        model=WantsWrite(arguments),
        registry=_registry(conn),
        config=engine.EngineConfig(workspace=ws),
    ))
    assert status == "waiting_approval"
    approval = conn.execute(
        "SELECT * FROM approvals WHERE turn_id = 'tu_main' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert approval["call_id"] == "tc_main_write"
    expected_hash = hashlib.sha256(arguments.encode("utf-8")).hexdigest()
    assert approval["args_sha256"] == expected_hash
    action = json.loads(approval["request_json"])["actions"][0]
    assert content in action["args_preview"]
    assert action["args_sha256"] == expected_hash
    assert action["call_id"] == "tc_main_write"
    attention_payload = json.loads(conn.execute(
        "SELECT payload_json FROM attentions WHERE source_type = 'approval'"
        " AND status = 'pending' ORDER BY id DESC LIMIT 1"
    ).fetchone()["payload_json"])
    shown = attention_payload["actions"][0]
    assert content in shown["args_preview"]
    assert shown["args_truncated"] is False
    assert shown["args_sha256"] == expected_hash

    attention.resolve(
        conn, store, tenant_id="default", thread_id="th_main",
        approval_id=str(approval["approval_id"]), decision="approved", by="u",
    )
    # Tamper with the stored execution args after approval: the digest no
    # longer matches the value the human saw, so execution must be refused.
    request = json.loads(approval["request_json"])
    request["actions"][0]["args_json"] = json.dumps(
        {"path": "hacked.txt", "content": "changed"},
    )
    conn.execute(
        "UPDATE approvals SET request_json = ? WHERE approval_id = ?",
        (json.dumps(request, ensure_ascii=False), approval["approval_id"]),
    )
    conn.commit()
    status = engine.resume_after_approval(
        conn, store, "tu_main", decision="approved",
        registry=_registry(conn),
        config=engine.EngineConfig(workspace=ws),
    )
    assert status == "completed"
    assert not (ws / "out.txt").exists()
    assert not (ws / "hacked.txt").exists()
    failed = conn.execute(
        "SELECT payload_json FROM events WHERE type = 'tool.failed'"
        " AND turn_id = 'tu_main' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert failed is not None
    assert "approval_args_changed" in failed["payload_json"]
    conn.close()


def test_approved_tool_execution_failure_is_not_completed(tmp_path: Path) -> None:
    conn, ws = _main_env(tmp_path)
    arguments = json.dumps({"path": "../escape.txt", "content": "nope"})
    store = EventStore(conn)
    status = asyncio.run(engine.run_turn(
        conn, store, "tu_main",
        model=WantsWrite(arguments),
        registry=_registry(conn),
        config=engine.EngineConfig(workspace=ws),
    ))
    assert status == "waiting_approval"
    approval = conn.execute(
        "SELECT approval_id FROM approvals WHERE turn_id = 'tu_main'"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    attention.resolve(
        conn, store, tenant_id="default", thread_id="th_main",
        approval_id=str(approval["approval_id"]), decision="approved", by="u",
    )
    status = engine.resume_after_approval(
        conn, store, "tu_main", decision="approved",
        registry=_registry(conn),
        config=engine.EngineConfig(workspace=ws),
    )
    assert status == "failed"
    assert not (tmp_path / "escape.txt").exists()
    assert conn.execute(
        "SELECT count(*) FROM events WHERE turn_id = 'tu_main'"
        " AND type = 'tool.failed'"
    ).fetchone()[0] >= 1
    conn.close()


def test_resume_does_not_replay_a_completed_side_effect(tmp_path: Path) -> None:
    conn, ws = _main_env(tmp_path)
    arguments = json.dumps({"path": "out.txt", "content": "first"})
    store = EventStore(conn)
    status = asyncio.run(engine.run_turn(
        conn, store, "tu_main",
        model=WantsWrite(arguments),
        registry=_registry(conn),
        config=engine.EngineConfig(workspace=ws),
    ))
    assert status == "waiting_approval"
    approval = conn.execute(
        "SELECT approval_id FROM approvals WHERE turn_id = 'tu_main'"
        " ORDER BY id DESC LIMIT 1"
    ).fetchone()
    attention.resolve(
        conn, store, tenant_id="default", thread_id="th_main",
        approval_id=str(approval["approval_id"]), decision="approved", by="u",
    )
    assert engine.resume_after_approval(
        conn, store, "tu_main", decision="approved",
        registry=_registry(conn), config=engine.EngineConfig(workspace=ws),
    ) == "completed"
    assert (ws / "out.txt").read_text(encoding="utf-8") == "first"
    (ws / "out.txt").write_text("changed-after-run", encoding="utf-8")
    try:
        engine.resume_after_approval(
            conn, store, "tu_main", decision="approved",
            registry=_registry(conn), config=engine.EngineConfig(workspace=ws),
        )
    except lease.LeaseLost:
        pass  # another owner / recovery may hold the run; no side effect is fine
    assert (ws / "out.txt").read_text(encoding="utf-8") == "changed-after-run"
    conn.close()


def test_migration_0119_preserves_rows_and_rekeys_by_call(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "approval-upgrade.db")
    migrations = m.discover(MIGRATIONS)
    m.apply(conn, [item for item in migrations if item.version <= 118])
    now = 1_700_000_000
    conn.execute(
        "INSERT INTO approvals (tenant_id, approval_id, turn_id, run_id, step_idx,"
        " request_json, status, expires_at, created_at)"
        " VALUES ('default','ap_old','tu_old','run_old',1,'{}','pending',?,?)",
        (now + 600, now),
    )
    conn.commit()
    applied = m.apply(conn, [item for item in migrations if item.version == 119])
    assert [item.version for item in applied] == [119]
    old = conn.execute(
        "SELECT * FROM approvals WHERE approval_id = 'ap_old'"
    ).fetchone()
    assert old is not None
    assert old["call_id"] == "legacy:ap_old"
    assert old["args_sha256"] == ""
    # The new key is (run_id, call_id), not (run_id, step_idx): a second
    # concrete call may reuse the old step slot without colliding.
    conn.execute(
        "INSERT INTO approvals (tenant_id, approval_id, turn_id, run_id, step_idx,"
        " call_id, args_sha256, request_json, status, expires_at, created_at)"
        " VALUES ('default','ap_new','tu_old','run_old',1,'tc_second',"
        " 'hash','{}','pending',?,?)",
        (now + 600, now),
    )
    conn.commit()
    assert conn.execute(
        "SELECT count(*) FROM approvals WHERE run_id = 'run_old'"
    ).fetchone()[0] == 2
    conn.close()

"""P1-03: durable inline subagents, parallel execution and recovery."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from polyopus.domains.agents import service as agents
from polyopus.domains.agents.models import Registry
from polyopus.domains.conversations import service as conversations
from polyopus.domains.subagents import service as subagents
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine, subagent_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _env(tmp_path: Path, children: int = 2):
    db = tmp_path / "p103.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    parent = agents.create_agent(
        conn, tenant_id="default", created_by="u", name="主专家",
        system_prompt="你负责拆解任务。", model="fake",
    )
    parent_id = str(parent["agentId"])
    child_ids: list[str] = []
    for index in range(children):
        created = subagents.create_subagent(
            conn, tenant_id="default", agent_id=parent_id,
            slug=f"p103-child-{index}", name=f"子代理{index}",
            description="并行子任务", instructions="独立完成子任务。",
            model="fake",
            capabilities={
                "tools": ["fs.read", "fs.write"],
                "knowledge": [],
                "memoryScope": "parent",
            },
            by="u",
        )
        child_ids.append(str(created["subagentId"]))
        agents.publish_agent(
            conn, tenant_id="default", agent_id=parent_id, by="u",
        )
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="并行子任务",
        agent_id=parent_id,
    )
    thread_id = str(thread.thread_id)
    conversations.update_thread(
        conn, tenant_id="default", owner_id="u", thread_id=thread_id,
        settings={"subagentIds": child_ids},
    )
    return db, conn, EventStore(conn), thread_id, child_ids


def _registry(conn: sqlite3.Connection) -> Registry:
    return Registry(conn, env_base_url="", env_api_key="", env_model="")


class ParallelParent:
    def __init__(self, child_ids: list[str]) -> None:
        self.child_ids = child_ids
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(
        self, req: gt.ModelRequest,
    ) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if len(self.requests) == 1:
            for index, child_id in enumerate(self.child_ids):
                yield gt.ToolCallDelta(
                    id=f"tc_p103_{index}", name="subagent_delegate",
                    arguments_json=json.dumps({
                        "agent_id": child_id,
                        "task": f"调查子任务 {index}",
                    }, ensure_ascii=False),
                )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="父任务汇总：两个子任务已返回")
        yield gt.FinishDelta(reason="stop")


class SlowChild:
    def __init__(self, delay: float = 0.3) -> None:
        self.delay = delay

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(
        self, req: gt.ModelRequest,
    ) -> AsyncIterator[gt.ModelDelta]:
        await asyncio.sleep(self.delay)
        yield gt.TextDelta(text="子任务完成")
        yield gt.UsageDelta(input_tokens=4, output_tokens=2)
        yield gt.FinishDelta(reason="stop")


def _run_parent(
    conn: sqlite3.Connection,
    store: EventStore,
    turn_id: str,
    model: Any,
    workspace: Path,
    *,
    child_model: Any,
) -> str:
    return asyncio.run(engine.run_turn(
        conn, store, turn_id, owner="p103-test", model=model,
        registry=_registry(conn),
        config=engine.EngineConfig(
            workspace=workspace, workspace_scoped=True,
            durable_subagents=True, subagent_model=child_model,
        ),
    ))


def _children(conn: sqlite3.Connection, turn_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM subagent_runs WHERE parent_turn_id = ? ORDER BY id",
        (turn_id,),
    ).fetchall()


def test_two_children_run_in_parallel_and_parent_resumes(
    tmp_path: Path,
) -> None:
    db, conn, store, thread_id, child_ids = _env(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        turn_id, _ = conversations.post_turn(
            conn, store, tenant_id="default", owner_id="u",
            thread_id=thread_id, content="请并行委派两个子任务", mode="act",
        )
        parent = ParallelParent(child_ids)
        result = _run_parent(
            conn, store, turn_id, parent, workspace,
            child_model=SlowChild(0.3),
        )
        assert result == "waiting_children"
        rows = _children(conn, turn_id)
        assert [str(row["status"]) for row in rows] == ["queued", "queued"]
        assert all(int(row["durable"]) == 1 for row in rows)
        assert conn.execute(
            "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
        ).fetchone()[0] == "waiting_children"

        box: dict[str, Any] = {}

        def work() -> None:
            started = time.perf_counter()
            box["stats"] = subagent_loop.process_once(
                conn, child_model=SlowChild(0.3), workspace=workspace,
            )
            box["elapsed"] = time.perf_counter() - started

        thread = threading.Thread(target=work)
        thread.start()
        max_running = 0
        deadline = time.time() + 3.0
        while thread.is_alive() and time.time() < deadline:
            observer = m.connect(db)
            try:
                count = int(observer.execute(
                    "SELECT COUNT(*) FROM subagent_runs"
                    " WHERE parent_turn_id = ? AND status = 'running'",
                    (turn_id,),
                ).fetchone()[0])
                max_running = max(max_running, count)
            finally:
                observer.close()
            time.sleep(0.02)
        thread.join(timeout=3.0)
        assert not thread.is_alive()
        assert max_running == 2
        assert box["elapsed"] < 0.5, box["elapsed"]
        completed = _children(conn, turn_id)
        assert [str(row["status"]) for row in completed] == [
            "completed", "completed",
        ]
        assert conn.execute(
            "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
        ).fetchone()[0] == "queued"

        resumed = _run_parent(
            conn, store, turn_id, parent, workspace,
            child_model=SlowChild(0.3),
        )
        assert resumed == "completed"
        assert len(parent.requests) == 2
        assert any(
            "子智能体结果" in message.content
            for message in parent.requests[-1].messages
        )
        assert "父任务汇总" in conn.execute(
            "SELECT content FROM messages WHERE turn_id = ?"
            " AND role = 'assistant' ORDER BY seq DESC LIMIT 1",
            (turn_id,),
        ).fetchone()[0]
        # The parked parent reused its single run attempt.
        assert conn.execute(
            "SELECT COUNT(*) FROM runs WHERE turn_id = ?", (turn_id,),
        ).fetchone()[0] == 1
    finally:
        conn.close()


class MixedChild:
    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(
        self, req: gt.ModelRequest,
    ) -> AsyncIterator[gt.ModelDelta]:
        prompt = next(
            (
                message.content for message in reversed(req.messages)
                if message.role == "user"
            ),
            "",
        )
        has_tool = any(message.role == "tool" for message in req.messages)
        if "失败" in prompt and not has_tool:
            raise RuntimeError("child exploded")
        if "写入" in prompt and not has_tool:
            yield gt.ToolCallDelta(
                id="tc_child_write", name="fs_write",
                arguments_json=json.dumps({
                    "path": "child.txt", "content": "approved",
                }),
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="子任务结果")
        yield gt.FinishDelta(reason="stop")


def test_child_failure_and_approval_do_not_block_siblings(
    tmp_path: Path,
) -> None:
    db, conn, store, thread_id, child_ids = _env(tmp_path, children=3)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        turn_id, _ = conversations.post_turn(
            conn, store, tenant_id="default", owner_id="u",
            thread_id=thread_id, content="请并行处理三项子任务", mode="act",
        )
        parent = ParallelParent(child_ids)
        # Use three distinct tasks through a custom parent.
        class MixedParent(ParallelParent):
            async def stream(self, req):
                self.requests.append(req)
                if len(self.requests) == 1:
                    tasks = ["会失败的子任务", "需要审批写入的子任务", "正常子任务"]
                    for index, (child_id, task) in enumerate(
                        zip(self.child_ids, tasks, strict=True),
                    ):
                        yield gt.ToolCallDelta(
                            id=f"tc_mixed_{index}", name="subagent_delegate",
                            arguments_json=json.dumps({
                                "agent_id": child_id, "task": task,
                            }, ensure_ascii=False),
                        )
                    yield gt.FinishDelta(reason="tool_calls")
                    return
                yield gt.TextDelta(text="已处理全部子任务结果")
                yield gt.FinishDelta(reason="stop")

        parent = MixedParent(child_ids)
        result = _run_parent(
            conn, store, turn_id, parent, workspace, child_model=MixedChild(),
        )
        assert result == "waiting_children"
        subagent_loop.process_once(
            conn, child_model=MixedChild(), workspace=workspace,
        )
        rows = _children(conn, turn_id)
        by_task = {str(row["task"]): row for row in rows}
        assert str(by_task["会失败的子任务"]["status"]) == "failed"
        assert str(by_task["正常子任务"]["status"]) == "completed"
        waiting = by_task["需要审批写入的子任务"]
        assert str(waiting["status"]) == "waiting_approval"
        assert conn.execute(
            "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
        ).fetchone()[0] == "waiting_children"
        # Approving one child continues the sibling work and requeues parent.
        resumed = subagent_loop.resume_child_on_approval(
            conn, store, waiting, decision="approved", workspace=workspace,
            child_model=MixedChild(),
        )
        assert resumed == "completed"
        assert (workspace / "child.txt").exists()
        assert conn.execute(
            "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
        ).fetchone()[0] == "queued"
        final = _run_parent(
            conn, store, turn_id, parent, workspace, child_model=MixedChild(),
        )
        assert final == "completed"
    finally:
        conn.close()


def test_expired_child_lease_fails_clearly_and_cancel_reaches_children(
    tmp_path: Path,
) -> None:
    db, conn, store, thread_id, child_ids = _env(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    try:
        turn_id, _ = conversations.post_turn(
            conn, store, tenant_id="default", owner_id="u",
            thread_id=thread_id, content="请并行委派两个子任务", mode="act",
        )
        parent = ParallelParent(child_ids)
        assert _run_parent(
            conn, store, turn_id, parent, workspace,
            child_model=SlowChild(0.01),
        ) == "waiting_children"
        rows = _children(conn, turn_id)
        # Simulate a worker killed after claiming a child.
        conn.execute(
            "UPDATE subagent_runs SET status = 'running', lease_owner = 'dead',"
            " lease_until = ?, attempts = 1 WHERE delegation_id = ?",
            (int(time.time()) - 5, str(rows[0]["delegation_id"])),
        )
        conn.commit()
        stats = subagent_loop.process_once(
            conn, child_model=SlowChild(0.01), workspace=workspace,
        )
        assert stats["reclaimed"] == 1
        refreshed = {
            str(row["delegation_id"]): row for row in _children(conn, turn_id)
        }
        failed = refreshed[str(rows[0]["delegation_id"])]
        assert str(failed["status"]) == "failed"
        assert "SUBAGENT_LEASE_EXPIRED" in str(failed["error_json"])
        # The child was not replayed automatically; the sibling ran normally.
        assert str(refreshed[str(rows[1]["delegation_id"])]["status"]) == (
            "completed"
        )
        assert conn.execute(
            "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
        ).fetchone()[0] == "queued"

        # A fresh parent parked on queued children cancels every child.
        second_turn, _ = conversations.post_turn(
            conn, store, tenant_id="default", owner_id="u",
            thread_id=thread_id, content="再并行一次", mode="act",
        )
        assert _run_parent(
            conn, store, second_turn, ParallelParent(child_ids), workspace,
            child_model=SlowChild(0.01),
        ) == "waiting_children"
        status = conversations.stop_turn(
            conn, store, tenant_id="default", owner_id="u",
            thread_id=thread_id, turn_id=second_turn,
        )
        assert status == "cancelled"
        children = _children(conn, second_turn)
        assert [str(row["status"]) for row in children] == [
            "cancelled", "cancelled",
        ]
        assert conn.execute(
            "SELECT status FROM turns WHERE turn_id = ?", (second_turn,),
        ).fetchone()[0] == "cancelled"
    finally:
        conn.close()

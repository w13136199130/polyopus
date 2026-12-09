"""CAP-10: a pinned thread keeps v1 capabilities after v2 is published."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import service as conversations
from polyopus.domains.tools import service as tools
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class Recorder:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        yield gt.TextDelta(text="好的")
        yield gt.UsageDelta(input_tokens=1, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


def _run(conn, thread_id: str, recorder: Recorder, workspace: Path) -> str:
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread_id, content="你好",
    )
    asyncio.run(engine.run_turn(
        conn, EventStore(conn), turn_id, owner="test", model=recorder,
        config=engine.EngineConfig(workspace=workspace),
    ))
    return turn_id


def _run_hash(conn, turn_id: str) -> str:
    row = conn.execute(
        "SELECT capabilities_hash FROM runs WHERE turn_id = ?"
        " ORDER BY attempt DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    assert row is not None and row[0]
    return str(row[0])


def test_pinned_thread_uses_v1_snapshot_after_v2_publish(
    tmp_path: Path, monkeypatch,
) -> None:
    conn = m.connect(tmp_path / "snapshot.db")
    m.apply(conn, m.discover(MIGRATIONS))
    agent = agents.create_agent(
        conn, tenant_id="default", created_by="u", name="快照专家",
        model="v1", system_prompt="v1 prompt",
    )
    agent_id = str(agent["agentId"])
    agents.publish_agent(
        conn, tenant_id="default", agent_id=agent_id, by="u",
        workspace_root=tmp_path,
    )
    pinned = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="v1 会话",
        agent_id=agent_id,
    )

    # v2 turns fs.write off and changes the model.
    tools.ensure_builtin_tools(conn)
    tools.set_agent_bindings(
        conn, tenant_id="default", agent_id=agent_id,
        items=[{"toolKey": "fs.write", "enabled": False}],
    )
    agents.update_agent(
        conn, tenant_id="default", agent_id=agent_id, model="v2",
    )
    agents.publish_agent(
        conn, tenant_id="default", agent_id=agent_id, by="u",
        workspace_root=tmp_path,
    )

    v1_recorder = Recorder()
    v1_turn = _run(conn, pinned.thread_id, v1_recorder, tmp_path)
    v1_tools = {tool.name for tool in v1_recorder.requests[0].tools}
    assert v1_recorder.requests[0].model == "v1"
    assert "fs.write" in v1_tools
    v1_hash = _run_hash(conn, v1_turn)

    latest = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="v2 会话",
        agent_id=agent_id,
    )
    v2_recorder = Recorder()
    v2_turn = _run(conn, latest.thread_id, v2_recorder, tmp_path)
    v2_tools = {tool.name for tool in v2_recorder.requests[0].tools}
    assert v2_recorder.requests[0].model == "v2"
    assert "fs.write" not in v2_tools
    assert "fs.read" in v2_tools
    assert _run_hash(conn, v2_turn) != v1_hash

    # Replaying the pinned thread keeps the same hash.
    replay_turn = _run(conn, pinned.thread_id, Recorder(), tmp_path)
    assert _run_hash(conn, replay_turn) == v1_hash

    # Flag off: prompt/model stay pinned (agent_context), tool tables go live.
    monkeypatch.setenv("POLY_CAPABILITY_SNAPSHOT_READ", "0")
    fallback = Recorder()
    _run(conn, pinned.thread_id, fallback, tmp_path)
    fallback_tools = {tool.name for tool in fallback.requests[0].tools}
    assert fallback.requests[0].model == "v1"
    assert "fs.write" not in fallback_tools

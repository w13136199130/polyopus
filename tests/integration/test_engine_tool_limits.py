"""Engine tool-loop limits: force a final answer and avoid artifact re-offload."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from polyopus.domains.conversations import offload
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path):
    c = m.connect(tmp_path / "engine-limits.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _seed(conn: sqlite3.Connection, thread_id: str, turn_id: str) -> None:
    now = 1797990000
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES ('default',?, 'u', 't', 'active', ?, ?)",
        (thread_id, now, now),
    )
    conn.execute(
        "INSERT INTO messages (tenant_id, message_id, thread_id, turn_id, role,"
        " content, status, seq, created_at, updated_at)"
        " VALUES ('default', ?, ?, ?, 'user', '问题', 'completed', 1, ?, ?)",
        (f"m_{turn_id}", thread_id, turn_id, now, now),
    )
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, user_message_id,"
        " status, mode, seq, created_at, updated_at)"
        " VALUES ('default', ?, ?, ?, 'queued', 'act', 1, ?, ?)",
        (turn_id, thread_id, f"m_{turn_id}", now, now),
    )
    conn.commit()


class _LimitGateway:
    def __init__(self, *, final_text: str = "最终答案") -> None:
        self.requests: list[gt.ModelRequest] = []
        self.final_text = final_text

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if req.tools:
            yield gt.ToolCallDelta(
                id=f"tc_{len(self.requests)}", name="fs.list",
                arguments_json="{}",
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text=self.final_text)
        yield gt.FinishDelta(reason="stop")


def test_tool_round_limit_forces_final_answer_without_tools(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed(conn, "th_limit", "tu_limit")
    gateway = _LimitGateway()
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), "tu_limit", model=gateway,
        registry=None,
        config=engine.EngineConfig(workspace=workspace, max_tool_rounds=1),
    ))
    assert result == "completed"
    assert len(gateway.requests) == 3
    assert gateway.requests[-1].tools == ()
    assert any(
        message.role == "system" and "工具调用次数上限" in message.content
        for message in gateway.requests[-1].messages
    )
    content = conn.execute(
        "SELECT content FROM messages WHERE thread_id = 'th_limit'"
        " AND role = 'assistant' ORDER BY seq DESC LIMIT 1"
    ).fetchone()[0]
    assert content == "最终答案"
    assert conn.execute(
        "SELECT count(*) FROM events WHERE thread_id = 'th_limit'"
        " AND type = 'tool.started'"
    ).fetchone()[0] == 1


def test_empty_final_after_tool_limit_gets_fallback_text(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws-empty"
    workspace.mkdir()
    _seed(conn, "th_empty", "tu_empty")
    gateway = _LimitGateway(final_text="")
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), "tu_empty", model=gateway,
        registry=None,
        config=engine.EngineConfig(workspace=workspace, max_tool_rounds=0),
    ))
    assert result == "completed"
    content = conn.execute(
        "SELECT content FROM messages WHERE thread_id = 'th_empty'"
        " AND role = 'assistant' ORDER BY seq DESC LIMIT 1"
    ).fetchone()[0]
    assert "没有返回最终文字" in content


class _ArtifactGateway:
    def __init__(self, artifact_id: str) -> None:
        self.artifact_id = artifact_id
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if len(self.requests) == 1:
            yield gt.ToolCallDelta(
                id="tc_art", name="artifact.read",
                arguments_json=json.dumps({
                    "artifactId": self.artifact_id, "limit": 16000,
                }),
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="已读取")
        yield gt.FinishDelta(reason="stop")


def test_artifact_read_output_is_not_offloaded_again(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws-artifact"
    workspace.mkdir()
    _seed(conn, "th_art", "tu_art")
    large_json = json.dumps({"content": "A" * 30_000}, ensure_ascii=False)
    _effective, meta = offload.maybe_offload_tool_output(
        conn, tenant_id="default", thread_id="th_art", turn_id="tu_art",
        run_id="run_art", tool_key="web.fetch", workspace=workspace,
        output_json=large_json,
    )
    assert meta is not None
    gateway = _ArtifactGateway(str(meta["artifactId"]))
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), "tu_art", model=gateway,
        registry=None,
        config=engine.EngineConfig(workspace=workspace),
    ))
    assert result == "completed"
    tool_messages = [
        message.content for message in gateway.requests[-1].messages
        if message.role == "tool"
    ]
    assert tool_messages
    payload = json.loads(tool_messages[-1])
    assert payload.get("offloaded") is not True
    assert "AAAA" in json.dumps(payload, ensure_ascii=False)

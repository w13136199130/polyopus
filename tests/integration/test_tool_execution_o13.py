"""O-13: inline tool timeout, parallel read-only, duplicate guard and ledger."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import pytest

from polyopus.kernel.models import gateway as gt
from polyopus.kernel.tools import GATEWAY_SPECS, ToolResult
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine, tool_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path):
    c = m.connect(tmp_path / "o13.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _seed(conn: sqlite3.Connection, thread_id: str, turn_id: str) -> None:
    now = 1797990000
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES ('default', ?, 'u', 't', 'active', ?, ?)",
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


class _CallsGateway:
    def __init__(self, calls: list[tuple[str, str]]) -> None:
        self.calls = calls
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if len(self.requests) == 1 and req.tools:
            for index, (name, arguments) in enumerate(self.calls):
                yield gt.ToolCallDelta(
                    id=f"tc_{index + 1}", name=name,
                    arguments_json=json.dumps(arguments),
                )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="done")
        yield gt.FinishDelta(reason="stop")


class _LoopingGateway:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if req.tools:
            yield gt.ToolCallDelta(
                id=f"tc_{len(self.requests)}", name="fs.read",
                arguments_json=json.dumps({"path": "a.txt"}),
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="final after duplicate")
        yield gt.FinishDelta(reason="stop")


def test_inline_tool_timeout_keeps_event_loop_responsive(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("hello", encoding="utf-8")
    _seed(conn, "th_to", "tu_to")
    monkeypatch.setitem(
        GATEWAY_SPECS, "fs.read",
        replace(GATEWAY_SPECS["fs.read"], timeout_seconds=0.1),
    )

    def slow_dispatch(internal: str, root: Path, arguments_json: str, **_kw: object):
        if internal == "fs.read":
            time.sleep(0.5)
        return ToolResult(ok=True, output={"path": "a.txt", "content": "hello"})

    monkeypatch.setattr(tool_loop, "dispatch", slow_dispatch)
    gateway = _CallsGateway([("fs_read", {"path": "a.txt"})])

    async def run() -> tuple[str, int]:
        ticks = 0
        stop = asyncio.Event()

        async def ticker() -> None:
            nonlocal ticks
            while not stop.is_set():
                ticks += 1
                await asyncio.sleep(0.02)

        task = asyncio.create_task(ticker())
        try:
            result = await engine.run_turn(
                conn, EventStore(conn), "tu_to", model=gateway,
                config=engine.EngineConfig(workspace=workspace),
            )
        finally:
            stop.set()
            await task
        return result, ticks

    started = time.monotonic()
    result, ticks = asyncio.run(run())
    elapsed = time.monotonic() - started
    assert result == "completed"
    assert elapsed < 0.4
    assert ticks >= 3  # event loop stayed responsive while the tool ran
    abandoned = conn.execute(
        "SELECT payload_json FROM events WHERE thread_id = 'th_to'"
        " AND type = 'tool.indeterminate' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert abandoned is not None
    payload = json.loads(str(abandoned["payload_json"]))
    assert payload["code"] == "tool.timeout"
    assert payload["indeterminate"] is True
    row = conn.execute(
        "SELECT status, error_code FROM tool_ledger"
        " WHERE tenant_id = 'default' AND tool_key = 'fs.read'"
        " ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert row is not None and row["status"] == "indeterminate"


def test_parallel_readonly_calls_are_concurrent_and_ordered(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed(conn, "th_par", "tu_par")
    seen: list[str] = []

    def slow_dispatch(internal: str, root: Path, arguments_json: str, **_kw: object):
        args = json.loads(arguments_json or "{}")
        path = str(args.get("path") or "")
        seen.append(path)
        time.sleep(0.2)
        return ToolResult(ok=True, output={"path": path, "content": path})

    monkeypatch.setattr(tool_loop, "dispatch", slow_dispatch)
    gateway = _CallsGateway([
        ("fs_read", {"path": "a.txt"}),
        ("fs_read", {"path": "b.txt"}),
    ])
    started = time.monotonic()
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), "tu_par", model=gateway,
        config=engine.EngineConfig(workspace=workspace),
    ))
    elapsed = time.monotonic() - started
    assert result == "completed"
    assert seen == ["a.txt", "b.txt"] or set(seen) == {"a.txt", "b.txt"}
    assert elapsed < 0.38  # both 0.2s reads overlapped
    tool_messages = [
        message for message in gateway.requests[-1].messages
        if message.role == "tool"
    ]
    assert [message.tool_call_id for message in tool_messages] == ["tc_1", "tc_2"]
    assert "a.txt" in tool_messages[0].content
    assert "b.txt" in tool_messages[1].content


def test_duplicate_tool_call_is_blocked_and_tools_disabled(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("hello", encoding="utf-8")
    _seed(conn, "th_dup", "tu_dup")
    executed: list[int] = []

    def counting_dispatch(internal: str, root: Path, arguments_json: str, **_kw: object):
        executed.append(1)
        return ToolResult(ok=True, output={"content": "hello"})

    monkeypatch.setattr(tool_loop, "dispatch", counting_dispatch)
    gateway = _LoopingGateway()
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), "tu_dup", model=gateway,
        config=engine.EngineConfig(
            workspace=workspace, max_duplicate_tool_calls=2,
        ),
    ))
    assert result == "completed"
    assert len(executed) == 1  # second identical call executed no tool
    assert gateway.requests[-1].tools == ()
    failed = conn.execute(
        "SELECT payload_json FROM events WHERE thread_id = 'th_dup'"
        " AND type = 'tool.failed' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert failed is not None
    assert json.loads(str(failed["payload_json"]))["code"] == "tool_duplicate_call"


def test_batch_in_flight_recovered_from_ledger(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed(conn, "th_led", "tu_led")
    now = int(time.time())
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " lease_owner, lease_until, heartbeat_at, last_step_idx, started_at)"
        " VALUES ('default', 'run_old', 'tu_led', 1, 'failed', NULL, NULL,"
        " NULL, -1, ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO tool_ledger (tenant_id, run_id, tool_round, call_id,"
        " tool_key, args_hash, status, result_json, created_at, updated_at)"
        " VALUES ('default', 'run_old', 1, 'tc_1', 'fs.read', 'h', 'completed',"
        " ?, ?, ?)",
        (json.dumps({"path": "a.txt", "content": "from-ledger"}), now, now),
    )
    from polyopus.kernel.models import gateway as gateway_types
    from polyopus.workers import turn_checkpoint

    saved_call = gateway_types.ToolCallDelta(
        id="tc_1", name="fs_read", arguments_json='{"path":"a.txt"}',
    )
    engine._save_checkpoint(
        conn,
        tenant_id="default", turn_id="tu_led", run_id="run_old",
        messages=[
            gateway_types.ChatMessage(role="system", content="sys"),
            gateway_types.ChatMessage(role="user", content="问题"),
            gateway_types.ChatMessage(
                role="assistant", content="",
                tool_calls=(
                    gateway_types.ToolCallMessagePart(
                        id="tc_1", name="fs_read",
                        arguments_json='{"path":"a.txt"}',
                    ),
                ),
            ),
        ],
        state=turn_checkpoint._StreamState(),
        tool_round=1, delegations=0, message_id="msg_led",
        model_in_flight=False, pending_calls=[saved_call],
        batch_in_flight=True,
    )
    called: list[int] = []
    monkeypatch.setattr(
        tool_loop, "dispatch",
        lambda *_a, **_k: called.append(1) or ToolResult(ok=True, output={}),
    )
    gateway = _CallsGateway([])
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), "tu_led", model=gateway,
        config=engine.EngineConfig(workspace=workspace),
    ))
    assert result == "completed"
    assert called == []  # side effect was not replayed
    tool_messages = [
        message for message in gateway.requests[-1].messages
        if message.role == "tool" and message.tool_call_id == "tc_1"
    ]
    assert tool_messages and "from-ledger" in tool_messages[0].content


def test_batch_in_flight_intent_without_result_fails_safely(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed(conn, "th_intent", "tu_intent")
    now = int(time.time())
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " lease_owner, lease_until, heartbeat_at, last_step_idx, started_at)"
        " VALUES ('default', 'run_old', 'tu_intent', 1, 'failed', NULL, NULL,"
        " NULL, -1, ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO tool_ledger (tenant_id, run_id, tool_round, call_id,"
        " tool_key, args_hash, status, created_at, updated_at)"
        " VALUES ('default', 'run_old', 1, 'tc_1', 'fs.write', 'h', 'intent',"
        " ?, ?)",
        (now, now),
    )
    from polyopus.kernel.models import gateway as gateway_types
    from polyopus.workers import turn_checkpoint

    saved_call = gateway_types.ToolCallDelta(
        id="tc_1", name="fs_write", arguments_json='{"path":"a.txt"}',
    )
    engine._save_checkpoint(
        conn,
        tenant_id="default", turn_id="tu_intent", run_id="run_old",
        messages=[
            gateway_types.ChatMessage(role="system", content="sys"),
            gateway_types.ChatMessage(role="user", content="问题"),
        ],
        state=turn_checkpoint._StreamState(),
        tool_round=1, delegations=0, message_id="msg_intent",
        model_in_flight=False, pending_calls=[saved_call],
        batch_in_flight=True,
    )
    gateway = _CallsGateway([])
    with pytest.raises(Exception) as exc:
        asyncio.run(engine.run_turn(
            conn, EventStore(conn), "tu_intent", model=gateway,
            config=engine.EngineConfig(workspace=workspace),
        ))
    assert "tool execution" in str(exc.value.message)
    assert gateway.requests == []


def test_cancelled_tool_is_abandoned_and_recorded_as_timeout(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("hello", encoding="utf-8")
    _seed(conn, "th_cancel_tool", "tu_cancel_tool")
    monkeypatch.setitem(
        GATEWAY_SPECS, "fs.read",
        replace(GATEWAY_SPECS["fs.read"], timeout_seconds=5.0),
    )

    def slow_dispatch(internal: str, root: Path, arguments_json: str, **_kw: object):
        if internal == "fs.read":
            time.sleep(0.5)
        return ToolResult(ok=True, output={"content": "hello"})

    monkeypatch.setattr(tool_loop, "dispatch", slow_dispatch)
    gateway = _CallsGateway([("fs_read", {"path": "a.txt"})])

    async def run() -> tuple[str, float]:
        started = time.monotonic()
        task = asyncio.create_task(engine.run_turn(
            conn, EventStore(conn), "tu_cancel_tool", model=gateway,
            config=engine.EngineConfig(workspace=workspace),
        ))
        await asyncio.sleep(0.1)
        conn.execute(
            "UPDATE turns SET status = 'cancel_requested'"
            " WHERE turn_id = 'tu_cancel_tool'",
        )
        conn.commit()
        result = await task
        return result, time.monotonic() - started

    result, elapsed = asyncio.run(run())
    assert result == "cancelled"
    assert elapsed < 0.4
    abandoned = conn.execute(
        "SELECT payload_json FROM events WHERE thread_id = 'th_cancel_tool'"
        " AND type = 'tool.indeterminate' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert abandoned is not None
    payload = json.loads(str(abandoned["payload_json"]))
    assert payload["code"] == "tool.timeout"
    assert payload["indeterminate"] is True

"""D-14: external ACP executor integration (fake ACP stdio agent)."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.tickets import external
from polyopus.domains.tickets import external as external_exec
from polyopus.domains.tickets import service as tickets
from polyopus.kernel.executor import ErrorEvent
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers import ticket_loop
from polyopus.workers.worker_loop import run_worker_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"

AGENT_SCRIPT = r'''
import json
import sys
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "ok"


def emit(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    rid = msg.get("id")
    if method == "initialize":
        emit({
            "jsonrpc": "2.0", "id": rid,
            "result": {"protocolVersion": 1, "agentCapabilities": {}},
        })
        continue
    if method == "session/new":
        emit({
            "jsonrpc": "2.0", "id": rid,
            "result": {"sessionId": "acp-session-1"},
        })
        continue
    if method == "session/prompt":
        if mode == "slow":
            time.sleep(30)
            continue
        if mode == "error":
            sys.stderr.write("acp agent crashed\n")
            sys.stderr.flush()
            sys.exit(2)
        emit({
            "jsonrpc": "2.0", "id": 99,
            "method": "session/request_permission",
            "params": {"sessionId": "acp-session-1",
                       "toolCall": {"toolCallId": "p1", "title": "write"}},
        })
        reply_raw = sys.stdin.readline()
        if not reply_raw:
            sys.exit(4)
        reply = json.loads(reply_raw)
        outcome = ((reply.get("result") or {}).get("outcome") or {}).get("outcome")
        if outcome != "cancelled":
            sys.stderr.write("permission was not cancelled\n")
            sys.stderr.flush()
            sys.exit(5)
        updates = [
            {"sessionUpdate": "agent_thought_chunk",
             "content": {"type": "text", "text": "thinking"}},
            {"sessionUpdate": "agent_message_chunk",
             "content": {"type": "text", "text": "Hello "}},
            {"sessionUpdate": "tool_call", "toolCallId": "t1",
             "title": "read_file", "rawInput": {"path": "a.txt"}},
            {"sessionUpdate": "tool_call_update", "toolCallId": "t1",
             "status": "completed"},
            {"sessionUpdate": "agent_message_chunk",
             "content": {"type": "text", "text": "world"}},
        ]
        for update in updates:
            emit({
                "jsonrpc": "2.0", "method": "session/update",
                "params": {"sessionId": "acp-session-1", "update": update},
            })
        emit({
            "jsonrpc": "2.0", "id": rid,
            "result": {
                "stopReason": "end_turn",
                "usage": {"totalTokens": 12, "costMicros": 34},
            },
        })
        break
'''


@pytest.fixture()
def env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[Path, TestClient, Path]]:
    db = tmp_path / "external.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    script = tmp_path / "fake_acp.py"
    script.write_text(AGENT_SCRIPT, encoding="utf-8")
    command = json.dumps([sys.executable, str(script), "ok"])
    monkeypatch.setenv("POLY_CODEX_EXECUTOR_COMMAND", command)
    monkeypatch.setenv("POLY_CLAUDE_CODE_EXECUTOR_COMMAND", command)
    monkeypatch.setenv("POLY_DSH_EXECUTOR_COMMAND", command)
    monkeypatch.setenv("POLY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("POLY_WORKSPACE_DIR", str(tmp_path / "workspace"))
    monkeypatch.setenv("POLY_SECRET_KEY", "s")
    monkeypatch.setenv("POLY_DB_PATH", str(db))
    settings = Settings(
        env="test",
        db_path=db,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="s",
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p",
        })
        assert login.status_code == 200, login.text
        yield db, client, script


def _new_ticket(client: TestClient, title: str, executor: str | None = None) -> str:
    body: dict[str, Any] = {"title": title, "content": f"do {title}"}
    if executor:
        body["executor"] = executor
    response = client.post("/api/v1/tickets", json=body)
    assert response.status_code == 201, response.text
    return str(response.json()["ticketId"])


def test_external_codex_executor_runs_ticket_and_reports(
    env: tuple[Path, TestClient, Path],
) -> None:
    db, client, _script = env
    ticket_id = _new_ticket(client, "Fix build", executor="codex")
    detail = client.get(f"/api/v1/tickets/{ticket_id}").json()
    assert detail["executor"] == "codex"

    conn = m.connect(db)
    try:
        store = EventStore(conn)
        state = tickets.run_assignment(conn, store, ticket_id)
        assert state == "ready"

        assignment = conn.execute(
            "SELECT * FROM assignments WHERE ticket_id = ? ORDER BY id DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
        assert assignment is not None
        assert assignment["executor"] == "codex"

        usage = conn.execute(
            "SELECT source, output_tokens, cost_micros FROM usage_ledger"
            " WHERE ticket_id = ? AND source = 'executor'",
            (ticket_id,),
        ).fetchone()
        assert usage is not None
        assert int(usage["output_tokens"]) == 12
        assert int(usage["cost_micros"]) == 34

        thread_row = conn.execute(
            "SELECT payload_json FROM timeline_events WHERE ticket_id = ?"
            " AND kind = 'execution_thread' ORDER BY id DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
        thread_id = str(json.loads(str(thread_row[0]))["thread_id"])
        event_types = [
            str(row[0]) for row in conn.execute(
                "SELECT type FROM events WHERE thread_id = ? ORDER BY seq",
                (thread_id,),
            ).fetchall()
        ]
        for expected in (
            "turn.started", "message.started", "message.delta",
            "message.reasoning", "tool.started", "tool.completed",
            "message.completed", "executor.reported", "turn.finished",
        ):
            assert expected in event_types, event_types
        executor_event = conn.execute(
            "SELECT payload_json FROM events WHERE thread_id = ?"
            " AND type = 'executor.reported' ORDER BY id DESC LIMIT 1",
            (thread_id,),
        ).fetchone()
        payload = json.loads(str(executor_event[0]))
        assert payload["executor"] == "codex"
        assert payload["facts"]["sessionId"] == "acp-session-1"
        assert payload["facts"]["stopReason"] == "end_turn"

        report = conn.execute(
            "SELECT state, summary, facts_json FROM reports"
            " WHERE ticket_id = ? ORDER BY id DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
        assert report is not None
        assert report["state"] == "ready"
        assert "Hello world" in str(report["summary"])
        facts = json.loads(str(report["facts_json"]))
        assert facts["executor"] == "codex"
        assert facts["usage"] == {"tokens": 12, "costMicros": 34}

        message = conn.execute(
            "SELECT content, status FROM messages WHERE thread_id = ?"
            " AND role = 'assistant' ORDER BY id DESC LIMIT 1",
            (thread_id,),
        ).fetchone()
        assert message is not None
        assert message["status"] == "completed"
        assert "Hello world" in str(message["content"])
    finally:
        conn.close()

    fresh = client.get(f"/api/v1/tickets/{ticket_id}").json()
    assert fresh["state"] == "ended"
    assert fresh["bucket"] == "done"
    assert fresh["report"]["state"] == "ready"
    assert "Hello world" in fresh["report"]["summary"]


def test_reassign_executor_hint_and_worker_dispatch(
    env: tuple[Path, TestClient, Path],
) -> None:
    db, client, _script = env
    ticket_id = _new_ticket(client, "Claude task")
    assert client.get(
        f"/api/v1/tickets/{ticket_id}",
    ).json()["executor"] == "builtin"

    response = client.post(
        f"/api/v1/tickets/{ticket_id}/reassign",
        json={"executor": "claude_code", "note": "hand off"},
    )
    assert response.status_code == 200, response.text
    detail = client.get(f"/api/v1/tickets/{ticket_id}").json()
    assert detail["executor"] == "claude_code"

    conn = m.connect(db)
    try:
        store = EventStore(conn)
        assert tickets.enqueue_assignment(conn, store, ticket_id) == "queued"
        stop = threading.Event()
        processed = run_worker_loop(
            lambda: db, stop=stop, poll_seconds=0.01, max_turns=1,
        )
        assert processed == 1
        ticket_loop.ticket_tick(conn)
        assignment = conn.execute(
            "SELECT executor, state FROM assignments WHERE ticket_id = ?"
            " ORDER BY id DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
        assert assignment is not None
        assert assignment["executor"] == "claude_code"
        assert assignment["state"] == "ended"
        row = conn.execute(
            "SELECT state, bucket FROM tickets WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()
        assert row is not None
        assert (row["state"], row["bucket"]) == ("ended", "done")
        report = conn.execute(
            "SELECT state, summary FROM reports WHERE ticket_id = ?"
            " ORDER BY id DESC LIMIT 1",
            (ticket_id,),
        ).fetchone()
        assert report is not None
        assert report["state"] == "ready"
        assert "Hello world" in str(report["summary"])
    finally:
        conn.close()


def test_acp_executor_cancel_terminates_process(
    tmp_path: Path,
) -> None:
    script = tmp_path / "slow_acp.py"
    script.write_text(AGENT_SCRIPT, encoding="utf-8")

    async def scenario() -> list[object]:
        executor = external.AcpExecutor(
            "codex", [sys.executable, str(script), "slow"],
            timeout_seconds=30.0, heartbeat_seconds=0.05,
        )
        ctx = external.make_execution_context(
            tenant_id="default", turn_id="tu_cancel_d14",
            ticket_id="tk_cancel_d14", workspace=tmp_path,
            trace_id="run_cancel_d14", prompt="work slowly",
        )
        events: list[object] = []

        async def consume() -> None:
            async for event in executor.execute(ctx):
                events.append(event)

        task = asyncio.create_task(consume())
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not executor._active:
            await asyncio.sleep(0.02)
        assert executor._active
        await executor.cancel(ctx.turn_id)
        await asyncio.wait_for(task, timeout=5.0)
        return events

    events = asyncio.run(scenario())
    assert any(isinstance(event, ErrorEvent) for event in events)


def test_external_executor_missing_command_and_invalid_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_CODEX_EXECUTOR_COMMAND", "")
    settings = Settings(
        env="test", db_path=tmp_path / "x.db",
        data_dir=tmp_path / "data", workspace_dir=tmp_path / "ws",
        secret_key="s",
    )
    with pytest.raises(AppError) as missing:
        external._build_executor("codex", settings)
    assert missing.value.code == "SERVICE_UNAVAILABLE"
    assert missing.value.details["reason"] == "executor_not_configured"

    with pytest.raises(AppError) as invalid:
        external_exec.normalize_executor("unknown")
    assert invalid.value.code == "VALIDATION_FAILED"
    assert invalid.value.details["reason"] == "unsupported_executor"
    assert external.parse_command("[]") is None

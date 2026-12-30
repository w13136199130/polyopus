"""P0-03: finish reasons, strict tool args, and per-attempt usage."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

from polyopus.domains.agents.models import Resolved
from polyopus.domains.attention import service as attention
from polyopus.domains.conversations import service as conversations
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.models.routing import ModelCandidate, RoutingGateway
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _env(tmp_path: Path) -> tuple[sqlite3.Connection, Path, str, str]:
    conn = m.connect(tmp_path / "output-semantics.db")
    m.apply(conn, m.discover(MIGRATIONS))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "note.txt").write_text("alpha", encoding="utf-8")
    (ws / "note2.txt").write_text("beta", encoding="utf-8")
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES ('default','th_1','us_1','t','active',1,1)"
    )
    conn.execute(
        "INSERT INTO messages (tenant_id, message_id, thread_id, turn_id, role,"
        " content, status, seq, created_at, updated_at)"
        " VALUES ('default','m_1','th_1','tu_1','user','请处理','completed',1,1,1)"
    )
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, user_message_id, status,"
        " mode, seq, created_at, updated_at)"
        " VALUES ('default','tu_1','th_1','m_1','queued','act',1,1,1)"
    )
    conn.commit()
    return conn, ws, "th_1", "tu_1"


class StubRegistry:
    def __init__(self, resolved: Resolved) -> None:
        self.resolved = resolved

    def resolve(self, model_hint: str | None = None) -> Resolved:
        return self.resolved


class TruncatedModel:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        yield gt.TextDelta(text="partial answer")
        yield gt.ToolCallDelta(
            id="tc_cut", name="fs_read",
            arguments_json='{"path": "note.txt"',
        )
        yield gt.UsageDelta(input_tokens=7, output_tokens=3)
        yield gt.FinishDelta(reason="length")


class BadArgsModel:
    def __init__(self) -> None:
        self.calls = 0

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.calls += 1
        if self.calls == 1:
            yield gt.ToolCallDelta(
                id="tc_bad", name="fs_read", arguments_json='{"path":',
            )
            yield gt.UsageDelta(input_tokens=4, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="参数不完整，未执行工具")
        yield gt.UsageDelta(input_tokens=3, output_tokens=2)
        yield gt.FinishDelta(reason="stop")


class FailingPrimary:
    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps(max_output_tokens=2048)

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        if False:  # pragma: no cover - makes this an async generator
            yield gt.TextDelta(text="")
        raise gt.ModelUnavailableError(
            "MODEL_NOT_AVAILABLE", "primary down", retryable=True,
            failure_kind="upstream",
        )


class PartialThenTimeout:
    def __init__(self) -> None:
        self.calls = 0

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.calls += 1
        if self.calls > 1:
            # A replay would concatenate a second answer onto the partial.
            yield gt.TextDelta(text="AB")
            yield gt.UsageDelta(input_tokens=1, output_tokens=1)
            yield gt.FinishDelta(reason="stop")
            return
        yield gt.TextDelta(text="A")
        yield gt.TextDelta(text="B")
        raise gt.ModelUnavailableError(
            "MODEL_NOT_AVAILABLE", "timed out mid-stream", retryable=True,
            failure_kind="timeout",
        )


class ScriptedFallback:
    def __init__(self) -> None:
        self.calls = 0

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps(max_output_tokens=1234)

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.calls += 1
        if self.calls == 1:
            yield gt.ToolCallDelta(
                id="tc_r1", name="fs_read",
                arguments_json=json.dumps({"path": "note.txt"}),
            )
            yield gt.UsageDelta(input_tokens=5, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        if self.calls == 2:
            yield gt.ToolCallDelta(
                id="tc_r2", name="fs_read",
                arguments_json=json.dumps({"path": "note2.txt"}),
            )
            yield gt.UsageDelta(input_tokens=6, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        if self.calls == 3:
            yield gt.ToolCallDelta(
                id="tc_w", name="fs_write",
                arguments_json=json.dumps({"path": "out.txt", "content": "ok"}),
            )
            yield gt.UsageDelta(input_tokens=9, output_tokens=2)
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="完成")
        yield gt.UsageDelta(input_tokens=4, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


def _resolved(model: gt.ModelGateway, *, name: str = "test-model",
              provider: str = "test-provider") -> Resolved:
    return Resolved(
        gateway=model, model=name,
        caps=model.capabilities(name), provider_id=provider, fake=False,
    )


def test_length_finish_is_persisted_and_incomplete_tool_is_not_run(
    tmp_path: Path,
) -> None:
    conn, ws, thread_id, turn_id = _env(tmp_path)
    model = TruncatedModel()
    registry = StubRegistry(_resolved(model))
    store = EventStore(conn)
    status = asyncio.run(engine.run_turn(
        conn, store, turn_id, owner="test",
        registry=registry,  # type: ignore[arg-type]
        config=engine.EngineConfig(workspace=ws),
    ))
    assert status == "completed"
    assert model.requests and model.requests[0].max_output_tokens > 2048

    event = conn.execute(
        "SELECT payload_json FROM events WHERE turn_id = ?"
        " AND type = 'message.completed' ORDER BY id DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    assert json.loads(event["payload_json"])["finish_reason"] == "length"
    message = conn.execute(
        "SELECT content, status, finish_reason FROM messages"
        " WHERE turn_id = ? AND role = 'assistant' ORDER BY seq DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    assert message["content"] == "partial answer"
    assert message["finish_reason"] == "length"
    listed = conversations.list_messages(
        conn, thread_id=thread_id, tenant_id="default",
    )
    assert listed[-1]["finishReason"] == "length"
    assert conn.execute(
        "SELECT count(*) FROM events WHERE turn_id = ? AND type = 'tool.started'",
        (turn_id,),
    ).fetchone()[0] == 0

    usage = conn.execute(
        "SELECT requested_model, model, provider, finish_reason, attempt_status,"
        " round, attempt, input_tokens, output_tokens, caps_json, duration_ms"
        " FROM usage_ledger WHERE turn_id = ?",
        (turn_id,),
    ).fetchall()
    assert len(usage) == 1
    row = usage[0]
    assert row["requested_model"] == "test-model"
    assert row["model"] == "test-model"
    assert row["provider"] == "test-provider"
    assert row["finish_reason"] == "length"
    assert row["attempt_status"] == "completed"
    assert (row["round"], row["attempt"]) == (1, 1)
    assert (row["input_tokens"], row["output_tokens"]) == (7, 3)
    assert "max_output_tokens" in row["caps_json"]
    assert row["duration_ms"] >= 0
    conn.close()


def test_invalid_tool_arguments_are_refused_not_executed(tmp_path: Path) -> None:
    conn, ws, _thread_id, turn_id = _env(tmp_path)
    model = BadArgsModel()
    registry = StubRegistry(_resolved(model))
    store = EventStore(conn)
    status = asyncio.run(engine.run_turn(
        conn, store, turn_id, owner="test",
        registry=registry,  # type: ignore[arg-type]
        config=engine.EngineConfig(workspace=ws),
    ))
    assert status == "completed"
    assert model.calls == 2
    failed = conn.execute(
        "SELECT payload_json FROM events WHERE turn_id = ? AND type = 'tool.failed'",
        (turn_id,),
    ).fetchall()
    assert any(
        "TOOL_ARGS_INVALID" in str(item["payload_json"]) for item in failed
    )
    assert conn.execute(
        "SELECT count(*) FROM events WHERE turn_id = ? AND type = 'tool.completed'",
        (turn_id,),
    ).fetchone()[0] == 0
    rows = conn.execute(
        "SELECT finish_reason FROM usage_ledger WHERE turn_id = ? ORDER BY id",
        (turn_id,),
    ).fetchall()
    assert [row["finish_reason"] for row in rows] == ["tool_calls", "stop"]
    conn.close()


def test_partial_stream_failure_keeps_partial_and_does_not_replay(
    tmp_path: Path,
) -> None:
    conn, ws, thread_id, turn_id = _env(tmp_path)
    model = PartialThenTimeout()
    registry = StubRegistry(_resolved(model))
    store = EventStore(conn)
    try:
        asyncio.run(engine.run_turn(
            conn, store, turn_id, owner="test",
            registry=registry,  # type: ignore[arg-type]
            config=engine.EngineConfig(workspace=ws),
        ))
    except gt.ModelUnavailableError:
        pass
    else:  # pragma: no cover - fixed assertion message
        raise AssertionError("expected the stream failure to surface")

    assert model.calls == 1
    message = conn.execute(
        "SELECT content, status FROM messages"
        " WHERE turn_id = ? AND role = 'assistant' ORDER BY seq DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    assert message["status"] == "failed"
    assert message["content"] == "AB"  # never "ABAB"
    assert conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
    ).fetchone()[0] == "failed"
    rows = conn.execute(
        "SELECT attempt_status, finish_reason FROM usage_ledger"
        " WHERE turn_id = ? ORDER BY id", (turn_id,),
    ).fetchall()
    assert len(rows) == 1  # attempts are not retried inside the engine
    assert (rows[0]["attempt_status"], rows[0]["finish_reason"]) == (
        "failed", "error",
    )
    conn.close()


def test_per_attempt_usage_tracks_fallback_and_approval_resume(
    tmp_path: Path,
) -> None:
    conn, ws, thread_id, turn_id = _env(tmp_path)
    fallback = ScriptedFallback()
    gateway = RoutingGateway([
        ModelCandidate(
            provider_id="primary-provider", model="primary-model",
            gateway=FailingPrimary(),
            caps=gt.ModelCaps(max_output_tokens=2048, supports_tools=True),
        ),
        ModelCandidate(
            provider_id="backup-provider", model="fallback-model",
            gateway=fallback,
            caps=gt.ModelCaps(max_output_tokens=2048, supports_tools=True),
        ),
    ])
    registry = StubRegistry(_resolved(
        gateway, name="primary-model", provider="primary-provider",
    ))
    store = EventStore(conn)
    cfg = engine.EngineConfig(workspace=ws)
    status = asyncio.run(engine.run_turn(
        conn, store, turn_id, owner="test",
        registry=registry,  # type: ignore[arg-type]
        config=cfg,
    ))
    assert status == "waiting_approval"
    assert (ws / "out.txt").exists() is False
    rows = conn.execute(
        "SELECT requested_model, model, provider, finish_reason, attempt_status,"
        " round, attempt FROM usage_ledger WHERE turn_id = ? ORDER BY id",
        (turn_id,),
    ).fetchall()
    assert len(rows) == 3
    for index, row in enumerate(rows, start=1):
        assert row["requested_model"] == "primary-model"
        assert row["model"] == "fallback-model"
        assert row["provider"] == "backup-provider"
        assert row["finish_reason"] == "tool_calls"
        assert row["attempt_status"] == "completed"
        assert (row["round"], row["attempt"]) == (index, 1)

    approval = conn.execute(
        "SELECT approval_id FROM approvals WHERE turn_id = ? AND status = 'pending'"
        " ORDER BY id DESC LIMIT 1", (turn_id,),
    ).fetchone()
    attention.resolve(
        conn, store, tenant_id="default", thread_id=thread_id,
        approval_id=str(approval["approval_id"]), decision="approved", by="u",
    )
    status = engine.resume_after_approval(
        conn, store, turn_id, owner="test", decision="approved",
        registry=registry,  # type: ignore[arg-type]
        config=cfg,
    )
    assert status == "completed"
    assert (ws / "out.txt").read_text(encoding="utf-8") == "ok"
    rows = conn.execute(
        "SELECT requested_model, model, provider, finish_reason, attempt_status,"
        " round, attempt, input_tokens, output_tokens"
        " FROM usage_ledger WHERE turn_id = ? ORDER BY id",
        (turn_id,),
    ).fetchall()
    assert len(rows) == 4
    assert [row["round"] for row in rows] == [1, 2, 3, 4]
    assert [row["finish_reason"] for row in rows] == [
        "tool_calls", "tool_calls", "tool_calls", "stop",
    ]
    assert all(row["model"] == "fallback-model" for row in rows)
    assert all(row["provider"] == "backup-provider" for row in rows)
    assert sum(int(row["input_tokens"]) for row in rows) == 5 + 6 + 9 + 4
    assert sum(int(row["output_tokens"]) for row in rows) == 1 + 1 + 2 + 1
    conn.close()

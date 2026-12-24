"""FE-2: tool.completed carries only normalised custom-UI descriptors."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

from polyopus.kernel.models import gateway as gt
from polyopus.kernel.tools.fs_read import ToolResult
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine, tool_loop


class _ScriptedGateway:
    def __init__(self) -> None:
        self.rounds = 0

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(
        self, req: gt.ModelRequest,
    ) -> AsyncIterator[gt.ModelDelta]:
        self.rounds += 1
        if self.rounds == 1:
            yield gt.ToolCallDelta(
                id="tc_ui", name="fs.read", arguments_json='{"path":"note.txt"}',
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="done")
        yield gt.FinishDelta(reason="stop")


def _run(tmp_path: Path, monkeypatch, output: dict[str, object]) -> dict[str, object]:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "note.txt").write_text("hi\n", encoding="utf-8")
    migrations = Path(__file__).resolve().parents[2] / "migrations"
    conn = m.connect(tmp_path / "ui.db")
    m.apply(conn, m.discover(migrations))
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES"
        " ('default','th_ui','us_1','t','active',1,1)"
    )
    conn.execute(
        "INSERT INTO messages (tenant_id, message_id, thread_id, turn_id, role,"
        " content, status, seq, created_at, updated_at) VALUES"
        " ('default','m_ui','th_ui','tu_ui','user','read','completed',1,1,1)"
    )
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, user_message_id,"
        " status, mode, seq, created_at, updated_at) VALUES"
        " ('default','tu_ui','th_ui','m_ui','queued','act',1,1,1)"
    )
    conn.commit()
    monkeypatch.setattr(
        tool_loop, "dispatch",
        lambda *args, **kwargs: ToolResult(ok=True, output=output),
    )
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), "tu_ui",
        model=_ScriptedGateway(),  # type: ignore[arg-type]
        registry=None,
        config=engine.EngineConfig(workspace=root),
    ))
    assert result == "completed"
    row = conn.execute(
        "SELECT payload_json FROM events WHERE type = 'tool.completed'"
        " ORDER BY seq DESC LIMIT 1"
    ).fetchone()
    assert row is not None
    payload = json.loads(str(row[0]))
    conn.close()
    return payload["output"]


def test_tool_completed_preserves_valid_ui_contract(tmp_path: Path, monkeypatch) -> None:
    output = _run(tmp_path, monkeypatch, {
        "text": "22°C",
        "ui": {
            "api_version": 1, "renderer": "weather.card",
            "props": {"city": "北京"},
        },
    })
    assert output == {
        "text": "22°C",
        "ui": {
            "api_version": 1, "renderer": "weather.card",
            "props": {"city": "北京"},
        },
    }


def test_tool_completed_drops_invalid_ui_contract(tmp_path: Path, monkeypatch) -> None:
    output = _run(tmp_path, monkeypatch, {
        "text": "keep me",
        "ui": {"api_version": 99, "renderer": "weather.card", "props": {}},
    })
    assert output == {"text": "keep me"}

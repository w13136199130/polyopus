"""O-26: remove production demo/legacy paths (fake runner, demo.sleep, /__kit)."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.tools import service as tools
from polyopus.kernel.tools import ToolError
from polyopus.kernel.tools.demo_sleep import execute_demo_sleep
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def test_fake_turn_runner_not_importable_from_production() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("polyopus.workers.turn_worker")


def test_demo_sleep_hidden_from_catalog_and_execution_outside_dev(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = tmp_path / "hygiene.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        owner = conn.execute(
            "SELECT user_id FROM users WHERE is_owner = 1",
        ).fetchone()
        if owner is None:
            from polyopus.platform.db.seed import ensure_admin

            _user, _pw = ensure_admin(conn, password="pw")
            owner = conn.execute(
                "SELECT user_id FROM users WHERE is_owner = 1",
            ).fetchone()
        assert owner is not None
        agent = agents.create_agent(
            conn, tenant_id="default", created_by=str(owner[0]), name="门禁专家",
        )
        agent_id = str(agent["agentId"])

        # Simulate a DB where demo.sleep was materialised by an older/dev run.
        monkeypatch.setenv("POLY_ENABLE_DEMO_TOOLS", "1")
        tools.ensure_builtin_tools(conn)
        assert any(
            item["toolKey"] == "demo.sleep" for item in tools.list_tools(conn)
        )

        monkeypatch.setenv("POLY_ENV", "production")
        monkeypatch.setenv("POLY_ENABLE_DEMO_TOOLS", "0")
        assert not any(
            item["toolKey"] == "demo.sleep" for item in tools.list_tools(conn)
        )
        with pytest.raises(AppError) as missing:
            tools.get_tool(conn, "demo.sleep")
        assert missing.value.code == "NOT_FOUND"
        assert missing.value.details["reason"] == "demo_tool_disabled"

        bindings = tools.agent_bindings(
            conn, tenant_id="default", agent_id=agent_id,
        )["items"]
        assert "demo.sleep" not in {item["toolKey"] for item in bindings}
        with pytest.raises(AppError) as rejected:
            tools.set_agent_bindings(
                conn, tenant_id="default", agent_id=agent_id,
                items=[{"toolKey": "demo.sleep", "enabled": True}],
            )
        assert rejected.value.code == "VALIDATION_FAILED"
        assert rejected.value.details["reason"] == "demo_tool_disabled"

        with pytest.raises(ToolError) as tool_error:
            execute_demo_sleep(Path("."), json.dumps({"seconds": 0}))
        assert tool_error.value.code == "TOOL_NOT_FOUND"

        # Explicit dev/demo opt-in restores the tool for tests and demos.
        monkeypatch.setenv("POLY_ENABLE_DEMO_TOOLS", "1")
        assert any(
            item["toolKey"] == "demo.sleep" for item in tools.list_tools(conn)
        )
        assert tools.get_tool(conn, "demo.sleep")["toolKey"] == "demo.sleep"
        result = execute_demo_sleep(Path("."), json.dumps({"seconds": 0}))
        assert result.ok and result.output["slept_seconds"] == 0.0
    finally:
        conn.close()

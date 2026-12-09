"""Copy / reset expert personalization configuration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from polyopus.domains.agents import config_transfer
from polyopus.domains.agents import service as agents
from polyopus.domains.memory import api as memory_api
from polyopus.domains.subagents import service as subagents
from polyopus.domains.tools import service as tools
from polyopus.platform.db import migrator as m

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _env(tmp_path: Path) -> tuple[sqlite3.Connection, Path]:
    conn = m.connect(tmp_path / "config-transfer.db")
    m.apply(conn, m.discover(MIGRATIONS))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return conn, workspace


def _agent(conn: sqlite3.Connection, name: str) -> str:
    row = agents.create_agent(
        conn, tenant_id="default", created_by="u", name=name,
    )
    return str(row["agentId"])


def test_copy_and_reset_modules(tmp_path: Path) -> None:
    conn, workspace = _env(tmp_path)
    source = _agent(conn, "源专家")
    target = _agent(conn, "目标专家")

    source_items = tools.agent_bindings(
        conn, tenant_id="default", agent_id=source,
    )["items"]
    for item in source_items:
        if item["toolKey"] == "fs.read":
            item["enabled"] = False
    tools.set_agent_bindings(
        conn, tenant_id="default", agent_id=source, items=source_items,
    )
    subagents.create_subagent(
        conn, tenant_id="default", agent_id=source, slug="copied-researcher",
        name="复制来的研究助手", description="只读调查",
        instructions="先给结论，再给依据。", by="u",
    )
    agents.update_agent(
        conn, tenant_id="default", agent_id=source, mbti="INTJ",
    )
    memory_api.set_settings(
        conn, "default", "u", agent_id=source, enabled=True,
        capture_mode="idle", idle_minutes=30, interval_minutes=120,
        extractor_model="model-under-test",
    )

    result = config_transfer.copy_config(
        conn, tenant_id="default", target_agent_id=target,
        source_agent_id=source,
        modules=["tools", "subagents", "mbti", "memory"],
        workspace_root=workspace, user_id="u", by="u",
    )
    assert result["copied"]["tools"] == len(source_items)
    assert result["copied"]["subagents"] == 1
    assert result["skipped"]["subagents"] == 1  # built-in 通用子智能体

    target_tools = {
        item["toolKey"]: item["enabled"]
        for item in tools.agent_bindings(
            conn, tenant_id="default", agent_id=target,
        )["items"]
    }
    assert target_tools["fs.read"] is False
    assert agents.get_agent(
        conn, tenant_id="default", agent_id=target,
    )["mbti"] == "INTJ"
    target_subagents = {
        item["subagentId"] for item in subagents.list_subagents(
            conn, tenant_id="default", agent_id=target,
        )
    }
    assert "copied-researcher" in target_subagents
    target_settings = memory_api.get_settings(
        conn, "default", "u", target,
    )
    assert target_settings["captureMode"] == "idle"
    assert target_settings["idleMinutes"] == 30
    assert target_settings["extractorModel"] == "model-under-test"

    config_transfer.reset_module(
        conn, tenant_id="default", agent_id=target, module="mbti",
        workspace_root=workspace, user_id="u", by="u",
    )
    assert agents.get_agent(
        conn, tenant_id="default", agent_id=target,
    ).get("mbti") in (None, "")

    reset = config_transfer.reset_module(
        conn, tenant_id="default", agent_id=target, module="subagents",
        workspace_root=workspace, user_id="u", by="u",
    )
    assert reset["cleared"] >= 1
    assert [
        item["subagentId"] for item in subagents.list_subagents(
            conn, tenant_id="default", agent_id=target,
        )
    ] == ["general-purpose"]
    conn.close()

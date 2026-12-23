"""Extended builtin tools (web fetch / memory / knowledge / cron / agents)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from polyopus.domains.agents import service as agents_service
from polyopus.domains.conversations import service as conversations
from polyopus.domains.knowledge import service as knowledge
from polyopus.domains.tools import service as tools
from polyopus.kernel.tools import GATEWAY_SPECS, POLICY_SPECS, ToolError, dispatch
from polyopus.kernel.tools.policy import PolicyEngine
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.security import egress

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "extended-tools.db")
    m.apply(c, m.discover(MIGRATIONS))
    ensure_admin(c, password="pw")
    yield c
    c.close()


def _owner(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT user_id FROM users WHERE is_owner = 1").fetchone()
    assert row is not None
    return str(row[0])


def _thread(conn: sqlite3.Connection, owner: str) -> str:
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id=owner, title="工具测试",
    )
    return thread.thread_id


def _call(conn: sqlite3.Connection, name: str, args: dict[str, Any], thread_id: str):
    return dispatch(
        name, Path("."), json.dumps(args, ensure_ascii=False),
        conn=conn, tenant_id="default", thread_id=thread_id,
    )


def test_extended_registry_and_defaults(conn: sqlite3.Connection) -> None:
    expected = {
        "web.fetch", "memory.search", "memory.get", "memory.save",
        "knowledge.search", "cron.list", "cron.get", "cron.create",
        "cron.update", "cron.delete", "cron.run_now", "agent.list",
    }
    assert expected <= set(GATEWAY_SPECS)
    assert set(expected) <= set(tools.READ_ONLY_TOOLS) | {
        "memory.save", "cron.create", "cron.update", "cron.delete",
        "cron.run_now",
    }
    assert "memory.save" in tools.BASELINE_TOOLS
    assert "cron.create" in tools.BASELINE_TOOLS
    engine = PolicyEngine([])
    assert engine.evaluate(POLICY_SPECS["web.fetch"], {}).effect == "allow"
    assert engine.evaluate(POLICY_SPECS["memory.save"], {}).effect == "ask"
    assert engine.evaluate(POLICY_SPECS["cron.create"], {}).effect == "ask"

    agent = agents_service.create_agent(
        conn, tenant_id="default", created_by=_owner(conn), name="扩展工具专家",
    )
    bindings = {
        str(item["toolKey"]): bool(item["enabled"])
        for item in tools.agent_bindings(
            conn, tenant_id="default", agent_id=str(agent["agentId"]),
        )["items"]
    }
    assert bindings["web.fetch"] is True
    assert bindings["knowledge.search"] is True
    assert bindings["cron.create"] is True
    assert bindings["memory.save"] is True
    assert bindings["demo.sleep"] is False


def test_web_fetch_extracts_readable_text_and_rejects_unsafe_urls(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_request(method: str, url: str, **kwargs: Any):
        assert method == "GET"
        assert url == "https://example.com/article"
        return SimpleNamespace(
            status=200,
            headers={"content-type": "text/html; charset=utf-8"},
            body=(
                b"<html><head><title>Example Article</title>"
                b"<style>.x{color:red}</style></head><body>"
                b"<h1>Hello</h1><script>bad()</script>"
                b"<p>World <b>news</b></p></body></html>"
            ),
            truncated=False,
        )

    monkeypatch.setattr(egress, "pinned_http_request", fake_request)
    result = _call(conn, "web.fetch", {"url": "https://example.com/article"}, "")
    assert result.output["title"] == "Example Article"
    assert "Hello" in result.output["text"]
    assert "World news" in result.output["text"]
    assert "bad()" not in result.output["text"]
    assert result.output["status"] == 200

    monkeypatch.undo()
    with pytest.raises(ToolError):
        dispatch(
            "web.fetch", Path("."), json.dumps({"url": "http://example.com"}),
            conn=conn, tenant_id="default",
        )


def test_memory_and_knowledge_tools_use_thread_owner(
    conn: sqlite3.Connection,
) -> None:
    owner = _owner(conn)
    thread_id = _thread(conn, owner)
    saved = _call(conn, "memory.save", {
        "text": "用户偏好中文回答", "kind": "preference",
    }, thread_id)
    atom_id = str(saved.output["atomId"])
    assert atom_id.startswith("ma_")
    found = _call(conn, "memory.search", {"query": "中文"}, thread_id)
    assert found.output["count"] >= 1
    assert any(item["atomId"] == atom_id for item in found.output["items"])
    got = _call(conn, "memory.get", {"atom_id": atom_id}, thread_id)
    assert got.output["atom"]["text"] == "用户偏好中文回答"
    with pytest.raises(ToolError):
        _call(conn, "memory.save", {"text": "password = secret123"}, thread_id)

    kb_id = knowledge.create_kb(
        conn, "运维手册", tenant_id="default", created_by=owner,
        visibility="tenant",
    )
    knowledge.ingest_markdown(
        conn, kb_id, "deploy.md",
        "# 发布流程\n\n部署前先运行回归测试，并确认数据库迁移版本。\n",
        tenant_id="default",
    )
    hits = _call(conn, "knowledge.search", {
        "query": "回归测试", "kb_id": kb_id,
    }, thread_id)
    assert hits.output["count"] >= 1
    assert hits.output["items"][0]["kbId"] == kb_id
    assert "回归测试" in str(hits.output["items"][0]["content"])


def test_cron_tools_manage_owned_jobs_and_gate_writes(
    conn: sqlite3.Connection,
) -> None:
    owner = _owner(conn)
    thread_id = _thread(conn, owner)
    created = _call(conn, "cron.create", {
        "name": "每日巡检",
        "schedule": "interval:3600",
        "timezone": "UTC",
        "text": "检查系统状态",
    }, thread_id)
    job = created.output["job"]
    job_id = str(job["cronJobId"])
    assert job["name"] == "每日巡检"
    assert job["enabled"] is True

    listed = _call(conn, "cron.list", {}, thread_id)
    assert any(item["cronJobId"] == job_id for item in listed.output["items"])
    got = _call(conn, "cron.get", {"cron_job_id": job_id}, thread_id)
    assert got.output["job"]["cronJobId"] == job_id

    updated = _call(conn, "cron.update", {
        "cron_job_id": job_id, "name": "每日巡检 v2", "enabled": False,
    }, thread_id)
    assert updated.output["job"]["name"] == "每日巡检 v2"
    assert updated.output["job"]["enabled"] is False

    ran = _call(conn, "cron.run_now", {"cron_job_id": job_id}, thread_id)
    assert ran.output["cronJobId"] == job_id
    assert str(ran.output["runId"]).startswith("cr_")
    assert ran.output["status"] in ("succeeded", "failed")

    deleted = _call(conn, "cron.delete", {"cron_job_id": job_id}, thread_id)
    assert deleted.output["deleted"] is True
    with pytest.raises(ToolError):
        _call(conn, "cron.get", {"cron_job_id": job_id}, thread_id)


def test_agent_list_returns_tenant_experts(conn: sqlite3.Connection) -> None:
    owner = _owner(conn)
    agents_service.create_agent(
        conn, tenant_id="default", created_by=owner, name="研究助手",
        description="负责资料检索",
    )
    result = _call(conn, "agent.list", {"limit": 10}, "")
    assert result.output["count"] >= 1
    assert any(item["name"] == "研究助手" for item in result.output["items"])

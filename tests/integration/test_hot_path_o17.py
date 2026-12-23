"""O-17: batched tool enablement, startup bootstrap, reconcile cadence, N+1."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.orchestration import service as orchestration
from polyopus.domains.tools import service as tools
from polyopus.kernel.tools import GATEWAY_SPECS
from polyopus.platform.db import migrator as m
from polyopus.workers import outbox_loop
from polyopus.workers.tool_runtime import _runtime_tools

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "o17.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _tool_row(conn: sqlite3.Connection, key: str, enabled_global: int = 1) -> None:
    conn.execute(
        "INSERT INTO tools (tool_key, source, version, spec_json,"
        " enabled_global, created_at, updated_at)"
        " VALUES (?, 'builtin', 'test', '{}', ?, 0, 0)",
        (key, enabled_global),
    )


def _setting(
    conn: sqlite3.Connection, agent_id: str, key: str, enabled: int,
) -> None:
    conn.execute(
        "INSERT INTO tool_settings (tenant_id, agent_id, tool_key, enabled,"
        " config_json, updated_at) VALUES (?, ?, ?, ?, '{}', 0)",
        (TENANT, agent_id, key, enabled),
    )


def test_tool_enablement_matches_effective_enabled_for_all_states(
    conn: sqlite3.Connection,
) -> None:
    for key in ("fs.read", "fs.write", "memory.save"):
        _tool_row(conn, key)
    keys = (*GATEWAY_SPECS.keys(), "fs.read", "fs.write", "unknown.tool")

    access = tools.tool_enablement(conn, tenant_id=TENANT, agent_id=None)
    for key in keys:
        assert access.enabled(key) == tools.effective_enabled(
            conn, tenant_id=TENANT, agent_id=None, tool_key=key,
        ), key

    # Per-agent switch + global kill switch.
    _setting(conn, "ag1", "fs.read", 0)
    _setting(conn, "ag1", "fs.write", 1)
    conn.execute("UPDATE tools SET enabled_global = 0 WHERE tool_key = 'fs.write'")
    access = tools.tool_enablement(conn, tenant_id=TENANT, agent_id="ag1")
    for key in keys:
        assert access.enabled(key) == tools.effective_enabled(
            conn, tenant_id=TENANT, agent_id="ag1", tool_key=key,
        ), key
    assert access.enabled("fs.read") is False
    assert access.enabled("fs.write") is False
    assert access.enabled("memory.save") is False  # no row on an existing expert

    # Legacy expert with no rows at all stays default-open (except global off).
    conn.execute("DELETE FROM tool_settings WHERE agent_id = 'ag1'")
    access = tools.tool_enablement(conn, tenant_id=TENANT, agent_id="ag1")
    for key in keys:
        assert access.enabled(key) == tools.effective_enabled(
            conn, tenant_id=TENANT, agent_id="ag1", tool_key=key,
        ), key
    assert access.enabled("fs.read") is True
    assert access.enabled("fs.write") is False


def test_runtime_tools_query_count_constant_in_tool_table_size(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    agent_id = "ag_hot"
    # Existing expert with explicit rows (the steady-state production shape).
    for key in GATEWAY_SPECS:
        _tool_row(conn, key)
        _setting(conn, agent_id, key, 1)

    def measure() -> tuple[int, dict[str, object]]:
        statements: list[str] = []
        conn.set_trace_callback(statements.append)
        try:
            found = _runtime_tools(
                conn, tenant_id=TENANT, workspace=workspace,
                agent_id=agent_id, session={},
            )
        finally:
            conn.set_trace_callback(None)
        return len(statements), found

    # Query-count baseline for the naive per-tool path (for comparison only).
    naive: list[str] = []
    conn.set_trace_callback(naive.append)
    try:
        for key in GATEWAY_SPECS:
            tools.effective_enabled(
                conn, tenant_id=TENANT, agent_id=agent_id, tool_key=key,
            )
    finally:
        conn.set_trace_callback(None)

    small_count, small = measure()
    assert "fs.read" in small

    # Scale tools × per-agent settings rows; query count must not grow.
    for index in range(120):
        key = f"plugin.tool{index}"
        _tool_row(conn, key)
        _setting(conn, agent_id, key, 1)
    large_count, large = measure()
    assert large_count == small_count
    assert len(large) >= len(small)
    assert small_count <= 15, small_count
    assert small_count < max(1, len(naive) // 2), (small_count, len(naive))

    # The batched path must not fall back to per-tool lookups.
    def boom(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("per-tool effective_enabled called on hot path")

    monkeypatch.setattr(tools, "effective_enabled", boom)
    _runtime_tools(
        conn, tenant_id=TENANT, workspace=workspace,
        agent_id=agent_id, session={},
    )


def test_list_and_bindings_do_not_run_builtin_bootstrap_per_call(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools.ensure_builtin_tools(conn)
    conn.execute(
        "INSERT INTO agents (tenant_id, agent_id, name, created_by,"
        " created_at, updated_at) VALUES (?, 'ag_missing', '专家', 'u', 0, 0)",
        (TENANT,),
    )
    calls: list[int] = []
    monkeypatch.setattr(
        tools, "ensure_builtin_tools", lambda *a, **k: calls.append(1),
    )
    listed = tools.list_tools(conn)
    assert listed
    assert tools.get_tool(conn, "fs.read")["toolKey"] == "fs.read"
    bindings = tools.agent_bindings(
        conn, tenant_id=TENANT, agent_id="ag_missing",
    )
    assert bindings["agentId"] == "ag_missing"
    assert calls == []


def test_app_startup_materialises_builtin_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_CONFIG_FILE", str(tmp_path / "missing.json"))
    db = tmp_path / "startup.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    assert conn.execute("SELECT COUNT(*) FROM tools").fetchone()[0] == 0
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert client.get("/healthz").status_code == 200
    conn = m.connect(db)
    try:
        count = conn.execute("SELECT COUNT(*) FROM tools").fetchone()[0]
        assert count >= 20
    finally:
        conn.close()


def test_delegation_list_batches_agent_names(
    conn: sqlite3.Connection,
) -> None:
    now = 1000
    for index in range(5):
        conn.execute(
            "INSERT INTO agents (tenant_id, agent_id, name, created_by,"
            " created_at, updated_at) VALUES (?, ?, ?, 'u', ?, ?)",
            (TENANT, f"ag_{index}", f"成员{index}", now, now),
        )
    conn.execute(
        "INSERT INTO teams (tenant_id, team_id, name, created_by, routing_json,"
        " version, created_at, updated_at)"
        " VALUES (?, 'tm_o17', 'N+1 团队', 'u', '{}', 1, ?, ?)",
        (TENANT, now, now),
    )
    for index in range(25):
        conn.execute(
            "INSERT INTO delegations (delegation_id, tenant_id, team_id,"
            " parent_ticket_id, parent_run_id, member_agent_id, dedupe_key,"
            " state, payload_json, attempts, max_attempts, created_at,"
            " task_id, depends_on_json, priority)"
            " VALUES (?, ?, 'tm_o17', NULL, 'run_o17', ?, ?, 'ended', ?,"
            " 1, 3, ?, ?, '[]', 0)",
            (
                f"dg_{index}", TENANT, f"ag_{index % 5}", f"key_{index}",
                json.dumps({"task": f"任务 {index}"}), now, f"t{index}",
            ),
        )
    conn.commit()

    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        items = orchestration.list_delegations(
            conn, tenant_id=TENANT, limit=100,
        )
    finally:
        conn.set_trace_callback(None)
    assert len(items) == 25
    assert {item["speaker"] for item in items} == {
        f"成员{index}" for index in range(5)
    }
    agent_queries = [sql for sql in statements if "FROM agents" in sql]
    assert len(agent_queries) == 1, agent_queries
    assert len(statements) <= 8, statements


def test_outbox_reconcile_runs_on_bounded_cadence(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    monkeypatch.setattr(outbox_loop, "_last_reconcile_at", None)
    monkeypatch.setattr(
        outbox_loop, "_reconcile_missing_replies",
        lambda _conn, **kw: calls.append(1) or 0,
    )
    outbox_loop.dispatch_once(conn, reconcile_interval=100)
    outbox_loop.dispatch_once(conn, reconcile_interval=100)
    assert len(calls) == 1
    # interval 0 means every tick (explicit override/legacy semantics).
    outbox_loop.dispatch_once(conn, reconcile_interval=0)
    assert len(calls) == 2
    # Direct calls without an interval keep reconciling every time.
    outbox_loop.dispatch_once(conn)
    assert len(calls) == 3

"""G-CAP-02: tool cache TTL, per-tool rate limit and cost cap/accounting.

covers: T-CAP-06
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from polyopus.domains.policy import service as policy_service
from polyopus.domains.tools import limits as tool_limits
from polyopus.domains.tools import service as tools_service
from polyopus.domains.usage import service as usage_service
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.tools import GATEWAY_SPECS, ToolResult
from polyopus.kernel.tools.policy import PolicyEngine, Rule, ToolPolicySpec
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import async_tools, engine, tool_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "gcap02.db")
    m.apply(c, m.discover(MIGRATIONS))
    tool_limits.reset_tool_cache()
    yield c
    tool_limits.reset_tool_cache()
    c.close()


def _seed_thread(
    conn: sqlite3.Connection,
    *,
    thread_id: str = "th_cap",
    turn_id: str = "tu_cap",
    workspace: Path | None = None,
) -> None:
    now = int(time.time())
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " settings_json, created_at, updated_at)"
        " VALUES ('default', ?, 'u_cap', 'tool governance', 'active', ?, ?, ?)",
        (thread_id, json.dumps({"workspace": str(workspace)}) if workspace else None,
         now, now),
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


def _call(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    internal: str,
    args: dict[str, object],
    call_id: str,
    workspace: Path,
    thread_id: str = "th_cap",
    turn_id: str = "tu_cap",
    tool_round: int = 1,
    obligations: tuple[str, ...] = (),
) -> tuple[str, bool]:
    return tool_loop._execute_call(
        conn, store,
        internal=internal,
        arguments_json=json.dumps(args, ensure_ascii=False),
        call_id=call_id,
        risk="low",
        run_id=f"run_{turn_id}",
        thread_id=thread_id,
        turn_id=turn_id,
        tenant_id="default",
        tool_round=tool_round,
        workspace=workspace,
        obligations=obligations,
    )


def test_tool_spec_fields_are_exposed_and_policy_obligations_roundtrip(
    conn: sqlite3.Connection,
) -> None:
    tools_service.ensure_builtin_tools(conn)
    view = tools_service.get_tool(conn, "web.search")
    assert view["cacheTtlSeconds"] == 300.0
    assert view["rateLimitPerMinute"] == 60
    assert view["costMicros"] == 2000

    rule = Rule(
        "r-cap", 60, {"tool": "fs.read"}, "allow",
        ("cache_ttl=3", "rate_limit_per_minute=5", "max_cost_micros=100"),
    )
    decision = PolicyEngine([rule]).evaluate(
        ToolPolicySpec("fs.read", "low", False), {},
    )
    assert decision.obligations == rule.obligations

    encoded = policy_service.rule_to_dict(rule)
    assert encoded["obligations"] == list(rule.obligations)
    decoded = policy_service.rule_from_dict(encoded)
    assert decoded.obligations == rule.obligations
    # Dict form from the admin API is normalized into key=value strings.
    assert policy_service.rule_from_dict({
        **encoded,
        "obligations": {"cache_ttl": 4, "rate_limit_per_minute": 2},
    }).obligations == ("cache_ttl=4", "rate_limit_per_minute=2")

    published = policy_service.publish(conn, [rule], by="tester")
    assert published["version"] == 1
    row = conn.execute(
        "SELECT obligations_json FROM policy_rules WHERE rule_id = 'r-cap'",
    ).fetchone()
    assert json.loads(str(row["obligations_json"])) == list(rule.obligations)
    resolved, _version, _source = policy_service.resolve_rules(conn)
    assert resolved[0].obligations == rule.obligations


def test_readonly_tool_cache_hit_skips_invocation_and_cost(
    conn: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("hello", encoding="utf-8")
    _seed_thread(conn, workspace=workspace)
    store = EventStore(conn)
    calls: list[str] = []

    def fake_dispatch(internal: str, root: Path, arguments_json: str, **_kw: object):
        calls.append(internal)
        return ToolResult(ok=True, output={"path": "a.txt", "content": "hello"})

    monkeypatch.setattr(tool_loop, "dispatch", fake_dispatch)
    obligations = ("cache_ttl=30", "cost_micros=100")

    first_json, first_ok = _call(
        conn, store, internal="fs.read", args={"path": "a.txt"},
        call_id="tc_cache_1", workspace=workspace, tool_round=1,
        obligations=obligations,
    )
    second_json, second_ok = _call(
        conn, store, internal="fs.read", args={"path": "a.txt"},
        call_id="tc_cache_2", workspace=workspace, tool_round=2,
        obligations=obligations,
    )
    assert first_ok is True and second_ok is True
    assert json.loads(first_json) == json.loads(second_json)
    assert calls == ["fs.read"]  # second call served from cache

    ledger = conn.execute(
        "SELECT source, model, cost_micros, price_version FROM usage_ledger"
        " WHERE source = 'tool' ORDER BY id",
    ).fetchall()
    assert len(ledger) == 1
    assert ledger[0]["model"] == "tool:fs.read"
    assert ledger[0]["cost_micros"] == 100
    assert ledger[0]["price_version"] == "tool-v1"

    completed = conn.execute(
        "SELECT payload_json FROM events WHERE thread_id = 'th_cap'"
        " AND type = 'tool.completed' ORDER BY id",
    ).fetchall()
    assert len(completed) == 2
    assert json.loads(str(completed[0]["payload_json"]))["usage"]["cost_micros"] == 100
    assert "usage" not in json.loads(str(completed[1]["payload_json"]))


def test_write_tools_are_never_cached_and_rate_limited_calls_are_retryable(
    conn: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed_thread(conn, workspace=workspace)
    store = EventStore(conn)
    calls: list[str] = []

    def fake_dispatch(internal: str, root: Path, arguments_json: str, **_kw: object):
        calls.append(internal)
        return ToolResult(ok=True, output={"ok": True})

    monkeypatch.setattr(tool_loop, "dispatch", fake_dispatch)
    # Even with a cache TTL obligation, fs.write has side effects and bypasses cache.
    for index in range(2):
        _json, ok = _call(
            conn, store, internal="fs.write",
            args={"path": f"w{index}.txt", "content": "x"},
            call_id=f"tc_write_{index}", workspace=workspace,
            tool_round=index + 1, obligations=("cache_ttl=60",),
        )
        assert ok is True
    assert calls == ["fs.write", "fs.write"]

    # A rate limit obligation stops the second uncached invocation; cached hits
    # still succeed because they do not consume upstream quota.
    (workspace / "b.txt").write_text("b", encoding="utf-8")
    calls.clear()
    limits = ("rate_limit_per_minute=1", "cache_ttl=60")
    _json, ok_1 = _call(
        conn, store, internal="fs.read", args={"path": "b.txt"},
        call_id="tc_rl_1", workspace=workspace, tool_round=10,
        obligations=limits,
    )
    assert ok_1 is True
    _json, ok_cached = _call(
        conn, store, internal="fs.read", args={"path": "b.txt"},
        call_id="tc_rl_2", workspace=workspace, tool_round=10,
        obligations=limits,
    )
    assert ok_cached is True  # cache hit bypasses the exhausted bucket
    _json, ok_3 = _call(
        conn, store, internal="fs.read", args={"path": "a.txt"},
        call_id="tc_rl_3", workspace=workspace, tool_round=10,
        obligations=limits,
    )
    assert ok_3 is False
    assert calls == ["fs.read"]
    failed = conn.execute(
        "SELECT payload_json FROM events WHERE thread_id = 'th_cap'"
        " AND type = 'tool.failed' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert failed is not None
    payload = json.loads(str(failed["payload_json"]))
    assert payload["code"] == "TOOL_RATE_LIMITED"
    assert payload["retryable"] is True
    row = conn.execute(
        "SELECT status, error_code FROM tool_ledger"
        " WHERE call_id = 'tc_rl_3'",
    ).fetchone()
    assert row is not None
    assert row["status"] == "failed" and row["error_code"] == "TOOL_RATE_LIMITED"


def test_cost_cap_checks_single_call_and_daily_ledger_spend(
    conn: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed_thread(conn=conn, workspace=workspace)
    store = EventStore(conn)
    calls: list[str] = []

    def fake_dispatch(internal: str, root: Path, arguments_json: str, **_kw: object):
        calls.append(internal)
        return ToolResult(ok=True, output={"content": "ok"})

    monkeypatch.setattr(tool_loop, "dispatch", fake_dispatch)

    _json, ok = _call(
        conn, store, internal="fs.read", args={"path": "a.txt"},
        call_id="tc_cap_single", workspace=workspace,
        obligations=("cost_micros=1000", "max_cost_micros=500"),
    )
    assert ok is False
    assert calls == []

    # Seed today's tool spend, then verify daily cap allows a small call and
    # rejects the next one that would cross the cap.
    now = int(time.time())
    conn.execute(
        "INSERT INTO usage_ledger"
        " (tenant_id, entry_id, model, provider, source, input_tokens,"
        "  output_tokens, cost_micros, currency, price_version, created_at)"
        " VALUES ('default', 'us_seed_tool', 'tool:web.search', 'tool', 'tool',"
        "  0, 0, 900, 'CNY', 'tool-v1', ?)",
        (now,),
    )
    conn.commit()
    _json, ok_small = _call(
        conn, store, internal="fs.read", args={"path": "a.txt"},
        call_id="tc_cap_ok", workspace=workspace, tool_round=2,
        obligations=("cost_micros=50", "tool_cost_cap_micros=1000"),
    )
    assert ok_small is True
    # Only the budgeted invocation ran; the blocked one never dispatched.
    assert calls == ["fs.read"]
    _json, ok_over = _call(
        conn, store, internal="fs.read", args={"path": "b.txt"},
        call_id="tc_cap_over", workspace=workspace, tool_round=3,
        obligations=("cost_micros=100", "tool_cost_cap_micros=1000"),
    )
    assert ok_over is False
    assert calls == ["fs.read"]
    failed = conn.execute(
        "SELECT payload_json FROM events WHERE thread_id = 'th_cap'"
        " AND type = 'tool.failed' AND payload_json LIKE '%TOOL_COST_CAP%'"
        " ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert failed is not None
    assert json.loads(str(failed["payload_json"]))["retryable"] is False
    assert usage_service.tenant_day_cost_micros(conn) == 950


class _TwoReadGateway:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if len(self.requests) == 1 and req.tools:
            yield gt.ToolCallDelta(
                id="tc_1", name="fs_read",
                arguments_json=json.dumps({"path": "a.txt"}),
            )
            yield gt.ToolCallDelta(
                id="tc_2", name="fs_read",
                arguments_json=json.dumps({"path": "b.txt"}),
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="done")
        yield gt.FinishDelta(reason="stop")


def test_policy_obligations_reach_engine_and_limit_tool_calls(
    conn: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("a", encoding="utf-8")
    (workspace / "b.txt").write_text("b", encoding="utf-8")
    _seed_thread(conn=conn, workspace=workspace)
    calls: list[str] = []

    def fake_dispatch(internal: str, root: Path, arguments_json: str, **_kw: object):
        calls.append(internal)
        return ToolResult(ok=True, output={"content": "ok"})

    monkeypatch.setattr(tool_loop, "dispatch", fake_dispatch)
    rules = (
        Rule(
            "r-read-limited", 50, {"tool": "fs.read"}, "allow",
            ("cache_ttl=0", "rate_limit_per_minute=1"),
        ),
    )
    gateway = _TwoReadGateway()
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), "tu_cap", model=gateway,
        config=engine.EngineConfig(
            workspace=workspace, policy_rules=rules,
            tool_parallel_readonly=False,
        ),
    ))
    assert result == "completed"
    assert calls == ["fs.read"]
    events = conn.execute(
        "SELECT type, payload_json FROM events WHERE thread_id = 'th_cap'"
        " AND type IN ('tool.completed', 'tool.failed') ORDER BY id",
    ).fetchall()
    types = [str(row["type"]) for row in events]
    assert types == ["tool.completed", "tool.failed"]
    failed = json.loads(str(events[1]["payload_json"]))
    assert failed["code"] == "TOOL_RATE_LIMITED"
    assert failed["retryable"] is True


def test_async_tools_enforce_governance_before_enqueue(
    conn: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _seed_thread(conn=conn, workspace=workspace)
    monkeypatch.setitem(
        GATEWAY_SPECS, "fs.grep",
        replace(GATEWAY_SPECS["fs.grep"], cost_micros=1000),
    )
    with pytest.raises(Exception) as exc:
        async_tools.start_async_call(
            conn, EventStore(conn), internal="fs.grep",
            arguments_json=json.dumps({"pattern": "needle"}),
            risk="low", workspace=workspace, timeout_seconds=5.0,
            tenant_id="default", thread_id="th_cap",
            turn_id="tu_cap", run_id="run_async_cap",
            obligations=("max_cost_micros=500",),
        )
    assert getattr(exc.value, "code", "") == "TOOL_COST_CAP"
    assert conn.execute(
        "SELECT count(*) FROM jobs WHERE queue = 'tool.call'",
    ).fetchone()[0] == 0
    failed = conn.execute(
        "SELECT payload_json FROM events WHERE thread_id = 'th_cap'"
        " AND type = 'tool.failed' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert failed is not None
    assert json.loads(str(failed["payload_json"]))["code"] == "TOOL_COST_CAP"


def test_tool_cache_bounds_entries_and_expires() -> None:
    now = [100.0]
    cache = tool_limits.ToolCache(max_entries=2, max_bytes=1024, clock=lambda: now[0])
    assert cache.set("a", {"v": 1}, 10) == 0
    assert cache.set("b", {"v": 2}, 10) == 0
    assert cache.get("a") == {"v": 1}
    assert cache.set("c", {"v": 3}, 10) == 1  # LRU eviction of b
    assert cache.get("b") is None
    now[0] = 111.0
    assert cache.get("a") is None  # expired
    assert len(cache) == 1

def test_async_tool_result_is_cached_and_cost_is_recorded(
    conn: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from polyopus.domains.conversations import service as conversations

    workspace = tmp_path / "ws_async"
    workspace.mkdir()
    (workspace / "notes.txt").write_text("needle here\n", encoding="utf-8")
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u_cap", title="async cap",
    )
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u_cap",
        thread_id=thread.thread_id, content="异步工具缓存",
    )
    async_tools.configure_limits(async_tools.AsyncToolLimits(
        max_workers=2, max_per_tenant=2, max_per_turn=2,
    ))
    try:
        monkeypatch.setitem(
            GATEWAY_SPECS, "fs.grep",
            replace(GATEWAY_SPECS["fs.grep"], cost_micros=300),
        )
        args = json.dumps({"pattern": "needle", "path": "notes.txt"})
        handle = async_tools.start_async_call(
            conn, EventStore(conn), internal="fs.grep",
            arguments_json=args, risk="low", workspace=workspace,
            timeout_seconds=10.0, tenant_id="default",
            thread_id=thread.thread_id, turn_id=turn_id,
            run_id="run_async_cache",
        )
        assert "handle_id" in handle
        deadline = time.time() + 8.0
        while time.time() < deadline:
            row = conn.execute(
                "SELECT status FROM tool_calls WHERE tool_call_id = ?",
                (str(handle["tool_call_id"]),),
            ).fetchone()
            if row is not None and row["status"] == "completed":
                break
            time.sleep(0.05)
        else:
            raise AssertionError("async tool did not complete")
        ledger = conn.execute(
            "SELECT model, cost_micros FROM usage_ledger WHERE source = 'tool'",
        ).fetchall()
        assert [(r["model"], r["cost_micros"]) for r in ledger] == [
            ("tool:fs.grep", 300),
        ]
        cached = async_tools.start_async_call(
            conn, EventStore(conn), internal="fs.grep",
            arguments_json=args, risk="low", workspace=workspace,
            timeout_seconds=10.0, tenant_id="default",
            thread_id=thread.thread_id, turn_id=turn_id,
            run_id="run_async_cache",
        )
        assert "handle_id" not in cached
        assert "needle" in str(cached)
        ledger_after = conn.execute(
            "SELECT COUNT(*) FROM usage_ledger WHERE source = 'tool'",
        ).fetchone()[0]
        assert ledger_after == 1
        completed = conn.execute(
            "SELECT COUNT(*) FROM events WHERE thread_id = ?"
            " AND type = 'tool.completed'",
            (thread.thread_id,),
        ).fetchone()[0]
        assert completed == 1
    finally:
        async_tools.configure_limits(None)


def test_sqlite_tool_cache_is_shared_across_connections(tmp_path: Path) -> None:
    db = tmp_path / "shared-cache.db"
    conn1 = m.connect(db)
    conn2 = m.connect(db)
    try:
        m.apply(conn1, m.discover(MIGRATIONS))
        writer = tool_limits.SqliteToolCache(conn1, clock=lambda: 1000.0)
        reader = tool_limits.SqliteToolCache(conn2, clock=lambda: 1005.0)
        assert writer.set("k", {"hello": "world"}, 30, tenant_id="t1") == 0
        assert reader.get("k", tenant_id="t1") == {"hello": "world"}
        assert reader.get("k", tenant_id="t2") is None
        expired = tool_limits.SqliteToolCache(conn2, clock=lambda: 1031.0)
        assert expired.get("k", tenant_id="t1") is None

        prepared = {
            "cacheable": True, "cache_key": "k2", "cache_ttl_seconds": 30,
            "tenant_id": "t1",
        }
        assert tool_limits.store_cached(prepared, {"v": 2}, conn1) == 0
        assert tool_limits.lookup_cached(prepared, conn2) == {"v": 2}
        tool_limits.reset_tool_cache(conn1)
        assert tool_limits.lookup_cached(prepared, conn2) is None
    finally:
        conn1.close()
        conn2.close()


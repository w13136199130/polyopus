"""LV2-03: token budget, compaction snapshots, tool output offload and context API.

covers: T-CHAT-20
"""

from __future__ import annotations

import asyncio
import json
import math
import secrets
import sqlite3
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.conversations import (
    compaction,
    context,
    context_state,
    context_usage,
    offload,
    token_budget,
)
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.tools import dispatch
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "ctx.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _seed_thread(
    conn: sqlite3.Connection,
    messages: list[tuple[str, str]],
    *,
    thread_id: str = "th_ctx",
    tenant_id: str = "default",
    seq_offset: int = 0,
) -> str:
    now = int(time.time())
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES (?, ?, 'u', 'ctx', 'active', ?, ?)",
        (tenant_id, thread_id, now, now),
    )
    for index, (role, content) in enumerate(messages, start=1):
        conn.execute(
            "INSERT INTO messages (tenant_id, message_id, thread_id, role,"
            " content, status, seq, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'completed', ?, ?, ?)",
            (
                tenant_id, f"{thread_id}_m{index}", thread_id, role, content,
                seq_offset + index, now, now,
            ),
        )
    conn.commit()
    return thread_id


def test_token_budget_ratios_and_provider_calibration(
    conn: sqlite3.Connection,
) -> None:
    cjk = "你好世界" * 10  # 40 CJK chars / 1.6 = 25 tokens
    assert token_budget.estimate_text_tokens(cjk) == 25
    latin = "a" * 40
    assert token_budget.estimate_text_tokens(latin) == 10
    payload = json.dumps({"alpha": 1, "beta": "two"})
    assert token_budget.estimate_text_tokens(payload) == math.ceil(
        len(payload) / 3.0
    )
    mixed = token_budget.estimate_text_tokens("中文 and English")
    assert 1 <= mixed <= 12
    assert token_budget.estimate_tokens(cjk, calibration=2.0) >= 49
    caps = gt.ModelCaps(max_input_tokens=8_000, max_output_tokens=2_000)
    assert token_budget.context_window(caps) == 8_000
    assert token_budget.output_reserve(caps) == 2_000
    assert token_budget.input_budget(caps) == 6_000

    assert token_budget.calibration_ratio(
        conn, tenant_id="default", model="m1",
    ) == 1.0
    first = token_budget.record_usage_calibration(
        conn, tenant_id="default", model="m1",
        estimated_tokens=100, actual_tokens=150,
    )
    assert first == pytest.approx(1.5)
    second = token_budget.record_usage_calibration(
        conn, tenant_id="default", model="m1",
        estimated_tokens=100, actual_tokens=200,
    )
    assert second == pytest.approx(1.75)
    assert token_budget.calibration_ratio(
        conn, tenant_id="default", model="m1",
    ) == pytest.approx(1.75)
    clamped = token_budget.record_usage_calibration(
        conn, tenant_id="default", model="m2",
        estimated_tokens=10, actual_tokens=1_000,
    )
    assert clamped == 2.0


def test_assemble_summary_memory_tail_and_segments() -> None:
    messages, stats = context.assemble(
        system_prompt="专家提示",
        agent_name=None,
        memory="已知记忆：偏好简洁",
        knowledge="知识依据：先灰度",
        history=[
            context.ChatMessage(role="user", content="旧问题"),
            context.ChatMessage(role="assistant", content="旧回答"),
            context.ChatMessage(role="user", content="当前问题"),
        ],
        current_user_content="当前问题",
        max_input_tokens=32_000,
        summary="旧的 20 条消息摘要",
        tools_tokens=120,
        skills_tokens=30,
    )
    system_contents = [m.content for m in messages if m.role == "system"]
    assert system_contents[0] == "专家提示"
    assert any("历史对话摘要" in content for content in system_contents)
    assert not any("知识依据" in content for content in system_contents)
    assert not any("已知记忆" in content for content in system_contents)
    knowledge = [m for m in messages if "知识依据" in m.content]
    memory = [m for m in messages if "已知记忆" in m.content]
    assert len(knowledge) == 1 and knowledge[0].role == "user"
    assert len(memory) == 1 and memory[0].role == "user"
    assert "<untrusted_tool_output" in knowledge[0].content
    assert "<untrusted_tool_output" in memory[0].content
    assert messages[-1].content == "当前问题"
    assert stats.summary_tokens > 0
    assert stats.memory_tokens > 0
    assert stats.tools_tokens == 120
    assert stats.skills_tokens == 30
    names = [name for name, _ in stats.breakdown]
    assert names == [
        "system", "tools", "skills", "memory", "knowledge", "summary",
        "recent", "output",
    ]
    assert stats.output_tokens == context.OUTPUT_RESERVE_TOKENS


def test_compaction_summary_probes_snapshot_and_events(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    probe_url = "https://example.com/spec"
    probe_artifact = "ar_abcdef123456"
    messages = [
        ("user", f"我们决定采用方案A，依据 {probe_url} 与 {probe_artifact}。"),
        ("assistant", "收到，继续讨论实现细节。" * 60),
    ]
    for index in range(6):
        messages.append(("user", f"历史消息 {index} " + "细节内容" * 120))
        messages.append(("assistant", f"历史回答 {index} " + "实现说明" * 120))
    messages.append(("user", "最新问题：继续推进"))
    thread_id = _seed_thread(conn, messages)
    store = EventStore(conn)
    prompts: list[str] = []

    def summarizer(prompt: str) -> str:
        prompts.append(prompt)
        return (
            f"摘要：决定采用方案A，保留引用 {probe_url} 与 {probe_artifact}，"
            "未决事项是实现排期。"
        )

    result = compaction.compact_thread(
        conn, store,
        tenant_id="default", thread_id=thread_id,
        max_input_tokens=4_000, mode="compress",
        before_tokens=5_000, other_tokens=100,
        summarizer=summarizer, data_dir=tmp_path,
    )
    assert prompts
    assert result["strategy"] == "summary"
    assert result["probesPassed"] is True
    assert result["beforeTokens"] == 5_000
    assert result["afterTokens"] < result["beforeTokens"]
    assert result["snapshotRef"]

    snapshot_file = tmp_path / result["snapshotRef"]
    assert snapshot_file.is_file()
    payload = json.loads(snapshot_file.read_text(encoding="utf-8"))
    assert probe_url in payload["summary"]
    assert probe_artifact in payload["summary"]
    assert payload["throughSeq"] > 0
    assert len(payload["recentMessageIds"]) >= 2

    snapshot = context_state.latest_snapshot(
        conn, tenant_id="default", thread_id=thread_id, data_dir=tmp_path,
    )
    assert snapshot is not None
    assert snapshot["summary"] == payload["summary"]
    assert snapshot["throughSeq"] == payload["throughSeq"]

    history = context.message_history(
        conn, tenant_id="default", thread_id=thread_id, data_dir=tmp_path,
    )
    assert history
    assert history[-1].content == "最新问题：继续推进"
    assert len(history) < len(messages)
    # User-visible messages are preserved; only model context is compacted.
    assert conn.execute(
        "SELECT count(*) FROM messages WHERE thread_id = ?", (thread_id,),
    ).fetchone()[0] == len(messages)

    events = conn.execute(
        "SELECT type, payload_json FROM events WHERE thread_id = ?"
        " AND type IN ('context.compacted', 'context.updated') ORDER BY seq",
        (thread_id,),
    ).fetchall()
    assert [str(row["type"]) for row in events] == [
        "context.compacted", "context.updated",
    ]
    compacted_payload = json.loads(str(events[0]["payload_json"]))
    assert compacted_payload["strategy"] == "summary"
    assert compacted_payload["before"] == 5_000
    assert compacted_payload["after"] == result["afterTokens"]

    assembled, stats = context.assemble(
        system_prompt="系统提示",
        agent_name=None,
        memory="",
        knowledge="",
        history=history,
        current_user_content="最新问题：继续推进",
        max_input_tokens=4_000,
        summary=snapshot["summary"],
    )
    assert any(
        m.role == "system" and probe_url in m.content for m in assembled
    )
    assert stats.summary_tokens > 0


def test_compaction_tier_fallback_and_probe_failure(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    probe_url = "https://example.com/long-spec"
    probe_id = "ar_deadbeef1234"
    messages: list[tuple[str, str]] = [
        ("user", f"关键引用 {probe_url} {probe_id} " + "长文本" * 200),
    ]
    for index in range(8):
        messages.append(("assistant", f"回答 {index} " + "内容" * 3_000))
        messages.append(("user", f"追问 {index} " + "问题" * 3_000))
    messages.append(("user", "最终问题"))
    thread_id = _seed_thread(conn, messages, thread_id="th_tiers")
    store = EventStore(conn)
    prompts: list[str] = []

    def tiered(prompt: str) -> str:
        prompts.append(prompt)
        if len(prompts) == 1:
            return "缺少引用的摘要"
        return f"摘要保留 {probe_url} 与 {probe_id}"

    result = compaction.compact_thread(
        conn, store,
        tenant_id="default", thread_id=thread_id,
        max_input_tokens=2_000, mode="compress",
        before_tokens=10_000, other_tokens=0,
        summarizer=tiered, data_dir=tmp_path,
    )
    assert len(prompts) == 2
    assert len(prompts[1]) < len(prompts[0])
    assert result["strategy"] == "summary"
    assert result["probesPassed"] is True

    failed_thread = _seed_thread(
        conn, [
            ("user", f"关键引用 {probe_url} {probe_id} " + "长文本" * 200),
            ("assistant", "中间回答 " + "内容" * 300),
            ("user", "中间问题 " + "问题" * 300),
            ("assistant", "最近回答"),
            ("user", "最近问题"),
        ],
        thread_id="th_fallback",
    )
    failed = compaction.compact_thread(
        conn, store,
        tenant_id="default", thread_id=failed_thread,
        max_input_tokens=1_000, mode="compress",
        before_tokens=3_000, other_tokens=0,
        summarizer=lambda prompt: "没有任何引用",
        data_dir=tmp_path,
    )
    assert failed["strategy"] == "truncate"
    assert failed["probesPassed"] is False
    snapshot = context_state.latest_snapshot(
        conn, tenant_id="default", thread_id=failed_thread, data_dir=tmp_path,
    )
    assert snapshot is not None
    assert "占位摘要" in snapshot["summary"]
    assert probe_url in snapshot["summary"]
    assert probe_id in snapshot["summary"]


def test_compaction_clear_and_auto_threshold(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    thread_id = _seed_thread(
        conn,
        [
            ("user", "旧问题 " + "内容" * 500),
            ("assistant", "旧回答 " + "内容" * 500),
            ("assistant", "最近回答"),
            ("user", "最近问题"),
        ],
        thread_id="th_auto",
    )
    store = EventStore(conn)
    unchanged = compaction.compact_thread(
        conn, store,
        tenant_id="default", thread_id=thread_id,
        max_input_tokens=10_000, mode="auto",
        before_tokens=500, data_dir=tmp_path,
    )
    assert unchanged["strategy"] == "none"
    assert unchanged["beforeTokens"] == unchanged["afterTokens"]
    assert conn.execute(
        "SELECT count(*) FROM context_snapshots WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()[0] == 0

    cleared = compaction.compact_thread(
        conn, store,
        tenant_id="default", thread_id=thread_id,
        max_input_tokens=1_000, mode="clear",
        before_tokens=2_000, other_tokens=0, data_dir=tmp_path,
    )
    assert cleared["strategy"] == "evict"
    assert cleared["afterTokens"] < cleared["beforeTokens"]
    snapshot = context_state.latest_snapshot(
        conn, tenant_id="default", thread_id=thread_id, data_dir=tmp_path,
    )
    assert snapshot is not None and snapshot["summary"] == ""


def test_tool_output_offload_artifact_read_and_events(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    assert offload.should_offload("small") == (False, 2)
    large_json = json.dumps({"content": "A" * 30_000})
    offload_flag, tokens = offload.should_offload(large_json)
    assert offload_flag is True and tokens > offload.OFFLOAD_TOKEN_THRESHOLD

    workspace = tmp_path / "ws"
    workspace.mkdir()
    thread_id = _seed_thread(conn, [], thread_id="th_offload")
    effective, meta = offload.maybe_offload_tool_output(
        conn, tenant_id="default", thread_id=thread_id,
        turn_id="tu_1", run_id="run_1", tool_key="fs.read",
        workspace=workspace, output_json=large_json,
    )
    assert meta is not None
    summary = json.loads(effective)
    assert summary["offloaded"] is True
    assert summary["artifact"]["artifactId"] == meta["artifactId"]
    assert summary["originalChars"] == len(large_json)
    stored = workspace / str(meta["ref"])
    assert stored.is_file()
    assert large_json in stored.read_text(encoding="utf-8")
    row = conn.execute(
        "SELECT kind, ref, mime FROM artifacts WHERE artifact_id = ?",
        (meta["artifactId"],),
    ).fetchone()
    assert row is not None
    assert str(row["kind"]) == "file"
    assert str(row["mime"]) == "text/plain"

    page = dispatch(
        "artifact.read", workspace,
        json.dumps({"artifactId": meta["artifactId"], "offset": 0, "limit": 120}),
        conn=conn, tenant_id="default",
    )
    output = page.output
    assert output["artifactId"] == meta["artifactId"]
    assert len(str(output["content"])) == 120
    assert output["totalChars"] == len(large_json)
    assert output["nextOffset"] == 120

    last_offset = len(large_json) - 10
    tail = dispatch(
        "artifact.read", workspace,
        json.dumps({
            "artifactId": meta["artifactId"], "offset": last_offset, "limit": 100,
        }),
        conn=conn, tenant_id="default",
    )
    assert tail.output["nextOffset"] is None
    assert tail.output["truncated"] is False


def test_offload_failure_clears_large_output_instead_of_full_payload(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    large_json = json.dumps({"content": "A" * 30_000})
    # A regular file where the workspace directory is expected makes the
    # offload write fail with an OSError.
    blocked = tmp_path / "blocked-workspace"
    blocked.write_text("not a directory", encoding="utf-8")
    thread_id = _seed_thread(conn, [], thread_id="th_offload_fail")

    effective, meta = offload.maybe_offload_tool_output(
        conn, tenant_id="default", thread_id=thread_id,
        turn_id="tu_fail", run_id="run_fail", tool_key="fs.read",
        workspace=blocked, output_json=large_json,
    )
    assert meta is None
    summary = json.loads(effective)
    assert summary["offloaded"] is False
    assert summary["cleared"] is True
    assert summary["reason"] == "storage_unavailable"
    assert summary["originalChars"] == len(large_json)
    assert len(summary["preview"]) == offload.PREVIEW_CHARS
    assert len(effective) < 2_000
    assert "A" * 5_000 not in effective
    assert conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 0

    cleared = offload.cleared_output_summary(
        tool_key="fs.read", output_json=large_json, reason="offload_error",
    )
    assert json.loads(cleared)["reason"] == "offload_error"


class _ToolGateway:
    def __init__(self) -> None:
        self.rounds = 0
        self.tool_messages: list[str] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.rounds += 1
        if self.rounds == 1:
            yield gt.ToolCallDelta(
                id="tc_big", name="fs.read", arguments_json='{"path":"big.txt"}',
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        self.tool_messages = [
            m.content for m in req.messages if m.role == "tool"
        ]
        yield gt.TextDelta(text="已读取")
        yield gt.FinishDelta(reason="stop")


def test_engine_tool_loop_offloads_large_output_and_can_read_back(
    conn: sqlite3.Connection, tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "big.txt").write_text("B" * 30_000, encoding="utf-8")
    now = int(time.time())
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES ('default','th_tool','u','t','active',?,?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO messages (tenant_id, message_id, thread_id, turn_id, role,"
        " content, status, seq, created_at, updated_at)"
        " VALUES ('default','m_u','th_tool','tu_tool','user','读 big.txt','completed',1,?,?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, user_message_id,"
        " status, mode, seq, created_at, updated_at)"
        " VALUES ('default','tu_tool','th_tool','m_u','queued','act',1,?,?)",
        (now, now),
    )
    conn.commit()
    gateway = _ToolGateway()
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), "tu_tool", owner="test",
        model=gateway, registry=None,
        config=engine.EngineConfig(workspace=workspace),
    ))
    assert result == "completed"
    assert gateway.tool_messages
    summary = json.loads(gateway.tool_messages[0])
    assert summary["offloaded"] is True
    artifact_id = summary["artifact"]["artifactId"]
    assert "artifact.read" in str(summary["message"])

    types = [
        str(row[0]) for row in conn.execute(
            "SELECT type FROM events WHERE thread_id = 'th_tool' ORDER BY seq"
        ).fetchall()
    ]
    assert "artifact.created" in types
    tool_event = json.loads(
        str(conn.execute(
            "SELECT payload_json FROM events WHERE thread_id = 'th_tool'"
            " AND type = 'tool.completed' ORDER BY id DESC LIMIT 1",
        ).fetchone()[0])
    )
    assert tool_event["tool_call_id"] == "tc_big"
    assert tool_event["output"]["offloaded"] is True
    art = conn.execute(
        "SELECT ref FROM artifacts WHERE artifact_id = ?", (artifact_id,),
    ).fetchone()
    assert art is not None
    stored_path = workspace / str(art["ref"])
    assert stored_path.is_file()
    text = stored_path.read_text(encoding="utf-8")
    assert "B" * 30_000 in text
    page = dispatch(
        "artifact.read", workspace,
        json.dumps({"artifactId": artifact_id, "offset": 0, "limit": 500}),
        conn=conn, tenant_id="default",
    )
    assert "BBBB" in str(page.output["content"])


class _SmallWindowGateway:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps(max_input_tokens=1_000, max_output_tokens=256)

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        yield gt.TextDelta(text="压缩后回答")
        yield gt.UsageDelta(input_tokens=900, output_tokens=10)
        yield gt.FinishDelta(reason="stop")


def test_engine_auto_compacts_over_threshold_and_calibrates(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setenv("POLY_DATA_DIR", str(data_dir))
    now_seed = int(time.time())
    conn.execute(
        "INSERT INTO providers (tenant_id, provider_id, name, kind, base_url,"
        " api_key_enc, status, created_at, updated_at) VALUES"
        " ('default','pv_ctx','ctx','openai_compat','http://127.0.0.1:9/v1',"
        " '', 'authorized', ?, ?)",
        (now_seed, now_seed),
    )
    conn.execute(
        "INSERT INTO models (model_id, provider_id, name, caps_json, is_default)"
        " VALUES ('mdl_ctx','pv_ctx','fake',?,1)",
        (json.dumps({
            "max_input_tokens": 1000, "max_output_tokens": 256,
        }),),
    )
    conn.commit()
    thread_id = "th_auto_engine"
    messages: list[tuple[str, str]] = []
    for index in range(12):
        messages.append(("user", f"历史问题 {index} " + "内容" * 120))
        messages.append(("assistant", f"历史回答 {index} " + "内容" * 120))
    messages.append(("user", "当前问题"))
    now = int(time.time())
    _seed_thread(
        conn, messages, thread_id=thread_id, seq_offset=1_000,
    )
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, user_message_id,"
        " status, mode, seq, created_at, updated_at)"
        " VALUES ('default','tu_auto','th_auto_engine',?, 'queued','act',1,?,?)",
        (f"{thread_id}_m25", now, now),
    )
    conn.execute(
        "UPDATE messages SET turn_id = 'tu_auto' WHERE thread_id = ?"
        " AND message_id = ?",
        (thread_id, f"{thread_id}_m25"),
    )
    conn.commit()
    gateway = _SmallWindowGateway()
    result = asyncio.run(engine.run_turn(
        conn, EventStore(conn), "tu_auto", owner="test",
        model=gateway, registry=None,
        config=engine.EngineConfig(workspace=tmp_path / "ws"),
    ))
    assert result == "completed"
    snapshot = context_state.latest_snapshot(
        conn, tenant_id="default", thread_id=thread_id, data_dir=data_dir,
    )
    assert snapshot is not None
    assert snapshot["summary"]
    assert snapshot["strategy"] in ("truncate", "summary")
    events = [
        str(row[0]) for row in conn.execute(
            "SELECT type FROM events WHERE thread_id = ? ORDER BY seq",
            (thread_id,),
        ).fetchall()
    ]
    assert "context.compacted" in events
    assert "context.updated" in events
    assert gateway.requests
    # The first call is the summary model (P0-04); the chat request follows it.
    chat_request = next(
        request for request in gateway.requests
        if any("当前问题" in message.content for message in request.messages)
    )
    contents = [m.content for m in chat_request.messages]
    assert any("历史对话摘要" in content for content in contents)
    assert "当前问题" in contents[-1]
    # Provider usage calibrated the estimator for this model.
    row = conn.execute(
        "SELECT ratio, samples FROM context_calibrations"
        " WHERE tenant_id = 'default' AND model = 'fake'",
    ).fetchone()
    assert row is not None and int(row["samples"]) >= 1
    assert 0.5 <= float(row["ratio"]) <= 2.0


@pytest.fixture()
def api_client(tmp_path: Path) -> Iterator[TestClient]:
    db = tmp_path / "context-api.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
        data_dir=tmp_path / "data", workspace_dir=tmp_path / "workspace",
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p",
        })
        assert login.status_code == 200, login.text
        yield client


def test_context_and_compact_api_endpoints(
    api_client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import polyopus.api.routers.threads as threads_router

    created = api_client.post("/api/v1/threads", json={"title": "上下文测试"})
    assert created.status_code == 201, created.text
    thread_id = str(created.json()["threadId"])
    settings = api_client.app.state.settings
    conn = m.connect(settings.resolved_db_path())
    now = int(time.time())
    rows = [
        ("user", "决定采用 https://example.com/spec 与 ar_abcdef123456 " + "背景" * 600),
        ("assistant", "中间回答 " + "内容" * 800),
        ("user", "追问 " + "问题" * 800),
        ("assistant", "补充回答 " + "说明" * 800),
        ("user", "再追问 " + "细节" * 800),
        ("assistant", "最近回答"),
        ("user", "当前问题"),
    ]
    try:
        max_seq = int(conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM messages WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()[0])
        for offset, (role, content) in enumerate(rows, start=1):
            conn.execute(
                "INSERT INTO messages (tenant_id, message_id, thread_id, role,"
                " content, status, seq, created_at, updated_at)"
                " VALUES ('default', ?, ?, ?, ?, 'completed', ?, ?, ?)",
                (
                    "msg_api_" + secrets.token_hex(4), thread_id, role, content,
                    max_seq + offset, now, now,
                ),
            )
        conn.commit()
        usage = context_usage.context_usage(
            conn, tenant_id="default", thread_id=thread_id,
            data_dir=Path(settings.data_dir),
        )
        assert usage["window"] >= 512
        assert usage["used"] > 0
        names = [segment["name"] for segment in usage["segments"]]
        assert names == [
            "system", "tools", "skills", "memory", "knowledge", "summary",
            "recent", "input", "output",
        ]
    finally:
        conn.close()

    context_response = api_client.get(
        f"/api/v1/threads/{thread_id}/context"
    )
    assert context_response.status_code == 200, context_response.text
    body = context_response.json()
    assert body["threadId"] == thread_id
    assert body["compactedAt"] is None
    assert body["used"] > 0

    monkeypatch.setattr(
        threads_router, "_compaction_summarizer",
        lambda *args, **kwargs: (
            lambda prompt: "摘要：保留 https://example.com/spec 与 "
            "ar_abcdef123456 以及关键决定"
        ),
    )
    compacted = api_client.post(
        f"/api/v1/threads/{thread_id}/compact",
        json={"strategy": "compress"},
    )
    assert compacted.status_code == 200, compacted.text
    result = compacted.json()
    assert result["strategy"] == "summary"
    assert result["probesPassed"] is True
    assert result["afterTokens"] <= result["beforeTokens"]
    assert result["snapshotRef"]

    after = api_client.get(f"/api/v1/threads/{thread_id}/context")
    assert after.status_code == 200
    after_body = after.json()
    assert after_body["compactedAt"] is not None
    summary_segment = next(
        s for s in after_body["segments"] if s["name"] == "summary"
    )
    assert summary_segment["tokens"] > 0

    # User-visible history remains intact after compaction.
    listed = api_client.get(f"/api/v1/threads/{thread_id}/messages")
    assert listed.status_code == 200
    contents = [item["content"] for item in listed.json()["items"]]
    assert any("ar_abcdef123456" in content for content in contents)
    assert contents[-1] == "当前问题"

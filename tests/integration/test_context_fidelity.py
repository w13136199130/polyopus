"""P0-04: summarizer fidelity, wire budget, manifests and approval restore."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from collections.abc import AsyncIterator
from pathlib import Path

from polyopus.domains.agents.models import Resolved
from polyopus.domains.attention import service as attention
from polyopus.domains.conversations import (
    compaction,
    context,
    context_manifest,
    context_state,
    context_usage,
    token_budget,
)
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _seed_thread(
    conn: sqlite3.Connection,
    messages: list[tuple[str, str]],
    *,
    thread_id: str = "th_ctx",
    settings: dict[str, object] | None = None,
    owner_id: str = "u",
    seq_offset: int = 0,
) -> str:
    now = int(time.time())
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " settings_json, created_at, updated_at)"
        " VALUES ('default', ?, ?, 'ctx', 'active', ?, ?, ?)",
        (thread_id, owner_id,
         json.dumps(settings or {}, ensure_ascii=False), now, now),
    )
    for index, (role, content) in enumerate(messages, start=1):
        conn.execute(
            "INSERT INTO messages (tenant_id, message_id, thread_id, role,"
            " content, status, seq, created_at, updated_at)"
            " VALUES ('default', ?, ?, ?, ?, 'completed', ?, ?, ?)",
            (
                f"{thread_id}_m{index}", thread_id, role, content,
                seq_offset + index, now, now,
            ),
        )
    conn.commit()
    return thread_id


class SummaryGateway:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []
        self.summary_calls = 0

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps(max_input_tokens=12_000, max_output_tokens=1_024)

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        prompt = "\n".join(m.content for m in req.messages)
        if "请将以下较早的对话压缩" in prompt:
            self.summary_calls += 1
            yield gt.TextDelta(
                text="摘要：FACT-ALPHA 保留 https://example.com/spec",
            )
            yield gt.UsageDelta(input_tokens=100, output_tokens=20)
            yield gt.FinishDelta(reason="stop")
            return
        yield gt.TextDelta(text="聊天最终回答")
        yield gt.UsageDelta(input_tokens=100, output_tokens=10)
        yield gt.FinishDelta(reason="stop")


def test_auto_compaction_calls_summary_model_and_manifest_is_actual(
    tmp_path: Path,
) -> None:
    conn = m.connect(tmp_path / "auto-summary.db")
    m.apply(conn, m.discover(MIGRATIONS))
    messages: list[tuple[str, str]] = [
        ("user", "最早决定 FACT-ALPHA，依据 https://example.com/spec " + "内容" * 400),
        ("assistant", "收到 " + "实现说明" * 400),
    ]
    for index in range(10):
        messages.append(("user", f"历史问题 {index} " + "细节" * 600))
        messages.append(("assistant", f"历史回答 {index} " + "说明" * 600))
    messages.append(("user", "当前问题"))
    thread_id = _seed_thread(conn, messages, seq_offset=1_000)
    now = int(time.time())
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, user_message_id,"
        " status, mode, seq, created_at, updated_at)"
        " VALUES ('default', 'tu_summary', ?, ?, 'queued', 'act', 1, ?, ?)",
        (thread_id, f"{thread_id}_m{len(messages)}", now, now),
    )
    conn.execute(
        "UPDATE messages SET turn_id = 'tu_summary' WHERE thread_id = ?"
        " AND message_id = ?",
        (thread_id, f"{thread_id}_m{len(messages)}"),
    )
    conn.commit()
    gateway = SummaryGateway()
    resolved = Resolved(
        gateway=gateway, model="compact-model",
        caps=gateway.capabilities("compact-model"),
        provider_id="stub-provider", fake=False,
    )

    class Registry:
        def resolve(self, model_hint: str | None = None) -> Resolved:
            return resolved

    data_dir = tmp_path / "data"
    old_data = os.environ.get("POLY_DATA_DIR")
    os.environ["POLY_DATA_DIR"] = str(data_dir)
    try:
        store = EventStore(conn)
        status = asyncio.run(engine.run_turn(
            conn, store, "tu_summary", owner="test",
            registry=Registry(),  # type: ignore[arg-type]
            config=engine.EngineConfig(workspace=tmp_path / "ws"),
        ))
    finally:
        if old_data is None:
            os.environ.pop("POLY_DATA_DIR", None)
        else:
            os.environ["POLY_DATA_DIR"] = old_data
    assert status == "completed"
    assert gateway.summary_calls >= 1
    snapshot = context_state.latest_snapshot(
        conn, tenant_id="default", thread_id=thread_id, data_dir=data_dir,
    )
    assert snapshot is not None
    assert snapshot["strategy"] == "summary"
    assert snapshot["probesPassed"] is True
    assert snapshot["degraded"] is False
    assert snapshot["coveredSeqFrom"] >= 1
    assert snapshot["coveredSeqTo"] > snapshot["coveredSeqFrom"]
    assert len(snapshot["sourceHash"]) == 64

    chat_request = next(
        req for req in gateway.requests
        if any("当前问题" in m.content for m in req.messages)
    )
    assert any(
        "FACT-ALPHA" in m.content and "example.com/spec" in m.content
        for m in chat_request.messages
    )
    summary_usage = conn.execute(
        "SELECT source, model, provider, input_tokens, output_tokens,"
        " finish_reason, attempt_status, requested_model FROM usage_ledger"
        " WHERE turn_id = 'tu_summary' AND source = 'summary'",
    ).fetchone()
    assert summary_usage is not None
    assert summary_usage["model"] == "compact-model"
    assert summary_usage["provider"] == "stub-provider"
    assert summary_usage["attempt_status"] == "completed"
    assert summary_usage["finish_reason"] == "stop"
    assert (summary_usage["input_tokens"], summary_usage["output_tokens"]) == (100, 20)

    row = conn.execute(
        "SELECT * FROM context_manifests WHERE turn_id = 'tu_summary'"
        " ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert row is not None
    assert row["kind"] == "chat"
    expected_tools = token_budget.estimate_tool_specs_tokens(chat_request.tools)
    expected_input = (
        token_budget.estimate_messages_tokens(chat_request.messages)
        + expected_tools
    )
    assert int(row["tools_tokens"]) == expected_tools > 0
    assert int(row["wire_input_tokens"]) == expected_input
    assert int(row["wire_input_tokens"]) <= int(row["input_budget"])
    assert int(row["output_limit"]) <= int(row["output_reserve"])
    segments = json.loads(str(row["segments_json"]))
    input_segment = next(s for s in segments if s["name"] == "input")
    assert input_segment["tokens"] == expected_input

    panel = context_usage.context_usage(
        conn, tenant_id="default", thread_id=thread_id, data_dir=data_dir,
        turn_id="tu_summary", round_no=1,
    )
    assert panel["source"] == "manifest"
    assert panel["estimated"] is False
    assert panel["used"] == expected_input
    assert panel["segments"] == segments
    assert panel["manifest"]["turnId"] == "tu_summary"
    missing = context_usage.context_usage(
        conn, tenant_id="default", thread_id=thread_id, data_dir=data_dir,
        turn_id="tu_summary", round_no=99,
    )
    assert missing["source"] == "estimate"
    assert missing["estimated"] is True
    assert missing["manifest"] is None
    conn.close()


def test_two_compactions_keep_first_fact_and_degraded_is_explicit(
    tmp_path: Path,
) -> None:
    conn = m.connect(tmp_path / "two-compactions.db")
    m.apply(conn, m.discover(MIGRATIONS))
    thread_id = _seed_thread(
        conn,
        [
            ("user", "第一版决定 FACT-ONE 依据 https://example.com/one " + "内容" * 200),
            ("assistant", "第一版回答 " + "细节" * 300),
            ("user", "继续讨论 " + "问题" * 300),
            ("assistant", "最近回答"),
            ("user", "最近问题"),
        ],
        thread_id="th_two",
    )
    store = EventStore(conn)
    prompts: list[str] = []

    def first(prompt: str) -> str:
        prompts.append(prompt)
        return "摘要一：FACT-ONE https://example.com/one"

    first_result = compaction.compact_thread(
        conn, store, tenant_id="default", thread_id=thread_id,
        max_input_tokens=1_000, mode="compress", before_tokens=3_000,
        other_tokens=0, summarizer=first, data_dir=tmp_path,
    )
    assert first_result["degraded"] is False
    first_snapshot = context_state.latest_snapshot(
        conn, tenant_id="default", thread_id=thread_id, data_dir=tmp_path,
    )
    assert first_snapshot is not None
    assert "FACT-ONE" in first_snapshot["summary"]

    now = int(time.time())
    for index, (role, content) in enumerate([
        ("user", "第二版决定 FACT-TWO 依据 https://example.com/two " + "内容" * 200),
        ("assistant", "第二版回答 " + "说明" * 300),
        ("user", "第二版追问 " + "问题" * 300),
        ("assistant", "第二版最近回答"),
        ("user", "第二版当前问题"),
    ], start=1):
        seq = 100 + index
        conn.execute(
            "INSERT INTO messages (tenant_id, message_id, thread_id, role,"
            " content, status, seq, created_at, updated_at)"
            " VALUES ('default', ?, ?, ?, ?, 'completed', ?, ?, ?)",
            (f"th_two_later_{index}", thread_id, role, content, seq, now, now),
        )
    conn.commit()

    def second(prompt: str) -> str:
        prompts.append(prompt)
        assert "FACT-ONE" in prompt
        assert "https://example.com/one" in prompt
        return (
            "摘要二：FACT-ONE 与 FACT-TWO "
            "https://example.com/one https://example.com/two"
        )

    second_result = compaction.compact_thread(
        conn, store, tenant_id="default", thread_id=thread_id,
        max_input_tokens=1_000, mode="compress", before_tokens=4_000,
        other_tokens=0, summarizer=second, data_dir=tmp_path,
    )
    assert second_result["degraded"] is False
    assert second_result["previousSnapshotId"] == first_snapshot["snapshotId"]
    assert second_result["coveredSeqFrom"] > first_snapshot["throughSeq"]
    assert second_result["sourceHash"] != first_result["sourceHash"]
    assert len(second_result["sourceHash"]) == 64
    final = context_state.latest_snapshot(
        conn, tenant_id="default", thread_id=thread_id, data_dir=tmp_path,
    )
    assert final is not None
    assert "FACT-ONE" in final["summary"]
    assert "FACT-TWO" in final["summary"]
    assert "https://example.com/one" in final["summary"]
    assert "https://example.com/two" in final["summary"]
    assert len(prompts) == 2
    assert "摘要一" in prompts[1]

    bad_thread = _seed_thread(
        conn,
        [
            ("user", "关键决定 KEEP-ME 依据 https://example.com/bad " + "内容" * 200),
            ("assistant", "回答 " + "细节" * 300),
            ("user", "问题 " + "细节" * 300),
            ("assistant", "最近回答"),
            ("user", "最近问题"),
        ],
        thread_id="th_bad_summary",
    )
    failed = compaction.compact_thread(
        conn, store, tenant_id="default", thread_id=bad_thread,
        max_input_tokens=1_000, mode="compress", before_tokens=3_000,
        other_tokens=0,
        summarizer=lambda prompt: "没有保留引用的摘要",
        data_dir=tmp_path,
    )
    assert failed["degraded"] is True
    assert failed["degradedReason"]
    bad_snapshot = context_state.latest_snapshot(
        conn, tenant_id="default", thread_id=bad_thread, data_dir=tmp_path,
    )
    assert bad_snapshot is not None
    assert bad_snapshot["degraded"] is True
    assert bad_snapshot["degradedReason"]
    event = conn.execute(
        "SELECT payload_json FROM events WHERE thread_id = ?"
        " AND type = 'context.compacted' ORDER BY id DESC LIMIT 1",
        (bad_thread,),
    ).fetchone()
    assert event is not None
    payload = json.loads(str(event["payload_json"]))
    assert payload["degraded"] is True
    conn.close()


def test_assemble_and_wire_audit_account_for_tools_skills_images_and_reserve(
    tmp_path: Path,
) -> None:
    conn = m.connect(tmp_path / "wire-budget.db")
    m.apply(conn, m.discover(MIGRATIONS))
    image = gt.VisionImage(mime="image/png", data_url="data:image/png;base64,AAAA")
    history = [
        context.ChatMessage(role="user", content="旧图片问题 " + "内容" * 80, images=(image,)),
        context.ChatMessage(role="assistant", content="旧回答 " + "说明" * 80),
        context.ChatMessage(role="user", content="旧追问 " + "细节" * 80),
        context.ChatMessage(role="assistant", content="旧补充 " + "细节" * 80),
        context.ChatMessage(role="user", content="当前问题"),
    ]
    _messages, stats = context.assemble(
        system_prompt="系统提示 " + "指令" * 80,
        skills_prompt="## Skills\n\n" + "\n".join(
            f"- skill-{i}：说明 " + "技能" * 40 for i in range(4)
        ),
        agent_name=None,
        memory="已知记忆（供参考）：\n- 记住 FACT-MEMORY",
        knowledge="会话已启用知识库，以下是检索依据：\n" + "- 依据 " * 80,
        history=history,
        current_user_content="当前问题",
        max_input_tokens=2_000,
        output_reserve=256,
        summary="较早摘要 " + "摘要" * 40,
        tools_tokens=900,
        extra_tokens=50,
    )
    assert stats.tools_tokens == 900 > 0
    assert stats.output_tokens == 256
    assert stats.wire_input_tokens <= 2_000 - 256
    assert stats.dropped_knowledge or stats.dropped_history or stats.dropped_images
    assert stats.dropped_history > 0 or stats.dropped_knowledge

    # Image accounting: one attached image costs exactly 256 estimated tokens.
    plain, plain_stats = context.assemble(
        system_prompt="s", agent_name=None, memory="", knowledge="",
        history=[context.ChatMessage(role="user", content="当前问题")],
        current_user_content="当前问题", max_input_tokens=8_000,
        output_reserve=256,
    )
    with_image, image_stats = context.assemble(
        system_prompt="s", agent_name=None, memory="", knowledge="",
        history=[context.ChatMessage(role="user", content="当前问题", images=(image,))],
        current_user_content="当前问题", max_input_tokens=8_000,
        output_reserve=256,
    )
    assert image_stats.estimated_tokens - plain_stats.estimated_tokens == 256
    assert len(with_image[-1].images) == 1 and not plain[-1].images

    # Final wire audit: oversized raw messages + large tool schemas. It must
    # drop history/knowledge, keep the tools that fit, and stay within budget.
    tools = tuple(
        gt.ToolSpec(
            name=f"big.tool_{i}",
            description="工具说明 " * 40,
            parameters_json_schema={
                "type": "object",
                "properties": {f"arg{j}": {"type": "string"} for j in range(12)},
            },
        )
        for i in range(4)
    )
    raw_messages = [
        context.ChatMessage(role="system", content="系统提示 " * 80),
        context.ChatMessage(role="system", content="## Skills\n\n" + "技能" * 120),
        context.ChatMessage(role="system", content=context.SUMMARY_PREFIX + "摘要" * 120),
        context.ChatMessage(role="system", content="会话已启用知识库：\n" + "依据" * 200),
        context.ChatMessage(role="user", content="旧问题 " * 200),
        context.ChatMessage(role="assistant", content="旧回答 " * 200),
        context.ChatMessage(role="user", content="当前问题 " * 40),
    ]
    wire = context_manifest.prepare_wire(
        raw_messages, tools, max_input_tokens=2_000, output_reserve=512,
    )
    assert wire.tools_tokens > 0
    assert wire.wire_input_tokens <= 2_000 - 512
    dropped_names = {item["name"] for item in wire.dropped}
    assert "history" in dropped_names
    assert {"knowledge", "summary", "skills"} & dropped_names
    request = gt.ModelRequest(
        model="m", messages=wire.messages, tools=wire.tools,
        max_output_tokens=token_budget.request_output_budget(
            gt.ModelCaps(max_input_tokens=2_000, max_output_tokens=1_024),
            input_tokens=wire.wire_input_tokens,
        ),
    )
    manifest = context_manifest.record_manifest(
        conn, tenant_id="default", thread_id="th_manifest", turn_id="tu_m",
        run_id="run_m", round=1, kind="chat", request=request,
        requested_model="m", effective_model="m", provider="p",
        caps=gt.ModelCaps(max_input_tokens=2_000, max_output_tokens=1_024),
        settings_hash_value="settings", capabilities_hash="caps",
        window_tokens=2_000, input_budget=2_000 - 512,
        output_reserve=512, dropped=wire.dropped,
    )
    assert manifest["toolsTokens"] > 0
    assert manifest["wireInputTokens"] <= manifest["inputBudget"]
    assert manifest["outputLimit"] <= manifest["outputReserve"]
    input_segment = next(
        s for s in manifest["segments"] if s["name"] == "input"
    )
    assert input_segment["tokens"] == manifest["wireInputTokens"]
    assert {"history", "knowledge"} & {d["name"] for d in manifest["dropped"]}
    conn.close()


class ReadThenWrite:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if len(self.requests) == 1:
            yield gt.ToolCallDelta(
                id="tc_read", name="fs_read",
                arguments_json=json.dumps({"path": "note.txt"}),
            )
            yield gt.ToolCallDelta(
                id="tc_write", name="fs_write",
                arguments_json=json.dumps({"path": "out.txt", "content": "approved"}),
            )
            yield gt.UsageDelta(input_tokens=5, output_tokens=2)
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="完成")
        yield gt.UsageDelta(input_tokens=3, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


def test_approval_restores_pre_approval_wire_and_reports_drift(
    tmp_path: Path,
) -> None:
    conn = m.connect(tmp_path / "approval-restore.db")
    m.apply(conn, m.discover(MIGRATIONS))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "note.txt").write_text("alpha-from-approved-context", encoding="utf-8")
    now = int(time.time())
    settings = {
        "model": "old-model",
        "dispatchBriefing": "OLD-BRIEFING-ALPHA",
        "kbIds": ["kb_old"],
        "approvalPolicy": "ask",
    }
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " settings_json, created_at, updated_at)"
        " VALUES ('default','th_main','u','t','active',?,?,?)",
        (json.dumps(settings, ensure_ascii=False), now, now),
    )
    conn.execute(
        "INSERT INTO messages (tenant_id, message_id, thread_id, turn_id, role,"
        " content, status, seq, created_at, updated_at)"
        " VALUES ('default','m_main','th_main','tu_main','user',"
        " '读 note.txt 然后写文件 旧记忆','completed',1000,?,?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO turns (tenant_id, turn_id, thread_id, user_message_id,"
        " status, mode, seq, created_at, updated_at)"
        " VALUES ('default','tu_main','th_main','m_main','queued','act',1,?,?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO memory_atoms (atom_id, tenant_id, agent_id, owner_id,"
        " scope, kind, text, confidence, status, valid_from, source,"
        " evidence_json, created_at, updated_at)"
        " VALUES ('ma_old','default','agent:default','u','user','fact',"
        " '写文件 OLD-MEMORY-FACT', 1.0, 'active', ?, 'explicit_user','{}',?,?)",
        (now, now, now),
    )
    conn.commit()
    gateway = ReadThenWrite()
    resolved = Resolved(
        gateway=gateway, model="old-model", caps=gateway.capabilities("old-model"),
        provider_id="stub-provider", fake=False,
    )

    class Registry:
        def resolve(self, model_hint: str | None = None) -> Resolved:
            return resolved

    store = EventStore(conn)
    cfg = engine.EngineConfig(workspace=ws)
    status = asyncio.run(engine.run_turn(
        conn, store, "tu_main", owner="test",
        registry=Registry(),  # type: ignore[arg-type]
        config=cfg,
    ))
    assert status == "waiting_approval"
    assert not (ws / "out.txt").exists()
    assert len(gateway.requests) == 1
    pre_approval = gateway.requests[0]
    assert any("OLD-BRIEFING-ALPHA" in m.content for m in pre_approval.messages)
    assert any("OLD-MEMORY-FACT" in m.content for m in pre_approval.messages)
    pre_manifest = conn.execute(
        "SELECT manifest_id, settings_hash, model FROM context_manifests"
        " WHERE turn_id = 'tu_main' AND kind = 'chat' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert pre_manifest is not None

    # Change model, briefing and a KB setting while the human is deciding,
    # then add a new memory that would enter a freshly assembled context.
    settings.update({
        "model": "new-model",
        "dispatchBriefing": "NEW-BRIEFING-BETA",
        "kbIds": ["kb_new"],
    })
    conn.execute(
        "UPDATE threads SET settings_json = ? WHERE thread_id = 'th_main'",
        (json.dumps(settings, ensure_ascii=False),),
    )
    conn.execute(
        "INSERT INTO memory_atoms (atom_id, tenant_id, agent_id, owner_id,"
        " scope, kind, text, confidence, status, valid_from, source,"
        " evidence_json, created_at, updated_at)"
        " VALUES ('ma_new','default','agent:default','u','user','fact',"
        " '写文件 NEW-MEMORY-FACT', 1.0, 'active', ?, 'explicit_user','{}',?,?)",
        (now, now, now),
    )
    conn.commit()
    approval = conn.execute(
        "SELECT approval_id FROM approvals WHERE turn_id = 'tu_main'"
        " AND status = 'pending' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert approval is not None
    attention.resolve(
        conn, store, tenant_id="default", thread_id="th_main",
        approval_id=str(approval["approval_id"]), decision="approved", by="u",
    )
    status = engine.resume_after_approval(
        conn, store, "tu_main", decision="approved",
        registry=Registry(), config=cfg,  # type: ignore[arg-type]
    )
    assert status == "completed"
    assert (ws / "out.txt").read_text(encoding="utf-8") == "approved"
    assert len(gateway.requests) == 2
    final = gateway.requests[1]
    assert final.messages[:len(pre_approval.messages)] == pre_approval.messages
    final_text = "\n".join(m.content for m in final.messages)
    assert "OLD-BRIEFING-ALPHA" in final_text
    assert "OLD-MEMORY-FACT" in final_text
    assert "NEW-BRIEFING-BETA" not in final_text
    assert "NEW-MEMORY-FACT" not in final_text

    tail = final.messages[len(pre_approval.messages):]
    assert len(tail) == 3
    assistant = tail[0]
    assert assistant.role == "assistant"
    assert {call.id for call in assistant.tool_calls} == {"tc_read", "tc_write"}
    tool_messages = tail[1:]
    assert {message.tool_call_id for message in tool_messages} == {
        "tc_read", "tc_write",
    }
    assert any("alpha-from-approved-context" in m.content for m in tool_messages)
    assert any("approved" in m.content for m in tool_messages)

    event = conn.execute(
        "SELECT payload_json FROM events WHERE turn_id = 'tu_main'"
        " AND type = 'context.approval_changed' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert event is not None
    payload = json.loads(str(event["payload_json"]))
    assert {"settings", "model", "context"} <= set(payload["changed"])
    assert payload["parent_manifest_id"] == str(pre_manifest["manifest_id"])

    manifest = conn.execute(
        "SELECT * FROM context_manifests WHERE turn_id = 'tu_main'"
        " AND kind = 'approval' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert manifest is not None
    assert manifest["parent_manifest_id"] == str(pre_manifest["manifest_id"])
    assert "approval_context_changed" in str(manifest["notice"])
    assert int(manifest["wire_input_tokens"]) <= int(manifest["input_budget"])
    assert int(manifest["output_limit"]) <= int(manifest["output_reserve"])
    conn.close()

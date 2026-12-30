"""P1-07: cross-turn tool evidence, branch inheritance and retrieval rewrite."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import attachments as attachments_svc
from polyopus.domains.conversations import (
    context,
    context_state,
    history_context,
    retrieval_query,
    tool_evidence,
)
from polyopus.domains.conversations import service as conversations
from polyopus.domains.knowledge import service as kb
from polyopus.kernel.models import gateway as gt
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


def _db(tmp_path: Path) -> sqlite3.Connection:
    conn = m.connect(tmp_path / "p107.db")
    m.apply(conn, m.discover(MIGRATIONS))
    return conn


def _message(
    conn: sqlite3.Connection,
    *,
    thread_id: str,
    seq: int,
    role: str,
    content: str,
    turn_id: str | None = None,
    content_json: str | None = None,
) -> str:
    message_id = "msg_p107_" + str(seq) + "_" + role
    now = int(time.time())
    conn.execute(
        "INSERT INTO messages"
        " (tenant_id, message_id, thread_id, turn_id, role, content,"
        "  content_json, status, seq, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?)",
        (
            TENANT, message_id, thread_id, turn_id, role, content,
            content_json, seq, now, now,
        ),
    )
    conn.commit()
    return message_id


def _fs_evidence(
    conn: sqlite3.Connection,
    *,
    thread_id: str,
    turn_id: str,
    call_id: str,
    path: str = "config.py",
    content: str = "1|\tOTHER = 1\n7|\tFIELD_NAME = 'amount'\n",
) -> str | None:
    arguments_json = json.dumps({"path": path}, ensure_ascii=False)
    return tool_evidence.record_tool_evidence(
        conn,
        tenant_id=TENANT,
        thread_id=thread_id,
        turn_id=turn_id,
        run_id="run_p107",
        tool_call_id=call_id,
        tool_key="fs.read",
        arguments_json=arguments_json,
        result_json=json.dumps(
            {"path": path, "content": content}, ensure_ascii=False,
        ),
        status="completed",
    )


def test_tool_evidence_is_structured_and_survives_compaction(
    tmp_path: Path,
) -> None:
    conn = _db(tmp_path)
    try:
        thread = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id="p107-user", title="证据",
        )
        evidence_id = _fs_evidence(
            conn, thread_id=thread.thread_id, turn_id="tu_prev",
            call_id="call_p107_1",
        )
        assert evidence_id
        row = conn.execute(
            "SELECT args_hash, args_preview, result_summary, refs_json, tokens"
            " FROM tool_evidence WHERE evidence_id = ?", (evidence_id,),
        ).fetchone()
        assert row is not None
        expected_hash = hashlib.sha256(
            json.dumps({"path": "config.py"}, ensure_ascii=False).encode(),
        ).hexdigest()
        assert row["args_hash"] == expected_hash
        assert "config.py" in row["args_preview"]
        assert "FIELD_NAME" in row["result_summary"]
        refs = json.loads(str(row["refs_json"]))
        assert refs["toolCallId"] == "call_p107_1"
        file_ref = refs["files"][0]
        assert file_ref["path"] == "config.py"
        assert 7 in file_ref["lineNumbers"]
        assert int(row["tokens"]) > 0

        _message(
            conn, thread_id=thread.thread_id, seq=1, role="user",
            content="先读配置。", turn_id="tu_prev",
        )
        _message(
            conn, thread_id=thread.thread_id, seq=2, role="assistant",
            content="已读取配置。", turn_id="tu_prev",
        )
        _message(
            conn, thread_id=thread.thread_id, seq=3, role="user",
            content="刚才那个字段在哪一行？", turn_id="tu_current",
        )
        history = context.message_history(
            conn, tenant_id=TENANT, thread_id=thread.thread_id,
            data_dir=tmp_path / "data",
        )
        state = next(
            item for item in history
            if item.role == "system" and "【历史计划/证据】" in item.content
        )
        assert evidence_id in state.content
        assert "call_id=call_p107_1" in state.content
        assert "tool=fs.read" in state.content
        assert "argsHash=" in state.content
        assert "config.py" in state.content
        assert "L7: FIELD_NAME" in state.content
        assert "file=config.py:1,7" in state.content
        assert history[-1].role == "user"
        assert history[-2] is state

        context_state.save_snapshot(
            conn,
            tenant_id=TENANT,
            thread_id=thread.thread_id,
            turn_id="tu_current",
            before_tokens=100,
            after_tokens=20,
            strategy="summary",
            through_seq=2,
            summary="旧消息已压缩，但保留工具证据。",
            recent_message_ids=[],
            data_dir=tmp_path / "data",
        )
        compacted = context.message_history(
            conn, tenant_id=TENANT, thread_id=thread.thread_id,
            data_dir=tmp_path / "data",
        )
        compacted_state = next(
            item for item in compacted
            if item.role == "system" and "【历史计划/证据】" in item.content
        )
        assert evidence_id in compacted_state.content
        assert "call_id=call_p107_1" in compacted_state.content
        assert "FIELD_NAME" in compacted_state.content
        assert compacted[-1].content == "刚才那个字段在哪一行？"
        assert all("先读配置" not in item.content for item in compacted)
    finally:
        conn.close()


def test_history_evidence_has_soft_token_cap_and_trim_marker(
    tmp_path: Path,
) -> None:
    conn = _db(tmp_path)
    try:
        thread = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id="p107-user", title="裁剪",
        )
        for index in range(8):
            tool_evidence.record_tool_evidence(
                conn,
                tenant_id=TENANT,
                thread_id=thread.thread_id,
                turn_id=f"tu_{index}",
                run_id="run_p107",
                tool_call_id=f"call_p107_{index}",
                tool_key="fs.read",
                arguments_json=json.dumps({"path": f"file_{index}.py"}),
                result_json=json.dumps({
                    "path": f"file_{index}.py",
                    "content": "1|\t" + "VALUE_" + str(index) + "=" + "x" * 600,
                }),
                status="completed",
            )
        block, meta = history_context.build_state_context(
            conn,
            tenant_id=TENANT,
            thread_id=thread.thread_id,
            max_tokens=300,
            plan_tokens=80,
            evidence_tokens=240,
        )
        assert block is not None
        assert "【上下文裁剪】" in block
        assert meta["evidence"]["evidenceTrimmed"] is True
        assert meta["evidence"]["evidenceOmitted"] > 0
        assert meta["evidence"]["evidenceBudget"] == 240
        assert meta["stateTokens"] <= int(meta["stateBudget"])
    finally:
        conn.close()


def test_followup_rewrite_combines_plan_evidence_and_reference(
    tmp_path: Path,
) -> None:
    conn = _db(tmp_path)
    try:
        thread = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id="p107-user", title="追问",
        )
        now = int(time.time())
        conn.execute(
            "INSERT INTO plans (tenant_id, plan_id, thread_id, created_by,"
            " current_revision, status, created_at, updated_at)"
            " VALUES (?, 'pl_p107', ?, 'p107-user', 1, 'executing', ?, ?)",
            (TENANT, thread.thread_id, now, now),
        )
        conn.execute(
            "INSERT INTO plan_revisions"
            " (tenant_id, plan_id, revision, title, summary, budget_json,"
            "  created_by, created_at, updated_at, status)"
            " VALUES (?, 'pl_p107', 1, '金额核对', '确认总金额字段', '{}',"
            " 'p107-user', ?, ?, 'executing')",
            (TENANT, now, now),
        )
        conn.execute(
            "INSERT INTO plan_tasks"
            " (tenant_id, plan_id, revision, task_id, seq, description,"
            "  status, acceptance_json, updated_at)"
            " VALUES (?, 'pl_p107', 1, 't1', 1, '定位总金额字段',"
            " 'running', '[\"给出文件与行号\"]', ?)",
            (TENANT, now),
        )
        conn.commit()
        _message(
            conn, thread_id=thread.thread_id, seq=1, role="user",
            content="请核对总金额字段配置。", turn_id="tu_prev",
        )
        _fs_evidence(
            conn, thread_id=thread.thread_id, turn_id="tu_prev",
            call_id="call_p107_rewrite", path="src/config.py",
            content="7|\ttotal_amount = 42\n",
        )
        rewrite = retrieval_query.build_retrieval_query(
            conn,
            tenant_id=TENANT,
            thread_id=thread.thread_id,
            query="刚才那个字段在哪一行",
            current_turn_id="tu_current",
        )
        assert rewrite["changed"] is True
        assert rewrite["originalQuery"] == "刚才那个字段在哪一行"
        assert "刚才那个字段在哪一行" in rewrite["rewrittenQuery"]
        assert "total_amount" in rewrite["rewrittenQuery"]
        assert "src/config.py" in rewrite["rewrittenQuery"]
        assert "金额核对" in rewrite["rewrittenQuery"]
        assert "previous_user" in rewrite["contexts"]
        assert "plan" in rewrite["contexts"]
        assert "tool_evidence" in rewrite["contexts"]
        assert rewrite["planId"] == "pl_p107"
        assert rewrite["evidenceIds"]

        kb_id = kb.create_kb(conn, "追问检索库")
        kb.ingest_markdown(
            conn,
            kb_id,
            "config.md",
            "# 配置说明\n## 总金额\n总金额字段 total_amount 位于 src/config.py 第 7 行。\n",
        )
        original = kb.search(conn, kb_id, rewrite["originalQuery"])
        improved = kb.search(conn, kb_id, rewrite["rewrittenQuery"])
        original_hits = original.get("hits") or []
        improved_hits = improved.get("hits") or []
        assert improved_hits
        assert any("total_amount" in str(hit.get("content") or "") for hit in improved_hits)
        assert len(improved_hits) >= len(original_hits)
        assert original.get("status") != "ok" or not original_hits
    finally:
        conn.close()


def _branch_source(
    tmp_path: Path,
) -> tuple[
    sqlite3.Connection,
    Any,
    Path,
    Path,
    str,
    str,
    str,
]:
    conn = _db(tmp_path)
    owner, _password = ensure_admin(conn, password="p107-pw")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by=owner, name="分支专家",
        model="fake", system_prompt="v1 prompt", workspace_root=workspace,
    )
    agent_id = str(agent["agentId"])
    agents.publish_agent(
        conn, tenant_id=TENANT, agent_id=agent_id, by=owner,
        workspace_root=workspace,
    )
    source = conversations.create_thread(
        conn, tenant_id=TENANT, owner_id=owner, agent_id=agent_id,
        title="源会话",
    )
    data_dir = tmp_path / "data"
    uploaded = attachments_svc.create_attachment(
        conn, tenant_id=TENANT, data=b"total_amount=42\n", filename="config.txt",
        mime="text/plain", thread_id=source.thread_id, data_dir=data_dir,
        max_bytes=1_000_000, actor_id=owner,
    )
    store = EventStore(conn)
    turn_id, message_id = conversations.post_turn(
        conn, store, tenant_id=TENANT, owner_id=owner,
        thread_id=source.thread_id, content="查看附件配置",
        attachments=[str(uploaded["attachmentId"])],
    )
    _message(
        conn, thread_id=source.thread_id, seq=2, role="assistant",
        content="附件已读取。", turn_id=turn_id,
    )
    context_state.save_snapshot(
        conn,
        tenant_id=TENANT,
        thread_id=source.thread_id,
        turn_id=turn_id,
        before_tokens=100,
        after_tokens=30,
        strategy="summary",
        through_seq=1,
        summary="源会话摘要，包含 total_amount。",
        recent_message_ids=[message_id],
        data_dir=data_dir,
    )
    _fs_evidence(
        conn, thread_id=source.thread_id, turn_id=turn_id,
        call_id="call_p107_branch",
    )
    return (
        conn, agent, workspace, data_dir, owner, agent_id, source.thread_id,
    )


class _FsReadGateway:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(
        self, req: gt.ModelRequest,
    ) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if req.tools:
            yield gt.ToolCallDelta(
                id="call_p107_engine", name="fs.read",
                arguments_json=json.dumps({"path": "config.py"}),
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="配置已读取。")
        yield gt.FinishDelta(reason="stop")


class _CaptureModel:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(
        self, req: gt.ModelRequest,
    ) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        yield gt.TextDelta(text="FIELD_NAME 在第 7 行。")
        yield gt.FinishDelta(reason="stop")


def test_engine_writes_tool_evidence_and_next_turn_sees_it(
    tmp_path: Path,
) -> None:
    conn = _db(tmp_path)
    try:
        workspace = tmp_path / "ws"
        workspace.mkdir()
        (workspace / "config.py").write_text(
            "OTHER = 1\nFIELD_NAME = 'amount'\n", encoding="utf-8",
        )
        thread = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id="p107-user", title="工具证据",
        )
        store = EventStore(conn)
        first, _ = conversations.post_turn(
            conn, store, tenant_id=TENANT, owner_id="p107-user",
            thread_id=thread.thread_id, content="读取 config.py", mode="act",
        )
        result = asyncio.run(engine.run_turn(
            conn, store, first, owner="p107-test", model=_FsReadGateway(),
            registry=None,
            config=engine.EngineConfig(
                workspace=workspace, workspace_scoped=False,
            ),
        ))
        assert result == "completed"
        row = conn.execute(
            "SELECT tool_key, tool_call_id, args_hash, result_summary,"
            " refs_json FROM tool_evidence WHERE thread_id = ?",
            (thread.thread_id,),
        ).fetchone()
        assert row is not None
        assert row["tool_key"] == "fs.read"
        assert row["tool_call_id"] == "call_p107_engine"
        assert "FIELD_NAME" in row["result_summary"]
        refs = json.loads(str(row["refs_json"]))
        assert refs["files"][0]["path"] == "config.py"
        assert 2 in refs["files"][0]["lineNumbers"]

        second, _ = conversations.post_turn(
            conn, store, tenant_id=TENANT, owner_id="p107-user",
            thread_id=thread.thread_id, content="刚才那个字段在哪一行？",
            mode="act",
        )
        model = _CaptureModel()
        assert asyncio.run(engine.run_turn(
            conn, store, second, owner="p107-test", model=model,
            registry=None,
            config=engine.EngineConfig(
                workspace=workspace, workspace_scoped=False,
            ),
        )) == "completed"
        assert model.requests
        messages = model.requests[0].messages
        state = next(
            item for item in messages
            if item.role == "system" and "【历史计划/证据】" in item.content
        )
        assert "call_id=call_p107_engine" in state.content
        assert "FIELD_NAME" in state.content
        assert "L2: FIELD_NAME" in state.content
    finally:
        conn.close()


def test_branch_inherits_version_attachments_snapshot_and_evidence(
    tmp_path: Path,
) -> None:
    conn, _agent, workspace, data_dir, owner, agent_id, source_id = _branch_source(
        tmp_path,
    )
    try:
        source = conversations.get_thread(
            conn, tenant_id=TENANT, owner_id=owner, thread_id=source_id,
        )
        source_version = source.agent_version_id
        assert source_version
        agents.update_agent(
            conn, tenant_id=TENANT, agent_id=agent_id,
            system_prompt="v2 prompt", by=owner,
        )
        agents.publish_agent(
            conn, tenant_id=TENANT, agent_id=agent_id, by=owner,
            workspace_root=workspace,
        )
        latest = conn.execute(
            "SELECT id FROM agent_versions WHERE tenant_id = ? AND agent_id = ?"
            " AND is_current = 1 ORDER BY version DESC LIMIT 1",
            (TENANT, agent_id),
        ).fetchone()
        assert latest is not None and str(latest[0]) != source_version

        branch = conversations.branch_thread(
            conn, tenant_id=TENANT, owner_id=owner, thread_id=source_id,
            data_dir=data_dir,
        )
        assert branch.branch_of == source_id
        assert branch.agent_id == agent_id
        assert branch.agent_version_id == source_version
        meta = branch.branch_meta
        assert meta["sourceAgentVersionId"] == source_version
        assert meta["agentVersionId"] == source_version
        assert meta["snapshotInherited"] is True
        assert meta["summaryInherited"] is True
        assert meta["snapshotStatus"] == "inherited"
        assert meta["warnings"] == []
        assert meta["attachmentsCloned"] == 1
        assert meta["toolEvidenceCopied"] == 1

        source_msg = conn.execute(
            "SELECT message_id, content_json FROM messages"
            " WHERE thread_id = ? AND role = 'user' ORDER BY seq LIMIT 1",
            (source_id,),
        ).fetchone()
        branch_msg = conn.execute(
            "SELECT message_id, content_json, finish_reason FROM messages"
            " WHERE thread_id = ? AND role = 'user' ORDER BY seq LIMIT 1",
            (branch.thread_id,),
        ).fetchone()
        assert source_msg is not None and branch_msg is not None
        source_block = json.loads(str(source_msg["content_json"]))[0]
        branch_block = json.loads(str(branch_msg["content_json"]))[0]
        assert branch_block["sourceAttachmentId"] == source_block["attachmentId"]
        assert branch_block["attachmentId"] != source_block["attachmentId"]
        assert branch_block["url"].endswith(branch_block["attachmentId"])
        cloned = conn.execute(
            "SELECT * FROM attachments WHERE tenant_id = ? AND attachment_id = ?",
            (TENANT, branch_block["attachmentId"]),
        ).fetchone()
        assert cloned is not None
        assert cloned["thread_id"] == branch.thread_id
        assert cloned["message_id"] == branch_msg["message_id"]
        cloned_path = attachments_svc.download_path(
            conn, cloned, data_dir=data_dir,
        )
        assert cloned_path.read_bytes() == b"total_amount=42\n"

        snapshot = context_state.latest_snapshot(
            conn, tenant_id=TENANT, thread_id=branch.thread_id, data_dir=data_dir,
        )
        assert snapshot is not None
        assert snapshot["summary"] == "源会话摘要，包含 total_amount。"
        assert snapshot["throughSeq"] == 1
        assert snapshot["previousSnapshotId"] == meta["sourceSnapshotId"]
        evidence = tool_evidence.recent_evidence(
            conn, tenant_id=TENANT, thread_id=branch.thread_id,
        )
        assert len(evidence) == 1
        assert evidence[0]["toolCallId"] == "call_p107_branch"
        assert evidence[0]["refs"]["branchSourceThreadId"] == source_id
    finally:
        conn.close()


def test_branch_marks_missing_attachment_and_cutoff_snapshot(
    tmp_path: Path,
) -> None:
    conn = _db(tmp_path)
    try:
        source = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id="p107-user", title="缺失",
        )
        block = [{
            "type": "file",
            "attachmentId": "af_missing_p107",
            "fileId": "af_missing_p107",
            "name": "lost.txt",
            "mime": "text/plain",
            "url": "/api/v1/attachments/af_missing_p107",
        }]
        _message(
            conn, thread_id=source.thread_id, seq=1, role="user",
            content="看这个附件", content_json=json.dumps(block),
        )
        _message(
            conn, thread_id=source.thread_id, seq=2, role="assistant",
            content="看不到附件。",
        )
        branch = conversations.branch_thread(
            conn, tenant_id=TENANT, owner_id="p107-user",
            thread_id=source.thread_id,
        )
        meta = branch.branch_meta
        assert meta["snapshotInherited"] is False
        assert meta["summaryInherited"] is False
        assert meta["snapshotStatus"] == "source_had_no_snapshot"
        assert meta["attachmentsCloned"] == 0
        codes = {item["code"] for item in meta["warnings"]}
        assert "attachment_not_found" in codes
        missing = next(
            item for item in meta["warnings"]
            if item["code"] == "attachment_not_found"
        )
        assert missing["attachmentId"] == "af_missing_p107"
        copied = conn.execute(
            "SELECT content_json FROM messages WHERE thread_id = ?"
            " ORDER BY seq LIMIT 1", (branch.thread_id,),
        ).fetchone()
        copied_block = json.loads(str(copied["content_json"]))[0]
        assert copied_block["missing"] is True
        assert copied_block["missingReason"] == "attachment_not_found"

        context_state.save_snapshot(
            conn,
            tenant_id=TENANT,
            thread_id=source.thread_id,
            turn_id="tu_prev",
            before_tokens=80,
            after_tokens=30,
            strategy="summary",
            through_seq=2,
            summary="摘要覆盖第二轮。",
            recent_message_ids=[],
        )
        # A branch cut before the snapshot range explicitly loses the summary.
        anchor = conn.execute(
            "SELECT message_id FROM messages WHERE thread_id = ? AND seq = 1",
            (source.thread_id,),
        ).fetchone()
        assert anchor is not None
        cutoff = conversations.branch_thread(
            conn, tenant_id=TENANT, owner_id="p107-user",
            thread_id=source.thread_id,
            up_to_message_id=str(anchor["message_id"]),
        )
        cutoff_meta = cutoff.branch_meta
        assert cutoff_meta["snapshotInherited"] is False
        assert cutoff_meta["snapshotStatus"] == "not_inherited_after_cutoff"
        cutoff_codes = {item["code"] for item in cutoff_meta["warnings"]}
        assert "snapshot_not_inherited" in cutoff_codes
    finally:
        conn.close()

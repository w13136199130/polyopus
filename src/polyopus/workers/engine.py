"""Turn engine: stream -> policy-gated tool loop -> approval pause/resume.

Pipeline step 6 is real now: every model tool call passes the policy engine
(allow executes, ask pauses the turn with the actual tool+args on the
approval card, deny/policy-error refuses and tells the model why). Resume
executes the approved tool, feeds the result back, and runs one final
model round. Kernel rule (ADR-007) is bent deliberately: the engine lives
in workers/ and only talks to domains via services; it never imports api.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from dataclasses import replace
from pathlib import Path
from typing import cast

from polyopus.domains import runtime as _domain_runtime
from polyopus.domains.agents import models as agents_registry
from polyopus.domains.attention import service as attention
from polyopus.domains.capabilities.manifest import capabilities_hash
from polyopus.domains.capabilities.snapshot import (
    manifest_for_snapshot,
)
from polyopus.kernel.models import FakeModel
from polyopus.kernel.models import gateway as gateway_types
from polyopus.kernel.tools import (
    SUBAGENT_TOOL,
    Decision,
    PolicyEngine,
    ToolError,
    ToolRuntime,
    dispatch,
    internal_name,
)
from polyopus.platform.errors import AppError
from polyopus.platform.events import projection
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.platform.telemetry import log as tlog
from polyopus.platform.telemetry import tracing
from polyopus.workers import async_tools
from polyopus.workers.delegation import (
    _execute_delegation as _execute_delegation,
)
from polyopus.workers.delegation import (
    _resume_child_delegation as _resume_child_delegation,
)
from polyopus.workers.engine_common import (
    EngineConfig as EngineConfig,
)
from polyopus.workers.engine_common import (
    _args_of,
    _cancel_requested,
    _Cancelled,
    _DelegationPaused,
    _record_file_artifact,
    _refuse_call,
    _set_turn_status,
    _thread_settings,
    _traced_stream,
)
from polyopus.workers.engine_context import (
    _agent_of,
    _effective_kb_ids,
    _harvest_memory,
    _open_ask_attention,
    _record_usage,
    _scoped_workspace,
    _session_with_snapshot,
    _shadow_capabilities,
    _thread_snapshot,
    _workspace_default,
)
from polyopus.workers.tool_runtime import (
    _auto_approve_of,
    _gate_rules,
    _redact_args_preview,
    _runtime_tools,
    _RuntimeTool,
    _scope_covers,
    _security_decision,
    _security_options,
)
from polyopus.workers.turn_checkpoint import (
    HEARTBEAT_INTERVAL_SECONDS,
    LEASE_TTL_SECONDS,
    _cleanup_streaming_messages,
    _clear_checkpoints,
    _deserialize_calls,
    _deserialize_messages,
    _load_checkpoint,
    _message_blocks,
    _restore_state,
    _save_checkpoint,
    _StreamState,
    fail_turn,
)

logger = tlog.get_logger("polyopus.engine")










def _now() -> int:
    return int(time.time())


def _turn(conn: sqlite3.Connection, turn_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM turns WHERE turn_id = ?", (turn_id,)).fetchone()
    if row is None:
        raise AppError("TURN_NOT_FOUND", details={"turn_id": turn_id})
    return cast(sqlite3.Row, row)


def _user_content(conn: sqlite3.Connection, turn_id: str) -> str:
    row = conn.execute(
        "SELECT content FROM messages WHERE turn_id = ? AND role = 'user' "
        "ORDER BY seq LIMIT 1",
        (turn_id,),
    ).fetchone()
    return str(row[0]) if row else ""


MODE_PROMPTS = {
    "ask": (
        "当前是 Ask 模式。不要执行任何工具，也不要修改工作区。"
        "先用 1-3 个关键问题澄清需求；如果信息足够，直接给出简短确认清单。"
        "需要提问时，在回答最后附一个 ```json 代码块，格式为 "
        '{"questions":[{"id":"q1","question":"问题","options":["选项A","选项B"]}]}；'
        "不要在该代码块外重复问题列表。等待用户回答后再进入执行。"
    ),
    "plan": (
        "当前是 Plan 模式。不要执行任何工具，也不要修改工作区。"
        "输出一份可执行计划：目标、步骤、涉及文件/工具、风险与验收标准。"
        "明确等待用户确认计划后再执行。"
    ),
}


def _mode_prompt(system_prompt: str, mode: str) -> str:
    instruction = MODE_PROMPTS.get(mode)
    return f"{system_prompt}\n\n{instruction}" if instruction else system_prompt




def _kb_evidence(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    query: str,
    kb_ids: object,
) -> tuple[str | None, list[dict[str, object]]]:
    """Prototype 知识库 chip: inject the top KB hits as grounded context.

    Returns the system block plus citation metadata for the chat message
    renderer (the same hits the model was shown). Only ready KBs contribute;
    one that is still ingesting or abstains is skipped rather than failing
    the turn."""
    if not isinstance(kb_ids, list) or not kb_ids or not query.strip():
        return None, []
    from polyopus.domains.knowledge import service as kb_service

    lines: list[str] = []
    citations: list[dict[str, object]] = []
    seen: set[tuple[str, str, str]] = set()
    for kb_id in [str(x) for x in kb_ids][:8]:
        try:
            result = kb_service.search(
                conn, kb_id, query, tenant_id=tenant_id, top_k=4
            )
        except AppError:
            continue
        if result.get("status") != "ok":
            continue
        kb_name = str((result.get("kb") or {}).get("name") or kb_id)
        for hit in result.get("hits", []):
            content = str(hit.get("content", "")).strip()
            if not content:
                continue
            doc = str(hit.get("doc", ""))
            heading = str(hit.get("heading") or "").strip()
            where = " › ".join(x for x in (doc, heading) if x)
            lines.append(f"- [{kb_name} · {where}] {content[:400]}")
            key = (kb_name, doc, heading)
            if key not in seen and len(citations) < 8:
                seen.add(key)
                citations.append({
                    "kb": kb_name,
                    "doc": doc,
                    "heading": heading,
                    "score": hit.get("score"),
                })
    if not lines:
        return None, []
    block = (
        "会话已启用知识库，以下是与当前问题最相关的检索依据（回答时优先引用；"
        "依据不足要明确说明）：\n" + "\n".join(lines)
    )
    return block, citations


def _kb_context(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    query: str,
    kb_ids: object,
) -> str | None:
    """Back-compat wrapper used by tests; engine uses `_kb_evidence`."""
    return _kb_evidence(
        conn, tenant_id=tenant_id, query=query, kb_ids=kb_ids
    )[0]






async def _stream_round(
    store: EventStore,
    gateway: gateway_types.ModelGateway,
    request: gateway_types.ModelRequest,
    state: _StreamState,
    *,
    thread_id: str,
    turn_id: str,
    run_id: str,
    tenant_id: str,
    message_id: str,
    conn: sqlite3.Connection | None = None,
    owner: str | None = None,
) -> list[gateway_types.ToolCallDelta]:
    """Stream one model round into events; returns accumulated tool calls.

    `conn` enables cooperative cancellation: a human stop flips the turn to
    `cancel_requested` and the next delta check aborts the stream.
    `owner` enables lease heartbeats during long model streams."""
    calls: list[gateway_types.ToolCallDelta] = []
    state.reasoning = ""  # reasoning belongs to this round's assistant message
    seen = 0
    last_heartbeat = time.monotonic()
    last_flush = time.monotonic()
    pending_text: list[str] = []

    def flush_text() -> None:
        if not pending_text:
            return
        text = "".join(pending_text)
        pending_text.clear()
        store.append(
            thread_id,
            "message.delta",
            {"message_id": message_id, "index": state.index, "text": text},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        state.index += 1

    async for delta in _traced_stream(
        gateway, request, turn_id=turn_id, model=request.model,
    ):
        seen += 1
        if (
            conn is not None and owner and seen % 16 == 0
            and time.monotonic() - last_heartbeat >= HEARTBEAT_INTERVAL_SECONDS
        ):
            try:
                lease.heartbeat(conn, run_id, owner, LEASE_TTL_SECONDS)
            except sqlite3.Error:
                pass
            last_heartbeat = time.monotonic()
        if conn is not None and seen % 8 == 0 and _cancel_requested(conn, turn_id):
            raise _Cancelled
        if isinstance(delta, gateway_types.TextDelta):
            if state.first_token_ms is None:
                state.first_token_ms = int((time.monotonic() - state.started) * 1000)
            state.text += delta.text
            pending_text.append(delta.text)
            if len(pending_text) >= 4 or time.monotonic() - last_flush >= 0.08:
                flush_text()
                last_flush = time.monotonic()
        elif isinstance(delta, gateway_types.ReasoningDelta):
            # thinking models: stream it to the UI as a separate block, and
            # keep it for the next model round (DeepSeek requires it back).
            state.reasoning += delta.text
            store.append(
                thread_id,
                "message.reasoning",
                {"message_id": message_id, "text": delta.text},
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            )
        elif isinstance(delta, gateway_types.ToolCallDelta):
            calls.append(delta)
        elif isinstance(delta, gateway_types.UsageDelta):
            state.input_tokens += delta.input_tokens
            state.output_tokens += delta.output_tokens
            state.cached_tokens += delta.cached_tokens
    if pending_text:
        # Short streams preserve at least two frames for incremental UI;
        # long streams coalesce every 4 deltas / 80ms.
        if state.index == 0 and len(pending_text) > 1:
            for piece in pending_text:
                store.append(
                    thread_id,
                    "message.delta",
                    {"message_id": message_id, "index": state.index, "text": piece},
                    tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                )
                state.index += 1
            pending_text.clear()
        else:
            flush_text()
    return calls


def _tool_messages_parts(
    calls: list[gateway_types.ToolCallDelta], tool_round: int, reasoning: str = ""
) -> gateway_types.ChatMessage:
    return gateway_types.ChatMessage(
        role="assistant",
        content="",
        reasoning_content=reasoning or None,
        tool_calls=tuple(
            gateway_types.ToolCallMessagePart(
                id=c.id or f"tc_{tool_round}",
                # Echo exactly the wire name the provider produced; MCP names
                # are already sanitized and builtin names may use dots.
                name=c.name,
                arguments_json=c.arguments_json,
            )
            for c in calls
        ),
    )










def _decision_filter_runtime(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    query: str,
    agent_ctx: object,
    runtime_tools: dict[str, _RuntimeTool],
) -> tuple[object, dict[str, _RuntimeTool]]:
    """Apply the configured decision model to tools, skills and members.

    Fail-open: any routing error keeps the unfiltered capabilities so a broken
    decision service never blocks a chat turn. Built-in tools are retained.
    """
    try:
        from polyopus.domains.models import runtime as model_runtime

        settings = model_runtime.decision_filter_settings(conn, tenant_id)
        if settings is None:
            return agent_ctx, runtime_tools
        tool_candidates: list[dict[str, str]] = []
        for key, tool in runtime_tools.items():
            if key == SUBAGENT_TOOL:
                continue
            if tool.connector is None and tool.plugin is None:
                continue
            tool_candidates.append({
                "id": key, "name": key,
                "description": tool.gateway.description[:400],
            })
        sub_tool = runtime_tools.get(SUBAGENT_TOOL)
        member_entries: list[tuple[str, str]] = []
        member_lines: list[str] = []
        prefix_lines: list[str] = []
        if sub_tool is not None:
            desc = sub_tool.gateway.description
            for line in desc.splitlines():
                if line.startswith("- ") and "（" in line and "）：" in line:
                    head, rest = line[2:].split("）：", 1)
                    if "（" in head:
                        name, sub_id = head.rsplit("（", 1)
                        member_entries.append((sub_id, name))
                        member_lines.append(line)
                        continue
                prefix_lines.append(line)
        member_candidates = [
            {"id": sub_id, "name": name, "description": ""}
            for sub_id, name in member_entries
        ]
        skill_slugs = tuple(
            str(item) for item in getattr(agent_ctx, "skills", ()) or ()
        )
        skill_candidates = [
            {"id": slug, "name": slug, "description": ""}
            for slug in skill_slugs
        ]
        kept = model_runtime.filter_decision_candidates(
            conn, tenant_id, query=query,
            tools=tool_candidates,
            skills=skill_candidates,
            members=member_candidates,
        )
        if kept is None:
            return agent_ctx, runtime_tools
        filtered: dict[str, _RuntimeTool] = {}
        for key, tool in runtime_tools.items():
            if key == SUBAGENT_TOOL:
                continue
            if (
                settings["filterTools"]
                and (tool.connector is not None or tool.plugin is not None)
                and key not in kept["tools"]
            ):
                continue
            filtered[key] = tool
        if sub_tool is not None:
            if not settings["filterMembers"] or not member_entries:
                filtered[SUBAGENT_TOOL] = sub_tool
            else:
                selected_ids = {
                    sub_id for sub_id, _ in member_entries
                    if sub_id in kept["members"]
                }
                if selected_ids:
                    selected_lines = [
                        line for line in member_lines
                        if any(f"（{sub_id}）" in line for sub_id in selected_ids)
                    ]
                    new_desc = "\n".join([*prefix_lines, *selected_lines])
                    schema = sub_tool.gateway.parameters_json_schema
                    props = dict(schema.get("properties") or {})
                    agent_prop = dict(props.get("agent_id") or {})
                    agent_prop["enum"] = [
                        sub_id for sub_id, _ in member_entries
                        if sub_id in selected_ids
                    ]
                    props["agent_id"] = agent_prop
                    new_schema = {**schema, "properties": props}
                    new_spec = replace(
                        sub_tool.gateway,
                        description=new_desc,
                        parameters_json_schema=new_schema,
                    )
                    filtered[SUBAGENT_TOOL] = _RuntimeTool(
                        SUBAGENT_TOOL, new_spec, sub_tool.policy,
                    )
        new_ctx = agent_ctx
        if settings["filterSkills"] and skill_candidates:
            kept_skills = {slug for slug in skill_slugs if slug in kept["skills"]}
            if kept_skills != set(skill_slugs):
                from polyopus.config import load_settings
                from polyopus.domains.conversations import context as context_svc

                new_ctx = context_svc.agent_context(
                    conn, tenant_id=tenant_id, thread_id=thread_id,
                    workspace_root=load_settings().workspace_dir,
                    allowed_skills=kept_skills,
                )
        return new_ctx, filtered
    except Exception:  # noqa: BLE001 - routing is an optimization, fail open
        return agent_ctx, runtime_tools


async def run_turn(
    conn: sqlite3.Connection,
    store: EventStore,
    turn_id: str,
    *,
    owner: str = "engine",
    config: EngineConfig | None = None,
    model: FakeModel | None = None,
    registry: agents_registry.Registry | None = None,
    trace_id: str | None = None,
) -> str:
    """Run one turn; any failure leaves the turn/run in a terminal state.

    THREAD_TURN_ACTIVE means another worker owns the active run and is
    intentionally re-raised without failing the turn.
    """
    cfg = config or EngineConfig()
    if registry is None:
        turn_row = conn.execute(
            "SELECT tenant_id FROM turns WHERE turn_id = ?", (turn_id,)
        ).fetchone()
        tenant_id = str(turn_row[0]) if turn_row is not None and turn_row[0] else "default"
        registry = agents_registry.Registry(conn, tenant_id=tenant_id)
    try:
        return await _run_turn(
            conn, store, turn_id,
            owner=owner, config=cfg, model=model,
            registry=registry, trace_id=trace_id,
        )
    except AppError as exc:
        if exc.normalized_code() != "THREAD_TURN_ACTIVE":
            fail_turn(
                conn, store, turn_id,
                code=exc.normalized_code(),
                message=exc.message or str(exc),
            )
        raise
    except Exception as exc:  # noqa: BLE001 - persist failure before surfacing
        fail_turn(
            conn, store, turn_id,
            code="INTERNAL_ERROR",
            message=str(exc),
        )
        raise


async def _run_turn(
    conn: sqlite3.Connection,
    store: EventStore,
    turn_id: str,
    *,
    owner: str = "engine",
    config: EngineConfig | None = None,
    model: FakeModel | None = None,
    registry: agents_registry.Registry | None = None,
    trace_id: str | None = None,
) -> str:
    """Run one queued turn to completion or to an approval pause."""
    cfg = config or EngineConfig()
    turn = _turn(conn, turn_id)
    thread_id = str(turn["thread_id"])
    tenant_id = str(turn["tenant_id"])
    if registry is None:
        registry = agents_registry.Registry(conn, tenant_id=tenant_id)
    if cfg.workspace_scoped:
        cfg = replace(cfg, workspace=_scoped_workspace(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            base=cfg.workspace or _workspace_default(),
        ), workspace_scoped=False)
    mode = str(turn["mode"] or "act")
    if mode not in ("act", "ask", "plan"):
        mode = "act"
    session = _thread_settings(conn, thread_id)
    # A thread pins its expert version at creation; that version's prompt and
    # model are the agent's identity for this conversation. Explicit config
    # and per-session model choices stay stronger than the agent default.
    from polyopus.config import load_settings
    from polyopus.domains.conversations import context as context_svc

    agent_ctx = context_svc.agent_context(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        workspace_root=load_settings().workspace_dir,
    )
    # CAP-10: a published thread reads the frozen capability manifest. A
    # session model still wins (it is an allowed L2 override); a draft or
    # pre-CAP-08 thread has no snapshot and falls back to the pinned config.
    snapshot = _thread_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id,
    )
    run_capabilities_hash = capabilities_hash(manifest_for_snapshot(
        conn, tenant_id=tenant_id, snapshot=snapshot, settings=session,
        workspace_root=load_settings().workspace_dir,
    ))
    session = _session_with_snapshot(session, snapshot)
    model_hint = cfg.model_hint or (
        str(session["model"]) if session.get("model") else None
    ) or snapshot.model or agent_ctx.model
    resolved = registry.resolve(model_hint)
    if resolved.fake:
        from polyopus.config import is_dev_env, load_settings

        if not is_dev_env(load_settings().env):
            raise AppError(
                "MODEL_NOT_CONFIGURED",
                details={"reason": "no model configured (production)"},
            )

    # V1-05 defense in depth: post_turn already rejects over-quota requests,
    # but a turn may have been queued before the limit was lowered.
    from polyopus.domains.usage import quota as quota_svc

    quota_thread = conn.execute(
        "SELECT owner_id, agent_id FROM threads WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()
    quota_owner = (
        str(quota_thread["owner_id"]) if quota_thread is not None else "system"
    )
    quota_thread_agent = (
        str(quota_thread["agent_id"])
        if quota_thread is not None and quota_thread["agent_id"] else None
    )
    quota_user: str | None = quota_owner if quota_owner != "system" else None
    if quota_user is None and turn["ticket_id"]:
        actor_row = conn.execute(
            "SELECT actor_json FROM tickets WHERE ticket_id = ?",
            (turn["ticket_id"],),
        ).fetchone()
        actor = None
        if actor_row is not None and actor_row[0]:
            try:
                actor = json.loads(str(actor_row[0])).get("id")
            except ValueError:
                actor = None
        quota_user = quota_svc.subject_for_actor(
            conn, tenant_id=tenant_id, actor_id=str(actor) if actor else None,
        )
    violation = quota_svc.check(
        conn, tenant_id=tenant_id, user_id=quota_user,
        agent_id=quota_thread_agent, model=resolved.model,
    )
    if violation is not None:
        code = "EXPERT_ACCESS_DENIED" if violation.denied else "QUOTA_EXCEEDED"
        raise AppError(code, details=violation.details())

    existing = conn.execute(
        "SELECT status, attempt FROM runs WHERE turn_id = ? ORDER BY attempt DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    if existing is not None and str(existing[0]) in ("leased", "running", "waiting"):
        raise AppError("THREAD_TURN_ACTIVE", details={"turn_id": turn_id, "status": str(existing[0])})
    attempt = 1 if existing is None else int(existing[1]) + 1  # keep retry history

    run_id = "run_" + secrets.token_hex(8)
    now = _now()
    try:
        conn.execute(
            """
            INSERT INTO runs
              (tenant_id, run_id, turn_id, attempt, status, lease_owner, lease_until,
               heartbeat_at, last_step_idx, started_at, capabilities_hash)
            VALUES (?, ?, ?, ?, 'leased', ?, ?, ?, -1, ?, ?)
            """,
            (tenant_id, run_id, turn_id, attempt, owner, now + 60, now, now,
             run_capabilities_hash),
        )
    except sqlite3.IntegrityError as exc:
        # two workers raced the same turn: UNIQUE(turn_id, attempt) decides
        raise AppError("THREAD_TURN_ACTIVE",
                       details={"turn_id": turn_id, "status": "race"}) from exc
    conn.commit()
    lease.claim(conn, run_id, owner, LEASE_TTL_SECONDS)
    _set_turn_status(conn, turn_id, "running", now)
    checkpoint = _load_checkpoint(conn, turn_id)
    if checkpoint is not None:
        store.append(
            thread_id,
            "turn.resumed",
            {
                "turn_id": turn_id,
                "run_id": run_id,
                "from_step": int(checkpoint.get("tool_round") or 0),
                "reason": "lease_expired",
            },
            tenant_id=tenant_id,
            turn_id=turn_id,
            run_id=run_id,
        )
    else:
        store.append(
            thread_id,
            "turn.started",
            {"turn_id": turn_id, "run_id": run_id, "attempt": attempt,
             "model": resolved.model, "mode": mode},
            tenant_id=tenant_id,
            turn_id=turn_id,
            run_id=run_id,
        )

    from polyopus.domains import memory as memory_svc

    user_content = _user_content(conn, turn_id)
    agent_id = _agent_of(conn, thread_id)

    from polyopus.domains.tools import service as tools_svc

    agent_row = conn.execute(
        "SELECT agent_id FROM threads WHERE thread_id = ?", (thread_id,)
    ).fetchone()
    quota_agent = str(agent_row[0]) if agent_row is not None and agent_row[0] else None
    runtime_tools = {} if mode != "act" else _runtime_tools(
        conn, tenant_id=tenant_id,
        workspace=cfg.workspace, agent_id=quota_agent, session=session,
        allowed_tools=snapshot.tools,
        allowed_subagents=snapshot.subagents,
        subagent_specs=snapshot.subagent_specs,
    )
    decision_ctx, runtime_tools = _decision_filter_runtime(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        query=user_content, agent_ctx=agent_ctx, runtime_tools=runtime_tools,
    )
    if decision_ctx is not None:
        agent_ctx = cast("context_svc.AgentContext", decision_ctx)
    if mode == "act":
        _shadow_capabilities(
            conn,
            tenant_id=tenant_id,
            thread_id=thread_id,
            agent_id=quota_agent,
            session=session,
            runtime_tools=set(runtime_tools),
            model=model_hint,
            skills=agent_ctx.skills,
            workspace_root=load_settings().workspace_dir,
        )
    toolspecs = tuple(tool.gateway for tool in runtime_tools.values())
    wire_to_internal = {
        tool.gateway.name: key for key, tool in runtime_tools.items()
    }

    hints = memory_svc.recall(
        conn, tenant_id, agent_id, user_content,
        owner_id=memory_svc.owner_of_thread(conn, thread_id),
    )
    memory_block = ""
    if hints:
        lines = "\n".join(f"- [{h['kind']}] {h['text']}" for h in hints)
        memory_block = f"已知记忆（供参考）：\n{lines}"
    # 会话级知识库（composer 的「知识库 · N」chip）：检索依据作为系统上下文，
    # 未选库或未命中时什么也不加，保持旧会话行为不变。
    kb_context, kb_citations = _kb_evidence(
        conn, tenant_id=tenant_id, query=user_content,
        kb_ids=_effective_kb_ids(session, snapshot),
    )
    kb_context = kb_context or ""
    if kb_citations:
        # The message renderer reads the exact evidence the model saw; the
        # trace endpoint already exposes this event, no projection change.
        store.append(
            thread_id,
            "context.knowledge",
            {"turn_id": turn_id, "citations": kb_citations},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
    history = context_svc.message_history(
        conn, tenant_id=tenant_id, thread_id=thread_id
    )
    messages, context_stats = context_svc.assemble(
        system_prompt=_mode_prompt(agent_ctx.system_prompt, mode),
        agent_name=agent_ctx.name,
        memory=memory_block,
        knowledge=kb_context,
        history=history,
        current_user_content=user_content,
        max_input_tokens=resolved.caps.max_input_tokens,
    )
    tlog.log(
        logger, 20, "turn.context",
        turn_id=turn_id,
        history=context_stats.history_messages,
        tokens=context_stats.estimated_tokens,
        budget=context_stats.budget_tokens,
        dropped_history=context_stats.dropped_history,
        dropped_knowledge=context_stats.dropped_knowledge,
        dropped_memory=context_stats.dropped_memory,
        truncated=context_stats.truncated,
    )

    pending_calls: list[gateway_types.ToolCallDelta] = []
    tool_round = 0
    delegations = 0
    if checkpoint is not None:
        saved_messages = _deserialize_messages(checkpoint.get("messages"))
        if saved_messages:
            messages = saved_messages
        tool_round = int(checkpoint.get("tool_round") or 0)
        delegations = int(checkpoint.get("delegations") or 0)
        if checkpoint.get("batch_in_flight"):
            raise AppError(
                "INTERNAL_ERROR",
                message="turn interrupted during tool execution",
            )
        if checkpoint.get("model_in_flight"):
            _cleanup_streaming_messages(
                conn, store, tenant_id=tenant_id, thread_id=thread_id,
                turn_id=turn_id, reason="interrupted_model",
            )
            message_id = "msg_" + secrets.token_hex(8)
            saved_state = checkpoint.get("state")
            tokens = saved_state if isinstance(saved_state, dict) else {}
            state = _StreamState(
                input_tokens=int(tokens.get("input_tokens") or 0),
                output_tokens=int(tokens.get("output_tokens") or 0),
                cached_tokens=int(tokens.get("cached_tokens") or 0),
            )
            projection.apply(
                conn,
                store.append(
                    thread_id,
                    "message.started",
                    {"message_id": message_id, "role": "assistant", "index": 0},
                    tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                ),
            )
        else:
            message_id = str(
                checkpoint.get("message_id") or ("msg_" + secrets.token_hex(8))
            )
            state = _restore_state(checkpoint.get("state"))
            pending_calls = _deserialize_calls(checkpoint.get("pending_calls"))
    else:
        state = _StreamState()
        message_id = "msg_" + secrets.token_hex(8)
        projection.apply(
            conn,
            store.append(
                thread_id,
                "message.started",
                {"message_id": message_id, "role": "assistant", "index": 0},
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            ),
        )

    source: gateway_types.ModelGateway
    if model is not None:
        source = model
    elif resolved.fake:
        source = FakeModel(chunk_words=cfg.chunk_words, delay_seconds=cfg.delay_seconds)
    else:
        source = resolved.gateway
    ticket_id = turn["ticket_id"]
    auto_tools, auto_max_risk = _auto_approve_of(conn, tenant_id, ticket_id)
    # "本会话允许" remembers the exact tool key in thread settings. It only
    # upgrades `ask` (deny still wins) and is scoped to this conversation.
    session_approved = session.get("approvedTools")
    if isinstance(session_approved, list) and session_approved:
        auto_tools = tuple(dict.fromkeys(
            (*auto_tools, *(str(item) for item in session_approved))
        ))
        auto_max_risk = "high"
    # Composer 审批策略「全允许」= 本会话内的 ask 自动升级为 allow；
    # 显式 deny（含 critical、未授权插件）仍然优先，策略引擎负责兜底。
    if str(session.get("approvalPolicy") or "ask") == "auto":
        auto_tools = tuple(runtime_tools)
        auto_max_risk = "high"
    runtime = ToolRuntime(
        PolicyEngine(
            _gate_rules(conn, cfg, ticket_id, tenant_id),
            auto_approve=auto_tools,
            auto_approve_max_risk=auto_max_risk,
            **_security_options(conn, tenant_id),
        )
    )

    while True:
        if not pending_calls:
            _save_checkpoint(
                conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                messages=messages, state=state, tool_round=tool_round,
                delegations=delegations, message_id=message_id,
                model_in_flight=True, pending_calls=[],
                batch_in_flight=False, owner=owner,
            )
            reasoning_cfg = None
            if resolved.caps.supports_reasoning and resolved.caps.reasoning_effort in (
                "low", "medium", "high", "max",
            ):
                reasoning_cfg = gateway_types.ReasoningConfig(
                    effort=resolved.caps.reasoning_effort,
                )
            request = gateway_types.ModelRequest(
                model=resolved.model,
                messages=tuple(messages),
                max_output_tokens=2048,
                tools=toolspecs,
                reasoning=reasoning_cfg,
                tenant_id=tenant_id,
                trace_id=trace_id,
            )
            try:
                calls = await _stream_round(
                    store, source, request, state,
                    thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                    tenant_id=tenant_id, message_id=message_id, conn=conn,
                    owner=owner,
                )
            except _Cancelled:
                _cancel_turn(
                    conn, store, tenant_id=tenant_id, thread_id=thread_id,
                    turn_id=turn_id, run_id=run_id, state=state,
                    message_id=message_id, model=resolved.model,
                )
                return "cancelled"
            if not calls or tool_round >= cfg.max_tool_rounds:
                break
            tool_round += 1

            messages.append(_tool_messages_parts(calls, tool_round, state.reasoning))
            pending_calls = calls
            _save_checkpoint(
                conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                messages=messages, state=state, tool_round=tool_round,
                delegations=delegations, message_id=message_id,
                model_in_flight=False, pending_calls=calls,
                batch_in_flight=False, owner=owner,
            )

        raw_calls = pending_calls
        pending_calls = []
        _save_checkpoint(
            conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            messages=messages, state=state, tool_round=tool_round,
            delegations=delegations, message_id=message_id,
            model_in_flight=False, pending_calls=raw_calls,
            batch_in_flight=True, owner=owner,
        )
        paused = False
        for call in raw_calls:
            call_id = call.id or f"tc_{tool_round}"
            internal = wire_to_internal.get(call.name, internal_name(call.name))
            runtime_tool = runtime_tools.get(internal)
            spec = runtime_tool.policy if runtime_tool is not None else None
            args = _args_of(call.arguments_json)
            risk = spec.risk if spec else "critical"
            connector = runtime_tool.connector if runtime_tool else None
            tool_label = (
                f"{connector.tool_name} · {connector.instance_name}"
                if connector is not None else internal
            )
            tool_source = "mcp" if connector is not None else "builtin"
            if spec is None:
                decision = Decision("deny", (), "unknown tool")
            else:
                decision = _security_decision(
                    conn, tenant_id, runtime.check(spec, args),
                    internal=internal, args=args, workspace=cfg.workspace,
                )
                # V05-12 scope enforcement (docs/09 §6.3): a write-class tool
                # on a TICKET turn must be covered by the mandate's scope.
                # Chat turns (no ticket) keep today's behaviour.
                if (
                    decision.effect != "deny"
                    and spec.required_scope
                    and ticket_id
                    and not _scope_covers(conn, str(ticket_id), spec.required_scope)
                ):
                    decision = Decision(
                        "deny", decision.matched,
                        f"scope_violation: {spec.required_scope} not in mandate scope",
                    )
                if (
                    decision.effect != "deny"
                    and internal != SUBAGENT_TOOL
                    and not tools_svc.effective_enabled(
                        conn, tenant_id=tenant_id, agent_id=quota_agent,
                        tool_key=internal,
                    )
                ):
                    decision = Decision("deny", decision.matched, "tool_disabled")

            if spec is not None and decision.effect == "allow":
                gateway_spec = runtime_tool.gateway if runtime_tool else None
                if internal == SUBAGENT_TOOL:
                    if delegations >= cfg.max_delegations:
                        output_json = _refuse_call(
                            conn, store,
                            call_id=call_id, internal=internal,
                            code="delegation_limit",
                            message=f"单轮最多委派 {cfg.max_delegations} 次",
                            risk=risk, run_id=run_id, thread_id=thread_id,
                            turn_id=turn_id, tenant_id=tenant_id,
                            tool_round=tool_round,
                            arguments_json=call.arguments_json,
                            display_name=tool_label, source=tool_source,
                        )
                    else:
                        delegations += 1
                        try:
                            output_json, _ok = await _execute_delegation(
                                conn, store,
                                tenant_id=tenant_id, thread_id=thread_id,
                                turn_id=turn_id, run_id=run_id,
                                call_id=call_id, tool_round=tool_round,
                                arguments_json=call.arguments_json,
                                parent_user=user_content,
                                parent_agent_id=quota_agent,
                                workspace=cfg.workspace, registry=registry,
                                cfg=cfg, owner=owner,
                                ticket_id=str(ticket_id) if ticket_id else None,
                            )
                        except _DelegationPaused:
                            # The child write is parked as an approval bound to
                            # this turn; the delegate tool stays "running".
                            _clear_checkpoints(conn, turn_id)
                            return "waiting_approval"
                        except _Cancelled:
                            _cancel_turn(
                                conn, store, tenant_id=tenant_id,
                                thread_id=thread_id, turn_id=turn_id,
                                run_id=run_id, state=state,
                                message_id=message_id, model=resolved.model,
                            )
                            return "cancelled"
                elif (
                    runtime_tool is not None
                    and runtime_tool.connector is None
                    and gateway_spec is not None
                    and gateway_spec.execution == "async"
                ):
                    assert cfg.workspace is not None  # async builtin tools need it
                    output_json = json.dumps(
                        async_tools.start_async_call(
                            conn, store,
                            internal=internal,
                            arguments_json=call.arguments_json,
                            risk=risk,
                            workspace=cfg.workspace,
                            timeout_seconds=gateway_spec.timeout_seconds,
                            tenant_id=tenant_id,
                            thread_id=thread_id,
                            turn_id=turn_id,
                            run_id=run_id,
                        ),
                        ensure_ascii=False,
                    )
                else:
                    with tracing.span(
                        "tool.call", tool=internal, turn_id=turn_id,
                    ):
                        output_json, _ok = _execute_call(
                            conn, store,
                            internal=internal, arguments_json=call.arguments_json,
                            call_id=call_id, risk=risk, run_id=run_id,
                            thread_id=thread_id,
                            turn_id=turn_id, tenant_id=tenant_id,
                            tool_round=tool_round,
                            workspace=cfg.workspace,
                            runtime_tool=runtime_tool,
                            display_name=tool_label,
                        )
            elif spec is not None and decision.effect == "ask":
                # pipeline step 6: pause with the REAL tool and args
                approval_id, _ = attention.request(
                    conn, store,
                    tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
                    run_id=run_id, step_idx=tool_round,
                    ticket_id=str(ticket_id) if ticket_id else None,
                    req=attention.ApprovalRequest(
                        tool=internal,
                        tool_label=tool_label,
                        source=tool_source,
                        args_preview=call.arguments_json[:200],
                        risk=risk,
                        summary=f"策略要求审批：{tool_label}",
                        args_json=call.arguments_json,
                        reasoning=state.reasoning,
                    ),
                )
                _set_turn_status(conn, turn_id, "waiting_approval")
                lease.release(conn, run_id, owner)
                conn.execute(
                    "UPDATE runs SET status = 'waiting' WHERE run_id = ?",
                    (run_id,),
                )
                conn.commit()
                paused = True
                break
            else:
                if spec is None:
                    code = "tool_not_found"
                elif decision.reason == "tool_disabled":
                    code = "tool_disabled"
                else:
                    code = "policy_denied"
                output_json = _refuse_call(
                    conn, store,
                    call_id=call_id, internal=internal, code=code,
                    message=decision.reason, risk=risk, run_id=run_id,
                    thread_id=thread_id, turn_id=turn_id, tenant_id=tenant_id,
                    tool_round=tool_round, arguments_json=call.arguments_json,
                    display_name=tool_label, source=tool_source,
                )
            messages.append(
                gateway_types.ChatMessage(
                    role="tool", content=output_json[:4000], tool_call_id=call_id,
                )
            )
        if paused:
            _clear_checkpoints(conn, turn_id)
            return "waiting_approval"
        _save_checkpoint(
            conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            messages=messages, state=state, tool_round=tool_round,
            delegations=delegations, message_id=message_id,
            model_in_flight=False, pending_calls=[],
            batch_in_flight=False, owner=owner,
        )

    projection.apply(
        conn,
        store.append(
            thread_id,
            "message.completed",
            {
                "message_id": message_id,
                "blocks": _message_blocks(state),
                "finish_reason": "stop",
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        ),
    )
    conn.commit()
    if mode == "ask":
        _open_ask_attention(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, text=state.text,
        )
    conn.execute("UPDATE runs SET last_step_idx = 0 WHERE run_id = ?", (run_id,))
    conn.commit()

    _record_usage(
        conn, store,
        tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
        model=resolved.model,
        input_tokens=state.input_tokens, output_tokens=state.output_tokens,
        cached_tokens=state.cached_tokens, first_token_ms=state.first_token_ms,
    )

    _finish(conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, status="completed")
    await _harvest_memory(conn, tenant_id=tenant_id, thread_id=thread_id,
                          turn_id=turn_id)
    return "completed"


def resume_after_approval(
    conn: sqlite3.Connection,
    store: EventStore,
    turn_id: str,
    *,
    owner: str = "engine",
    decision: str,
    registry: agents_registry.Registry | None = None,
    config: EngineConfig | None = None,
) -> str:
    """Execute (or refuse) the approved tool, then run one final model round."""
    import asyncio

    cfg = config or EngineConfig()
    turn = _turn(conn, turn_id)
    thread_id = str(turn["thread_id"])
    tenant_id = str(turn["tenant_id"])
    if registry is None:
        registry = agents_registry.Registry(conn, tenant_id=tenant_id)
    if cfg.workspace_scoped:
        cfg = replace(cfg, workspace=_scoped_workspace(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            base=cfg.workspace or _workspace_default(),
        ), workspace_scoped=False)
    mode = str(turn["mode"] or "act")
    if mode not in ("act", "ask", "plan"):
        mode = "act"
    session = _thread_settings(conn, thread_id)
    from polyopus.config import load_settings
    from polyopus.domains.conversations import context as context_svc

    agent_ctx = context_svc.agent_context(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        workspace_root=load_settings().workspace_dir,
    )
    snapshot = _thread_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id,
    )
    run_capabilities_hash = capabilities_hash(manifest_for_snapshot(
        conn, tenant_id=tenant_id, snapshot=snapshot, settings=session,
        workspace_root=load_settings().workspace_dir,
    ))
    session = _session_with_snapshot(session, snapshot)
    model_hint = (
        cfg.model_hint
        or (str(session["model"]) if session.get("model") else None)
        or snapshot.model
        or agent_ctx.model
    )
    resolved = registry.resolve(model_hint)
    if resolved.fake:
        from polyopus.config import is_dev_env, load_settings

        if not is_dev_env(load_settings().env):
            raise AppError(
                "MODEL_NOT_CONFIGURED",
                details={"reason": "no model configured (production)"},
            )
    run_row = conn.execute(
        "SELECT * FROM runs WHERE turn_id = ? ORDER BY attempt DESC LIMIT 1", (turn_id,)
    ).fetchone()
    if run_row is None:
        raise AppError("TURN_NOT_FOUND", details={"turn_id": turn_id})
    run_id = str(run_row["run_id"])
    conn.execute(
        "UPDATE runs SET capabilities_hash = COALESCE(capabilities_hash, ?)"
        " WHERE run_id = ?",
        (run_capabilities_hash, run_id),
    )
    conn.commit()
    lease.claim(conn, run_id, owner, 60)
    _set_turn_status(conn, turn_id, "running")

    approval = conn.execute(
        "SELECT * FROM approvals WHERE turn_id = ? ORDER BY id DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    if approval is None:
        raise AppError("ATTENTION_NOT_FOUND")
    request_data = json.loads(approval["request_json"])
    action = (request_data.get("actions") or [{}])[0]
    internal = str(action.get("tool", ""))
    arguments_json = str(action.get("args_json", "") or action.get("args_preview", ""))
    risk = str(action.get("risk", "high"))

    store.append(
        thread_id,
        "turn.resumed",
        {"turn_id": turn_id, "run_id": run_id, "from_step": 1, "reason": "approval"},
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )

    workspace = cfg.workspace or _workspace_default()
    call_id = f"tc_ap_{approval['approval_id'][-6:]}"
    user_content = _user_content(conn, turn_id)
    wire_name = internal
    runtime_tools = _runtime_tools(
        conn, tenant_id=tenant_id,
        workspace=workspace, agent_id=_agent_of(conn, thread_id),
        session=session,
        allowed_tools=snapshot.tools,
        allowed_subagents=snapshot.subagents,
        subagent_specs=snapshot.subagent_specs,
    )
    if mode == "act":
        _shadow_capabilities(
            conn,
            tenant_id=tenant_id,
            thread_id=thread_id,
            agent_id=_agent_of(conn, thread_id),
            session=session,
            runtime_tools=set(runtime_tools),
            model=model_hint,
            skills=agent_ctx.skills,
            workspace_root=load_settings().workspace_dir,
        )

    # A child write paused the parent turn. Resume the child state machine
    # first; its result becomes the delegate tool's output.
    delegation_row = conn.execute(
        "SELECT * FROM subagent_runs WHERE tenant_id = ? AND approval_id = ?"
        " AND status = 'waiting_approval' LIMIT 1",
        (tenant_id, str(approval["approval_id"])),
    ).fetchone()
    delegation_output: str | None = None
    if delegation_row is not None:
        try:
            child_output = _resume_child_delegation(
                conn, store, delegation_row,
                decision=decision, owner=owner,
                registry=registry, cfg=cfg,
            )
        except (ToolError, AppError, OSError, RuntimeError) as exc:
            code = exc.code if isinstance(exc, (ToolError, AppError)) else "SUBAGENT_FAILED"
            child_output = None
            output = {"error": code, "message": str(exc)}
            delegation_output = json.dumps(output, ensure_ascii=False)
            store.append(
                thread_id, "tool.failed",
                {"tool_call_id": str(delegation_row["parent_call_id"]),
                 "code": code, "message": str(exc), "retryable": False,
                 "source": "subagent"},
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            )
            store.append(
                thread_id, "subagent.failed",
                {"tool_call_id": str(delegation_row["parent_call_id"]),
                 "agent_id": str(delegation_row["agent_id"]),
                 "code": code, "message": str(exc)},
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            )
        if delegation_output is None and child_output is None:
            # The child paused again: a new approval is now pending and the
            # parent turn is parked in waiting_approval.
            return "waiting_approval"
        if delegation_output is None and child_output is not None:
            delegation_output = json.dumps(child_output, ensure_ascii=False)
            store.append(
                thread_id, "tool.completed",
                {"tool_call_id": str(delegation_row["parent_call_id"]),
                 "output": child_output, "source": "subagent"},
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            )
        call_id = str(delegation_row["parent_call_id"])
        arguments_json = str(delegation_row["parent_args_json"])
        wire_name = SUBAGENT_TOOL
        request_data = {}

    if delegation_output is not None:
        output_json = delegation_output
    elif decision in ("approved", "approved_session"):
        # execution-time re-evaluation (ADR-011); deny still wins over approval.
        # V05-12: the re-check runs against the CURRENT active bundle — an
        # approval granted minutes ago must not survive a stricter publish.
        runtime_tool = runtime_tools.get(internal)
        spec = runtime_tool.policy if runtime_tool is not None else None
        if runtime_tool is not None:
            wire_name = runtime_tool.gateway.name
        from polyopus.domains.policy import service as policy_service

        policy = PolicyEngine(
            list(cfg.policy_rules)
            if cfg.policy_rules
            else list(policy_service.resolve_rules(conn, tenant_id)[0]),
            **_security_options(conn, tenant_id),
        )
        verdict = (
            _security_decision(
                conn, tenant_id, policy.evaluate(spec, _args_of(arguments_json)),
                internal=internal, args=_args_of(arguments_json),
                workspace=workspace,
            )
            if spec
            else Decision("deny", (), "unknown tool")
        )
        if spec is None or verdict.effect == "deny":
            output_json = _refuse_call(
                conn, store, call_id=call_id, internal=internal,
                code="policy_denied" if spec else "tool_not_found",
                message=f"规则变更后拒绝：{verdict.reason}", risk=risk,
                run_id=run_id, thread_id=thread_id, turn_id=turn_id,
                tenant_id=tenant_id, tool_round=99,
                arguments_json=arguments_json,
            )
        else:
            gateway_spec = runtime_tool.gateway if runtime_tool else None
            if internal == SUBAGENT_TOOL:
                output_json, _ok = asyncio.run(_execute_delegation(
                    conn, store,
                    tenant_id=tenant_id, thread_id=thread_id,
                    turn_id=turn_id, run_id=run_id,
                    call_id=call_id, tool_round=99,
                    arguments_json=arguments_json,
                    parent_user=user_content,
                    parent_agent_id=_agent_of(conn, thread_id),
                    workspace=workspace, registry=registry, cfg=cfg,
                    owner=owner,
                    ticket_id=str(turn["ticket_id"]) if turn["ticket_id"] else None,
                ))
            elif (
                runtime_tool is not None
                and runtime_tool.connector is None
                and gateway_spec is not None
                and gateway_spec.execution == "async"
            ):
                output_json = json.dumps(
                    async_tools.start_async_call(
                        conn, store,
                        internal=internal,
                        arguments_json=arguments_json,
                        risk=risk,
                        workspace=workspace,
                        timeout_seconds=gateway_spec.timeout_seconds,
                        tenant_id=tenant_id,
                        thread_id=thread_id,
                        turn_id=turn_id,
                        run_id=run_id,
                    ),
                    ensure_ascii=False,
                )
            else:
                with tracing.span("tool.call", tool=internal, turn_id=turn_id):
                    output_json, _ok = _execute_call(
                        conn, store,
                        internal=internal, arguments_json=arguments_json,
                        call_id=call_id, risk=risk, run_id=run_id,
                        thread_id=thread_id, turn_id=turn_id,
                        tenant_id=tenant_id, tool_round=99,
                        workspace=workspace, runtime_tool=runtime_tool,
                    )
    else:
        output_json = _refuse_call(
            conn, store, call_id=call_id, internal=internal,
            code="approval_denied", message="用户拒绝了该操作", risk=risk,
            run_id=run_id, thread_id=thread_id, turn_id=turn_id,
            tenant_id=tenant_id, tool_round=99, arguments_json=arguments_json,
        )

    # final model round with the tool outcome, streamed into a fresh message
    state = _StreamState()
    message_id = "msg_" + secrets.token_hex(8)
    projection.apply(
        conn,
        store.append(
            thread_id,
            "message.started",
            {"message_id": message_id, "role": "assistant", "index": 0},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        ),
    )
    # The final round must see the same expert prefix + history as the first
    # round; only the tool exchange is new.
    base_messages, _stats = context_svc.assemble(
        system_prompt=_mode_prompt(agent_ctx.system_prompt, mode),
        agent_name=agent_ctx.name,
        memory="",
        knowledge="",
        history=context_svc.message_history(
            conn, tenant_id=tenant_id, thread_id=thread_id
        ),
        current_user_content=user_content,
        max_input_tokens=resolved.caps.max_input_tokens,
    )
    messages: list[gateway_types.ChatMessage] = [
        *base_messages,
        gateway_types.ChatMessage(
            role="assistant", content="",
            reasoning_content=str(request_data.get("reasoning_content") or "") or None,
            tool_calls=(
                gateway_types.ToolCallMessagePart(
                    id=call_id, name=wire_name, arguments_json=arguments_json
                ),
            ),
        ),
        gateway_types.ChatMessage(
            role="tool", content=output_json[:4000], tool_call_id=call_id
        ),
    ]
    source: gateway_types.ModelGateway
    if resolved.fake:
        source = FakeModel(chunk_words=cfg.chunk_words, delay_seconds=cfg.delay_seconds)
    else:
        source = resolved.gateway
    request = gateway_types.ModelRequest(
        model=resolved.model, messages=tuple(messages), max_output_tokens=2048,
        tools=(), tenant_id=tenant_id,
    )
    try:
        asyncio.run(
            _stream_round(
                store, source, request, state,
                thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                tenant_id=tenant_id, message_id=message_id, conn=conn,
            )
        )
    except _Cancelled:
        _cancel_turn(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, state=state,
            message_id=message_id, model=resolved.model,
        )
        return "cancelled"
    projection.apply(
        conn,
        store.append(
            thread_id,
            "message.completed",
            {
                "message_id": message_id,
                "blocks": _message_blocks(state),
                "finish_reason": "stop",
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        ),
    )
    conn.commit()
    if mode == "ask":
        _open_ask_attention(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, text=state.text,
        )
    _record_usage(
        conn, store,
        tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
        model=resolved.model,
        input_tokens=state.input_tokens, output_tokens=state.output_tokens,
        cached_tokens=state.cached_tokens, first_token_ms=state.first_token_ms,
    )
    _finish(conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, status="completed",
            note=f"approval {decision}")
    asyncio.run(_harvest_memory(
        conn, tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
    ))
    return "completed"


def _execute_call(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    internal: str,
    arguments_json: str,
    call_id: str,
    risk: str,
    run_id: str,
    thread_id: str,
    turn_id: str,
    tenant_id: str,
    tool_round: int,
    workspace: Path | None,
    runtime_tool: _RuntimeTool | None = None,
    display_name: str | None = None,
) -> tuple[str, bool]:
    """Run one allowed builtin, MCP or plugin tool; returns (output_json, ok)."""
    connector = runtime_tool.connector if runtime_tool is not None else None
    plugin = runtime_tool.plugin if runtime_tool is not None else None
    source = "plugin" if plugin is not None else (
        "mcp" if connector is not None else "builtin"
    )
    if display_name is None:
        if plugin is not None:
            display_name = f"{plugin.tool_name} · {plugin.plugin_name}"
        elif connector is not None:
            display_name = f"{connector.tool_name} · {connector.instance_name}"
        else:
            display_name = internal
    store.append(
        thread_id,
        "tool.started",
        {
            "tool_call_id": call_id,
            "name": display_name,
            "tool_key": internal,
            "source": source,
            "risk": risk,
            "args_digest": str(len(arguments_json)),
            "args_preview": _redact_args_preview(
                conn, tenant_id, arguments_json,
            ),
        },
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    now_tool = _now()
    try:
        output: dict[str, object]
        if plugin is not None:
            from polyopus.domains.plugins import runtime as plugin_runtime

            output = plugin_runtime.call_tool(
                conn, tenant_id=tenant_id, plugin_id=plugin.plugin_id,
                tool_name=plugin.tool_name,
                arguments=_args_of(arguments_json),
            )
        elif connector is not None:
            from polyopus.config import load_settings
            from polyopus.domains.connectors import tool_catalog

            output = tool_catalog.call_tool(
                conn,
                tenant_id=tenant_id,
                instance_id=connector.instance_id,
                server=connector.server,
                tool_name=connector.tool_name,
                arguments=_args_of(arguments_json),
                secret_key=str(load_settings().secret_key),
            )
        else:
            if workspace is None and internal != "web.search":
                raise ToolError("TOOL_WORKSPACE", "工作区未配置，无法执行内置工具")
            result = dispatch(
                internal, workspace or Path("."), arguments_json,
                conn=conn, tenant_id=tenant_id,
            )
            output = result.output
            if internal == "fs.write":
                rel_path = str(output.get("path") or "")
                if rel_path:
                    assert workspace is not None
                    _record_file_artifact(
                        conn, tenant_id=tenant_id, thread_id=thread_id,
                        turn_id=turn_id, run_id=run_id, workspace=workspace,
                        rel_path=rel_path,
                    )
                    from polyopus.config import load_settings
                    from polyopus.domains.storage import scope as storage_scope

                    storage_scope.sync_path_for_thread(
                        conn, settings=load_settings(), tenant_id=tenant_id,
                        thread_id=thread_id, rel=rel_path,
                    )
        from polyopus.domains.security import service as security_service

        output, redaction_mode = security_service.redact_tool_output(
            conn, tenant_id, output,
        )
        if redaction_mode == "block":
            raise ToolError(
                "SENSITIVE_BLOCKED", "工具输出包含疑似 API Key，已阻断",
            )
        output_json = json.dumps(output, ensure_ascii=False)
        store.append(
            thread_id,
            "tool.completed",
            {"tool_call_id": call_id, "output": output, "source": source},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        ok = True
    except (ToolError, AppError, OSError, RuntimeError) as exc:
        code = exc.code if isinstance(exc, (ToolError, AppError)) else "TOOL_FAILED"
        message = str(exc)
        output_json = json.dumps({"error": code, "message": message})
        store.append(
            thread_id,
            "tool.failed",
            {"tool_call_id": call_id, "code": code, "message": message,
             "retryable": False, "source": source},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        ok = False
    if plugin is not None:
        store.append(
            thread_id,
            "plugin.call",
            {
                "plugin_id": plugin.plugin_id,
                "tool_key": plugin.tool_key,
                "tool": plugin.tool_name,
                "ok": ok,
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
    conn.execute(
        """
        INSERT OR REPLACE INTO steps
          (tenant_id, step_id, run_id, idx, kind, status, input_json,
           output_json, started_at, finished_at)
        VALUES (?, ?, ?, ?, 'tool', 'completed', ?, ?, ?, ?)
        """,
        (tenant_id, f"st_{run_id}_tool{tool_round}_{call_id[-6:]}", run_id,
         tool_round, arguments_json[:500], output_json[:4000], now_tool, _now()),
    )
    conn.commit()
    from polyopus.platform.observability import metrics

    metrics.tool_call(display_name, "ok" if ok else "failed")
    return output_json, ok


def _cancel_turn(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    state: _StreamState,
    message_id: str,
    model: str,
) -> None:
    """Close a turn that was cancelled while streaming or delegating."""
    projection.apply(
        conn,
        store.append(
            thread_id,
            "message.failed",
            {
                "message_id": message_id,
                "blocks": _message_blocks(state),
                "reason": "cancelled",
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        ),
    )
    _record_usage(
        conn, store, tenant_id=tenant_id, thread_id=thread_id,
        turn_id=turn_id, model=model,
        input_tokens=state.input_tokens, output_tokens=state.output_tokens,
        cached_tokens=state.cached_tokens,
        first_token_ms=state.first_token_ms,
    )
    _finish(
        conn, store, tenant_id=tenant_id, thread_id=thread_id,
        turn_id=turn_id, run_id=run_id, status="cancelled",
        note="cancelled_by_human",
    )


def _finish(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    status: str,
    note: str | None = None,
) -> None:
    now = _now()
    # events are the truth: append turn.finished BEFORE flipping row status,
    # so no reader can observe status=completed without the terminal event.
    store.append(
        thread_id,
        "turn.finished",
        {
            "turn_id": turn_id,
            "run_id": run_id,
            "status": status,
            "duration_ms": 0,
            "finish_reason": "cancelled" if status == "cancelled" else "stop",
        },
        tenant_id=tenant_id,
        turn_id=turn_id,
        run_id=run_id,
    )
    conn.execute(
        "UPDATE runs SET status = ?, finished_at = ?, lease_owner = NULL, "
        "lease_until = NULL WHERE run_id = ?",
        (status, now, run_id),
    )
    _set_turn_status(conn, turn_id, status, now)
    _clear_checkpoints(conn, turn_id)
    _ = note  # reserved for richer finish payloads
    if status == "completed":
        # V05-11 (S8): a completed HUMAN-message turn on a parked ticket's
        # execution thread re-queues the ticket. Auto/approval turns are
        # filtered out inside (re-running them would loop into the same
        # pause); plain chat threads no-op; the wake itself never raises.
        from polyopus.domains.tickets import service as tickets

        tickets.wake_thread_ticket(conn, store, thread_id, turn_id)


async def _domain_run_turn(
    conn: sqlite3.Connection,
    store: EventStore,
    turn_id: str,
    *,
    owner: str,
    config: EngineConfig | None = None,
) -> str:
    # Look up the module global at call time so tests patching engine.run_turn
    # (and future instrumentation) see the wrapper.
    return await run_turn(conn, store, turn_id, owner=owner, config=config)


def _domain_resume_after_approval(
    conn: sqlite3.Connection,
    store: EventStore,
    turn_id: str,
    *,
    owner: str,
    decision: str,
    config: EngineConfig | None = None,
) -> str:
    return resume_after_approval(
        conn, store, turn_id, owner=owner, decision=decision, config=config,
    )


_domain_runtime.register_engine_hooks(
    run_turn=_domain_run_turn,
    resume_after_approval=_domain_resume_after_approval,
    config_factory=lambda workspace: EngineConfig(
        workspace=workspace, workspace_scoped=True,
    ),
)

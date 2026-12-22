"""Subagent delegation flow for a turn (P1-09 extraction from engine.py).

Contains child-turn state, tool allow-listing, approval pause/resume and the
delegation execution wrapper used by the main turn engine.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from polyopus.domains.agents import models as agents_registry
from polyopus.domains.attention import service as attention
from polyopus.domains.capabilities.manifest import capabilities_hash
from polyopus.domains.capabilities.snapshot import (
    load_snapshot,
    manifest_for_snapshot,
)
from polyopus.domains.capabilities.subagents import child_tools, parse_profile
from polyopus.kernel.models import FakeModel
from polyopus.kernel.models import gateway as gateway_types
from polyopus.kernel.tools import (
    GATEWAY_SPECS,
    POLICY_SPECS,
    SUBAGENT_TOOL,
    Decision,
    PolicyEngine,
    ToolError,
    dispatch,
    internal_name,
)
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.workers.engine_common import (
    EngineConfig,
    _args_of,
    _cancel_requested,
    _Cancelled,
    _DelegationPaused,
    _now,
    _record_file_artifact,
    _refuse_call,
    _set_turn_status,
    _thread_settings,
    _traced_stream,
)
from polyopus.workers.engine_context import (
    _agent_of,
    _record_usage,
    _workspace_default,
)
from polyopus.workers.tool_runtime import (
    _auto_approve_of,
    _redact_args_preview,
    _scope_covers,
    _security_decision,
    _security_options,
)


async def _collect_child_round(
    gateway: gateway_types.ModelGateway,
    request: gateway_types.ModelRequest,
    *,
    conn: sqlite3.Connection | None = None,
    parent_turn_id: str | None = None,
) -> tuple[str, str, list[gateway_types.ToolCallDelta], int, int, int, int | None]:
    """Consume one child model round without touching the parent message stream.

    The child's text is returned to the parent as a tool result, so it must not
    emit `message.delta` events on the parent turn.
    """
    text: list[str] = []
    reasoning: list[str] = []
    calls: list[gateway_types.ToolCallDelta] = []
    input_tokens = output_tokens = cached_tokens = 0
    first_token_ms: int | None = None
    started = time.monotonic()
    seen = 0
    async for delta in _traced_stream(
        gateway, request, turn_id=parent_turn_id or "", model=request.model,
    ):
        seen += 1
        if (
            conn is not None and parent_turn_id
            and seen % 8 == 0
            and _cancel_requested(conn, parent_turn_id)
        ):
            raise _Cancelled
        if isinstance(delta, gateway_types.TextDelta):
            if first_token_ms is None:
                first_token_ms = int((time.monotonic() - started) * 1000)
            text.append(delta.text)
        elif isinstance(delta, gateway_types.ReasoningDelta):
            reasoning.append(delta.text)
        elif isinstance(delta, gateway_types.ToolCallDelta):
            calls.append(delta)
        elif isinstance(delta, gateway_types.UsageDelta):
            input_tokens += delta.input_tokens
            output_tokens += delta.output_tokens
            cached_tokens += delta.cached_tokens
    return (
        "".join(text), "".join(reasoning), calls,
        input_tokens, output_tokens, cached_tokens, first_token_ms,
    )


@dataclass
class _ChildState:
    delegation_id: str
    tenant_id: str
    thread_id: str
    parent_turn_id: str
    parent_run_id: str
    parent_call_id: str
    parent_args_json: str
    agent_id: str
    agent_name: str
    child_model: str
    task: str
    parent_user: str
    messages: list[gateway_types.ChatMessage]
    owner: str = "engine"
    pending: dict[str, object] | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cached_write_tokens: int = 0
    first_token_ms: int | None = None
    tools_used: list[str] = field(default_factory=list)
    rounds: int = 0
    approval_id: str | None = None
    ticket_id: str | None = None
    capabilities_hash: str | None = None
    status: str = "running"


def _dump_child_messages(messages: list[gateway_types.ChatMessage]) -> str:
    return json.dumps(
        [
            {
                "role": message.role,
                "content": message.content,
                "tool_calls": [
                    {
                        "id": call.id,
                        "name": call.name,
                        "arguments_json": call.arguments_json,
                    }
                    for call in message.tool_calls
                ],
                "tool_call_id": message.tool_call_id,
                "reasoning_content": message.reasoning_content,
            }
            for message in messages
        ],
        ensure_ascii=False,
    )


def _load_child_messages(raw: str) -> list[gateway_types.ChatMessage]:
    rows = json.loads(raw or "[]")
    messages: list[gateway_types.ChatMessage] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        calls = tuple(
            gateway_types.ToolCallMessagePart(
                id=str(call.get("id") or ""),
                name=str(call.get("name") or ""),
                arguments_json=str(call.get("arguments_json") or "{}"),
            )
            for call in row.get("tool_calls") or []
            if isinstance(call, dict)
        )
        messages.append(gateway_types.ChatMessage(
            role=row.get("role") or "user",
            content=str(row.get("content") or ""),
            tool_calls=calls,
            tool_call_id=row.get("tool_call_id"),
            reasoning_content=row.get("reasoning_content"),
        ))
    return messages


def _persist_child(conn: sqlite3.Connection, state: _ChildState) -> None:
    now = _now()
    usage = {
        "input_tokens": state.input_tokens,
        "output_tokens": state.output_tokens,
        "cached_tokens": state.cached_tokens,
        "first_token_ms": state.first_token_ms,
    }
    conn.execute(
        """
        INSERT INTO subagent_runs
          (delegation_id, tenant_id, thread_id, parent_turn_id, parent_run_id,
           parent_call_id, parent_args_json, agent_id, agent_name, child_model,
           task, parent_user, messages_json, pending_json, usage_json,
           tools_json, rounds, approval_id, status, ticket_id,
           capabilities_hash, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(delegation_id) DO UPDATE SET
          messages_json = excluded.messages_json,
          pending_json = excluded.pending_json,
          usage_json = excluded.usage_json,
          tools_json = excluded.tools_json,
          rounds = excluded.rounds,
          approval_id = excluded.approval_id,
          status = excluded.status,
          capabilities_hash = excluded.capabilities_hash,
          updated_at = excluded.updated_at
        """,
        (
            state.delegation_id, state.tenant_id, state.thread_id,
            state.parent_turn_id, state.parent_run_id, state.parent_call_id,
            state.parent_args_json, state.agent_id, state.agent_name,
            state.child_model, state.task, state.parent_user,
            _dump_child_messages(state.messages),
            json.dumps(state.pending, ensure_ascii=False)
            if state.pending is not None else None,
            json.dumps(usage, ensure_ascii=False),
            json.dumps(state.tools_used, ensure_ascii=False),
            state.rounds, state.approval_id, state.status, state.ticket_id,
            state.capabilities_hash, now, now,
        ),
    )
    conn.commit()


def _load_child(row: sqlite3.Row) -> _ChildState:
    usage = json.loads(str(row["usage_json"] or "{}"))
    return _ChildState(
        delegation_id=str(row["delegation_id"]),
        tenant_id=str(row["tenant_id"]),
        thread_id=str(row["thread_id"]),
        parent_turn_id=str(row["parent_turn_id"]),
        parent_run_id=str(row["parent_run_id"]),
        parent_call_id=str(row["parent_call_id"]),
        parent_args_json=str(row["parent_args_json"]),
        agent_id=str(row["agent_id"]),
        agent_name=str(row["agent_name"]),
        child_model=str(row["child_model"]),
        task=str(row["task"]),
        parent_user=str(row["parent_user"]),
        messages=_load_child_messages(str(row["messages_json"])),
        pending=json.loads(str(row["pending_json"]))
        if row["pending_json"] else None,
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        cached_tokens=int(usage.get("cached_tokens") or 0),
        first_token_ms=usage.get("first_token_ms"),
        tools_used=list(json.loads(str(row["tools_json"] or "[]"))),
        rounds=int(row["rounds"] or 0),
        approval_id=row["approval_id"],
        ticket_id=row["ticket_id"],
        capabilities_hash=row["capabilities_hash"],
        status=str(row["status"]),
    )


def _child_tool_specs(
    conn: sqlite3.Connection, *, tenant_id: str, parent_agent_id: str | None,
    workspace: Path | None,
    allowed_tools: frozenset[str] | None = None,
) -> tuple[gateway_types.ToolSpec, ...]:
    if workspace is None:
        return ()
    from polyopus.domains.tools import service as tools_svc

    if allowed_tools is None:
        allowed_tools = frozenset(
            key for key in ("fs.read", "fs.write")
            if tools_svc.effective_enabled(
                conn, tenant_id=tenant_id, agent_id=parent_agent_id,
                tool_key=key,
            )
        )
    # Child subagents run only workspace tools; skill.read needs the parent
    # turn's skill allowlist and is intentionally not exposed to children.
    return tuple(
        GATEWAY_SPECS[key]
        for key in sorted(GATEWAY_SPECS)
        if key in allowed_tools and key != "skill.read"
    )


def _live_parent_tools(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str | None,
) -> frozenset[str]:
    from polyopus.domains.tools import service as tools_svc

    return frozenset(
        key for key in GATEWAY_SPECS
        if tools_svc.effective_enabled(
            conn, tenant_id=tenant_id, agent_id=agent_id, tool_key=key,
        )
    )


def _child_allowed_tools(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    parent_agent_id: str | None,
    child_agent_id: str,
) -> frozenset[str]:
    """parent snapshot tools ∩ the child profile (CAP-15b)."""
    from polyopus.config import load_settings
    from polyopus.domains.subagents import service as subagents_service

    snapshot = load_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        enabled=load_settings().capability_snapshot_read,
    )
    parent_tools = (
        snapshot.tools if snapshot.tools is not None
        else _live_parent_tools(
            conn, tenant_id=tenant_id, agent_id=parent_agent_id,
        )
    )
    frozen = (snapshot.subagent_specs or {}).get(child_agent_id)
    if frozen is not None:
        profile = parse_profile(frozen.get("capabilities"))
    else:
        try:
            row = subagents_service.get_subagent(
                conn, tenant_id=tenant_id, agent_id=parent_agent_id or "",
                subagent_id=child_agent_id,
            )
        except AppError:
            return frozenset(child_tools(parent_tools, parse_profile(None)))
        profile = parse_profile(row.get("capabilities"))
    return frozenset(child_tools(parent_tools, profile))


def _child_gate(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    parent_agent_id: str | None,
    session: dict[str, object],
    ticket_id: str | None,
    cfg: EngineConfig,
    internal: str,
    args: dict[str, object],
    workspace: Path | None = None,
) -> Decision:
    from polyopus.domains.policy import service as policy_service
    from polyopus.domains.tools import service as tools_svc

    rules = (
        list(cfg.policy_rules) if cfg.policy_rules
        else list(policy_service.resolve_rules(conn, tenant_id)[0])
    )
    auto_tools, auto_max = _auto_approve_of(conn, tenant_id, ticket_id)
    session_approved = session.get("approvedTools")
    if isinstance(session_approved, list) and session_approved:
        auto_tools = tuple(dict.fromkeys(
            (*auto_tools, *(str(item) for item in session_approved))
        ))
        auto_max = "high"
    if str(session.get("approvalPolicy") or "ask") == "auto":
        auto_tools = ("fs.read", "fs.write")
        auto_max = "high"
    engine = PolicyEngine(
        rules, auto_approve=auto_tools, auto_approve_max_risk=auto_max,
        **_security_options(conn, tenant_id),
    )
    spec = POLICY_SPECS[internal]
    decision = _security_decision(
        conn, tenant_id, engine.evaluate(spec, args),
        internal=internal, args=args, workspace=workspace,
    )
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
        and internal != SUBAGENT_TOOL  # governed by session selection, not the registry
        and not tools_svc.effective_enabled(
            conn, tenant_id=tenant_id, agent_id=parent_agent_id,
            tool_key=internal,
        )
    ):
        decision = Decision("deny", decision.matched, "tool_disabled")
    return decision


def _execute_child_tool(
    conn: sqlite3.Connection,
    store: EventStore,
    state: _ChildState,
    *,
    call: dict[str, object],
    internal: str,
    arguments_json: str,
    risk: str,
    workspace: Path | None,
) -> str:
    call_id = str(call.get("call_id") or "")
    display = f"子智能体 · {internal}"
    store.append(
        state.thread_id,
        "tool.started",
        {
            "tool_call_id": call_id,
            "name": display,
            "tool_key": internal,
            "source": "subagent",
            "risk": risk,
            "args_digest": str(len(arguments_json)),
            "args_preview": _redact_args_preview(
                conn, state.tenant_id, arguments_json,
            ),
        },
        tenant_id=state.tenant_id,
        turn_id=state.parent_turn_id, run_id=state.parent_run_id,
    )
    try:
        if workspace is None and internal != "web.search":
            raise ToolError("TOOL_WORKSPACE", "工作区未配置，无法执行内置工具")
        result = dispatch(
            internal, workspace or Path("."), arguments_json,
            conn=conn, tenant_id=state.tenant_id,
        )
        output = result.output
        if internal == "fs.write":
            rel_path = str(output.get("path") or "")
            if rel_path:
                assert workspace is not None
                _record_file_artifact(
                    conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
                    turn_id=state.parent_turn_id, run_id=state.parent_run_id,
                    workspace=workspace, rel_path=rel_path,
                )
                from polyopus.config import load_settings
                from polyopus.domains.storage import scope as storage_scope

                storage_scope.sync_path_for_thread(
                    conn, settings=load_settings(), tenant_id=state.tenant_id,
                    thread_id=state.thread_id, rel=rel_path,
                )
        from polyopus.domains.security import service as security_service

        output, redaction_mode = security_service.redact_tool_output(
            conn, state.tenant_id, output,
        )
        if redaction_mode == "block":
            raise ToolError(
                "SENSITIVE_BLOCKED", "工具输出包含疑似 API Key，已阻断",
            )
        output_json = json.dumps(output, ensure_ascii=False)
        store.append(
            state.thread_id,
            "tool.completed",
            {"tool_call_id": call_id, "output": output, "source": "subagent"},
            tenant_id=state.tenant_id,
            turn_id=state.parent_turn_id, run_id=state.parent_run_id,
        )
        if internal not in state.tools_used:
            state.tools_used.append(internal)
        return output_json
    except (ToolError, AppError, OSError, RuntimeError) as exc:
        code = exc.code if isinstance(exc, (ToolError, AppError)) else "TOOL_FAILED"
        output_json = json.dumps(
            {"error": code, "message": str(exc)}, ensure_ascii=False
        )
        store.append(
            state.thread_id,
            "tool.failed",
            {
                "tool_call_id": call_id,
                "code": code,
                "message": str(exc),
                "retryable": False,
                "source": "subagent",
            },
            tenant_id=state.tenant_id,
            turn_id=state.parent_turn_id, run_id=state.parent_run_id,
        )
        return output_json


def _pause_child(
    conn: sqlite3.Connection,
    store: EventStore,
    state: _ChildState,
    *,
    call: dict[str, object],
    internal: str,
    arguments_json: str,
    risk: str,
) -> None:
    approval_id, _ = attention.request(
        conn, store,
        tenant_id=state.tenant_id, thread_id=state.thread_id,
        turn_id=state.parent_turn_id, run_id=state.parent_run_id,
        step_idx=state.rounds,
        ticket_id=state.ticket_id,
        req=attention.ApprovalRequest(
            tool=internal,
            tool_label=f"子智能体 · {internal}",
            source="subagent",
            args_preview=arguments_json[:200],
            risk=risk,
            summary=f"子智能体「{state.agent_name}」请求执行 {internal}",
            args_json=arguments_json,
            reasoning="",
        ),
    )
    state.approval_id = approval_id
    state.status = "waiting_approval"
    _persist_child(conn, state)
    _set_turn_status(conn, state.parent_turn_id, "waiting_approval")
    conn.execute(
        "UPDATE runs SET status = 'waiting' WHERE run_id = ?",
        (state.parent_run_id,),
    )
    lease.release(conn, state.parent_run_id, state.owner)
    conn.commit()
    store.append(
        state.thread_id,
        "subagent.waiting",
        {
            "tool_call_id": call.get("call_id"),
            "agent_id": state.agent_id,
            "agent_name": state.agent_name,
            "tool": internal,
            "approval_id": approval_id,
        },
        tenant_id=state.tenant_id,
        turn_id=state.parent_turn_id, run_id=state.parent_run_id,
    )


def _deny_child_tool(
    conn: sqlite3.Connection,
    store: EventStore,
    state: _ChildState,
    *,
    call: dict[str, object],
    internal: str,
    arguments_json: str,
    code: str,
    message: str,
) -> str:
    return _refuse_call(
        conn, store,
        call_id=str(call.get("call_id") or ""),
        internal=internal, code=code, message=message, risk="high",
        run_id=state.parent_run_id, thread_id=state.thread_id,
        turn_id=state.parent_turn_id, tenant_id=state.tenant_id,
        tool_round=state.rounds, arguments_json=arguments_json,
        display_name=f"子智能体 · {internal}", source="subagent",
    )


async def _process_child_pending(
    conn: sqlite3.Connection,
    store: EventStore,
    state: _ChildState,
    *,
    session: dict[str, object],
    parent_agent_id: str | None,
    workspace: Path | None,
    cfg: EngineConfig,
    decision: str | None = None,
) -> bool:
    """Process queued child tool calls; True means the child paused for approval."""
    pending = state.pending or {}
    calls = pending.get("calls") if isinstance(pending, dict) else None
    if not isinstance(calls, list) or not calls:
        state.pending = None
        return False
    index = int(str(pending.get("index") or 0))
    while index < len(calls):
        call = calls[index] if isinstance(calls[index], dict) else {}
        internal = internal_name(str(call.get("name") or ""))
        arguments_json = str(call.get("arguments_json") or "{}")
        args = _args_of(arguments_json)
        if decision is not None:
            if decision in ("approved", "approved_session"):
                verdict = _child_gate(
                    conn, tenant_id=state.tenant_id,
                    parent_agent_id=parent_agent_id, session=session,
                    ticket_id=state.ticket_id, cfg=cfg,
                    internal=internal, args=args, workspace=workspace,
                )
                if verdict.effect == "deny":
                    output_json = _deny_child_tool(
                        conn, store, state, call=call, internal=internal,
                        arguments_json=arguments_json,
                        code="policy_denied",
                        message=f"规则变更后拒绝：{verdict.reason}",
                    )
                else:
                    output_json = _execute_child_tool(
                        conn, store, state, call=call, internal=internal,
                        arguments_json=arguments_json,
                        risk=str(POLICY_SPECS[internal].risk),
                        workspace=workspace,
                    )
            else:
                output_json = _deny_child_tool(
                    conn, store, state, call=call, internal=internal,
                    arguments_json=arguments_json,
                    code="approval_denied", message="用户拒绝了该操作",
                )
            decision = None
        else:
            verdict = _child_gate(
                conn, tenant_id=state.tenant_id,
                parent_agent_id=parent_agent_id, session=session,
                ticket_id=state.ticket_id, cfg=cfg,
                internal=internal, args=args, workspace=workspace,
            )
            if verdict.effect == "ask":
                state.pending = {"calls": calls, "index": index}
                _pause_child(
                    conn, store, state, call=call, internal=internal,
                    arguments_json=arguments_json,
                    risk=str(POLICY_SPECS[internal].risk),
                )
                return True
            if verdict.effect == "deny":
                output_json = _deny_child_tool(
                    conn, store, state, call=call, internal=internal,
                    arguments_json=arguments_json,
                    code="policy_denied", message=verdict.reason,
                )
            else:
                output_json = _execute_child_tool(
                    conn, store, state, call=call, internal=internal,
                    arguments_json=arguments_json,
                    risk=str(POLICY_SPECS[internal].risk),
                    workspace=workspace,
                )
        state.messages.append(gateway_types.ChatMessage(
            role="tool",
            content=output_json[:4000],
            tool_call_id=str(call.get("call_id") or ""),
        ))
        index += 1
        state.pending = {"calls": calls, "index": index}
    state.pending = None
    return False


async def _drive_child(
    conn: sqlite3.Connection,
    store: EventStore,
    state: _ChildState,
    *,
    gateway: gateway_types.ModelGateway,
    tools: tuple[gateway_types.ToolSpec, ...],
    session: dict[str, object],
    parent_agent_id: str | None,
    workspace: Path | None,
    cfg: EngineConfig,
    decision: str | None = None,
) -> dict[str, object] | None:
    """Run or resume the child loop; None means it paused for an approval."""
    final_text = ""
    while state.rounds <= cfg.subagent_max_rounds:
        if state.pending:
            paused = await _process_child_pending(
                conn, store, state,
                session=session, parent_agent_id=parent_agent_id,
                workspace=workspace, cfg=cfg, decision=decision,
            )
            decision = None
            if paused:
                return None
            continue
        state.rounds += 1
        request = gateway_types.ModelRequest(
            model=state.child_model,
            messages=tuple(state.messages),
            max_output_tokens=2048,
            tools=tools,
            tenant_id=state.tenant_id,
        )
        text, reasoning, calls, in_tok, out_tok, cache_tok, first = (
            await _collect_child_round(
                gateway, request,
                conn=conn, parent_turn_id=state.parent_turn_id,
            )
        )
        state.input_tokens += in_tok
        state.output_tokens += out_tok
        state.cached_tokens += cache_tok
        if state.first_token_ms is None and first is not None:
            state.first_token_ms = first
        if not calls:
            final_text = text
            break
        state.messages.append(gateway_types.ChatMessage(
            role="assistant",
            content=text,
            reasoning_content=reasoning or None,
            # The tool result is keyed by the SAME id we put on the assistant
            # tool call; providers reject a tool message that answers an id the
            # assistant never emitted (`_sub` namespacing avoids parent clashes).
            tool_calls=tuple(
                gateway_types.ToolCallMessagePart(
                    id=f"{state.parent_call_id}_sub{state.rounds}_{index}",
                    name=call.name,
                    arguments_json=call.arguments_json,
                )
                for index, call in enumerate(calls)
            ),
        ))
        state.pending = {
            "calls": [
                {
                    "call_id": (
                        f"{state.parent_call_id}_sub{state.rounds}_{index}"
                    ),
                    "name": call.name,
                    "arguments_json": call.arguments_json,
                }
                for index, call in enumerate(calls)
            ],
            "index": 0,
        }
        paused = await _process_child_pending(
            conn, store, state,
            session=session, parent_agent_id=parent_agent_id,
            workspace=workspace, cfg=cfg,
        )
        if paused:
            return None
    if not final_text.strip():
        final_text = "（子智能体没有返回文本）"
    state.status = "completed"
    _persist_child(conn, state)
    usage = {
        "input_tokens": state.input_tokens,
        "output_tokens": state.output_tokens,
        "cached_tokens": state.cached_tokens,
        "model": state.child_model,
    }
    _record_usage(
        conn, store,
        tenant_id=state.tenant_id, thread_id=state.thread_id,
        turn_id=state.parent_turn_id, model=state.child_model,
        input_tokens=state.input_tokens, output_tokens=state.output_tokens,
        cached_tokens=state.cached_tokens,
        cached_write_tokens=state.cached_write_tokens,
        first_token_ms=state.first_token_ms,
        agent_id=_agent_of(conn, state.thread_id),
        subagent_id=state.agent_id,
        delegation_id=state.delegation_id,
    )
    result: dict[str, object] = {
        "agentId": state.agent_id,
        "agentName": state.agent_name,
        "summary": final_text[:6000],
        "rounds": state.rounds,
        "tools": state.tools_used,
        "usage": usage,
    }
    store.append(
        state.thread_id,
        "subagent.completed",
        {
            "tool_call_id": state.parent_call_id,
            "agent_id": state.agent_id,
            "agent_name": state.agent_name,
            "summary": final_text[:1000],
            "usage": usage,
            "tools": state.tools_used,
            "rounds": state.rounds,
        },
        tenant_id=state.tenant_id,
        turn_id=state.parent_turn_id, run_id=state.parent_run_id,
    )
    return result


async def _delegate_to_subagent(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    parent_turn_id: str,
    run_id: str,
    call_id: str,
    owner: str,
    parent_agent_id: str | None,
    arguments_json: str,
    parent_user: str,
    workspace: Path | None,
    registry: agents_registry.Registry,
    cfg: EngineConfig,
    ticket_id: str | None = None,
) -> dict[str, object]:
    """Start a delegated child; may raise _DelegationPaused."""
    args = _args_of(arguments_json)
    agent_id = str(args.get("agent_id") or "").strip()
    task = str(args.get("task") or "").strip()
    if not agent_id or not task:
        raise ToolError("TOOL_ARGS_INVALID", "agent_id and task are required")

    session = _thread_settings(conn, thread_id)
    selected = session.get("subagentIds")
    if not isinstance(selected, list) or agent_id not in {str(item) for item in selected}:
        raise ToolError("SUBAGENT_NOT_SELECTED", "该子智能体未被本会话选中")
    if not parent_agent_id:
        raise ToolError("SUBAGENT_NOT_SELECTED", "当前会话没有绑定专家")

    from polyopus.config import load_settings
    from polyopus.domains.agents import service as agents_service
    from polyopus.domains.subagents import service as subagents_service

    snapshot = load_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        enabled=load_settings().capability_snapshot_read,
    )
    frozen = (snapshot.subagent_specs or {}).get(agent_id)
    if frozen is not None:
        subagent = {
            "name": str(frozen.get("name") or agent_id),
            "instructions": str(frozen.get("instructions") or ""),
            "model": frozen.get("model"),
        }
    else:
        try:
            subagent = subagents_service.get_subagent(
                conn, tenant_id=tenant_id, agent_id=parent_agent_id,
                subagent_id=agent_id,
            )
        except AppError as exc:
            raise ToolError(
                "SUBAGENT_NOT_FOUND", "子智能体不存在或不属于当前专家",
            ) from exc

    child_model = str(subagent.get("model") or "").strip() or None
    if not child_model:
        try:
            parent = agents_service.get_agent(
                conn, tenant_id=tenant_id, agent_id=parent_agent_id,
            )
            child_model = str(parent.get("model") or "").strip() or None
        except AppError:
            child_model = None
    resolved = registry.resolve(child_model)
    gateway: gateway_types.ModelGateway
    if cfg.subagent_model is not None:
        gateway = cfg.subagent_model
    elif resolved.fake:
        gateway = FakeModel(
            chunk_words=cfg.chunk_words, delay_seconds=cfg.delay_seconds
        )
    else:
        gateway = resolved.gateway

    allowed_tools = _child_allowed_tools(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        parent_agent_id=parent_agent_id, child_agent_id=agent_id,
    )
    tools = _child_tool_specs(
        conn, tenant_id=tenant_id, parent_agent_id=parent_agent_id,
        workspace=workspace, allowed_tools=allowed_tools,
    )
    read_line = "可读取工作区文件（fs.read）" if "fs.read" in allowed_tools else ""
    write_line = (
        "写入文件（fs.write）需要主会话人工批准，被拒绝时不要重复尝试。"
        if "fs.write" in allowed_tools else ""
    )
    child_prompt = str(subagent.get("instructions") or "").strip()
    system_prompt = (
        f"你是子智能体「{subagent['name']}」。\n{child_prompt}\n\n"
        "你只负责完成主智能体交办的子任务。"
        f"{read_line}{write_line}"
        "不能调用其他子智能体。完成后用简洁中文返回：结论、依据（文件路径/行号）、"
        "未解决项。不要寒暄。"
    )
    context = parent_user.strip()
    user_content = (
        f"主任务：{context[:2000]}\n\n子任务：{task}"
        if context else f"子任务：{task}"
    )
    child_capabilities_hash = capabilities_hash(manifest_for_snapshot(
        conn, tenant_id=tenant_id, snapshot=snapshot, settings=session,
        workspace_root=workspace,
    ))
    state = _ChildState(
        delegation_id="sg_" + secrets.token_hex(8),
        tenant_id=tenant_id,
        thread_id=thread_id,
        parent_turn_id=parent_turn_id,
        parent_run_id=run_id,
        parent_call_id=call_id,
        parent_args_json=arguments_json,
        agent_id=agent_id,
        agent_name=str(subagent["name"]),
        child_model=resolved.model,
        task=task,
        parent_user=parent_user,
        messages=[
            gateway_types.ChatMessage(role="system", content=system_prompt),
            gateway_types.ChatMessage(role="user", content=user_content),
        ],
        owner=owner,
        ticket_id=ticket_id,
        capabilities_hash=child_capabilities_hash,
    )
    store.append(
        thread_id,
        "subagent.started",
        {
            "tool_call_id": call_id,
            "agent_id": agent_id,
            "subagent_id": agent_id,
            "agent_name": str(subagent["name"]),
            "task": task[:500],
            "model": resolved.model,
        },
        tenant_id=tenant_id, turn_id=parent_turn_id, run_id=run_id,
    )
    result = await _drive_child(
        conn, store, state,
        gateway=gateway, tools=tools, session=session,
        parent_agent_id=parent_agent_id, workspace=workspace, cfg=cfg,
    )
    if result is None:
        raise _DelegationPaused
    return result


def _resume_child_delegation(
    conn: sqlite3.Connection,
    store: EventStore,
    row: sqlite3.Row,
    *,
    decision: str,
    owner: str,
    registry: agents_registry.Registry,
    cfg: EngineConfig,
) -> dict[str, object] | None:
    """Continue a parked child; None means it paused again."""
    import asyncio

    state = _load_child(row)
    state.owner = owner
    state.approval_id = None
    state.status = "running"
    session = _thread_settings(conn, state.thread_id)
    resolved = registry.resolve(state.child_model)
    gateway: gateway_types.ModelGateway
    if cfg.subagent_model is not None:
        gateway = cfg.subagent_model
    elif resolved.fake:
        gateway = FakeModel(
            chunk_words=cfg.chunk_words, delay_seconds=cfg.delay_seconds
        )
    else:
        gateway = resolved.gateway
    workspace = cfg.workspace or _workspace_default()
    parent_agent_id = _agent_of(conn, state.thread_id)
    allowed_tools = _child_allowed_tools(
        conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
        parent_agent_id=parent_agent_id, child_agent_id=state.agent_id,
    )
    tools = _child_tool_specs(
        conn, tenant_id=state.tenant_id,
        parent_agent_id=parent_agent_id,
        workspace=workspace,
        allowed_tools=allowed_tools,
    )
    return asyncio.run(_drive_child(
        conn, store, state,
        gateway=gateway, tools=tools, session=session,
        parent_agent_id=parent_agent_id,
        workspace=workspace, cfg=cfg, decision=decision,
    ))


async def _execute_delegation(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    call_id: str,
    tool_round: int,
    arguments_json: str,
    parent_user: str,
    parent_agent_id: str | None,
    workspace: Path | None,
    registry: agents_registry.Registry,
    cfg: EngineConfig,
    owner: str = "engine",
    ticket_id: str | None = None,
) -> tuple[str, bool]:
    """Wrap a delegation with tool.started/completed events + a steps row."""
    args = _args_of(arguments_json)
    agent_id = str(args.get("agent_id") or "").strip()
    row = conn.execute(
        "SELECT name FROM subagents WHERE tenant_id = ? AND agent_id = ?"
        " AND subagent_id = ?",
        (tenant_id, parent_agent_id or "", agent_id),
    ).fetchone()
    display = f"子智能体 · {row[0]}" if row is not None else "子智能体"
    store.append(
        thread_id,
        "tool.started",
        {
            "tool_call_id": call_id,
            "name": display,
            "tool_key": SUBAGENT_TOOL,
            "source": "builtin",
            "risk": "low",
            "args_digest": str(len(arguments_json)),
            "args_preview": arguments_json[:200],
        },
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    started = _now()
    try:
        output = await _delegate_to_subagent(
            conn, store,
            tenant_id=tenant_id, thread_id=thread_id,
            parent_turn_id=turn_id, run_id=run_id, call_id=call_id,
            owner=owner, ticket_id=ticket_id,
            parent_agent_id=parent_agent_id,
            arguments_json=arguments_json, parent_user=parent_user,
            workspace=workspace, registry=registry, cfg=cfg,
        )
        output_json = json.dumps(output, ensure_ascii=False)
        store.append(
            thread_id,
            "tool.completed",
            {"tool_call_id": call_id, "output": output, "source": "builtin"},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        ok = True
    except _Cancelled:
        row = conn.execute(
            "SELECT name FROM subagents WHERE tenant_id = ? AND agent_id = ?"
            " AND subagent_id = ?",
            (tenant_id, parent_agent_id or "", agent_id),
        ).fetchone()
        store.append(
            thread_id,
            "subagent.cancelled",
            {
                "tool_call_id": call_id,
                "agent_id": agent_id,
                "agent_name": str(row[0]) if row is not None else agent_id,
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        store.append(
            thread_id,
            "tool.failed",
            {"tool_call_id": call_id, "code": "cancelled",
             "message": "父任务已取消，子智能体停止", "retryable": False,
             "source": "builtin"},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        raise
    except (ToolError, AppError, OSError, RuntimeError) as exc:
        code = exc.code if isinstance(exc, (ToolError, AppError)) else "SUBAGENT_FAILED"
        message = str(exc)
        output_json = json.dumps(
            {"error": code, "message": message}, ensure_ascii=False
        )
        store.append(
            thread_id,
            "tool.failed",
            {
                "tool_call_id": call_id,
                "code": code,
                "message": message,
                "retryable": False,
                "source": "builtin",
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        store.append(
            thread_id,
            "subagent.failed",
            {"tool_call_id": call_id, "agent_id": agent_id,
             "code": code, "message": message},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        ok = False
    conn.execute(
        """
        INSERT OR REPLACE INTO steps
          (tenant_id, step_id, run_id, idx, kind, status, input_json,
           output_json, started_at, finished_at)
        VALUES (?, ?, ?, ?, 'tool', 'completed', ?, ?, ?, ?)
        """,
        (tenant_id, f"st_{run_id}_sub{call_id[-6:]}", run_id, tool_round,
         arguments_json[:500], output_json[:4000], started, _now()),
    )
    conn.commit()
    from polyopus.platform.observability import metrics

    metrics.tool_call(display, "ok" if ok else "failed")
    return output_json, ok



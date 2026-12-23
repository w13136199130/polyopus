"""Subagent delegation flow for a turn (P1-09 extraction from engine.py).

Contains child-turn state, tool allow-listing, approval pause/resume and the
delegation execution wrapper used by the main turn engine.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from pathlib import Path

from polyopus.domains.agents import models as agents_registry
from polyopus.domains.capabilities.manifest import capabilities_hash
from polyopus.domains.capabilities.snapshot import (
    load_snapshot,
    manifest_for_snapshot,
)
from polyopus.domains.security import ai_guard
from polyopus.kernel.models import FakeModel
from polyopus.kernel.models import gateway as gateway_types
from polyopus.kernel.tools import (
    POLICY_SPECS,
    SUBAGENT_TOOL,
    ToolError,
    internal_name,
)
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.workers.delegation_child import (
    _child_allowed_tools as _child_allowed_tools,
)
from polyopus.workers.delegation_child import (
    _child_gate as _child_gate,
)
from polyopus.workers.delegation_child import (
    _child_tool_specs as _child_tool_specs,
)
from polyopus.workers.delegation_child import (
    _ChildState as _ChildState,
)
from polyopus.workers.delegation_child import (
    _deny_child_tool as _deny_child_tool,
)
from polyopus.workers.delegation_child import (
    _dump_child_messages as _dump_child_messages,
)
from polyopus.workers.delegation_child import (
    _execute_child_tool as _execute_child_tool,
)
from polyopus.workers.delegation_child import (
    _live_parent_tools as _live_parent_tools,
)
from polyopus.workers.delegation_child import (
    _load_child as _load_child,
)
from polyopus.workers.delegation_child import (
    _load_child_messages as _load_child_messages,
)
from polyopus.workers.delegation_child import (
    _pause_child as _pause_child,
)
from polyopus.workers.delegation_child import (
    _persist_child as _persist_child,
)
from polyopus.workers.engine_common import (
    EngineConfig,
    _args_of,
    _cancel_requested,
    _Cancelled,
    _DelegationPaused,
    _now,
    _thread_settings,
    _traced_stream,
)
from polyopus.workers.engine_context import (
    _agent_of,
    _record_usage,
    _workspace_default,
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
            content=ai_guard.wrap_untrusted_tool_output(
                output_json[:4000], tool_key=str(call.get("name") or internal),
                source="subagent",
            ),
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
    lease_token: str | None = None,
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
        lease_token=lease_token,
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
    lease_token: str | None = None,
) -> dict[str, object] | None:
    """Continue a parked child; None means it paused again."""
    import asyncio

    state = _load_child(row)
    state.owner = owner
    state.lease_token = lease_token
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
    lease_token: str | None = None,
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
            owner=owner, ticket_id=ticket_id, lease_token=lease_token,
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
    except lease.LeaseLost:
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


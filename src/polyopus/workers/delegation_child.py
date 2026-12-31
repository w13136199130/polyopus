"""Subagent child state and tool-loop helpers (split from delegation.py)."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from polyopus.domains.attention import service as attention
from polyopus.domains.capabilities.snapshot import (
    CapabilitySnapshot,
    load_snapshot,
)
from polyopus.domains.capabilities.subagents import (
    SubagentCapabilityProfile,
    child_tools,
    parse_profile,
)
from polyopus.domains.security import ai_guard
from polyopus.kernel.models import gateway as gateway_types
from polyopus.kernel.tools import (
    GATEWAY_SPECS,
    NON_WORKSPACE_TOOLS,
    POLICY_SPECS,
    SUBAGENT_TOOL,
    Decision,
    PolicyEngine,
    ToolError,
    dispatch,
)
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.workers.engine_common import (
    EngineConfig,
    _now,
    _record_file_artifact,
    _refuse_call,
    _set_turn_status,
)
from polyopus.workers.tool_runtime import (
    _auto_approve_of,
    _redact_args_preview,
    _scope_covers,
    _security_decision,
    _security_options,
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
    lease_token: str | None = None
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
    durable: bool = False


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
        role = cast(
            Literal["system", "user", "assistant", "tool"],
            row.get("role") or "user",
        )
        content = str(row.get("content") or "")
        if role == "tool" and not ai_guard.is_untrusted_wrapped(content):
            content = ai_guard.wrap_untrusted_tool_output(
                content, source="subagent",
            )
        messages.append(gateway_types.ChatMessage(
            role=role,
            content=content,
            tool_calls=calls,
            tool_call_id=row.get("tool_call_id"),
            reasoning_content=row.get("reasoning_content"),
        ))
    return messages


def _persist_child(
    conn: sqlite3.Connection, state: _ChildState, *, commit: bool = True,
) -> None:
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
           capabilities_hash, created_at, updated_at, durable)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(delegation_id) DO UPDATE SET
          messages_json = excluded.messages_json,
          pending_json = excluded.pending_json,
          usage_json = excluded.usage_json,
          tools_json = excluded.tools_json,
          rounds = excluded.rounds,
          approval_id = excluded.approval_id,
          status = excluded.status,
          capabilities_hash = excluded.capabilities_hash,
          durable = excluded.durable,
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
            state.capabilities_hash, now, now, 1 if state.durable else 0,
        ),
    )
    if commit:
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
        durable=bool(row["durable"]) if "durable" in row.keys() else False,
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
        access = tools_svc.tool_enablement(
            conn, tenant_id=tenant_id, agent_id=parent_agent_id,
        )
        allowed_tools = frozenset(
            key for key in ("fs.read", "fs.write")
            if access.enabled(key)
        )
    # Child subagents run only workspace tools; skill.read needs the parent
    # turn's skill allowlist and is intentionally not exposed to children.
    demo_enabled = tools_svc.demo_tools_enabled()
    return tuple(
        GATEWAY_SPECS[key]
        for key in sorted(GATEWAY_SPECS)
        if key in allowed_tools and key != "skill.read"
        and (key != "demo.sleep" or demo_enabled)
    )


def _live_parent_tools(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str | None,
) -> frozenset[str]:
    from polyopus.domains.tools import service as tools_svc

    access = tools_svc.tool_enablement(
        conn, tenant_id=tenant_id, agent_id=agent_id,
    )
    demo_enabled = tools_svc.demo_tools_enabled()
    return frozenset(
        key for key in GATEWAY_SPECS
        if (key != "demo.sleep" or demo_enabled) and access.enabled(key)
    )


def _child_profile(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    parent_agent_id: str | None,
    child_agent_id: str,
    snapshot: CapabilitySnapshot | None = None,
) -> SubagentCapabilityProfile:
    """Frozen (or live) subagent capability profile; corrupt rows use default."""
    from polyopus.config import load_settings
    from polyopus.domains.subagents import service as subagents_service

    cap_snapshot = snapshot
    if cap_snapshot is None:
        cap_snapshot = load_snapshot(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            enabled=load_settings().capability_snapshot_read,
        )
    frozen = (cap_snapshot.subagent_specs or {}).get(child_agent_id)
    if frozen is not None:
        return parse_profile(frozen.get("capabilities"))
    try:
        row = subagents_service.get_subagent(
            conn, tenant_id=tenant_id, agent_id=parent_agent_id or "",
            subagent_id=child_agent_id,
        )
    except AppError:
        return parse_profile(None)
    return parse_profile(row.get("capabilities"))


def _child_allowed_tools(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    parent_agent_id: str | None,
    child_agent_id: str,
    snapshot: CapabilitySnapshot | None = None,
) -> frozenset[str]:
    """parent snapshot tools ∩ the child profile (CAP-15b)."""
    from polyopus.config import load_settings

    if snapshot is None:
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
    profile = _child_profile(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        parent_agent_id=parent_agent_id, child_agent_id=child_agent_id,
        snapshot=snapshot,
    )
    return frozenset(child_tools(parent_tools, profile))


def _child_dispatch_context(
    conn: sqlite3.Connection, state: _ChildState,
) -> tuple[tuple[str, ...] | None, tuple[str, ...], bool]:
    """KB ceiling, memory owners and memory switch for child tool calls."""
    from polyopus.config import load_settings
    from polyopus.domains.capabilities.subagents import child_knowledge
    from polyopus.domains.memory import service as memory_svc
    from polyopus.workers.engine_common import _thread_settings
    from polyopus.workers.engine_context import _effective_kb_ids

    turn_row = conn.execute(
        "SELECT agent_version_id FROM turns WHERE turn_id = ?",
        (state.parent_turn_id,),
    ).fetchone()
    version = (
        str(turn_row[0]) if turn_row is not None and turn_row[0] else None
    )
    snapshot = load_snapshot(
        conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
        enabled=load_settings().capability_snapshot_read,
        version_id=version,
    )
    thread_row = conn.execute(
        "SELECT COALESCE(agent_id, 'agent:default') FROM threads"
        " WHERE thread_id = ?",
        (state.thread_id,),
    ).fetchone()
    thread_agent = (
        str(thread_row[0]) if thread_row is not None and thread_row[0]
        else "agent:default"
    )
    profile = _child_profile(
        conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
        parent_agent_id=thread_agent, child_agent_id=state.agent_id,
        snapshot=snapshot,
    )
    session = _thread_settings(conn, state.thread_id)
    parent_kb_obj = _effective_kb_ids(
        session, snapshot, conn=conn, tenant_id=state.tenant_id,
        thread_id=state.thread_id,
    )
    if isinstance(parent_kb_obj, (list, tuple, set, frozenset)):
        parent_kb: tuple[str, ...] | None = tuple(
            str(item) for item in parent_kb_obj if str(item).strip()
        )
    else:
        parent_kb = None
    if parent_kb is None:
        allowed_kb = profile.knowledge
    else:
        allowed_kb = child_knowledge(parent_kb, profile)
    memory_scope = memory_svc.memory_access(
        conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
        agent_id=thread_agent, ticket_id=state.ticket_id,
    )
    return (
        tuple(allowed_kb) if allowed_kb is not None else None,
        memory_scope.owner_ids,
        memory_scope.enabled,
    )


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
    tool_access: Any = None,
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
        # Keep "auto" identical in the parent and its durable children: relax
        # every ask for tools this child is allowed to call, while explicit
        # policy denies and security ceilings still win. Child tool exposure is
        # enforced separately by the frozen capability profile.
        auto_tools = tuple(dict.fromkeys((
            *POLICY_SPECS.keys(), *GATEWAY_SPECS.keys(), SUBAGENT_TOOL,
        )))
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
    if tool_access is None:
        tool_access = tools_svc.tool_enablement(
            conn, tenant_id=tenant_id, agent_id=parent_agent_id,
        )
    if (
        decision.effect != "deny"
        and internal != SUBAGENT_TOOL  # governed by session selection, not the registry
        and not tool_access.enabled(internal)
    ):
        decision = Decision("deny", decision.matched, "tool_disabled")
    return decision


async def _execute_child_tool_async(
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
    """Run one child inline tool in the bounded pool with ToolSpec timeout."""
    import asyncio

    from polyopus.workers.tool_loop import tool_pool

    spec = GATEWAY_SPECS.get(internal)
    timeout = float(spec.timeout_seconds if spec is not None else 300.0)
    abort = threading.Event()
    loop = asyncio.get_running_loop()
    def run_child() -> str:
        if abort.is_set():
            return json.dumps(
                {"error": "tool.timeout", "message": "tool abandoned"},
                ensure_ascii=False,
            )
        return _execute_child_tool(
            conn, store, state, call=call, internal=internal,
            arguments_json=arguments_json, risk=risk,
            workspace=workspace, cancel_event=abort,
        )

    future = loop.run_in_executor(tool_pool(), run_child)
    try:
        return await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
    except TimeoutError:
        abort.set()
        future.cancel()
        call_id = str(call.get("call_id") or "")
        message = f"tool execution timed out after {timeout:g}s"
        output_json = json.dumps(
            {
                "error": "tool.timeout", "message": message,
                "indeterminate": True, "retryable": False,
            },
            ensure_ascii=False,
        )
        store.append(
            state.thread_id,
            "subagent.tool",
            {
                "tool_call_id": state.parent_call_id,
                "agent_id": state.agent_id,
                "agent_name": state.agent_name,
                "child_call_id": call_id,
                "name": internal,
                "phase": "indeterminate",
                "risk": risk,
                "code": "tool.timeout",
                "message": message[:500],
                "indeterminate": True,
            },
            tenant_id=state.tenant_id,
            turn_id=state.parent_turn_id, run_id=state.parent_run_id,
        )
        store.append(
            state.thread_id,
            "tool.indeterminate",
            {
                "tool_call_id": call_id,
                "code": "tool.timeout",
                "message": message,
                "retryable": False,
                "source": "subagent",
                "indeterminate": True,
            },
            tenant_id=state.tenant_id,
            turn_id=state.parent_turn_id, run_id=state.parent_run_id,
        )
        return output_json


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
    cancel_event: threading.Event | None = None,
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
    def _subagent_tool_event(
        phase: str, *, code: str | None = None, message: str = "",
    ) -> None:
        try:
            payload: dict[str, object] = {
                "tool_call_id": state.parent_call_id,
                "agent_id": state.agent_id,
                "agent_name": state.agent_name,
                "child_call_id": call_id,
                "name": internal,
                "phase": phase,
                "risk": risk,
            }
            if code:
                payload["code"] = code
            if message:
                payload["message"] = message[:500]
            if phase == "started":
                payload["args_preview"] = arguments_json[:300]
            store.append(
                state.thread_id, "subagent.tool", payload,
                tenant_id=state.tenant_id,
                turn_id=state.parent_turn_id, run_id=state.parent_run_id,
            )
        except Exception:  # noqa: BLE001
            pass

    _subagent_tool_event("started")
    try:
        if workspace is None and internal not in NON_WORKSPACE_TOOLS:
            raise ToolError("TOOL_WORKSPACE", "工作区未配置，无法执行内置工具")
        if internal in ("fs.write", "fs.edit"):
            from polyopus.domains.storage import barrier as storage_barrier

            storage_barrier.assert_writes_allowed(
                conn, tenant_id=state.tenant_id,
            )
        allowed_kb_ids, memory_owner_ids, memory_enabled = _child_dispatch_context(
            conn, state,
        )
        result = dispatch(
            internal, workspace or Path("."), arguments_json,
            conn=conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
            agent_id=state.agent_id,
            allowed_kb_ids=allowed_kb_ids,
            memory_owner_ids=memory_owner_ids,
            memory_enabled=memory_enabled,
        )
        output = result.output
        if cancel_event is not None and cancel_event.is_set():
            return json.dumps(
                {"error": "tool.timeout", "message": "tool abandoned"},
                ensure_ascii=False,
            )
        if internal in ("fs.write", "fs.edit"):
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
        original_json = output_json
        offload_meta: dict[str, object] | None = None
        if internal != "artifact.read":
            try:
                from polyopus.config import load_settings
                from polyopus.domains.conversations import offload as output_offload

                offload_workspace = workspace or Path(load_settings().workspace_dir)
                output_json, offload_meta = output_offload.maybe_offload_tool_output(
                    conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
                    turn_id=state.parent_turn_id, run_id=state.parent_run_id,
                    tool_key=internal, workspace=offload_workspace,
                    output_json=output_json,
                )
            except Exception:  # noqa: BLE001 - offload is best effort
                try:
                    from polyopus.domains.conversations import offload as output_offload

                    if output_offload.should_offload(original_json)[0]:
                        output_json = output_offload.cleared_output_summary(
                            tool_key=internal, output_json=original_json,
                            reason="offload_error",
                        )
                except Exception:  # noqa: BLE001 - never break the tool result
                    pass
                offload_meta = None
        if cancel_event is not None and cancel_event.is_set():
            return json.dumps(
                {"error": "tool.timeout", "message": "tool abandoned"},
                ensure_ascii=False,
            )
        event_output: object = (
            json.loads(output_json)
            if offload_meta is not None or output_json != original_json
            else output
        )
        completed_payload: dict[str, object] = {
            "tool_call_id": call_id, "output": event_output,
            "source": "subagent",
        }
        if offload_meta is not None:
            completed_payload["artifacts"] = [offload_meta]
        store.append(
            state.thread_id,
            "tool.completed",
            completed_payload,
            tenant_id=state.tenant_id,
            turn_id=state.parent_turn_id, run_id=state.parent_run_id,
        )
        if offload_meta is not None:
            store.append(
                state.thread_id,
                "artifact.created",
                {
                    "artifact_id": str(offload_meta["artifactId"]),
                    "kind": str(offload_meta["kind"]),
                    "mime": str(offload_meta.get("mime") or "text/plain"),
                    "size": int(str(offload_meta.get("size") or 0)),
                    "ref": str(offload_meta["ref"]),
                },
                tenant_id=state.tenant_id,
                turn_id=state.parent_turn_id, run_id=state.parent_run_id,
            )
        if internal not in state.tools_used:
            state.tools_used.append(internal)
        _subagent_tool_event("completed")
        return output_json
    except (ToolError, AppError, OSError, RuntimeError) as exc:
        code = exc.code if isinstance(exc, (ToolError, AppError)) else "TOOL_FAILED"
        message = ai_guard.redact_output_text(str(exc))
        output_json = json.dumps(
            {"error": code, "message": message}, ensure_ascii=False
        )
        if cancel_event is not None and cancel_event.is_set():
            return output_json
        _subagent_tool_event("failed", code=code, message=message)
        store.append(
            state.thread_id,
            "tool.failed",
            {
                "tool_call_id": call_id,
                "code": code,
                "message": message,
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
            call_id=str(call.get("call_id") or ""),
            reasoning="",
        ),
    )
    state.approval_id = approval_id
    state.status = "waiting_approval"
    _persist_child(conn, state)
    if not state.durable:
        _set_turn_status(conn, state.parent_turn_id, "waiting_approval")
        conn.execute(
            "UPDATE runs SET status = 'waiting' WHERE run_id = ?",
            (state.parent_run_id,),
        )
        lease.release(
            conn, state.parent_run_id, state.owner, token=state.lease_token,
        )
        lease.stop_heartbeat(state.parent_run_id, state.lease_token)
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

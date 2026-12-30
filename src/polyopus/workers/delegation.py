"""Subagent delegation flow for a turn (P1-09 extraction from engine.py).

Contains child-turn state, tool allow-listing, approval pause/resume and the
delegation execution wrapper used by the main turn engine.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from polyopus.domains.agents import models as agents_registry
from polyopus.domains.capabilities.manifest import capabilities_hash
from polyopus.domains.capabilities.snapshot import (
    load_snapshot,
    manifest_for_snapshot,
)
from polyopus.domains.conversations import context_manifest as context_manifest_svc
from polyopus.domains.conversations import runs as runs_svc
from polyopus.domains.security import ai_guard
from polyopus.kernel.models import FakeModel
from polyopus.kernel.models import gateway as gateway_types
from polyopus.kernel.tools import (
    POLICY_SPECS,
    SUBAGENT_TOOL,
    ToolError,
    internal_name,
)
from polyopus.platform.db.tx import transaction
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
    _child_profile,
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
    _execute_child_tool_async as _execute_child_tool_async,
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
    _with_system_briefing,
)
from polyopus.workers.engine_context import (
    _agent_of,
    _record_usage,
    _workspace_default,
)


def _settle_child_failure(
    conn: sqlite3.Connection,
    store: EventStore,
    state: _ChildState,
    *,
    status: str = "failed",
    code: str = "SUBAGENT_FAILED",
    message: str = "",
) -> None:
    """Persist a terminal child status and settle accumulated usage."""
    state.status = status
    _persist_child(conn, state)
    from polyopus.platform.observability import metrics

    metrics.subagent_run(status)


def _reserve_child_run(
    conn: sqlite3.Connection,
    state: _ChildState,
    *,
    parent_limit: int,
    tenant_limit: int,
    status: str = "running",
) -> None:
    """Atomically admission-check and persist the child as running.

    The row is committed before the first model await, so the quota seen by
    another worker includes a child that is currently blocked in its model
    call. PostgreSQL takes a tenant-scoped transaction advisory lock; SQLite
    relies on the BEGIN IMMEDIATE transaction lock.
    """
    from polyopus.platform.db.dialect import POSTGRESQL, dialect_of_connection

    with transaction(conn):
        if dialect_of_connection(conn) == POSTGRESQL:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(?))",
                (f"subagents:{state.tenant_id}",),
            )
        _check_child_quota(
            conn, tenant_id=state.tenant_id,
            parent_turn_id=state.parent_turn_id,
            parent_limit=parent_limit, tenant_limit=tenant_limit,
        )
        state.status = status
        _persist_child(conn, state, commit=False)


def _check_child_quota(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    parent_turn_id: str,
    parent_limit: int,
    tenant_limit: int,
) -> None:
    if parent_limit:
        active_parent = int(conn.execute(
            "SELECT COUNT(*) FROM subagent_runs WHERE tenant_id = ?"
            " AND parent_turn_id = ?"
            " AND status IN ('queued', 'running', 'waiting_approval')",
            (tenant_id, parent_turn_id),
        ).fetchone()[0])
        if active_parent >= parent_limit:
            raise ToolError(
                "SUBAGENT_CONCURRENCY_LIMIT",
                f"同一轮最多并行 {parent_limit} 个子智能体，请等待现有子任务结束",
            )
    if tenant_limit:
        active_tenant = int(conn.execute(
            "SELECT COUNT(*) FROM subagent_runs WHERE tenant_id = ?"
            " AND status IN ('queued', 'running', 'waiting_approval')",
            (tenant_id,),
        ).fetchone()[0])
        if active_tenant >= tenant_limit:
            raise ToolError(
                "SUBAGENT_CONCURRENCY_LIMIT",
                f"租户子智能体并发已达上限（{tenant_limit}），请稍后重试",
            )


async def _collect_child_round(
    gateway: gateway_types.ModelGateway,
    request: gateway_types.ModelRequest,
    state: _ChildState,
    *,
    conn: sqlite3.Connection | None = None,
    store: EventStore | None = None,
    parent_turn_id: str | None = None,
    provider_id: str | None = None,
    max_tokens: int | None = None,
    deadline: float | None = None,
) -> tuple[str, str, list[gateway_types.ToolCallDelta], int | None]:
    """Consume one child model round without touching the parent message stream.

    The child's text is returned to the parent as a tool result, so it must not
    emit `message.delta` events on the parent turn. Usage deltas are accumulated
    onto ``state`` as they arrive so a timeout/cancel still settles tokens.
    """
    text: list[str] = []
    reasoning: list[str] = []
    calls: list[gateway_types.ToolCallDelta] = []
    first_token_ms: int | None = None
    started = time.monotonic()
    seen = 0
    finish_reason = ""
    attempt_status = "failed"
    round_input = 0
    round_output = 0
    round_cached = 0
    round_cache_write = 0

    def record_attempt() -> None:
        if conn is None or store is None or not parent_turn_id:
            return
        try:
            effective_model = str(
                getattr(gateway, "last_model", "") or state.child_model,
            )
            effective_provider = str(
                getattr(gateway, "last_provider_id", "") or provider_id or "",
            )
            caps_used = None
            try:
                caps_used = gateway.capabilities(effective_model)
            except Exception:  # noqa: BLE001 - custom test gateways
                caps_used = None
            caps_json = (
                json.dumps(asdict(caps_used), ensure_ascii=False, default=str)
                if caps_used is not None else ""
            )
            _record_usage(
                conn, store,
                tenant_id=state.tenant_id, thread_id=state.thread_id,
                turn_id=parent_turn_id, run_id=state.parent_run_id,
                model=effective_model, provider=effective_provider,
                requested_model=request.model,
                input_tokens=round_input, output_tokens=round_output,
                cached_tokens=round_cached,
                cached_write_tokens=round_cache_write,
                first_token_ms=first_token_ms,
                agent_id=_agent_of(conn, state.thread_id),
                subagent_id=state.agent_id, delegation_id=state.delegation_id,
                round=state.rounds, attempt=1,
                finish_reason=finish_reason or "error",
                attempt_status=attempt_status, caps_json=caps_json,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        except Exception:  # noqa: BLE001 - usage must not hide child failure
            pass

    async def consume() -> None:
        nonlocal first_token_ms, seen, finish_reason, round_input, round_output
        nonlocal round_cached, round_cache_write
        async for delta in _traced_stream(
            gateway, request, turn_id=parent_turn_id or "", model=request.model,
        ):
            seen += 1
            if (
                conn is not None and parent_turn_id
                and seen % 2 == 0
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
                round_input += delta.input_tokens
                round_output += delta.output_tokens
                round_cached += delta.cached_tokens
                round_cache_write += delta.cached_write_tokens
                state.input_tokens += delta.input_tokens
                state.output_tokens += delta.output_tokens
                state.cached_tokens += delta.cached_tokens
                if (
                    max_tokens is not None
                    and state.input_tokens + state.output_tokens > max_tokens
                ):
                    raise ToolError(
                        "SUBAGENT_BUDGET_EXCEEDED",
                        f"子智能体 token 预算已用尽（上限 {max_tokens}）",
                    )
            elif isinstance(delta, gateway_types.FinishDelta):
                finish_reason = str(delta.reason)

    try:
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ToolError("SUBAGENT_TIMEOUT", "子智能体执行超时")
            try:
                await asyncio.wait_for(consume(), timeout=remaining)
            except TimeoutError as exc:
                raise ToolError("SUBAGENT_TIMEOUT", "子智能体执行超时") from exc
        else:
            await consume()
        attempt_status = "completed"
        if not finish_reason:
            finish_reason = "tool_calls" if calls else "stop"
        if finish_reason == "length":
            calls = []
    except _Cancelled:
        attempt_status = "cancelled"
        finish_reason = finish_reason or "cancelled"
        raise
    except ToolError:
        attempt_status = "failed"
        finish_reason = finish_reason or "error"
        raise
    except Exception:
        attempt_status = "failed"
        finish_reason = finish_reason or "error"
        raise
    finally:
        record_attempt()
    return "".join(text), "".join(reasoning), calls, first_token_ms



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
    from polyopus.domains.tools import service as tools_svc

    tool_access = tools_svc.tool_enablement(
        conn, tenant_id=state.tenant_id, agent_id=parent_agent_id,
    )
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
                    tool_access=tool_access,
                )
                if verdict.effect == "deny":
                    output_json = _deny_child_tool(
                        conn, store, state, call=call, internal=internal,
                        arguments_json=arguments_json,
                        code="policy_denied",
                        message=f"规则变更后拒绝：{verdict.reason}",
                    )
                else:
                    output_json = await _execute_child_tool_async(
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
                tool_access=tool_access,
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
                output_json = await _execute_child_tool_async(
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


def _child_resource_briefing(
    conn: sqlite3.Connection,
    state: _ChildState,
    *,
    parent_agent_id: str | None,
    workspace: Path | None,
    session: dict[str, object],
) -> tuple[str, str]:
    """Build the request-scoped resource briefing for a child agent (O-07).

    Effective resources are the intersection of the parent's snapshot and the
    child's capability profile (`child_tools/skills/knowledge`); anything the
    child asked for but the parent did not grant is explicitly listed as
    unauthorized (fail-closed) instead of silently inherited.
    """
    from polyopus.config import load_settings
    from polyopus.domains.capabilities.subagents import (
        child_knowledge,
        child_skills,
    )
    from polyopus.domains.conversations import context as context_svc
    from polyopus.domains.skills import service as skill_service
    from polyopus.workers.engine_context import _effective_kb_ids, _kb_evidence

    turn_row = conn.execute(
        "SELECT agent_version_id FROM turns WHERE turn_id = ?",
        (state.parent_turn_id,),
    ).fetchone()
    turn_version = (
        str(turn_row[0]) if turn_row is not None and turn_row[0] else None
    )
    snapshot = load_snapshot(
        conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
        enabled=load_settings().capability_snapshot_read,
        version_id=turn_version,
    )
    profile = _child_profile(
        conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
        parent_agent_id=parent_agent_id, child_agent_id=state.agent_id,
        snapshot=snapshot,
    )
    sections: list[str] = []
    untrusted_sections: list[str] = []

    # Skills: parent agent context skills ∩ child profile.
    parent_skills: tuple[str, ...] = ()
    if workspace is not None:
        try:
            parent_skills = context_svc.agent_context(
                conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
                workspace_root=workspace, version_id=turn_version,
            ).skills
        except Exception:  # noqa: BLE001 - optional resource context
            parent_skills = ()
    allowed_skills = child_skills(parent_skills, profile)
    if allowed_skills:
        library: dict[str, dict[str, Any]] = {}
        if workspace is not None:
            try:
                library = skill_service.all_skills(
                    workspace, tenant_id=state.tenant_id,
                )
            except Exception:  # noqa: BLE001
                library = {}
        lines: list[str] = []
        for skill_id in allowed_skills[:10]:
            meta = library.get(skill_id) or {}
            name = str(meta.get("name") or skill_id)
            desc = str(meta.get("description") or "").strip()
            when = str(meta.get("whenToUse") or "").strip()
            body = ""
            if workspace is not None:
                try:
                    loaded = skill_service.get_any_skill(
                        workspace, tenant_id=state.tenant_id, skill_id=skill_id,
                    )
                    body = str(loaded.get("content") or "").strip()
                except Exception:  # noqa: BLE001
                    body = ""
            line = f"- {name}（{skill_id}）：{desc}"
            if when:
                line += f"；适用：{when}"
            if body:
                line += f"\n  内容摘要：{body[:600]}"
            lines.append(line)
        if lines:
            sections.append("可用技能（仅以下授权技能）：\n" + "\n".join(lines))
    if profile.skills is not None:
        denied_skills = [
            item for item in profile.skills if item not in parent_skills
        ]
        if denied_skills:
            sections.append(
                "未授权技能（已忽略）：" + ", ".join(denied_skills[:10])
            )

    # Knowledge: parent allowed KBs ∩ child profile, retrieve evidence for task.
    parent_kb_obj = _effective_kb_ids(
        session, snapshot, conn=conn, tenant_id=state.tenant_id,
        thread_id=state.thread_id,
    )
    if isinstance(parent_kb_obj, list):
        parent_kb = [str(item) for item in parent_kb_obj if str(item).strip()]
    elif isinstance(parent_kb_obj, tuple):
        parent_kb = [str(item) for item in parent_kb_obj]
    elif snapshot.knowledge:
        parent_kb = sorted(snapshot.knowledge)
    else:
        parent_kb = []
    allowed_kb = child_knowledge(parent_kb, profile)
    if allowed_kb:
        try:
            block, _citations = _kb_evidence(
                conn, tenant_id=state.tenant_id, query=state.task,
                kb_ids=list(allowed_kb),
            )
        except Exception:  # noqa: BLE001
            block = None
        if block:
            untrusted_sections.append("知识库依据：\n" + str(block)[:3000])
    if profile.knowledge is not None:
        denied_kb = [item for item in profile.knowledge if item not in parent_kb]
        if denied_kb:
            sections.append(
                "未授权知识库（已忽略）：" + ", ".join(denied_kb[:10])
            )

    # Memory: parent scope keeps the parent agent's atoms; user scope reads
    # only the same thread owner's atoms across agents.
    try:
        from polyopus.domains.memory import service as memory_svc

        memory_agent = parent_agent_id or _agent_of(conn, state.thread_id)
        memory_scope = memory_svc.memory_access(
            conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
            agent_id=memory_agent, ticket_id=state.ticket_id,
        )
        hints: list[dict[str, Any]] = []
        if not memory_scope.enabled or not memory_scope.owner_ids:
            hints = []
        elif profile.memory_scope == "parent" and parent_agent_id:
            hints = memory_svc.recall(
                conn, state.tenant_id, parent_agent_id, state.task,
                owner_ids=memory_scope.owner_ids,
            )
        else:
            placeholders = ",".join("?" for _ in memory_scope.owner_ids)
            rows = conn.execute(
                "SELECT text, kind, confidence FROM memory_atoms"
                " WHERE tenant_id = ? AND status = 'active'"
                " AND (valid_to IS NULL OR valid_to > ?)"
                f" AND owner_id IN ({placeholders})"
                " ORDER BY updated_at DESC, id DESC LIMIT 100",
                (state.tenant_id, int(time.time()), *memory_scope.owner_ids),
            ).fetchall()
            scored = []
            for row in rows:
                score = memory_svc.keyword_score(
                    state.task, str(row["text"]),
                    confidence=float(row["confidence"] or 1.0),
                )
                if score > 0:
                    scored.append((score, row))
            scored.sort(key=lambda item: item[0], reverse=True)
            hints = [
                {"kind": str(row["kind"]), "text": str(row["text"])}
                for _score, row in scored[:5]
            ]
        if hints:
            memory_lines = "\n".join(
                f"- [{item.get('kind') or 'fact'}] {item.get('text') or ''}"
                for item in hints
            )
            untrusted_sections.append(
                f"相关记忆（scope={profile.memory_scope}）：\n"
                + memory_lines[:2000]
            )
    except Exception:  # noqa: BLE001 - memory recall is best effort
        pass

    trusted = (
        "【子智能体资源（按能力授权，仅本次模型调用有效）】\n"
        + "\n\n".join(sections)
        if sections else ""
    )
    return trusted, "\n\n".join(untrusted_sections)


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
    provider_id: str = "",
) -> dict[str, object] | None:
    """Run or resume the child loop; None means it paused for an approval.

    Budgets are hard limits: model rounds, total tokens and wall-clock
    deadline. Exhausting a budget or returning no text fails the child with a
    structured error instead of fabricating a placeholder answer, and always
    settles usage into the parent turn's ledger.
    """
    max_rounds = max(0, int(cfg.subagent_max_rounds))
    max_tokens = max(1, int(cfg.subagent_max_tokens))
    timeout = max(0.05, float(cfg.subagent_timeout_seconds))
    deadline = time.monotonic() + timeout
    from polyopus.domains.conversations import context_envelope

    child_envelope = context_envelope.build_envelope(
        conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
        kind="subagent", scope_id=state.delegation_id,
        parent_scope_id=state.parent_run_id, goal=state.task,
        task_id=state.parent_call_id, turn_id=state.parent_turn_id,
        agent_id=state.agent_id, query=state.task,
        budget={
            "maxTokens": max_tokens, "maxRounds": max_rounds,
            "maxSeconds": timeout,
        },
        include_thread_history=False,
    )
    parent_manifest = context_manifest_svc.latest_manifest(
        conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
        turn_id=state.parent_turn_id, kinds=("chat", "approval"),
    )
    parent_manifest_id = (
        str(parent_manifest.get("manifestId") or "")
        if parent_manifest is not None else ""
    )
    last_child_manifest_id = ""
    try:
        trusted_briefing, untrusted_context = _child_resource_briefing(
            conn, state,
            parent_agent_id=parent_agent_id, workspace=workspace,
            session=session,
        )
    except Exception:  # noqa: BLE001 - resource context must not block child
        trusted_briefing, untrusted_context = "", ""
    final_text = ""
    while True:
        if state.pending:
            paused = await _process_child_pending(
                conn, store, state,
                session=session, parent_agent_id=parent_agent_id,
                workspace=workspace, cfg=cfg, decision=decision,
            )
            decision = None
            if paused:
                return None
            _persist_child(conn, state)
            continue
        if state.rounds >= max_rounds:
            break
        if _cancel_requested(conn, state.parent_turn_id):
            _settle_child_failure(
                conn, store, state, status="cancelled",
                code="cancelled", message="父任务已取消",
            )
            raise _Cancelled
        run_state = conn.execute(
            "SELECT status FROM subagent_runs WHERE delegation_id = ?",
            (state.delegation_id,),
        ).fetchone()
        if run_state is not None and str(run_state[0]) == "cancelled":
            _settle_child_failure(
                conn, store, state, status="cancelled",
                code="execution_cancelled", message="子任务执行已取消",
            )
            raise _Cancelled
        used_tokens = state.input_tokens + state.output_tokens
        if used_tokens >= max_tokens:
            message = f"子智能体 token 预算已用尽（上限 {max_tokens}）"
            _settle_child_failure(
                conn, store, state, code="SUBAGENT_BUDGET_EXCEEDED",
                message=message,
            )
            raise ToolError("SUBAGENT_BUDGET_EXCEEDED", message)
        if time.monotonic() >= deadline:
            message = f"子智能体执行超时（{timeout:.1f}s）"
            _settle_child_failure(
                conn, store, state, code="SUBAGENT_TIMEOUT", message=message,
            )
            raise ToolError("SUBAGENT_TIMEOUT", message)
        state.rounds += 1
        round_started = time.monotonic()

        def _round_event(phase: str, **extra: object) -> None:
            try:
                store.append(
                    state.thread_id,
                    "subagent.round",
                    {
                        "tool_call_id": state.parent_call_id,
                        "task_id": state.parent_call_id,
                        "agent_id": state.agent_id,
                        "agent_name": state.agent_name,
                        "round": state.rounds,
                        "phase": phase,
                        "model": state.child_model,
                        **extra,
                    },
                    tenant_id=state.tenant_id,
                    turn_id=state.parent_turn_id,
                    run_id=state.parent_run_id,
                )
            except Exception:  # noqa: BLE001
                pass

        _round_event("started")
        from polyopus.domains.conversations import token_budget

        try:
            child_caps = gateway.capabilities(state.child_model)
        except Exception:  # noqa: BLE001 - custom test gateways
            child_caps = gateway_types.ModelCaps()
        child_output_reserve = token_budget.output_reserve(child_caps)
        child_input_budget = max(
            512, child_caps.max_input_tokens - child_output_reserve,
        )
        request_messages = list(_with_system_briefing(
            state.messages, trusted_briefing,
        ))
        if untrusted_context:
            untrusted_message = gateway_types.ChatMessage(
                role="user",
                content=ai_guard.wrap_untrusted_tool_output(
                    untrusted_context,
                    tool_key="subagent_resources", source="resource",
                ),
            )
            insert_at = (
                1 if request_messages
                and request_messages[0].role == "system" else 0
            )
            request_messages.insert(insert_at, untrusted_message)
        wire = context_manifest_svc.prepare_wire(
            request_messages,
            tools,
            max_input_tokens=child_caps.max_input_tokens,
            output_reserve=child_output_reserve,
        )
        child_output_limit = min(
            max(1, max_tokens - used_tokens),
            token_budget.request_output_budget(
                child_caps, input_tokens=wire.wire_input_tokens,
            ),
        )
        request = gateway_types.ModelRequest(
            model=state.child_model,
            messages=wire.messages,
            max_output_tokens=child_output_limit,
            tools=wire.tools,
            tenant_id=state.tenant_id,
        )
        child_manifest = context_manifest_svc.record_manifest(
            conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
            turn_id=state.parent_turn_id, run_id=state.parent_run_id,
            round=state.rounds, kind="child", request=request,
            requested_model=state.child_model,
            effective_model=state.child_model, provider=provider_id,
            caps=child_caps,
            settings_hash_value=context_manifest_svc.settings_hash(session),
            capabilities_hash=state.capabilities_hash or "",
            window_tokens=token_budget.context_window(child_caps),
            input_budget=child_input_budget,
            output_reserve=child_output_reserve,
            parent_manifest_id=parent_manifest_id,
            envelope=child_envelope,
            refs={
                "artifacts": child_envelope.get("artifacts") or [],
                "scope": {"parentScopeId": state.parent_run_id},
                "retrieval": child_envelope.get("retrieval") or {},
            },
            policy_hash=state.capabilities_hash or "",
            usage={},
            replaced_manifest_id=last_child_manifest_id,
            scope_kind="subagent",
            scope_id=state.delegation_id,
            parent_scope_id=state.parent_run_id,
            retrieval=child_envelope.get("retrieval") or {},
            dropped=list(wire.dropped),
            degraded_reason=(
                "wire_context_over_budget" if wire.over_budget else ""
            ),
        )
        last_child_manifest_id = str(child_manifest["manifestId"])
        usage_base = (
            state.input_tokens, state.output_tokens,
            state.cached_tokens, state.cached_write_tokens,
        )
        try:
            text, reasoning, calls, first = await _collect_child_round(
                gateway, request, state,
                conn=conn, store=store, parent_turn_id=state.parent_turn_id,
                provider_id=provider_id,
                max_tokens=max_tokens, deadline=deadline,
            )
            context_manifest_svc.attach_usage(
                conn, manifest_id=last_child_manifest_id,
                usage={
                    "inputTokens": state.input_tokens - usage_base[0],
                    "outputTokens": state.output_tokens - usage_base[1],
                    "cachedTokens": state.cached_tokens - usage_base[2],
                    "cacheWriteTokens": state.cached_write_tokens - usage_base[3],
                },
            )
        except _Cancelled:
            _round_event("cancelled")
            _settle_child_failure(
                conn, store, state, status="cancelled",
                code="cancelled", message="父任务已取消",
            )
            raise
        except ToolError as exc:
            _round_event("failed", duration_ms=int((time.monotonic() - round_started) * 1000))
            _settle_child_failure(
                conn, store, state, code=exc.code, message=str(exc),
            )
            raise
        except Exception as exc:  # noqa: BLE001 - child failures stay contained
            _round_event("failed", duration_ms=int((time.monotonic() - round_started) * 1000))
            _settle_child_failure(
                conn, store, state, code="SUBAGENT_FAILED", message=str(exc),
            )
            raise ToolError("SUBAGENT_FAILED", str(exc)) from exc
        _round_event(
            "completed", tool_calls=len(calls),
            duration_ms=int((time.monotonic() - round_started) * 1000),
        )
        if state.first_token_ms is None and first is not None:
            state.first_token_ms = first
        if not calls:
            final_text = text
            _persist_child(conn, state)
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
        _persist_child(conn, state)
        paused = await _process_child_pending(
            conn, store, state,
            session=session, parent_agent_id=parent_agent_id,
            workspace=workspace, cfg=cfg,
        )
        if paused:
            return None
        _persist_child(conn, state)
    if not final_text.strip():
        exhausted = state.rounds >= max_rounds
        code = "SUBAGENT_MAX_ROUNDS" if exhausted else "SUBAGENT_EMPTY_RESULT"
        message = (
            f"子智能体达到最大轮次上限（{max_rounds}），未返回最终结果"
            if exhausted else "子智能体没有返回文本"
        )
        _settle_child_failure(
            conn, store, state, code=code, message=message,
        )
        raise ToolError(code, message)
    state.status = "completed"
    _persist_child(conn, state)
    from polyopus.platform.observability import metrics

    metrics.subagent_run("completed")
    usage = {
        "input_tokens": state.input_tokens,
        "output_tokens": state.output_tokens,
        "cached_tokens": state.cached_tokens,
        "model": state.child_model,
    }
    result: dict[str, object] = {
        "agentId": state.agent_id,
        "agentName": state.agent_name,
        "summary": final_text[:6000],
        "rounds": state.rounds,
        "tools": state.tools_used,
        "usage": usage,
        "truncated": False,
    }
    store.append(
        state.thread_id,
        "subagent.completed",
        {
            "tool_call_id": state.parent_call_id,
            "task_id": state.parent_call_id,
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

    sub_cfg = load_settings()
    parent_limit = max(
        0, int(getattr(sub_cfg, "subagent_max_concurrent_per_parent", 3) or 0),
    )
    tenant_limit = max(
        0, int(getattr(sub_cfg, "subagent_max_concurrent_per_tenant", 8) or 0),
    )
    # Fail fast before resolving the registry; _reserve_child_run repeats
    # this check atomically in the transaction that inserts the running row.
    _check_child_quota(
        conn, tenant_id=tenant_id, parent_turn_id=parent_turn_id,
        parent_limit=parent_limit, tenant_limit=tenant_limit,
    )
    from polyopus.domains.agents import service as agents_service
    from polyopus.domains.subagents import service as subagents_service

    turn_row = conn.execute(
        "SELECT agent_version_id FROM turns WHERE turn_id = ?",
        (parent_turn_id,),
    ).fetchone()
    turn_version = (
        str(turn_row[0]) if turn_row is not None and turn_row[0] else None
    )
    snapshot = load_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        enabled=load_settings().capability_snapshot_read,
        version_id=turn_version,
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
        snapshot=snapshot,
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
    from polyopus.domains.conversations import context_envelope

    delegation_id = "sg_" + secrets.token_hex(8)
    child_envelope = context_envelope.build_envelope(
        conn, tenant_id=tenant_id, thread_id=thread_id, kind="subagent",
        scope_id=delegation_id, parent_scope_id=run_id, goal=task,
        task_id=call_id, turn_id=parent_turn_id, agent_id=agent_id,
        query=task,
        budget={
            "maxTokens": cfg.subagent_max_tokens,
            "maxRounds": cfg.subagent_max_rounds,
            "maxSeconds": cfg.subagent_timeout_seconds,
        },
        include_thread_history=False,
    )
    user_content = context_envelope.render_envelope(
        child_envelope, max_tokens=3000,
    )
    child_capabilities_hash = capabilities_hash(manifest_for_snapshot(
        conn, tenant_id=tenant_id, snapshot=snapshot, settings=session,
        workspace_root=workspace,
    ))
    state = _ChildState(
        delegation_id=delegation_id,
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
    if cfg.durable_subagents:
        state.durable = True
        _reserve_child_run(
            conn, state, parent_limit=parent_limit, tenant_limit=tenant_limit,
            status="queued",
        )
        store.append(
            thread_id,
            "subagent.started",
            {
                "tool_call_id": call_id,
                "task_id": call_id,
                "delegation_id": state.delegation_id,
                "agent_id": agent_id,
                "subagent_id": agent_id,
                "agent_name": str(subagent["name"]),
                "task": task[:500],
                "model": resolved.model,
                "status": "queued",
            },
            tenant_id=tenant_id, turn_id=parent_turn_id, run_id=run_id,
        )
        return {
            "delegationId": state.delegation_id,
            "agentId": agent_id,
            "agentName": str(subagent["name"]),
            "status": "queued",
            "message": "子任务已持久化，结果将在完成后回填到父任务",
        }
    _reserve_child_run(
        conn, state, parent_limit=parent_limit, tenant_limit=tenant_limit,
    )
    store.append(
        thread_id,
        "subagent.started",
        {
            "tool_call_id": call_id,
            "task_id": call_id,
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
        provider_id=resolved.provider_id,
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
    from polyopus.config import load_settings

    resume_turn_row = conn.execute(
        "SELECT agent_version_id FROM turns WHERE turn_id = ?",
        (state.parent_turn_id,),
    ).fetchone()
    resume_version = (
        str(resume_turn_row[0])
        if resume_turn_row is not None and resume_turn_row[0] else None
    )
    snapshot = load_snapshot(
        conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
        enabled=load_settings().capability_snapshot_read,
        version_id=resume_version,
    )
    current_hash = capabilities_hash(manifest_for_snapshot(
        conn, tenant_id=state.tenant_id, snapshot=snapshot, settings=session,
        workspace_root=workspace,
    ))
    if state.capabilities_hash and current_hash != state.capabilities_hash:
        message = "子智能体能力配置已变更，请重新委派"
        _settle_child_failure(
            conn, store, state, code="SUBAGENT_CAPABILITIES_CHANGED",
            message=message,
        )
        raise ToolError("SUBAGENT_CAPABILITIES_CHANGED", message)
    parent_agent_id = _agent_of(conn, state.thread_id)
    allowed_tools = _child_allowed_tools(
        conn, tenant_id=state.tenant_id, thread_id=state.thread_id,
        parent_agent_id=parent_agent_id, child_agent_id=state.agent_id,
        snapshot=snapshot,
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
        provider_id=resolved.provider_id,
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
                "task_id": call_id,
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
            {"tool_call_id": call_id, "task_id": call_id,
             "agent_id": agent_id,
             "code": code, "message": message},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        ok = False
    conn.execute(
        """
        INSERT INTO steps
          (tenant_id, step_id, run_id, idx, kind, status, input_json,
           output_json, started_at, finished_at)
        VALUES (?, ?, ?, ?, 'tool', ?, ?, ?, ?, ?)
        ON CONFLICT(step_id) DO UPDATE SET
          tenant_id = excluded.tenant_id,
          run_id = excluded.run_id,
          idx = excluded.idx,
          kind = excluded.kind,
          status = excluded.status,
          input_json = excluded.input_json,
          output_json = excluded.output_json,
          started_at = excluded.started_at,
          finished_at = excluded.finished_at
        """,
        (tenant_id,
         runs_svc.tool_step_id(run_id, tool_round, call_id, delegation=True),
         run_id, runs_svc.next_tool_step_idx(conn, run_id),
         "completed" if ok else "failed",
         arguments_json[:500], output_json[:4000], started, _now()),
    )
    conn.commit()
    from polyopus.platform.observability import metrics

    metrics.tool_call(display, "ok" if ok else "failed")
    return output_json, ok

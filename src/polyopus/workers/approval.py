"""Approval resume flow: execute/refuse the approved tool and finish the turn.

Extracted from ``workers/engine.py`` (P1-09) without behavior changes; the
engine facade re-exports ``resume_after_approval`` for existing callers.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
from dataclasses import replace
from pathlib import Path

from polyopus.domains import memory as memory_svc
from polyopus.domains.agents import models as agents_registry
from polyopus.domains.attention import service as attention_service
from polyopus.domains.capabilities.manifest import capabilities_hash
from polyopus.domains.capabilities.snapshot import manifest_for_snapshot
from polyopus.domains.conversations import context_manifest as context_manifest_svc
from polyopus.domains.conversations import runs as runs_svc
from polyopus.domains.models.router import ModelRouter
from polyopus.domains.security import ai_guard
from polyopus.kernel.models import FakeModel
from polyopus.kernel.models import gateway as gateway_types
from polyopus.kernel.tools import (
    SUBAGENT_TOOL,
    Decision,
    PolicyEngine,
    ToolError,
)
from polyopus.platform.errors import AppError
from polyopus.platform.events import projection
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.platform.telemetry import tracing
from polyopus.workers import async_tools
from polyopus.workers.delegation import (
    _execute_delegation,
    _resume_child_delegation,
)
from polyopus.workers.engine_common import (
    EngineConfig,
    _args_of,
    _Cancelled,
    _dispatch_briefing,
    _refuse_call,
    _set_turn_status,
    _thread_settings,
    _with_system_briefing,
)
from polyopus.workers.engine_context import (
    _agent_of,
    _effective_kb_ids,
    _harvest_memory,
    _kb_evidence,
    _open_ask_attention,
    _scoped_workspace,
    _session_with_snapshot,
    _shadow_capabilities,
    _thread_snapshot,
    _workspace_default,
)
from polyopus.workers.stream_runner import (
    _mode_prompt,
    _stream_round,
    _turn,
    _user_content,
)
from polyopus.workers.tool_loop import _execute_call
from polyopus.workers.tool_runtime import (
    _runtime_tools,
    _scope_covers,
    _security_decision,
    _security_options,
)
from polyopus.workers.turn_checkpoint import (
    HEARTBEAT_INTERVAL_SECONDS,
    LEASE_TTL_SECONDS,
    _deserialize_messages,
    _load_checkpoint,
    _message_blocks,
    _serialize_messages,
    _StreamState,
)
from polyopus.workers.turn_finalize import _cancel_turn, _finish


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

    cfg = config or EngineConfig()
    turn = _turn(conn, turn_id)
    thread_id = str(turn["thread_id"])
    tenant_id = str(turn["tenant_id"])
    if registry is None:
        registry = ModelRouter(conn, tenant_id=tenant_id)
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

    turn_version_id = (
        str(turn["agent_version_id"])
        if "agent_version_id" in turn.keys() and turn["agent_version_id"] else None
    )
    agent_ctx = context_svc.agent_context(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        workspace_root=load_settings().workspace_dir,
        version_id=turn_version_id,
    )
    snapshot = _thread_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        version_id=turn_version_id,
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

        settings = load_settings()
        if not (is_dev_env(settings.env) and settings.allow_fake_model):
            raise AppError(
                "MODEL_NOT_CONFIGURED",
                details={"reason": "no model configured"},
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
    lease_token = lease.claim(conn, run_id, owner, 60)
    if not lease_token:
        raise lease.LeaseLost(f"run {run_id} is owned by another worker")
    lease.start_heartbeat(
        conn, run_id, owner, lease_token,
        ttl=LEASE_TTL_SECONDS, interval=HEARTBEAT_INTERVAL_SECONDS,
    )
    _set_turn_status(conn, turn_id, "running")

    current_session_hash = context_manifest_svc.settings_hash(session)
    current_model_hint = model_hint
    current_resolved_model = resolved.model
    pause = _load_checkpoint(conn, turn_id)
    pause_ctx = (
        pause.get("approval") if isinstance(pause, dict) else None
    )
    if not isinstance(pause_ctx, dict):
        pause_ctx = None
    stored_model_hint = ""
    if pause_ctx is not None:
        stored_model_hint = str(
            pause_ctx.get("model_hint")
            or pause_ctx.get("requested_model")
            or ""
        )
    if stored_model_hint and stored_model_hint != resolved.model:
        # The approval was granted against this model/context. Keep the
        # pre-approval model for the restored request; policy still uses the
        # current rules below.
        resolved = registry.resolve(stored_model_hint)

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
    expected_sha = str(
        approval["args_sha256"] or action.get("args_sha256") or "",
    )
    actual_sha = attention_service.approval_args_sha256(arguments_json)
    stored_call_id = str(approval["call_id"] or action.get("call_id") or "")
    approval_mismatch = bool(expected_sha and actual_sha != expected_sha)
    if not approval_mismatch and stored_call_id:
        if action.get("call_id") and str(action["call_id"]) != stored_call_id:
            approval_mismatch = True
    approval_agent_id = _agent_of(conn, thread_id)
    memory_manifest = (
        snapshot.manifest.get("memory")
        if snapshot is not None and isinstance(snapshot.manifest, dict)
        else None
    )
    expert_memory_enabled = not (
        isinstance(memory_manifest, dict)
        and memory_manifest.get("enabled") is False
    )
    memory_scope = memory_svc.memory_access(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        agent_id=approval_agent_id,
        ticket_id=str(turn["ticket_id"]) if turn["ticket_id"] else None,
        expert_enabled=expert_memory_enabled,
    )
    kb_ceiling_obj = _effective_kb_ids(
        session, snapshot, conn=conn, tenant_id=tenant_id, thread_id=thread_id,
    )
    allowed_kb_ids = (
        tuple(str(item) for item in kb_ceiling_obj if str(item).strip())
        if isinstance(kb_ceiling_obj, (list, tuple, set, frozenset))
        else None
    )

    store.append(
        thread_id,
        "turn.resumed",
        {"turn_id": turn_id, "run_id": run_id, "from_step": 1, "reason": "approval"},
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )

    workspace = cfg.workspace or _workspace_default()
    call_id = stored_call_id or f"tc_ap_{approval['approval_id'][-6:]}"
    user_content = _user_content(conn, turn_id)
    wire_name = internal
    runtime_tools = _runtime_tools(
        conn, tenant_id=tenant_id,
        workspace=workspace, agent_id=_agent_of(conn, thread_id),
        session=session,
        allowed_tools=snapshot.tools,
        allowed_subagents=snapshot.subagents,
        subagent_specs=snapshot.subagent_specs,
        allowed_skills=frozenset(agent_ctx.skills),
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
            version_id=turn_version_id,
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
        if approval_mismatch:
            delegation_output = json.dumps(
                {
                    "error": "approval_args_changed",
                    "message": "审批参数在批准后被修改，已拒绝执行",
                },
                ensure_ascii=False,
            )
            store.append(
                thread_id, "tool.failed",
                {"tool_call_id": str(delegation_row["parent_call_id"]),
                 "code": "approval_args_changed",
                 "message": "审批参数在批准后被修改，已拒绝执行",
                 "retryable": False, "source": "subagent"},
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            )
            store.append(
                thread_id, "subagent.failed",
                {"tool_call_id": str(delegation_row["parent_call_id"]),
                 "task_id": str(delegation_row["parent_call_id"]),
                 "agent_id": str(delegation_row["agent_id"]),
                 "code": "approval_args_changed",
                 "message": "审批参数在批准后被修改，已拒绝执行"},
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            )
            conn.execute(
                "UPDATE subagent_runs SET status = 'failed'"
                " WHERE delegation_id = ?",
                (str(delegation_row["delegation_id"]),),
            )
            conn.commit()
        try:
            child_output = (
                None if approval_mismatch
                else _resume_child_delegation(
                    conn, store, delegation_row,
                    decision=decision, owner=owner,
                    registry=registry, cfg=cfg, lease_token=lease_token,
                )
            )
        except lease.LeaseLost:
            raise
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
                 "task_id": str(delegation_row["parent_call_id"]),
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

    if approval_mismatch and delegation_output is None:
        # Do not execute an approval whose bound arguments changed after the
        # human saw them. Route through the normal refusal/final-answer path.
        decision = "denied"

    ledger_replay: sqlite3.Row | None = None
    if delegation_output is None and decision in ("approved", "approved_session"):
        try:
            ledger_replay = conn.execute(
                "SELECT status, result_json, error_code FROM tool_ledger"
                " WHERE tenant_id = ? AND run_id = ? AND tool_round = 99"
                " AND call_id = ?",
                (tenant_id, run_id, call_id),
            ).fetchone()
        except sqlite3.Error:
            ledger_replay = None

    execution_ok = True
    if delegation_output is not None:
        output_json = delegation_output
    elif ledger_replay is not None:
        # Resume can race with a retried API answer or a recovery sweep. The
        # tool ledger is the idempotency fence: never replay a side effect that
        # already has a terminal record for this exact call.
        ledger_status = str(ledger_replay["status"] or "")
        if ledger_status == "completed":
            output_json = str(ledger_replay["result_json"] or "{}")
        else:
            execution_ok = False
            output_json = json.dumps(
                {
                    "error": str(ledger_replay["error_code"] or "tool_indeterminate"),
                    "message": "该调用已执行过或处于不确定状态，未重复执行",
                },
                ensure_ascii=False,
            )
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
        if spec is not None and verdict.effect != "deny":
            ticket_id = str(turn["ticket_id"]) if turn["ticket_id"] else None
            if (
                spec.required_scope
                and ticket_id
                and not _scope_covers(conn, ticket_id, spec.required_scope)
            ):
                verdict = Decision(
                    "deny", verdict.matched,
                    f"scope_violation: {spec.required_scope} not in mandate scope",
                )
            elif internal != SUBAGENT_TOOL:
                from polyopus.domains.tools import service as tools_svc

                tool_access = tools_svc.tool_enablement(
                    conn, tenant_id=tenant_id,
                    agent_id=_agent_of(conn, thread_id),
                )
                if not tool_access.enabled(internal):
                    verdict = Decision("deny", verdict.matched, "tool_disabled")
        if spec is None or verdict.effect == "deny":
            execution_ok = False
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
                    owner=owner, lease_token=lease_token,
                    ticket_id=str(turn["ticket_id"]) if turn["ticket_id"] else None,
                ))
                execution_ok = bool(_ok)
            elif (
                runtime_tool is not None
                and runtime_tool.connector is None
                and gateway_spec is not None
                and gateway_spec.execution == "async"
            ):
                try:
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
                            obligations=verdict.obligations,
                        ),
                        ensure_ascii=False,
                    )
                except AppError as exc:
                    if exc.details.get("reason") not in (
                        "async_tool_concurrency_limit",
                        "tool_rate_limited",
                        "tool_cost_cap",
                    ):
                        raise
                    output_json = json.dumps({
                        "error": exc.code,
                        "message": exc.message or str(exc),
                        "details": dict(exc.details),
                    }, ensure_ascii=False)
            else:
                with tracing.span("tool.call", tool=internal, turn_id=turn_id):
                    output_json, _ok = _execute_call(
                        conn, store,
                        internal=internal, arguments_json=arguments_json,
                        call_id=call_id, risk=risk, run_id=run_id,
                        thread_id=thread_id, turn_id=turn_id,
                        tenant_id=tenant_id, tool_round=99,
                        workspace=workspace, runtime_tool=runtime_tool,
                        allowed_skills=agent_ctx.skills,
                        allowed_kb_ids=allowed_kb_ids,
                        memory_owner_ids=memory_scope.owner_ids,
                        memory_enabled=memory_scope.enabled,
                        obligations=verdict.obligations,
                    )
                execution_ok = bool(_ok)
    else:
        refusal_code = (
            "approval_args_changed"
            if approval_mismatch
            else "approval_denied"
        )
        refusal_message = (
            "审批参数在批准后被修改，已拒绝执行"
            if approval_mismatch
            else "用户拒绝了该操作"
        )
        output_json = _refuse_call(
            conn, store, call_id=call_id, internal=internal,
            code=refusal_code, message=refusal_message, risk=risk,
            run_id=run_id, thread_id=thread_id, turn_id=turn_id,
            tenant_id=tenant_id, tool_round=99, arguments_json=arguments_json,
        )
    if delegation_output is not None:
        try:
            parsed_output = json.loads(delegation_output)
        except ValueError:
            parsed_output = {}
        if isinstance(parsed_output, dict) and parsed_output.get("error"):
            execution_ok = False

    # final model round with the tool outcome, streamed into a fresh message
    prior_rounds = conn.execute(
        "SELECT COALESCE(MAX(round), 0) FROM usage_ledger WHERE turn_id = ?",
        (turn_id,),
    ).fetchone()[0]
    state = _StreamState(model_rounds=int(prior_rounds or 0))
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
    # The restored request uses the exact pre-approval wire base; re-assembling
    # the current context happens only to detect memory/KB/settings drift and
    # as an explicit degraded fallback when no pause checkpoint exists.
    from polyopus.config import load_settings
    from polyopus.domains.conversations import context_state, token_budget

    context_data_dir = Path(load_settings().data_dir)
    snapshot_ctx = context_state.latest_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        data_dir=context_data_dir,
    )
    memory_skipped: list[dict[str, object]] = []
    if memory_scope.enabled:
        memory_hints = memory_svc.recall(
            conn, tenant_id, approval_agent_id, user_content,
            owner_ids=memory_scope.owner_ids,
        )
    else:
        memory_hints = []
        memory_skipped.append({
            "name": "memory",
            "reason": memory_scope.skipped_reason or "disabled",
        })
    current_memory_block = ""
    if memory_hints:
        lines = "\n".join(
            f"- [{hint['kind']}] {hint['text']}" for hint in memory_hints
        )
        current_memory_block = f"已知记忆（供参考）：\n{lines}"
    current_kb_context, _ = _kb_evidence(
        conn, tenant_id=tenant_id, query=user_content,
        kb_ids=_effective_kb_ids(
            session, snapshot, conn=conn, tenant_id=tenant_id,
            thread_id=thread_id,
        ),
    )
    approval_briefing = _dispatch_briefing(session)
    approval_briefing_tokens = token_budget.estimate_tokens(
        approval_briefing,
    ) if approval_briefing else 0
    approval_output_reserve = token_budget.output_reserve(resolved.caps)
    approval_input_budget = max(
        512, resolved.caps.max_input_tokens - approval_output_reserve,
    )
    assembled_messages, context_stats = context_svc.assemble(
        system_prompt=_mode_prompt(agent_ctx.base_prompt, mode),
        skills_prompt=agent_ctx.skills_prompt,
        agent_name=agent_ctx.name,
        memory=current_memory_block,
        knowledge=current_kb_context or "",
        history=context_svc.message_history(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            data_dir=context_data_dir,
            vision_max_images=(
                int(getattr(resolved.caps, "max_images", 0) or 0)
                if bool(getattr(resolved.caps, "supports_vision", False)) else 0
            ),
            vision_max_image_bytes=int(
                getattr(resolved.caps, "max_image_bytes", 4_000_000) or 4_000_000
            ),
        ),
        current_user_content=user_content,
        max_input_tokens=resolved.caps.max_input_tokens,
        output_reserve=approval_output_reserve,
        summary=str(snapshot_ctx.get("summary") or "") if snapshot_ctx else "",
        extra_tokens=approval_briefing_tokens,
        calibration=token_budget.calibration_ratio(
            conn, tenant_id=tenant_id, model=resolved.model,
        ),
    )
    current_wire_base = list(_with_system_briefing(
        assembled_messages, approval_briefing,
    ))
    exchange: list[gateway_types.ChatMessage] = [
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
            role="tool",
            content=ai_guard.wrap_untrusted_tool_output(
                output_json[:4000], tool_key=internal,
            ),
            tool_call_id=call_id
        ),
    ]
    # The approved (or refused) call is a step like any other: record it on
    # the run's replay so it can be retried. Whatever it was asked for by, the
    # turn's retry directive is spent now that the call ran.
    try:
        runs_svc.append_replay_exchange(
            conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            internal=internal, tool_round=99, call_id=call_id,
            wire_name=wire_name, arguments_json=arguments_json,
            exchange=exchange,
        )
    except Exception:  # noqa: BLE001 - replay only enables retry
        pass
    runs_svc.clear_retry(conn, turn_id=turn_id)
    pause_data = pause_ctx or {}
    restored_base: list[gateway_types.ChatMessage] | None = None
    if pause_data.get("base_messages") is not None:
        restored_base = _deserialize_messages(pause_data.get("base_messages"))
    restored = bool(restored_base)
    messages: list[gateway_types.ChatMessage]
    if restored_base:
        tail = _deserialize_messages(pause_data.get("tail_messages"))
        assistant_message = (
            tail[0]
            if tail and tail[0].role == "assistant" and tail[0].tool_calls
            else None
        )
        if assistant_message is not None:
            results = {
                str(message.tool_call_id): message
                for message in tail[1:]
                if message.role == "tool" and message.tool_call_id
            }
            results[call_id] = gateway_types.ChatMessage(
                role="tool",
                content=ai_guard.wrap_untrusted_tool_output(
                    output_json[:4000], tool_key=internal,
                ),
                tool_call_id=call_id,
            )
            # Drop pending calls without a result (they were never executed);
            # the assistant tool_calls message and its tool results stay paired.
            calls = [
                call for call in assistant_message.tool_calls
                if call.id in results
            ]
            if call_id not in {call.id for call in calls}:
                calls.append(gateway_types.ToolCallMessagePart(
                    id=call_id, name=wire_name, arguments_json=arguments_json,
                ))
            messages = [
                *restored_base,
                gateway_types.ChatMessage(
                    role="assistant",
                    content=assistant_message.content,
                    reasoning_content=assistant_message.reasoning_content,
                    tool_calls=tuple(calls),
                ),
                *(results[call.id] for call in calls),
            ]
        else:
            messages = [*restored_base, *exchange]
    else:
        messages = [*assembled_messages, *exchange]

    changes: list[str] = []
    if pause_ctx is not None:
        if current_session_hash != str(pause_data.get("settings_hash") or ""):
            changes.append("settings")
        if stored_model_hint and (
            current_model_hint != stored_model_hint
            or current_resolved_model != resolved.model
        ):
            changes.append("model")
        if run_capabilities_hash != str(
            pause_data.get("capabilities_hash") or "",
        ):
            changes.append("capabilities")
        if restored_base and _serialize_messages(restored_base) != _serialize_messages(
            current_wire_base,
        ):
            changes.append("context")
    else:
        changes.append("restore_missing")
    notice = ""
    if "restore_missing" in changes:
        notice = "approval_checkpoint_missing"
    elif changes:
        notice = "approval_context_changed:" + ",".join(changes)

    prepared = context_manifest_svc.prepare_wire(
        messages, (),
        max_input_tokens=resolved.caps.max_input_tokens,
        output_reserve=approval_output_reserve,
    )
    output_limit = token_budget.request_output_budget(
        resolved.caps, input_tokens=prepared.wire_input_tokens,
    )
    source: gateway_types.ModelGateway
    if resolved.fake:
        source = FakeModel(chunk_words=cfg.chunk_words, delay_seconds=cfg.delay_seconds)
    else:
        source = resolved.gateway
    request = gateway_types.ModelRequest(
        model=resolved.model,
        messages=prepared.messages,
        max_output_tokens=output_limit, tools=prepared.tools, tenant_id=tenant_id,
    )
    manifest = context_manifest_svc.record_manifest(
        conn,
        tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
        run_id=run_id, round=int(prior_rounds or 0) + 1, kind="approval",
        request=request, requested_model=stored_model_hint or resolved.model,
        effective_model=resolved.model, provider=resolved.provider_id,
        caps=resolved.caps, settings_hash_value=current_session_hash,
        capabilities_hash=run_capabilities_hash,
        window_tokens=token_budget.context_window(resolved.caps),
        input_budget=approval_input_budget,
        output_reserve=approval_output_reserve,
        parent_manifest_id=(
            str(pause_data.get("manifest_id") or "") if pause_ctx else ""
        ),
        notice=notice,
        dropped=context_manifest_svc.merge_dropped(
            [] if restored else context_manifest_svc.dropped_from_stats(context_stats),
            prepared.dropped,
        ),
        skipped=(
            list(pause_data.get("skipped") or [])
            if restored else memory_skipped
        ),
        degraded_reason=(
            "wire_context_over_budget" if prepared.over_budget
            else (
                "compaction_degraded"
                if snapshot_ctx and snapshot_ctx.get("degraded") else ""
            )
        ),
    )
    if changes:
        store.append(
            thread_id,
            (
                "context.approval_restore_missing"
                if "restore_missing" in changes
                else "context.approval_changed"
            ),
            {
                "turn_id": turn_id,
                "run_id": run_id,
                "changed": changes,
                "notice": notice,
                "manifest_id": str(manifest["manifestId"]),
                "parent_manifest_id": str(manifest["parentManifestId"]),
                "model": resolved.model,
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
    try:
        asyncio.run(
            _stream_round(
                store, source, request, state,
                thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                tenant_id=tenant_id, message_id=message_id, conn=conn,
                owner=owner, lease_token=lease_token,
                provider_id=resolved.provider_id, caps=resolved.caps,
            )
        )
    except _Cancelled:
        _cancel_turn(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, state=state,
            message_id=message_id, model=resolved.model,
            owner=owner, lease_token=lease_token,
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
                "finish_reason": state.finish_reason or "stop",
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
    lease.assert_owned(conn, run_id, owner=owner, token=lease_token)
    _finish(conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, status="completed",
            note=f"approval {decision}", owner=owner, lease_token=lease_token,
            finish_reason=state.finish_reason or "stop")
    asyncio.run(_harvest_memory(
        conn, tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
    ))
    return "failed" if not execution_ok else "completed"

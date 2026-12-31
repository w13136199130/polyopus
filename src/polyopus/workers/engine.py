"""Turn orchestration: entry, checkpointed tool loop and runtime hooks.

P1-09 split: streaming in ``stream_runner``, tools in ``tool_loop``, approval
resume in ``approval``, finalization in ``turn_finalize``; original names are
re-exported here for compatibility.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, cast

from polyopus.domains import runtime as _domain_runtime
from polyopus.domains.agents import models as agents_registry
from polyopus.domains.attention import service as attention
from polyopus.domains.capabilities.manifest import capabilities_hash
from polyopus.domains.capabilities.snapshot import (
    manifest_for_snapshot as manifest_for_snapshot,
)
from polyopus.domains.conversations import context_manifest as context_manifest_svc
from polyopus.domains.conversations import runs as runs_svc
from polyopus.domains.models.router import ModelRouter
from polyopus.domains.security import ai_guard
from polyopus.kernel.models import FakeModel as FakeModel
from polyopus.kernel.models import gateway as gateway_types
from polyopus.kernel.tools import (
    PLAN_SUBMIT_TOOL,
    SUBAGENT_TOOL,
    Decision,
    PolicyEngine,
    ToolRuntime,
    internal_name,
)
from polyopus.platform.errors import AppError
from polyopus.platform.events import projection
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.platform.telemetry import log as tlog
from polyopus.platform.telemetry import tracing
from polyopus.workers import async_tools
from polyopus.workers.approval import (
    resume_after_approval as resume_after_approval,
)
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
    _Cancelled,
    _DelegationPaused,
    _dispatch_briefing,
    _now,
    _refuse_call,
    _set_turn_status,
    _thread_settings,
    _with_system_briefing,
    permission_mode_of,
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
from polyopus.workers.engine_context import (
    _kb_context as _kb_context,
)
from polyopus.workers.stream_runner import (
    _mode_prompt,
    _stream_round,
    _tool_messages_parts,
    _turn,
    _user_content,
)
from polyopus.workers.tool_loop import (
    _decision_filter_runtime,
    can_parallelize,
    execute_parallel_batch,
    execute_prepared,
    prepare_call,
)
from polyopus.workers.tool_runtime import (
    _auto_approve_of,
    _gate_rules,
    _runtime_tools,
    _scope_covers,
    _security_decision,
    _security_options,
)
from polyopus.workers.turn_checkpoint import (
    HEARTBEAT_INTERVAL_SECONDS,
    LEASE_TTL_SECONDS,
    _cleanup_streaming_messages,
    _deserialize_calls,
    _deserialize_messages,
    _load_checkpoint,
    _message_blocks,
    _restore_state,
    _save_checkpoint,
    _serialize_messages,
    _StreamState,
    fail_turn,
    tail_start_of,
)
from polyopus.workers.turn_finalize import (
    _cancel_turn,
    _finish,
)

logger = tlog.get_logger("polyopus.engine")
_DUPLICATE_EXEMPT_TOOLS = frozenset({"async.result"})


def _recover_tool_batch_from_ledger(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    old_run_id: str,
    tool_round: int,
    raw_calls: list[gateway_types.ToolCallDelta],
    wire_to_internal: dict[str, str],
) -> list[tuple[str, str, str]] | None:
    """Reconstruct tool messages for a crashed batch when every call settled.

    Returns ``None`` when there is no ledger row or any call is still only an
    ``intent`` (unknown side-effect state) — callers then fail the turn safely.
    """
    if not raw_calls or not old_run_id:
        return None
    try:
        rows = conn.execute(
            "SELECT call_id, tool_key, status, result_json, error_code"
            " FROM tool_ledger WHERE tenant_id = ? AND run_id = ?"
            " AND tool_round = ?",
            (tenant_id, old_run_id, int(tool_round)),
        ).fetchall()
    except sqlite3.Error:
        return None
    by_call = {str(row["call_id"]): row for row in rows}
    recovered: list[tuple[str, str, str]] = []
    for call in raw_calls:
        call_id = call.id or f"tc_{tool_round}"
        row = by_call.get(call_id)
        if row is None or str(row["status"]) == "intent":
            return None
        internal = wire_to_internal.get(call.name, internal_name(call.name))
        output_json = str(row["result_json"] or "")
        if not output_json:
            output_json = json.dumps({
                "error": str(row["error_code"] or "TOOL_INTERRUPTED"),
                "message": "tool batch recovered from ledger",
            }, ensure_ascii=False)
        recovered.append((call_id, internal, output_json))
    return recovered


def _drain_steers(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    messages: list[gateway_types.ChatMessage],
) -> int:
    """Inject queued user interjections at a safe model boundary (LV2-04)."""
    from polyopus.domains.conversations import steer as steer_svc

    items = steer_svc.drain_pending(
        conn, store, tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
    )
    for item in items:
        messages.append(gateway_types.ChatMessage(
            role="user", content=str(item.get("text") or ""),
        ))
    return len(items)


def _save_replay(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    turn_id: str,
    run_id: str,
    tail_start: int | None,
    messages: list[gateway_types.ChatMessage],
    calls: list[dict[str, Any]],
    tool_round: int,
    delegations: int,
) -> None:
    """Store the run's tool exchange for single-step retry. Best effort: a
    finished turn must not fail because its replay did not store."""
    try:
        runs_svc.save_replay(
            conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            tail_start=tail_start, messages=messages, calls=calls,
            tool_round=tool_round, delegations=delegations,
        )
    except Exception as exc:  # noqa: BLE001 - replay only enables retry
        tlog.log(logger, 30, "turn.replay_failed", turn_id=turn_id, error=str(exc))


def _load_retry_plan(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    attempt: int,
) -> runs_svc.RetryPlan | None:
    """The step retry waiting for this run, announced on the event stream."""
    try:
        plan = runs_svc.load_retry_plan(
            conn, tenant_id=tenant_id, turn_id=turn_id, attempt=attempt,
        )
    except Exception as exc:  # noqa: BLE001 - a damaged directive degrades to a plain re-run
        tlog.log(logger, 30, "turn.step_retry_invalid", turn_id=turn_id, error=str(exc))
        runs_svc.clear_retry(conn, turn_id=turn_id)
        return None
    if plan is None:
        return None
    store.append(
        thread_id,
        "turn.resumed",
        {
            "turn_id": turn_id,
            "run_id": run_id,
            "from_step": plan.tool_round,
            "reason": "user_resume",
            "step_id": plan.step_id,
            "retry_of_run_id": plan.source_run_id,
        },
        tenant_id=tenant_id,
        turn_id=turn_id,
        run_id=run_id,
    )
    return plan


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
        registry = ModelRouter(conn, tenant_id=tenant_id)
    try:
        from polyopus.domains.tickets import external as external_exec
        from polyopus.workers import external_runner

        if external_exec.is_external_turn(conn, turn_id):
            return await external_runner.run_external_turn(
                conn, store, turn_id, owner=owner, workspace=cfg.workspace,
            )
        return await _run_turn(
            conn, store, turn_id,
            owner=owner, config=cfg, model=model,
            registry=registry, trace_id=trace_id,
        )
    except lease.LeaseLost:
        # Another worker owns this run now; never overwrite its turn state.
        raise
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
    permission = permission_mode_of(session, turn_mode=mode)
    # A thread pins its expert version at creation; that version's prompt and
    # model are the agent's identity for this conversation. Explicit config
    # and per-session model choices stay stronger than the agent default.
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
    # CAP-10: a published thread reads the frozen capability manifest. A
    # session model still wins (it is an allowed L2 override); a draft or
    # pre-CAP-08 thread has no snapshot and falls back to the pinned config.
    snapshot = _thread_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        version_id=turn_version_id,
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

        settings = load_settings()
        if not (is_dev_env(settings.env) and settings.allow_fake_model):
            raise AppError(
                "MODEL_NOT_CONFIGURED",
                details={"reason": "no model configured"},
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

    checkpoint = _load_checkpoint(conn, turn_id)
    resume_children = bool(checkpoint and checkpoint.get("waiting_children"))
    existing = conn.execute(
        "SELECT run_id, status, attempt FROM runs WHERE turn_id = ?"
        " ORDER BY attempt DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    now = _now()
    if (
        existing is not None
        and str(existing["status"]) == "waiting"
        and resume_children
    ):
        # P1-03: a parent parked on its durable children reuses the same run
        # attempt. The waiting lease was released on pause, so claim it again.
        run_id = str(existing["run_id"])
        attempt = int(existing["attempt"])
        lease_token = lease.claim(conn, run_id, owner, LEASE_TTL_SECONDS)
        if not lease_token:
            raise lease.LeaseLost(f"run {run_id} is owned by another worker")
        lease.start_heartbeat(
            conn, run_id, owner, lease_token,
            ttl=LEASE_TTL_SECONDS, interval=HEARTBEAT_INTERVAL_SECONDS,
        )
        _set_turn_status(conn, turn_id, "running", now)
    else:
        if existing is not None and str(existing["status"]) in (
            "leased", "running", "waiting",
        ):
            raise AppError(
                "THREAD_TURN_ACTIVE",
                details={
                    "turn_id": turn_id, "status": str(existing["status"]),
                },
            )
        attempt = 1 if existing is None else int(existing["attempt"]) + 1
        run_id = "run_" + secrets.token_hex(8)
        try:
            conn.execute(
                """
                INSERT INTO runs
                  (tenant_id, run_id, turn_id, attempt, status, lease_owner, lease_until,
                   heartbeat_at, last_step_idx, started_at, capabilities_hash)
                VALUES (?, ?, ?, ?, 'leased', ?, ?, ?, -1, ?, ?)
                """,
                (tenant_id, run_id, turn_id, attempt, owner,
                 now + LEASE_TTL_SECONDS, now, now,
                 run_capabilities_hash),
            )
        except sqlite3.IntegrityError as exc:
            # two workers raced the same turn: UNIQUE(turn_id, attempt) decides
            raise AppError("THREAD_TURN_ACTIVE",
                           details={"turn_id": turn_id, "status": "race"}) from exc
        conn.commit()
        lease_token = lease.claim(conn, run_id, owner, LEASE_TTL_SECONDS)
        if not lease_token:
            raise lease.LeaseLost(f"run {run_id} is owned by another worker")
        lease.start_heartbeat(
            conn, run_id, owner, lease_token,
            ttl=LEASE_TTL_SECONDS, interval=HEARTBEAT_INTERVAL_SECONDS,
        )
        _set_turn_status(conn, turn_id, "running", now)
    if checkpoint is not None:
        store.append(
            thread_id,
            "turn.resumed",
            {
                "turn_id": turn_id,
                "run_id": run_id,
                "from_step": int(checkpoint.get("tool_round") or 0),
                "reason": (
                    "waiting_children" if resume_children else "lease_expired"
                ),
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
    # O-17: one batch snapshot of tool switches for the whole turn.
    tool_access = tools_svc.tool_enablement(
        conn, tenant_id=tenant_id, agent_id=quota_agent,
    )
    if mode in ("act", "plan"):
        runtime_tools = _runtime_tools(
            conn, tenant_id=tenant_id,
            workspace=cfg.workspace, agent_id=quota_agent, session=session,
            allowed_tools=snapshot.tools,
            allowed_subagents=snapshot.subagents,
            subagent_specs=snapshot.subagent_specs,
            allowed_skills=frozenset(agent_ctx.skills),
            tool_access=tool_access,
            mode=mode,
        )
    else:
        runtime_tools = {}
    decision_ctx, runtime_tools = _decision_filter_runtime(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        query=user_content, agent_ctx=agent_ctx, runtime_tools=runtime_tools,
        version_id=turn_version_id,
    )
    if decision_ctx is not None:
        agent_ctx = cast("context_svc.AgentContext", decision_ctx)
    if permission == "read":
        excluded = {SUBAGENT_TOOL}
        if mode != "plan":
            excluded.add(PLAN_SUBMIT_TOOL)
        runtime_tools = {
            key: tool for key, tool in runtime_tools.items()
            if key not in excluded
            and not tool.policy.side_effects
            and tool.policy.risk in ("low", "medium")
        }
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
            version_id=turn_version_id,
        )
    toolspecs = tuple(tool.gateway for tool in runtime_tools.values())
    wire_to_internal = {
        tool.gateway.name: key for key, tool in runtime_tools.items()
    }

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
        conn, tenant_id=tenant_id, thread_id=thread_id, agent_id=agent_id,
        ticket_id=str(turn["ticket_id"]) if turn["ticket_id"] else None,
        expert_enabled=expert_memory_enabled,
    )
    from polyopus.domains.conversations import retrieval_query as retrieval_query_svc

    retrieval_rewrite = retrieval_query_svc.build_retrieval_query(
        conn, tenant_id=tenant_id, thread_id=thread_id, query=user_content,
        current_turn_id=turn_id,
    )
    retrieval_query_text = str(
        retrieval_rewrite.get("rewrittenQuery") or user_content
    )
    memory_skipped: list[dict[str, object]] = []
    if memory_scope.enabled:
        hints = memory_svc.recall(
            conn, tenant_id, agent_id, retrieval_query_text,
            owner_ids=memory_scope.owner_ids,
        )
    else:
        hints = []
        memory_skipped.append({
            "name": "memory",
            "reason": memory_scope.skipped_reason or "disabled",
        })
    kb_ceiling_obj = _effective_kb_ids(
        session, snapshot, conn=conn, tenant_id=tenant_id, thread_id=thread_id,
    )
    allowed_kb_ids = (
        tuple(str(item) for item in kb_ceiling_obj if str(item).strip())
        if isinstance(kb_ceiling_obj, (list, tuple, set, frozenset))
        else None
    )
    memory_block = ""
    if hints:
        lines = "\n".join(f"- [{h['kind']}] {h['text']}" for h in hints)
        memory_block = f"已知记忆（供参考）：\n{lines}"
    # 会话级知识库（composer 的「知识库 · N」chip）：检索依据作为系统上下文，
    # 未选库或未命中时什么也不加，保持旧会话行为不变。
    kb_context, kb_citations = _kb_evidence(
        conn, tenant_id=tenant_id, query=retrieval_query_text,
        kb_ids=_effective_kb_ids(
            session, snapshot, conn=conn, tenant_id=tenant_id,
            thread_id=thread_id,
        ),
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
    store.append(
        thread_id,
        "context.retrieval",
        {
            **retrieval_rewrite,
            "memoryHits": len(hints),
            "knowledgeCitations": len(kb_citations),
        },
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    from polyopus.domains.conversations import compaction as context_compaction
    from polyopus.domains.conversations import context_state, token_budget

    context_settings = load_settings()
    context_data_dir = Path(context_settings.data_dir)
    calibration = token_budget.calibration_ratio(
        conn, tenant_id=tenant_id, model=resolved.model,
    )
    source: gateway_types.ModelGateway
    if model is not None:
        source = model
    elif resolved.fake:
        source = FakeModel(chunk_words=cfg.chunk_words, delay_seconds=cfg.delay_seconds)
    else:
        source = resolved.gateway
    system_prompt = _mode_prompt(agent_ctx.base_prompt, mode)
    if permission == "read" and mode == "act":
        system_prompt += (
            "\n\n当前会话权限为“仅可查看”：只能读取文件、检索资料或查看产物，"
            "不能修改文件、执行命令或调用会产生副作用的工具。"
            "请直接基于可读信息回答，不要承诺执行修改。"
        )
    skills_prompt = agent_ctx.skills_prompt
    briefing = _dispatch_briefing(session)
    briefing_tokens = token_budget.estimate_tokens(
        briefing, calibration=calibration,
    ) if briefing else 0
    tools_tokens = token_budget.estimate_tool_specs_tokens(toolspecs)
    # O-20: vision-capable models receive display derivatives within limits;
    # all other models get attachment references as text only.
    vision_max_images = (
        int(getattr(resolved.caps, "max_images", 0) or 0)
        if bool(getattr(resolved.caps, "supports_vision", False)) else 0
    )
    vision_max_image_bytes = int(
        getattr(resolved.caps, "max_image_bytes", 4_000_000) or 4_000_000
    )
    history = context_svc.message_history(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        data_dir=context_data_dir,
        vision_max_images=vision_max_images,
        vision_max_image_bytes=vision_max_image_bytes,
    )
    history_tokens = token_budget.estimate_messages_tokens(
        history, calibration=calibration,
    )
    rough_input = (
        token_budget.estimate_tokens(system_prompt, calibration=calibration)
        + token_budget.estimate_tokens(skills_prompt, calibration=calibration)
        + token_budget.estimate_tokens(memory_block, calibration=calibration)
        + token_budget.estimate_tokens(kb_context, calibration=calibration)
        + history_tokens + tools_tokens + briefing_tokens
    )
    if (
        rough_input >= context_compaction.threshold_tokens(
            resolved.caps.max_input_tokens
        )
        and len(history) > 2
    ):
        from polyopus.domains.conversations.summarizer import (
            build_model_summarizer,
            usage_recorder,
        )

        summarizer = build_model_summarizer(
            source,
            model=resolved.model,
            provider=resolved.provider_id,
            caps=resolved.caps,
            tenant_id=tenant_id,
            requested_model=resolved.model,
            turn_id=turn_id,
            run_id=run_id,
            on_attempt=usage_recorder(conn, tenant_id=tenant_id),
        )
        await asyncio.to_thread(
            context_compaction.compact_thread, conn, store,
            tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
            max_input_tokens=resolved.caps.max_input_tokens,
            mode="auto", before_tokens=rough_input,
            other_tokens=max(0, rough_input - history_tokens),
            output_reserve=token_budget.output_reserve(resolved.caps),
            summarizer=summarizer, data_dir=context_data_dir,
            calibration=calibration,
        )
        history = context_svc.message_history(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            data_dir=context_data_dir,
            vision_max_images=vision_max_images,
            vision_max_image_bytes=vision_max_image_bytes,
        )
    context_snapshot = context_state.latest_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        data_dir=context_data_dir,
    )
    summary_text = (
        str(context_snapshot.get("summary") or "")
        if context_snapshot else ""
    )
    from polyopus.domains.conversations import history_context

    _state_block, history_state_meta = history_context.build_state_context(
        conn, tenant_id=tenant_id, thread_id=thread_id,
    )
    turn_output_reserve = token_budget.output_reserve(resolved.caps)
    turn_input_budget = max(
        512, resolved.caps.max_input_tokens - turn_output_reserve,
    )
    messages, context_stats = context_svc.assemble(
        system_prompt=system_prompt,
        skills_prompt=skills_prompt,
        agent_name=agent_ctx.name,
        memory=memory_block,
        knowledge=kb_context,
        history=history,
        current_user_content=user_content,
        max_input_tokens=resolved.caps.max_input_tokens,
        output_reserve=turn_output_reserve,
        summary=summary_text,
        tools_tokens=tools_tokens,
        extra_tokens=briefing_tokens,
        calibration=calibration,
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
    tools_enabled = True
    delegations = 0
    # Everything the run appends after this index is its own tool exchange —
    # what the replay keeps so one failed step can be retried later.
    tail_start: int | None = len(messages)
    replay_calls: list[dict[str, Any]] = []
    retry_plan: runs_svc.RetryPlan | None = None
    waiting_children_round = False
    if checkpoint is not None:
        saved_messages = _deserialize_messages(checkpoint.get("messages"))
        if saved_messages:
            messages = saved_messages
        tail_start = tail_start_of(checkpoint)
        tool_round = int(checkpoint.get("tool_round") or 0)
        delegations = int(checkpoint.get("delegations") or 0)
        if checkpoint.get("batch_in_flight"):
            saved_calls = _deserialize_calls(checkpoint.get("pending_calls"))
            recovered = _recover_tool_batch_from_ledger(
                conn,
                tenant_id=tenant_id,
                old_run_id=str(checkpoint.get("run_id") or ""),
                tool_round=tool_round,
                raw_calls=saved_calls,
                wire_to_internal=wire_to_internal,
            )
            if recovered is None:
                raise AppError(
                    "INTERNAL_ERROR",
                    message="turn interrupted during tool execution",
                )
            message_id = str(
                checkpoint.get("message_id") or ("msg_" + secrets.token_hex(8))
            )
            state = _restore_state(checkpoint.get("state"))
            for call_id, internal, output_json in recovered:
                tool_content = (
                    output_json if internal == "artifact.read"
                    else output_json[:16000]
                )
                messages.append(gateway_types.ChatMessage(
                    role="tool",
                    content=ai_guard.wrap_untrusted_tool_output(
                        tool_content, tool_key=internal,
                    ),
                    tool_call_id=call_id,
                ))
            pending_calls = []
        elif checkpoint.get("model_in_flight"):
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
                cached_write_tokens=int(tokens.get("cached_write_tokens") or 0),
                finish_reason=str(tokens.get("finish_reason") or ""),
                model_rounds=int(tokens.get("model_rounds") or 0),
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
        retry_plan = _load_retry_plan(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, attempt=attempt,
        )
        if retry_plan is not None:
            # Single-step retry: continue from the stored exchange instead of
            # a blank round. The retried call goes through the same policy
            # gate as any other call once the loop below plans it.
            messages.extend(retry_plan.prefix)
            pending_calls = [retry_plan.call]
            tool_round = retry_plan.tool_round
            delegations = retry_plan.delegations

    if checkpoint is not None and resume_children:
        from polyopus.workers.subagent_runtime import (
            active_child_count,
            child_results_message,
        )

        if active_child_count(
            conn, tenant_id=tenant_id, parent_turn_id=turn_id,
        ):
            _set_turn_status(conn, turn_id, "waiting_children")
            conn.execute(
                "UPDATE runs SET status = 'waiting', lease_owner = NULL,"
                " lease_until = NULL, lease_token = NULL WHERE run_id = ?",
                (run_id,),
            )
            lease.stop_heartbeat(run_id, lease_token)
            conn.commit()
            return "waiting_children"
        results_text = child_results_message(
            conn, tenant_id=tenant_id, parent_turn_id=turn_id,
        )
        if results_text:
            messages.append(gateway_types.ChatMessage(
                role="user",
                content=(
                    "【系统回填的子智能体结果】\n"
                    + ai_guard.wrap_untrusted_tool_output(
                        results_text, source="subagent",
                    )
                ),
            ))
        _save_checkpoint(
            conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            messages=messages, state=state, tool_round=tool_round,
            delegations=delegations, message_id=message_id,
            model_in_flight=False, pending_calls=[],
            batch_in_flight=False, owner=owner,
            lease_token=lease_token, tail_start=tail_start,
        )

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
    permission_raw = str(session.get("permissionMode") or "").strip().lower()
    if permission_raw == "full" or (
        permission_raw == ""
        and str(session.get("approvalPolicy") or "ask") == "auto"
    ):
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
    duplicate_signature: tuple[str, str] | None = None
    duplicate_streak = 0
    last_request_wire: tuple[gateway_types.ChatMessage, ...] = ()
    last_request_base_len = 0
    last_manifest_id = ""
    session_hash = context_manifest_svc.settings_hash(session)
    active_skill_tools: set[str] | None = None

    def _observe_skill_tools(internal: str, output_json: str) -> None:
        nonlocal active_skill_tools
        if internal != "skill.read":
            return
        try:
            parsed = json.loads(output_json)
        except (TypeError, ValueError):
            return
        if isinstance(parsed, dict) and isinstance(parsed.get("output"), dict):
            parsed = parsed["output"]
        raw = parsed.get("allowed_tools") if isinstance(parsed, dict) else None
        if not isinstance(raw, list):
            return
        allowed = {
            internal_name(str(item).strip())
            for item in raw
            if str(item).strip()
        }
        if not allowed:
            return
        active_skill_tools = (
            allowed if active_skill_tools is None
            else active_skill_tools & allowed
        )

    def _pause_extra() -> dict[str, Any]:
        tail = (
            messages[last_request_base_len:]
            if last_request_base_len and len(messages) >= last_request_base_len
            else []
        )
        return {
            "approval": {
                "v": 1,
                "base_messages": _serialize_messages(list(last_request_wire)),
                "tail_messages": _serialize_messages(list(tail)),
                "manifest_id": last_manifest_id,
                "requested_model": resolved.model,
                "provider_id": resolved.provider_id,
                "caps": asdict(resolved.caps),
                "settings": session,
                "settings_hash": session_hash,
                "capabilities_hash": run_capabilities_hash,
                "model_hint": model_hint or resolved.model,
                "skipped": list(memory_skipped),
            },
        }

    from polyopus.domains.conversations import context_envelope as envelope_svc

    main_envelope = envelope_svc.build_envelope(
        conn, tenant_id=tenant_id, thread_id=thread_id, kind="main",
        scope_id=run_id, parent_scope_id=thread_id, goal=user_content,
        turn_id=turn_id, agent_id=quota_agent, query=retrieval_query_text,
        budget={
            "maxInputTokens": turn_input_budget,
            "outputReserve": turn_output_reserve,
        },
        output_schema=session.get("outputSchema"),
        include_thread_history=True,
    )
    if isinstance(main_envelope.get("retrieval"), dict):
        main_envelope["retrieval"] = {
            **main_envelope["retrieval"],
            "originalQuery": retrieval_rewrite.get("originalQuery"),
            "rewrittenQuery": retrieval_rewrite.get("rewrittenQuery"),
            "rewrite": {
                "changed": bool(retrieval_rewrite.get("changed")),
                "reason": retrieval_rewrite.get("reason"),
                "signals": retrieval_rewrite.get("signals") or [],
                "contexts": retrieval_rewrite.get("contexts") or [],
            },
            "memoryHits": len(hints),
            "knowledgeHits": len(kb_citations),
            "plan": history_state_meta.get("plan") or {},
            "evidence": history_state_meta.get("evidence") or {},
            "historyTrimmed": bool(history_state_meta.get("trimmed")),
        }

    while True:
        if waiting_children_round:
            child_ids = [
                str(row["delegation_id"])
                for row in conn.execute(
                    "SELECT delegation_id FROM subagent_runs"
                    " WHERE tenant_id = ? AND parent_turn_id = ? AND durable = 1"
                    " AND status IN ('queued', 'running', 'waiting_approval')",
                    (tenant_id, turn_id),
                ).fetchall()
            ]
            _save_checkpoint(
                conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                messages=messages, state=state, tool_round=tool_round,
                delegations=delegations, message_id=message_id,
                model_in_flight=False, pending_calls=[],
                batch_in_flight=False, owner=None, lease_token=None,
                tail_start=tail_start,
                extra={
                    "waiting_children": True,
                    "child_run_ids": child_ids,
                },
            )
            _save_replay(
                conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                tail_start=tail_start, messages=messages, calls=replay_calls,
                tool_round=tool_round, delegations=delegations,
            )
            lease.stop_heartbeat(run_id, lease_token)
            lease.release(conn, run_id, owner, token=lease_token)
            conn.execute(
                "UPDATE runs SET status = 'waiting' WHERE run_id = ?",
                (run_id,),
            )
            _set_turn_status(conn, turn_id, "waiting_children")
            conn.commit()
            try:
                from polyopus.workers.subagent_runtime import (
                    maybe_resume_parent,
                )

                maybe_resume_parent(
                    conn, store, tenant_id=tenant_id,
                    parent_turn_id=turn_id,
                )
            except Exception:  # noqa: BLE001 - resume is a worker concern
                pass
            return "waiting_children"
        if not pending_calls:
            _drain_steers(
                conn, store, tenant_id=tenant_id, thread_id=thread_id,
                turn_id=turn_id, messages=messages,
            )
            _save_checkpoint(
                conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                messages=messages, state=state, tool_round=tool_round,
                delegations=delegations, message_id=message_id,
                model_in_flight=True, pending_calls=[],
                batch_in_flight=False, owner=owner,
                lease_token=lease_token, tail_start=tail_start,
            )
            reasoning_cfg = None
            if resolved.caps.supports_reasoning and resolved.caps.reasoning_effort in (
                "low", "medium", "high", "max",
            ):
                reasoning_cfg = gateway_types.ReasoningConfig(
                    effort=resolved.caps.reasoning_effort,
                )
            if tools_enabled:
                if active_skill_tools is None:
                    request_tools = toolspecs
                else:
                    allowed_keys = set(active_skill_tools) | {"skill.read"}
                    request_tools = tuple(
                        tool.gateway for key, tool in runtime_tools.items()
                        if key in allowed_keys
                    )
            else:
                request_tools = ()
            wire_tools = request_tools
            wire = context_manifest_svc.prepare_wire(
                _with_system_briefing(messages, briefing),
                wire_tools,
                max_input_tokens=resolved.caps.max_input_tokens,
                output_reserve=turn_output_reserve,
            )
            if wire_tools and not wire.tools:
                tools_enabled = False
            request_output_limit = token_budget.request_output_budget(
                resolved.caps, input_tokens=wire.wire_input_tokens,
            )
            request = gateway_types.ModelRequest(
                model=resolved.model,
                messages=wire.messages,
                max_output_tokens=request_output_limit,
                tools=wire.tools,
                reasoning=reasoning_cfg,
                tenant_id=tenant_id,
                trace_id=trace_id,
            )
            manifest = context_manifest_svc.record_manifest(
                conn,
                tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
                run_id=run_id, round=state.model_rounds + 1, kind="chat",
                request=request, requested_model=resolved.model,
                effective_model=resolved.model, provider=resolved.provider_id,
                caps=resolved.caps, settings_hash_value=session_hash,
                capabilities_hash=run_capabilities_hash,
                window_tokens=token_budget.context_window(resolved.caps),
                input_budget=turn_input_budget,
                output_reserve=turn_output_reserve,
                dropped=context_manifest_svc.merge_dropped(
                    context_manifest_svc.dropped_from_stats(context_stats),
                    wire.dropped,
                ),
                skipped=memory_skipped,
                envelope=main_envelope,
                refs={
                    "skills": list(agent_ctx.skills),
                    "knowledge": list(allowed_kb_ids or []),
                    "memory": {
                        "enabled": bool(memory_scope.enabled),
                        "owners": list(memory_scope.owner_ids),
                        "skipped": memory_skipped,
                    },
                    "artifacts": main_envelope.get("artifacts") or [],
                    "summary": {
                        "snapshotId": (
                            context_snapshot.get("snapshotId")
                            if isinstance(context_snapshot, dict) else None
                        ),
                    },
                    "toolEvidence": history_state_meta.get("evidence") or {},
                    "planContext": history_state_meta.get("plan") or {},
                    "retrievalRewrite": {
                        "changed": bool(retrieval_rewrite.get("changed")),
                        "reason": retrieval_rewrite.get("reason"),
                        "originalQuery": retrieval_rewrite.get("originalQuery"),
                        "rewrittenQuery": retrieval_rewrite.get("rewrittenQuery"),
                    },
                },
                policy_hash=context_manifest_svc.settings_hash({
                    "autoTools": list(auto_tools),
                    "maxRisk": auto_max_risk,
                    "approvedTools": (
                        list(session_approved)
                        if isinstance(session_approved, list) else []
                    ),
                }),
                replaced_manifest_id=last_manifest_id,
                scope_kind="main",
                scope_id=run_id,
                parent_scope_id=thread_id,
                retrieval=main_envelope.get("retrieval") or {},
                degraded_reason=(
                    "wire_context_over_budget" if wire.over_budget
                    else (
                        "compaction_degraded"
                        if context_snapshot and context_snapshot.get("degraded")
                        else ""
                    )
                ),
            )
            last_manifest_id = str(manifest["manifestId"])
            last_request_wire = request.messages
            last_request_base_len = len(messages)
            usage_base = (
                state.input_tokens, state.output_tokens,
                state.cached_tokens, state.cached_write_tokens,
            )
            try:
                calls = await _stream_round(
                    store, source, request, state,
                    thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                    tenant_id=tenant_id, message_id=message_id, conn=conn,
                    owner=owner, lease_token=lease_token,
                    provider_id=resolved.provider_id, caps=resolved.caps,
                )
            except _Cancelled:
                _cancel_turn(
                    conn, store, tenant_id=tenant_id, thread_id=thread_id,
                    turn_id=turn_id, run_id=run_id, state=state,
                    message_id=message_id, model=resolved.model,
                    owner=owner, lease_token=lease_token,
                )
                return "cancelled"
            context_manifest_svc.attach_usage(
                conn, manifest_id=last_manifest_id,
                usage={
                    "inputTokens": state.input_tokens - usage_base[0],
                    "outputTokens": state.output_tokens - usage_base[1],
                    "cachedTokens": state.cached_tokens - usage_base[2],
                    "cacheWriteTokens": state.cached_write_tokens - usage_base[3],
                },
            )
            if not calls:
                if _drain_steers(
                    conn, store, tenant_id=tenant_id, thread_id=thread_id,
                    turn_id=turn_id, messages=messages,
                ):
                    continue
                break
            if state.finish_reason == "length":
                # A length-truncated round can carry half a tool call; never
                # execute a guessed/incomplete payload. The visible answer is
                # kept and can be continued by the next user turn.
                calls = []
                break
            if tool_round >= cfg.max_tool_rounds:
                if not tools_enabled:
                    break
                # Do not discard the model's request silently. Ask once more
                # without tools so it must answer from the results collected.
                tools_enabled = False
                messages.append(gateway_types.ChatMessage(
                    role="system",
                    content=(
                        "已达到工具调用次数上限。请不要再调用工具，直接基于已有"
                        "工具结果向用户给出最终回答；信息不足时明确说明限制。"
                    ),
                ))
                continue
            tool_round += 1

            messages.append(_tool_messages_parts(calls, tool_round, state.reasoning))
            pending_calls = calls
            _save_checkpoint(
                conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                messages=messages, state=state, tool_round=tool_round,
                delegations=delegations, message_id=message_id,
                model_in_flight=False, pending_calls=calls,
                batch_in_flight=False, owner=owner,
                lease_token=lease_token, tail_start=tail_start,
            )

        raw_calls = pending_calls
        pending_calls = []
        _save_checkpoint(
            conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            messages=messages, state=state, tool_round=tool_round,
            delegations=delegations, message_id=message_id,
            model_in_flight=False, pending_calls=raw_calls,
            batch_in_flight=True, owner=owner,
            lease_token=lease_token, tail_start=tail_start,
        )
        paused = False
        planned: list[dict[str, Any]] = []
        duplicate_terminated = False
        for call in raw_calls:
            lease.assert_owned(
                conn, run_id, owner=owner, token=lease_token,
            )
            call_id = call.id or f"tc_{tool_round}"
            internal = wire_to_internal.get(call.name, internal_name(call.name))
            runtime_tool = runtime_tools.get(internal)
            spec = runtime_tool.policy if runtime_tool is not None else None
            args_valid = True
            try:
                parsed_args = json.loads(call.arguments_json or "{}")
                if not isinstance(parsed_args, dict):
                    raise ValueError("tool arguments must be a JSON object")
                args = parsed_args
            except (TypeError, ValueError):
                # Truncated/streamed tool arguments are not safe to execute
                # with a guessed empty object.
                args = {}
                args_valid = False
            risk = spec.risk if spec else "critical"
            connector = runtime_tool.connector if runtime_tool else None
            tool_label = (
                f"{connector.tool_name} · {connector.instance_name}"
                if connector is not None else internal
            )
            tool_source = connector.source if connector is not None else "builtin"
            duplicate_blocked = False
            if internal not in _DUPLICATE_EXEMPT_TOOLS:
                signature = (
                    internal,
                    json.dumps(args, sort_keys=True, ensure_ascii=False, default=str),
                )
                if signature == duplicate_signature:
                    duplicate_streak += 1
                else:
                    duplicate_signature = signature
                    duplicate_streak = 1
                if duplicate_streak >= max(1, int(cfg.max_duplicate_tool_calls)):
                    duplicate_blocked = True
                    duplicate_terminated = True
            if not args_valid:
                decision = Decision("deny", (), "tool_args_invalid")
            elif spec is None:
                decision = Decision("deny", (), "unknown tool")
            elif (
                active_skill_tools is not None
                and internal != "skill.read"
                and internal not in active_skill_tools
            ):
                decision = Decision("deny", (), "skill_tool_not_allowed")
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
                    and not tool_access.enabled(internal)
                ):
                    decision = Decision("deny", decision.matched, "tool_disabled")
                if duplicate_blocked and decision.effect != "deny":
                    decision = Decision(
                        "deny", decision.matched, "duplicate_tool_call",
                    )
            planned.append({
                "call": call,
                "call_id": call_id,
                "internal": internal,
                "runtime_tool": runtime_tool,
                "spec": spec,
                "risk": risk,
                "args": args,
                "connector": connector,
                "tool_label": tool_label,
                "tool_source": tool_source,
                "decision": decision,
            })
            if decision.effect == "ask":
                break

        # Wire call of every planned entry, for the replay record below.
        planned_calls = {
            str(entry["call_id"]): entry["call"] for entry in planned
        }

        def _append_tool_message(
            call_id: str, internal: str, source: str, output_json: str,
            _calls: dict[str, gateway_types.ToolCallDelta] = planned_calls,
            _round: int = tool_round,
        ) -> None:
            _observe_skill_tools(internal, output_json)
            call = _calls.get(call_id)
            if call is not None and tail_start is not None:
                replay_calls.append(runs_svc.replay_call(
                    run_id=run_id, call_id=call_id, internal=internal,
                    tool_round=_round, call=call,
                    tail_index=len(messages) - tail_start,
                ))
            tool_content = (
                output_json if internal == "artifact.read"
                else output_json[:16000]
            )
            messages.append(
                gateway_types.ChatMessage(
                    role="tool",
                    content=ai_guard.wrap_untrusted_tool_output(
                        tool_content, tool_key=internal, source=source,
                    ),
                    tool_call_id=call_id,
                )
            )

        async def _execute_group(
            group_prepared: list[dict[str, Any]],
        ) -> tuple[list[tuple[str, bool]], bool]:
            return await execute_parallel_batch(
                conn, store, group_prepared, turn_id=turn_id,
            )

        index = 0
        while index < len(planned):
            entry = planned[index]
            call = entry["call"]
            call_id = str(entry["call_id"])
            internal = str(entry["internal"])
            runtime_tool = entry["runtime_tool"]
            spec = entry["spec"]
            risk = str(entry["risk"])
            tool_label = str(entry["tool_label"])
            tool_source = str(entry["tool_source"])
            decision = entry["decision"]
            gateway_spec = runtime_tool.gateway if runtime_tool else None
            if (
                active_skill_tools is not None
                and internal != "skill.read"
                and internal not in active_skill_tools
                and decision.effect != "deny"
            ):
                decision = Decision(
                    "deny", decision.matched, "skill_tool_not_allowed",
                )

            if spec is not None and decision.effect == "allow":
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
                                cfg=cfg, owner=owner, lease_token=lease_token,
                                ticket_id=str(ticket_id) if ticket_id else None,
                            )
                            if cfg.durable_subagents:
                                waiting_children_round = True
                        except _DelegationPaused:
                            lease.stop_heartbeat(run_id, lease_token)
                            _save_checkpoint(
                                conn, tenant_id=tenant_id, turn_id=turn_id,
                                run_id=run_id, messages=messages, state=state,
                                tool_round=tool_round, delegations=delegations,
                                message_id=message_id, model_in_flight=False,
                                pending_calls=[], batch_in_flight=False,
                                owner=None, lease_token=None,
                                tail_start=tail_start, extra=_pause_extra(),
                            )
                            _save_replay(
                                conn, tenant_id=tenant_id, turn_id=turn_id,
                                run_id=run_id, tail_start=tail_start,
                                messages=messages, calls=replay_calls,
                                tool_round=tool_round, delegations=delegations,
                            )
                            return "waiting_approval"
                        except _Cancelled:
                            _cancel_turn(
                                conn, store, tenant_id=tenant_id,
                                thread_id=thread_id, turn_id=turn_id,
                                run_id=run_id, state=state,
                                message_id=message_id, model=resolved.model,
                                owner=owner, lease_token=lease_token,
                            )
                            return "cancelled"
                    _append_tool_message(
                        call_id, internal, tool_source, output_json,
                    )
                    index += 1
                    continue
                if (
                    runtime_tool is not None
                    and runtime_tool.connector is None
                    and gateway_spec is not None
                    and gateway_spec.execution == "async"
                ):
                    assert cfg.workspace is not None  # async builtin tools need it
                    try:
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
                                obligations=decision.obligations,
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
                    _append_tool_message(
                        call_id, internal, tool_source, output_json,
                    )
                    index += 1
                    continue

                if cfg.tool_parallel_readonly and can_parallelize(
                    runtime_tool, internal,
                ):
                    group_prepared: list[dict[str, Any]] = []
                    j = index
                    while j < len(planned):
                        next_entry = planned[j]
                        next_spec = next_entry["spec"]
                        next_rt = next_entry["runtime_tool"]
                        next_internal = str(next_entry["internal"])
                        if (
                            next_spec is None
                            or next_entry["decision"].effect != "allow"
                            or next_internal == SUBAGENT_TOOL
                            or next_rt is None
                            or next_rt.connector is not None
                            or next_rt.gateway.execution == "async"
                            or not can_parallelize(next_rt, next_internal)
                        ):
                            break
                        next_call = next_entry["call"]
                        group_prepared.append(prepare_call(
                            conn, store,
                            internal=next_internal,
                            arguments_json=next_call.arguments_json,
                            call_id=str(next_entry["call_id"]),
                            risk=str(next_entry["risk"]),
                            run_id=run_id, thread_id=thread_id,
                            turn_id=turn_id, tenant_id=tenant_id,
                            tool_round=tool_round, workspace=cfg.workspace,
                            runtime_tool=next_rt,
                            display_name=str(next_entry["tool_label"]),
                            allowed_skills=agent_ctx.skills,
                            allowed_kb_ids=allowed_kb_ids,
                            memory_owner_ids=memory_scope.owner_ids,
                            memory_enabled=memory_scope.enabled,
                            timeout_seconds=cfg.tool_timeout_seconds,
                            obligations=next_entry["decision"].obligations,
                        ))
                        j += 1
                    results, was_cancelled = await _execute_group(group_prepared)
                    if was_cancelled:
                        _cancel_turn(
                            conn, store, tenant_id=tenant_id,
                            thread_id=thread_id, turn_id=turn_id,
                            run_id=run_id, state=state,
                            message_id=message_id, model=resolved.model,
                            owner=owner, lease_token=lease_token,
                        )
                        return "cancelled"
                    for next_entry, (output_json, _ok) in zip(
                        planned[index:j], results, strict=True,
                    ):
                        _append_tool_message(
                            str(next_entry["call_id"]),
                            str(next_entry["internal"]),
                            str(next_entry["tool_source"]),
                            output_json,
                        )
                    index = j
                    continue

                prepared = prepare_call(
                    conn, store, internal=internal,
                    arguments_json=call.arguments_json,
                    call_id=call_id, risk=risk, run_id=run_id,
                    thread_id=thread_id, turn_id=turn_id,
                    tenant_id=tenant_id, tool_round=tool_round,
                    workspace=cfg.workspace, runtime_tool=runtime_tool,
                    display_name=tool_label, allowed_skills=agent_ctx.skills,
                    allowed_kb_ids=allowed_kb_ids,
                    memory_owner_ids=memory_scope.owner_ids,
                    memory_enabled=memory_scope.enabled,
                    timeout_seconds=cfg.tool_timeout_seconds,
                    obligations=decision.obligations,
                )
                try:
                    with tracing.span(
                        "tool.call", tool=internal, turn_id=turn_id,
                    ):
                        output_json, _ok = await execute_prepared(
                            conn, store, prepared, turn_id=turn_id,
                        )
                except _Cancelled:
                    _cancel_turn(
                        conn, store, tenant_id=tenant_id,
                        thread_id=thread_id, turn_id=turn_id,
                        run_id=run_id, state=state,
                        message_id=message_id, model=resolved.model,
                        owner=owner, lease_token=lease_token,
                    )
                    return "cancelled"
                _append_tool_message(
                    call_id, internal, tool_source, output_json,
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
                        call_id=call_id,
                        reasoning=state.reasoning,
                    ),
                )
                _set_turn_status(conn, turn_id, "waiting_approval")
                lease.release(conn, run_id, owner, token=lease_token)
                lease.stop_heartbeat(run_id, lease_token)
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
                elif decision.reason == "tool_args_invalid":
                    code = "TOOL_ARGS_INVALID"
                elif decision.reason == "skill_tool_not_allowed":
                    code = "TOOL_NOT_ALLOWED"
                elif decision.reason == "duplicate_tool_call":
                    code = "tool_duplicate_call"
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
                _append_tool_message(
                    call_id, internal, tool_source, output_json,
                )
            index += 1
        if duplicate_terminated:
            tools_enabled = False
        if retry_plan is not None and not paused:
            # The retried call's fresh result is in. Put back the same-round
            # siblings that followed it — with their original results, they
            # are not re-run — so the assistant tool_calls message above
            # stays fully answered, and a later retry of this call finds them.
            followup_at = len(messages) - int(tail_start or 0)
            messages.extend(retry_plan.followup)
            replay_calls.extend(
                {**entry, "index": followup_at + offset,
                 "prefixLen": followup_at + offset}
                for offset, entry in enumerate(retry_plan.followup_calls)
            )
            runs_svc.clear_retry(conn, turn_id=turn_id)
            retry_plan = None
        if paused:
            _save_checkpoint(
                conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                messages=messages, state=state, tool_round=tool_round,
                delegations=delegations, message_id=message_id,
                model_in_flight=False, pending_calls=[],
                batch_in_flight=False, owner=None, lease_token=None,
                tail_start=tail_start, extra=_pause_extra(),
            )
            _save_replay(
                conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                tail_start=tail_start, messages=messages, calls=replay_calls,
                tool_round=tool_round, delegations=delegations,
            )
            return "waiting_approval"
        _save_checkpoint(
            conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            messages=messages, state=state, tool_round=tool_round,
            delegations=delegations, message_id=message_id,
            model_in_flight=False, pending_calls=[],
            batch_in_flight=False, owner=owner,
            lease_token=lease_token, tail_start=tail_start,
        )

    lease.assert_owned(conn, run_id, owner=owner, token=lease_token)
    _save_replay(
        conn, tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        tail_start=tail_start, messages=messages, calls=replay_calls,
        tool_round=tool_round, delegations=delegations,
    )
    if not state.text.strip() and (tool_round > 0 or not tools_enabled):
        state.text = (
            "工具调用已完成，但模型没有返回最终文字。"
            "请重试，或把需求拆成更具体的一步。"
        )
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
    conn.execute("UPDATE runs SET last_step_idx = 0 WHERE run_id = ?", (run_id,))
    conn.commit()

    if state.input_tokens > 0:
        try:
            from polyopus.domains.conversations import token_budget

            token_budget.record_usage_calibration(
                conn, tenant_id=tenant_id, model=resolved.model,
                estimated_tokens=context_stats.estimated_tokens,
                actual_tokens=state.input_tokens,
            )
        except Exception:  # noqa: BLE001 - calibration is advisory
            pass

    _finish(conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, status="completed",
            owner=owner, lease_token=lease_token,
            finish_reason=state.finish_reason or "stop")
    await _harvest_memory(conn, tenant_id=tenant_id, thread_id=thread_id,
                          turn_id=turn_id)
    return "completed"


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

"""Tool-loop helpers: decision filtering and tool execution (P1-09).

Extracted from ``workers/engine.py`` without behavior changes; re-exported
by the engine facade for compatibility.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import threading
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

from polyopus.domains.conversations import runs as runs_svc
from polyopus.kernel.tools import (
    NON_WORKSPACE_TOOLS,
    SKILL_READ_TOOL,
    SUBAGENT_TOOL,
    ToolError,
    dispatch,
)
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers.engine_common import (
    _args_of,
    _cancel_requested,
    _Cancelled,
    _now,
    _record_file_artifact,
)
from polyopus.workers.tool_runtime import _redact_args_preview, _RuntimeTool


def _decision_filter_runtime(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    query: str,
    agent_ctx: object,
    runtime_tools: dict[str, _RuntimeTool],
    version_id: str | None = None,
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
                    version_id=version_id,
                )
        return new_ctx, filtered
    except Exception:  # noqa: BLE001 - routing is an optimization, fail open
        return agent_ctx, runtime_tools


MAX_TOOL_WORKERS = 8
DEFAULT_TOOL_TIMEOUT_SECONDS = 300.0
# Pure local/network read-only tools that never touch the DB connection and
# can safely run concurrently inside a bounded executor. Everything else
# (writes, approvals, MCP/plugin/skill, DB-backed builtins) stays serial.
PARALLEL_READONLY_TOOLS = frozenset({
    "fs.read", "fs.list", "fs.glob", "fs.grep", "time.now", "web.fetch",
})

_POOL_LOCK = threading.Lock()
_TOOL_POOL: ThreadPoolExecutor | None = None


def tool_pool() -> ThreadPoolExecutor:
    return _tool_pool()


def _tool_pool() -> ThreadPoolExecutor:
    global _TOOL_POOL
    with _POOL_LOCK:
        if _TOOL_POOL is None:
            _TOOL_POOL = ThreadPoolExecutor(
                max_workers=MAX_TOOL_WORKERS,
                thread_name_prefix="tool-inline",
            )
        return _TOOL_POOL


def shutdown_tool_pool(*, wait: bool = False) -> bool:
    """O-18: stop accepting inline tool work and drop queued tasks."""
    global _TOOL_POOL
    with _POOL_LOCK:
        pool = _TOOL_POOL
        _TOOL_POOL = None
    if pool is None:
        return False
    pool.shutdown(wait=wait, cancel_futures=True)
    return True


class _ToolAbandoned(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _ledger_intent(
    conn: sqlite3.Connection, prepared: dict[str, Any],
) -> dict[str, object] | None:
    now = int(prepared["now_tool"])
    args_hash = hashlib.sha256(
        str(prepared["arguments_json"]).encode("utf-8"),
    ).hexdigest()
    try:
        existing = conn.execute(
            "SELECT status, result_json, error_code FROM tool_ledger"
            " WHERE tenant_id = ? AND run_id = ? AND tool_round = ?"
            " AND call_id = ?",
            (
                prepared["tenant_id"], prepared["run_id"],
                int(prepared["tool_round"]), prepared["call_id"],
            ),
        ).fetchone()
        if (
            existing is not None
            and bool(prepared.get("side_effects"))
            and str(existing["status"]) in ("completed", "indeterminate")
        ):
            # Completed/indeterminate side effects are final for this exact
            # call id. A retry may surface the recorded outcome but must never
            # invoke the external effect again.
            return {
                "status": str(existing["status"]),
                "result_json": existing["result_json"],
                "error_code": existing["error_code"],
            }
        conn.execute(
            "INSERT INTO tool_ledger"
            " (tenant_id, run_id, tool_round, call_id, tool_key, args_hash,"
            "  idempotency_key, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'intent', ?, ?)"
            " ON CONFLICT(tenant_id, run_id, tool_round, call_id) DO UPDATE SET"
            "  tool_key = excluded.tool_key, args_hash = excluded.args_hash,"
            "  idempotency_key = excluded.idempotency_key,"
            "  status = 'intent', result_json = NULL, error_code = NULL,"
            "  updated_at = excluded.updated_at",
            (
                prepared["tenant_id"], prepared["run_id"],
                int(prepared["tool_round"]), prepared["call_id"],
                prepared["internal"], args_hash,
                str(prepared.get("idempotency_key") or ""), now, now,
            ),
        )
        conn.commit()
    except sqlite3.Error:
        # Ledger is a recovery aid; never block a tool on an old schema.
        pass
    return None


def _ledger_result(
    conn: sqlite3.Connection,
    prepared: dict[str, Any],
    *,
    status: str,
    result_json: str | None,
    error_code: str | None,
) -> None:
    try:
        conn.execute(
            "UPDATE tool_ledger SET status = ?, result_json = ?, error_code = ?,"
            " updated_at = ? WHERE tenant_id = ? AND run_id = ?"
            " AND tool_round = ? AND call_id = ?",
            (
                status, result_json, error_code, _now(),
                prepared["tenant_id"], prepared["run_id"],
                int(prepared["tool_round"]), prepared["call_id"],
            ),
        )
    except sqlite3.Error:
        pass


def can_parallelize(runtime_tool: _RuntimeTool | None, internal: str) -> bool:
    if internal not in PARALLEL_READONLY_TOOLS or runtime_tool is None:
        return False
    if runtime_tool.connector is not None or runtime_tool.plugin is not None:
        return False
    policy = runtime_tool.policy
    gateway = runtime_tool.gateway
    return (
        not policy.side_effects
        and policy.risk in ("low", "medium")
        and gateway.execution != "async"
    )


def _is_parallel_readonly(prepared: dict[str, Any]) -> bool:
    internal = str(prepared["internal"])
    runtime_tool = prepared.get("runtime_tool")
    if not can_parallelize(runtime_tool, internal):
        return False
    return True


def prepare_call(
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
    allowed_skills: Iterable[str] | None = None,
    skill_workspace_root: Path | None = None,
    allowed_kb_ids: Iterable[str] | None = None,
    memory_owner_ids: Iterable[str] | None = None,
    memory_enabled: bool = True,
    timeout_seconds: float | None = None,
    obligations: Iterable[str] = (),
) -> dict[str, Any]:
    """Emit tool.started + ledger intent; returns metadata for execution."""
    connector = runtime_tool.connector if runtime_tool is not None else None
    plugin = runtime_tool.plugin if runtime_tool is not None else None
    source = "plugin" if plugin is not None else (
        connector.source if connector is not None else "builtin"
    )
    if display_name is None:
        if plugin is not None:
            display_name = f"{plugin.tool_name} · {plugin.plugin_name}"
        elif connector is not None:
            display_name = f"{connector.tool_name} · {connector.instance_name}"
        else:
            display_name = internal
    idempotency_key = "tool:" + hashlib.sha256(
        f"{tenant_id}:{run_id}:{tool_round}:{call_id}".encode(),
    ).hexdigest()[:32]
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
            "idempotency_key": idempotency_key,
            "args_preview": _redact_args_preview(
                conn, tenant_id, arguments_json,
            ),
        },
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    now_tool = _now()
    try:
        from polyopus.domains.orchestration.bridge import relay_delegation_tool

        relay_delegation_tool(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            tool_call_id=call_id, name=display_name, phase="started",
            risk=risk, args_preview=_redact_args_preview(
                conn, tenant_id, arguments_json,
            ),
        )
    except Exception:  # noqa: BLE001
        pass
    timeout = float(
        timeout_seconds
        if timeout_seconds is not None
        else (
            runtime_tool.gateway.timeout_seconds
            if runtime_tool is not None else DEFAULT_TOOL_TIMEOUT_SECONDS
        )
    )
    from polyopus.domains.tools import limits as tool_limits
    from polyopus.kernel.tools import GATEWAY_SPECS, POLICY_SPECS

    gateway_spec = (
        runtime_tool.gateway if runtime_tool is not None
        else GATEWAY_SPECS.get(internal)
    )
    policy_spec = (
        runtime_tool.policy if runtime_tool is not None
        else POLICY_SPECS.get(internal)
    )
    resolved_limits = tool_limits.resolve_limits(
        gateway_spec,
        side_effects=(
            bool(policy_spec.side_effects) if policy_spec is not None else True
        ),
        obligations=obligations,
    )
    prepared: dict[str, Any] = {
        "internal": internal,
        "arguments_json": arguments_json,
        "call_id": call_id,
        "idempotency_key": idempotency_key,
        "risk": risk,
        "run_id": run_id,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "tenant_id": tenant_id,
        "tool_round": tool_round,
        "workspace": workspace,
        "runtime_tool": runtime_tool,
        "connector": connector,
        "plugin": plugin,
        "source": source,
        "display_name": display_name,
        "allowed_skills": tuple(allowed_skills) if allowed_skills else None,
        "skill_workspace_root": skill_workspace_root,
        "allowed_kb_ids": (
            tuple(str(item) for item in allowed_kb_ids)
            if allowed_kb_ids is not None else None
        ),
        "memory_owner_ids": (
            tuple(str(item) for item in memory_owner_ids)
            if memory_owner_ids is not None else None
        ),
        "memory_enabled": bool(memory_enabled),
        "timeout_seconds": max(0.05, timeout),
        "now_tool": now_tool,
        "obligations": tuple(str(item) for item in obligations),
        "limits": resolved_limits,
        "side_effects": (
            bool(policy_spec.side_effects) if policy_spec is not None else True
        ),
        "cache_ttl_seconds": resolved_limits.cache_ttl_seconds,
        "rate_limit_per_minute": resolved_limits.rate_limit_per_minute,
        "cost_micros": resolved_limits.cost_micros,
        "cacheable": resolved_limits.cacheable,
        "cache_hit": False,
    }
    if resolved_limits.cacheable:
        context_key = json.dumps({
            "kb": (
                sorted(prepared["allowed_kb_ids"])
                if prepared["allowed_kb_ids"] is not None else None
            ),
            "memoryOwners": (
                sorted(prepared["memory_owner_ids"])
                if prepared["memory_owner_ids"] is not None else None
            ),
            "memoryEnabled": bool(prepared["memory_enabled"]),
        }, sort_keys=True, ensure_ascii=False)
        prepared["cache_key"] = tool_limits.cache_key(
            tenant_id=tenant_id,
            thread_id=thread_id,
            tool_key=internal,
            arguments_json=arguments_json,
            workspace=workspace,
            context=context_key,
        )
    prepared["parallel_safe"] = _is_parallel_readonly(prepared)
    prepared["ledger_replay"] = _ledger_intent(conn, prepared)
    return prepared


def _invoke_call(
    conn: sqlite3.Connection | None, prepared: dict[str, Any],
) -> dict[str, object]:
    internal = str(prepared["internal"])
    arguments_json = str(prepared["arguments_json"])
    workspace: Path | None = prepared["workspace"]
    connector = prepared["connector"]
    plugin = prepared["plugin"]
    tenant_id = str(prepared["tenant_id"])
    thread_id = str(prepared["thread_id"])
    turn_id = str(prepared["turn_id"])
    run_id = str(prepared["run_id"])
    if plugin is not None:
        from polyopus.domains.plugins import runtime as plugin_runtime

        assert conn is not None
        return plugin_runtime.call_tool(
            conn, tenant_id=tenant_id, plugin_id=plugin.plugin_id,
            tool_name=plugin.tool_name,
            arguments=_args_of(arguments_json),
            workspace=workspace,
        )
    if connector is not None:
        from polyopus.config import load_settings
        from polyopus.domains.connectors import tool_catalog

        assert conn is not None
        return tool_catalog.call_tool(
            conn,
            tenant_id=tenant_id,
            instance_id=connector.instance_id,
            server=connector.server,
            tool_name=connector.tool_name,
            arguments=_args_of(arguments_json),
            secret_key=str(load_settings().secret_key),
        )
    if internal == SKILL_READ_TOOL:
        from polyopus.domains.skills import runtime as skill_runtime

        assert conn is not None
        args = _args_of(arguments_json)
        return skill_runtime.read_skill(
            conn,
            tenant_id=tenant_id,
            thread_id=thread_id,
            slug=args.get("slug"),  # type: ignore[arg-type]
            allowed_skills=prepared["allowed_skills"],
            workspace_root=prepared["skill_workspace_root"],
            turn_id=turn_id,
            run_id=run_id,
            reason="skill.read",
        )
    if workspace is None and internal not in NON_WORKSPACE_TOOLS:
        raise ToolError("TOOL_WORKSPACE", "工作区未配置，无法执行内置工具")
    if internal in ("fs.write", "fs.edit") and conn is not None:
        from polyopus.domains.storage import barrier as storage_barrier

        storage_barrier.assert_writes_allowed(conn, tenant_id=tenant_id)
    result = dispatch(
        internal, workspace or Path("."), arguments_json,
        conn=conn, tenant_id=tenant_id, thread_id=thread_id,
        allowed_kb_ids=prepared.get("allowed_kb_ids"),
        memory_owner_ids=prepared.get("memory_owner_ids"),
        memory_enabled=bool(prepared.get("memory_enabled", True)),
        turn_id=turn_id, run_id=run_id,
    )
    output = result.output
    if internal in ("fs.write", "fs.edit"):
        rel_path = str(output.get("path") or "")
        if rel_path:
            assert workspace is not None
            assert conn is not None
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
    return output


def _record_success(
    conn: sqlite3.Connection,
    store: EventStore,
    prepared: dict[str, Any],
    output: dict[str, object],
) -> tuple[str, bool]:
    internal = str(prepared["internal"])
    call_id = str(prepared["call_id"])
    tenant_id = str(prepared["tenant_id"])
    thread_id = str(prepared["thread_id"])
    turn_id = str(prepared["turn_id"])
    run_id = str(prepared["run_id"])
    source = str(prepared["source"])
    display_name = str(prepared["display_name"])
    tool_round = int(prepared["tool_round"])
    arguments_json = str(prepared["arguments_json"])
    now_tool = int(prepared["now_tool"])
    workspace: Path | None = prepared["workspace"]
    plugin = prepared["plugin"]
    from polyopus.domains.security import service as security_service

    output, redaction_mode = security_service.redact_tool_output(
        conn, tenant_id, output,
    )
    if redaction_mode == "block":
        raise ToolError(
            "SENSITIVE_BLOCKED", "工具输出包含疑似 API Key，已阻断",
        )
    from polyopus.domains.tools import ui as tool_ui

    output = tool_ui.apply_ui_contract(output)
    if prepared.get("cacheable") and not prepared.get("cache_hit"):
        from polyopus.domains.tools import limits as tool_limits
        from polyopus.platform.observability import metrics

        evicted = tool_limits.store_cached(prepared, output, conn)
        for _ in range(evicted):
            metrics.tool_cache_event(display_name, "eviction")
    if internal in {
        "fs.write", "fs.edit", "memory.save",
        "cron.create", "cron.update", "cron.delete", "cron.run_now",
    }:
        # A successful mutation invalidates cached read results so the next
        # read in the same thread sees the new state.
        from polyopus.domains.tools import limits as tool_limits

        tool_limits.reset_tool_cache(conn)
    output_json = json.dumps(output, ensure_ascii=False)
    from polyopus.domains.security import ai_guard

    findings = ai_guard.detect_prompt_injection(output_json)
    if findings["flagged"]:
        from polyopus.domains.audit import service as audit

        audit.record(
            conn, tenant_id=tenant_id, action="security.tool_injection.detected",
            result="warn", actor_id="system", resource_type="tool",
            resource_id=internal,
            detail={"categories": findings["categories"],
                    "toolCallId": call_id, "source": source},
        )
    original_json = output_json
    offload_meta: dict[str, object] | None = None
    if internal != "artifact.read":
        try:
            from polyopus.config import load_settings
            from polyopus.domains.conversations import offload as output_offload

            offload_workspace = workspace or Path(load_settings().workspace_dir)
            output_json, offload_meta = output_offload.maybe_offload_tool_output(
                conn, tenant_id=tenant_id, thread_id=thread_id,
                turn_id=turn_id, run_id=run_id, tool_key=internal,
                workspace=offload_workspace, output_json=output_json,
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
    event_output: object = (
        json.loads(output_json)
        if offload_meta is not None or output_json != original_json
        else output
    )
    charged_cost = 0
    if not prepared.get("cache_hit") and prepared.get("limits") is not None:
        from polyopus.domains.tools import limits as tool_limits
        from polyopus.platform.observability import metrics

        charged_cost = tool_limits.charge_tool_cost(conn, prepared)
        if charged_cost:
            metrics.tool_cost(display_name, charged_cost)
    completed_payload: dict[str, object] = {
        "tool_call_id": call_id, "output": event_output, "source": source,
        "idempotency_key": str(prepared.get("idempotency_key") or ""),
    }
    if charged_cost:
        completed_payload["usage"] = {
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_micros": charged_cost,
            "model": f"tool:{internal}",
        }
    if offload_meta is not None:
        completed_payload["artifacts"] = [offload_meta]
    _ledger_result(
        conn, prepared, status="completed",
        result_json=output_json, error_code=None,
    )
    from polyopus.domains.conversations import tool_evidence

    tool_evidence.record_tool_evidence(
        conn,
        tenant_id=tenant_id,
        thread_id=thread_id,
        turn_id=turn_id,
        run_id=run_id,
        tool_call_id=call_id,
        tool_key=internal,
        arguments_json=arguments_json,
        result_json=original_json,
        status="completed",
        offload_meta=offload_meta,
    )
    store.append(
        thread_id,
        "tool.completed",
        completed_payload,
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    if offload_meta is not None:
        store.append(
            thread_id,
            "artifact.created",
            {
                "artifact_id": str(offload_meta["artifactId"]),
                "kind": str(offload_meta["kind"]),
                "mime": str(offload_meta.get("mime") or "text/plain"),
                "size": int(str(offload_meta.get("size") or 0)),
                "ref": str(offload_meta["ref"]),
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
    if plugin is not None:
        store.append(
            thread_id,
            "plugin.call",
            {
                "plugin_id": plugin.plugin_id,
                "tool_key": plugin.tool_key,
                "tool": plugin.tool_name,
                "ok": True,
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
    conn.execute(
        """
        INSERT INTO steps
          (tenant_id, step_id, run_id, idx, kind, status, input_json,
           output_json, started_at, finished_at)
        VALUES (?, ?, ?, ?, 'tool', 'completed', ?, ?, ?, ?)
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
        (tenant_id, runs_svc.tool_step_id(run_id, tool_round, call_id), run_id,
         runs_svc.next_tool_step_idx(conn, run_id),
         arguments_json[:500], output_json[:4000], now_tool, _now()),
    )
    conn.commit()
    from polyopus.platform.observability import metrics

    try:
        from polyopus.domains.orchestration.bridge import relay_delegation_tool

        relay_delegation_tool(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            tool_call_id=call_id, name=display_name, phase="completed",
            risk=str(prepared["risk"]),
        )
    except Exception:  # noqa: BLE001
        pass
    metrics.tool_call(display_name, "ok")
    return output_json, True


def _record_failure(
    conn: sqlite3.Connection,
    store: EventStore,
    prepared: dict[str, Any],
    *,
    code: str,
    message: str,
    ledger_status: str = "failed",
    retryable: bool = False,
    indeterminate: bool = False,
) -> tuple[str, bool]:
    call_id = str(prepared["call_id"])
    tenant_id = str(prepared["tenant_id"])
    thread_id = str(prepared["thread_id"])
    turn_id = str(prepared["turn_id"])
    run_id = str(prepared["run_id"])
    source = str(prepared["source"])
    display_name = str(prepared["display_name"])
    tool_round = int(prepared["tool_round"])
    arguments_json = str(prepared["arguments_json"])
    now_tool = int(prepared["now_tool"])
    plugin = prepared["plugin"]
    from polyopus.domains.security import ai_guard

    safe_message = ai_guard.redact_output_text(message)
    if indeterminate:
        ledger_status = "indeterminate"
    output: dict[str, object] = {
        "error": code, "message": safe_message,
    }
    if indeterminate:
        output["indeterminate"] = True
        output["retryable"] = False
    output_json = json.dumps(output, ensure_ascii=False)
    _ledger_result(
        conn, prepared, status=ledger_status,
        result_json=output_json, error_code=code,
    )
    from polyopus.domains.conversations import tool_evidence

    tool_evidence.record_tool_evidence(
        conn,
        tenant_id=tenant_id,
        thread_id=thread_id,
        turn_id=turn_id,
        run_id=run_id,
        tool_call_id=call_id,
        tool_key=str(prepared["internal"]),
        arguments_json=arguments_json,
        result_json=output_json,
        status=ledger_status,
        error_code=code,
    )
    store.append(
        thread_id,
        "tool.indeterminate" if indeterminate else "tool.failed",
        {"tool_call_id": call_id, "code": code, "message": safe_message,
         "retryable": False if indeterminate else retryable, "source": source,
         "indeterminate": True if indeterminate else False,
         "idempotency_key": str(prepared.get("idempotency_key") or "")},
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    if plugin is not None:
        store.append(
            thread_id,
            "plugin.call",
            {
                "plugin_id": plugin.plugin_id,
                "tool_key": plugin.tool_key,
                "tool": plugin.tool_name,
                "ok": False,
                "indeterminate": True if indeterminate else False,
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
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
        (tenant_id, runs_svc.tool_step_id(run_id, tool_round, call_id), run_id,
         runs_svc.next_tool_step_idx(conn, run_id),
         "indeterminate" if indeterminate else "failed",
         arguments_json[:500], output_json[:4000], now_tool, _now()),
    )
    conn.commit()
    from polyopus.platform.observability import metrics

    try:
        from polyopus.domains.orchestration.bridge import relay_delegation_tool

        relay_delegation_tool(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            tool_call_id=call_id, name=display_name,
            phase="indeterminate" if indeterminate else "failed",
            risk=str(prepared["risk"]), code=code, message=safe_message,
        )
    except Exception:  # noqa: BLE001
        pass
    metrics.tool_call(
        display_name, "indeterminate" if indeterminate else "failed",
    )
    return output_json, False


def _exception_code(exc: BaseException) -> tuple[str, str]:
    if isinstance(exc, AppError):
        return exc.normalized_code(), str(exc.message or exc)
    if isinstance(exc, ToolError):
        return exc.code, str(exc)
    return "TOOL_FAILED", str(exc)


def _preflight_call(
    conn: sqlite3.Connection,
    store: EventStore,
    prepared: dict[str, Any],
) -> tuple[str, bool] | None:
    """Apply cache, cost cap and rate limit before invoking a tool.

    Returns a recorded ``(output_json, ok)`` tuple when the call was fully
    handled (cache hit or denied), or None when it should execute normally.
    """
    from polyopus.domains.tools import limits as tool_limits
    from polyopus.platform.observability import metrics

    display_name = str(prepared["display_name"])
    replay = prepared.get("ledger_replay")
    if isinstance(replay, dict):
        if str(replay.get("status")) == "completed":
            output_json = str(replay.get("result_json") or "{}")
            try:
                replay_output: object = json.loads(output_json)
            except ValueError:
                replay_output = output_json
            store.append(
                str(prepared["thread_id"]),
                "tool.completed",
                {
                    "tool_call_id": str(prepared["call_id"]),
                    "output": replay_output,
                    "source": str(prepared["source"]),
                    "idempotency_key": str(
                        prepared.get("idempotency_key") or "",
                    ),
                    "replayed": True,
                },
                tenant_id=str(prepared["tenant_id"]),
                turn_id=str(prepared["turn_id"]),
                run_id=str(prepared["run_id"]),
            )
            from polyopus.domains.conversations import tool_evidence

            tool_evidence.record_tool_evidence(
                conn,
                tenant_id=str(prepared["tenant_id"]),
                thread_id=str(prepared["thread_id"]),
                turn_id=str(prepared["turn_id"]),
                run_id=str(prepared["run_id"]),
                tool_call_id=str(prepared["call_id"]),
                tool_key=str(prepared["internal"]),
                arguments_json=str(prepared["arguments_json"]),
                result_json=output_json,
                status="completed",
            )
            return output_json, True
        if str(replay.get("status")) == "indeterminate":
            return _record_failure(
                conn, store, prepared,
                code=str(replay.get("error_code") or "tool.indeterminate"),
                message="该副作用调用已处于不确定状态，未重复执行",
                indeterminate=True,
            )
    if prepared.get("cacheable"):
        cached = tool_limits.lookup_cached(prepared, conn)
        if cached is not None:
            prepared["cache_hit"] = True
            metrics.tool_cache_event(display_name, "hit")
            try:
                return _record_success(conn, store, prepared, cached)
            except (ToolError, AppError, OSError, RuntimeError) as exc:
                code, message = _exception_code(exc)
                return _record_failure(
                    conn, store, prepared, code=code, message=message,
                )
        metrics.tool_cache_event(display_name, "miss")
    ok, message = tool_limits.check_cost_limit(conn, prepared, now=_now())
    if not ok:
        metrics.tool_cost_capped(display_name)
        return _record_failure(
            conn, store, prepared, code="TOOL_COST_CAP", message=message,
        )
    allowed, retry_after = tool_limits.consume_rate_limit(
        conn, prepared, now=float(_now()),
    )
    if not allowed:
        metrics.tool_rate_limited(display_name)
        return _record_failure(
            conn, store, prepared, code="TOOL_RATE_LIMITED",
            message=(
                f"工具 {prepared['internal']} 触发每分钟限速，"
                f"请在 {retry_after} 秒后重试"
            ),
            retryable=True,
        )
    return None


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
    allowed_skills: Iterable[str] | None = None,
    skill_workspace_root: Path | None = None,
    allowed_kb_ids: Iterable[str] | None = None,
    memory_owner_ids: Iterable[str] | None = None,
    memory_enabled: bool = True,
    timeout_seconds: float | None = None,
    obligations: Iterable[str] = (),
) -> tuple[str, bool]:
    """Run one allowed builtin, MCP or plugin tool in the bounded pool.

    Sync callers (approval resume, direct unit tests) still await the result,
    but tool timeout is enforced with ``ToolSpec.timeout_seconds`` and slow
    tools no longer run unbounded on the caller thread.
    """
    prepared = prepare_call(
        conn, store, internal=internal, arguments_json=arguments_json,
        call_id=call_id, risk=risk, run_id=run_id, thread_id=thread_id,
        turn_id=turn_id, tenant_id=tenant_id, tool_round=tool_round,
        workspace=workspace, runtime_tool=runtime_tool,
        display_name=display_name, allowed_skills=allowed_skills,
        skill_workspace_root=skill_workspace_root,
        allowed_kb_ids=allowed_kb_ids,
        memory_owner_ids=memory_owner_ids,
        memory_enabled=memory_enabled,
        timeout_seconds=timeout_seconds, obligations=obligations,
    )
    preflight = _preflight_call(conn, store, prepared)
    if preflight is not None:
        return preflight
    timeout = float(prepared["timeout_seconds"])
    future = _tool_pool().submit(_invoke_call, conn, prepared)
    try:
        output = future.result(timeout=timeout)
    except TimeoutError as exc:
        if not future.done():
            future.cancel()
            from polyopus.platform.observability import metrics

            metrics.tool_timeout(str(prepared["display_name"]))
            return _record_failure(
                conn, store, prepared, code="tool.timeout",
                message=_abandon_message("timeout", timeout),
                indeterminate=True,
            )
        code, message = _exception_code(exc)
        return _record_failure(conn, store, prepared, code=code, message=message)
    except (ToolError, AppError, OSError, RuntimeError) as exc:
        code, message = _exception_code(exc)
        return _record_failure(conn, store, prepared, code=code, message=message)
    try:
        return _record_success(conn, store, prepared, output)
    except (ToolError, AppError, OSError, RuntimeError) as exc:
        code, message = _exception_code(exc)
        return _record_failure(conn, store, prepared, code=code, message=message)


async def _await_tool_future(
    future: asyncio.Future[dict[str, object]],
    conn: sqlite3.Connection,
    turn_id: str,
    timeout_seconds: float,
) -> dict[str, object]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.05, float(timeout_seconds))
    while True:
        if _cancel_requested(conn, turn_id):
            future.cancel()
            raise _ToolAbandoned("cancelled")
        remaining = deadline - loop.time()
        if remaining <= 0:
            future.cancel()
            raise _ToolAbandoned("timeout")
        done, _ = await asyncio.wait({future}, timeout=min(0.05, remaining))
        if done:
            return future.result()


def _abandon_message(reason: str, timeout_seconds: float) -> str:
    if reason == "cancelled":
        return "tool execution abandoned because the turn was cancelled"
    return f"tool execution timed out after {timeout_seconds:g}s"


async def execute_prepared(
    conn: sqlite3.Connection,
    store: EventStore,
    prepared: dict[str, Any],
    *,
    turn_id: str,
    timeout_seconds: float | None = None,
) -> tuple[str, bool]:
    """Execute a prepared tool in the bounded pool with per-tool timeout."""
    preflight = _preflight_call(conn, store, prepared)
    if preflight is not None:
        return preflight
    timeout = float(
        timeout_seconds if timeout_seconds is not None
        else prepared.get("timeout_seconds") or DEFAULT_TOOL_TIMEOUT_SECONDS
    )
    loop = asyncio.get_running_loop()
    invoke_conn = None if prepared.get("parallel_safe") else conn
    future = loop.run_in_executor(_tool_pool(), _invoke_call, invoke_conn, prepared)
    try:
        output = await _await_tool_future(future, conn, turn_id, timeout)
    except _ToolAbandoned as exc:
        message = _abandon_message(exc.reason, timeout)
        output_json, ok = _record_failure(
            conn, store, prepared, code="tool.timeout", message=message,
            indeterminate=True,
        )
        from polyopus.platform.observability import metrics

        name = str(prepared["display_name"])
        if exc.reason == "cancelled":
            metrics.tool_cancelled(name)
            raise _Cancelled() from exc
        metrics.tool_timeout(name)
        return output_json, ok
    except (ToolError, AppError, OSError, RuntimeError) as exc:
        code, message = _exception_code(exc)
        return _record_failure(conn, store, prepared, code=code, message=message)
    try:
        return _record_success(conn, store, prepared, output)
    except (ToolError, AppError, OSError, RuntimeError) as exc:
        code, message = _exception_code(exc)
        return _record_failure(conn, store, prepared, code=code, message=message)


async def execute_parallel_batch(
    conn: sqlite3.Connection,
    store: EventStore,
    prepared_calls: list[dict[str, Any]],
    *,
    turn_id: str,
) -> tuple[list[tuple[str, bool]], bool]:
    """Run pure read-only calls concurrently; record results in input order.

    Returns ``(results, cancelled)`` where cancelled means the turn was
    cancelled mid-flight (caller should finalize the turn as cancelled).
    """
    loop = asyncio.get_running_loop()
    preflight_results: dict[int, tuple[str, bool]] = {}
    work: list[tuple[int, dict[str, Any], asyncio.Future[dict[str, object]]]] = []
    for index, prepared in enumerate(prepared_calls):
        handled = _preflight_call(conn, store, prepared)
        if handled is not None:
            preflight_results[index] = handled
            continue
        future = loop.run_in_executor(_tool_pool(), _invoke_call, None, prepared)
        work.append((index, prepared, future))

    async def wait_one(
        prepared: dict[str, Any], future: asyncio.Future[dict[str, object]],
    ) -> tuple[str, object]:
        timeout = float(
            prepared.get("timeout_seconds") or DEFAULT_TOOL_TIMEOUT_SECONDS
        )
        try:
            output = await _await_tool_future(future, conn, turn_id, timeout)
            return "ok", output
        except _ToolAbandoned as exc:
            return "abandoned", (exc.reason, timeout)
        except (ToolError, AppError, OSError, RuntimeError) as exc:
            return "error", exc

    work_outcomes = await asyncio.gather(*[
        wait_one(prepared, future) for _, prepared, future in work
    ])
    outcomes_by_index: dict[int, tuple[str, object]] = {}
    for (index, _prepared, _future), outcome in zip(
        work, work_outcomes, strict=True,
    ):
        outcomes_by_index[index] = outcome
    results: list[tuple[str, bool]] = []
    cancelled = False
    for index, prepared in enumerate(prepared_calls):
        if index in preflight_results:
            results.append(preflight_results[index])
            continue
        kind, value = outcomes_by_index[index]
        if kind == "ok":
            try:
                results.append(_record_success(
                    conn, store, prepared, value,  # type: ignore[arg-type]
                ))
            except (ToolError, AppError, OSError, RuntimeError) as exc:
                code, message = _exception_code(exc)
                results.append(_record_failure(
                    conn, store, prepared, code=code, message=message,
                ))
        elif kind == "abandoned":
            info = value
            assert isinstance(info, tuple) and len(info) == 2
            reason = str(info[0])
            timeout = float(info[1])
            results.append(_record_failure(
                conn, store, prepared, code="tool.timeout",
                message=_abandon_message(reason, timeout),
                indeterminate=True,
            ))
            from polyopus.platform.observability import metrics

            name = str(prepared["display_name"])
            if reason == "cancelled":
                metrics.tool_cancelled(name)
                cancelled = True
            else:
                metrics.tool_timeout(name)
        else:
            assert isinstance(value, BaseException)
            code, message = _exception_code(value)
            results.append(_record_failure(
                conn, store, prepared, code=code, message=message,
            ))
    return results, cancelled

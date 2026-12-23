"""Tool-loop helpers: decision filtering and tool execution (P1-09).

Extracted from ``workers/engine.py`` without behavior changes; re-exported
by the engine facade for compatibility.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from polyopus.kernel.tools import (
    NON_WORKSPACE_TOOLS,
    SKILL_READ_TOOL,
    SUBAGENT_TOOL,
    ToolError,
    dispatch,
)
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers.engine_common import _args_of, _now, _record_file_artifact
from polyopus.workers.tool_runtime import _redact_args_preview, _RuntimeTool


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
                workspace=workspace,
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
        elif internal == SKILL_READ_TOOL:
            from polyopus.domains.skills import runtime as skill_runtime

            args = _args_of(arguments_json)
            output = skill_runtime.read_skill(
                conn,
                tenant_id=tenant_id,
                thread_id=thread_id,
                slug=args.get("slug"),  # type: ignore[arg-type]
                allowed_skills=allowed_skills,
                workspace_root=skill_workspace_root,
                turn_id=turn_id,
                run_id=run_id,
                reason="skill.read",
            )
        else:
            if workspace is None and internal not in NON_WORKSPACE_TOOLS:
                raise ToolError("TOOL_WORKSPACE", "工作区未配置，无法执行内置工具")
            result = dispatch(
                internal, workspace or Path("."), arguments_json,
                conn=conn, tenant_id=tenant_id, thread_id=thread_id,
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
        offload_meta: dict[str, object] | None = None
        # artifact.read is the recovery path for an offloaded output; offloading
        # its page again would trap the model in a read -> artifact loop.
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
                offload_meta = None
        event_output: object = (
            json.loads(output_json) if offload_meta is not None else output
        )
        completed_payload: dict[str, object] = {
            "tool_call_id": call_id, "output": event_output, "source": source,
        }
        if offload_meta is not None:
            completed_payload["artifacts"] = [offload_meta]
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
                    "size": int(
                        str(offload_meta.get("size") or 0)
                    ),
                    "ref": str(offload_meta["ref"]),
                },
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            )
        ok = True
    except (ToolError, AppError, OSError, RuntimeError) as exc:
        code = (
            exc.normalized_code() if isinstance(exc, AppError)
            else exc.code if isinstance(exc, ToolError) else "TOOL_FAILED"
        )
        from polyopus.domains.security import ai_guard

        message = ai_guard.redact_output_text(str(exc))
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


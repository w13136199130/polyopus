"""Team supervisor: bounded lead-model planning + durable run metadata (LV4-01).

The planner asks the lead expert's model for a structured JSON plan of member
subtasks with explicit dependencies, validates it (member membership, task
limit, unique ids, acyclic deps), and falls back deterministically to
one-task-per-member fan-out when model calls fail or exceed the planning
budget. Plans/runs are persisted in ``team_runs``; subtasks/dependencies are
persisted on ``delegations`` rows by the orchestration service.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import sqlite3
import time
from typing import Any

from polyopus.kernel.models import gateway as gt
from polyopus.platform.errors import AppError

MODE_FANOUT = "parallel_fanout"
MODE_SUPERVISOR = "supervisor"
MODES = (MODE_FANOUT, MODE_SUPERVISOR)

DEFAULT_BUDGET: dict[str, Any] = {
    "maxTasks": 8,
    "maxPlanningRounds": 2,
    "maxPlannerTokens": 4000,
    "planningTimeoutSeconds": 10.0,
    "maxTotalSeconds": 3600,
    "maxSynthesisTokens": 1200,
    "synthesisTimeoutSeconds": 10.0,
}

_TASK_MAX_CHARS = 2000
_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S | re.I)


class PlanError(ValueError):
    pass


def _int_budget(
    raw: Any, key: str, snake: str, default: int, low: int, high: int,
) -> int:
    value = raw.get(key, raw.get(snake, default)) if isinstance(raw, dict) else default
    try:
        parsed = int(str(value))
    except (TypeError, ValueError):
        parsed = default
    return max(low, min(high, parsed))


def normalize_budget(
    routing: dict[str, Any] | None,
    raw: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge team routing defaults with per-run budget overrides."""
    merged: dict[str, Any] = {}
    for source in (routing or {}, raw or {}):
        if not isinstance(source, dict):
            continue
        budget = source.get("budget")
        if isinstance(budget, dict):
            merged.update(budget)
        for key in DEFAULT_BUDGET:
            if key in source:
                merged[key] = source[key]
    timeout_raw = (
        merged.get("planningTimeoutSeconds",
                   merged.get("planning_timeout_seconds",
                              DEFAULT_BUDGET["planningTimeoutSeconds"]))
    )
    try:
        timeout = max(0.05, min(120.0, float(timeout_raw)))
    except (TypeError, ValueError):
        timeout = float(DEFAULT_BUDGET["planningTimeoutSeconds"])
    synth_timeout_raw = merged.get(
        "synthesisTimeoutSeconds",
        merged.get(
            "synthesis_timeout_seconds",
            DEFAULT_BUDGET["synthesisTimeoutSeconds"],
        ),
    )
    try:
        synth_timeout = max(0.05, min(120.0, float(synth_timeout_raw)))
    except (TypeError, ValueError):
        synth_timeout = float(DEFAULT_BUDGET["synthesisTimeoutSeconds"])
    return {
        "maxTasks": _int_budget(merged, "maxTasks", "max_tasks", 8, 1, 32),
        "maxPlanningRounds": _int_budget(
            merged, "maxPlanningRounds", "max_planning_rounds", 2, 0, 5,
        ),
        "maxPlannerTokens": _int_budget(
            merged, "maxPlannerTokens", "max_planner_tokens", 4000, 1, 200_000,
        ),
        "planningTimeoutSeconds": timeout,
        "maxTotalSeconds": _int_budget(
            merged, "maxTotalSeconds", "max_total_seconds", 3600, 1, 86_400,
        ),
        "maxSynthesisTokens": _int_budget(
            merged, "maxSynthesisTokens", "max_synthesis_tokens",
            1200, 1, 16_000,
        ),
        "synthesisTimeoutSeconds": synth_timeout,
    }


def parse_plan_text(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if not raw:
        raise PlanError("empty planner response")
    match = _FENCE.search(raw)
    candidate = match.group(1) if match else raw
    if not match:
        start, end = candidate.find("{"), candidate.rfind("}")
        if start >= 0 and end > start:
            candidate = candidate[start:end + 1]
    try:
        parsed = json.loads(candidate)
    except ValueError as exc:
        raise PlanError(f"invalid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise PlanError("plan must be a JSON object")
    return parsed


def _cycle(tasks: list[dict[str, Any]]) -> bool:
    graph = {task["id"]: list(task["dependsOn"]) for task in tasks}
    state: dict[str, int] = {}

    def visit(node: str) -> bool:
        mark = state.get(node, 0)
        if mark == 1:
            return True
        if mark == 2:
            return False
        state[node] = 1
        for dep in graph.get(node, []):
            if dep in graph and visit(dep):
                return True
        state[node] = 2
        return False

    return any(visit(node) for node in graph)


def normalize_plan(
    data: dict[str, Any], *,
    member_ids: set[str], max_tasks: int,
) -> dict[str, Any]:
    raw_tasks = data.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise PlanError("tasks must be a non-empty list")
    if len(raw_tasks) > max_tasks:
        raise PlanError(f"too many tasks ({len(raw_tasks)} > {max_tasks})")
    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw_tasks, start=1):
        if not isinstance(item, dict):
            raise PlanError(f"task {index} must be an object")
        task_id = str(item.get("id") or f"t{index}").strip()
        if not task_id or len(task_id) > 64:
            raise PlanError(f"task {index} id invalid")
        if task_id in seen:
            raise PlanError(f"duplicate task id: {task_id}")
        member_id = str(
            item.get("memberAgentId") or item.get("member_agent_id")
            or item.get("agentId") or item.get("agent_id") or ""
        ).strip()
        if not member_id or member_id not in member_ids:
            raise PlanError(f"task {task_id} member not in team: {member_id}")
        text = str(item.get("task") or "").strip()
        if not text:
            raise PlanError(f"task {task_id} text required")
        if len(text) > _TASK_MAX_CHARS:
            raise PlanError(f"task {task_id} text too long")
        raw_deps = item.get("dependsOn", item.get("depends_on", []))
        if raw_deps is None:
            raw_deps = []
        if not isinstance(raw_deps, list):
            raise PlanError(f"task {task_id} dependsOn must be a list")
        deps: list[str] = []
        for dep in raw_deps:
            dep_id = str(dep).strip()
            if dep_id and dep_id not in deps:
                deps.append(dep_id)
        if task_id in deps:
            raise PlanError(f"task {task_id} cannot depend on itself")
        try:
            priority = int(item.get("priority", 0))
        except (TypeError, ValueError):
            priority = 0
        tasks.append({
            "id": task_id,
            "memberAgentId": member_id,
            "task": text,
            "dependsOn": deps,
            "priority": max(-10, min(10, priority)),
        })
        seen.add(task_id)
    for task in tasks:
        for dep in task["dependsOn"]:
            if dep not in seen:
                raise PlanError(f"task {task['id']} depends on unknown task {dep}")
    if _cycle(tasks):
        raise PlanError("task dependencies contain a cycle")
    summary = str(data.get("summary") or "").strip()[:1000]
    return {"tasks": tasks, "summary": summary}


def fallback_tasks(
    *, worker_ids: list[str], task: str,
) -> list[dict[str, Any]]:
    return [
        {
            "id": f"t{index}",
            "memberAgentId": agent_id,
            "task": task,
            "dependsOn": [],
            "priority": 0,
        }
        for index, agent_id in enumerate(worker_ids, start=1)
    ]


def fallback_plan(
    *, worker_ids: list[str], task: str, reason: str,
    usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from polyopus.platform.observability import metrics

    metrics.team_fallback(reason)
    elapsed = (usage or {}).get("elapsedSeconds")
    if isinstance(elapsed, (int, float)):
        metrics.planner_duration(float(elapsed), planner="fallback")
    return {
        "planner": "fallback",
        "tasks": fallback_tasks(worker_ids=worker_ids, task=task),
        "summary": "",
        "fallbackReason": reason,
        "usage": usage or {},
    }


def _planner_messages(
    *,
    task: str,
    members: list[dict[str, Any]],
    budget: dict[str, Any],
    previous_error: str = "",
) -> tuple[gt.ChatMessage, gt.ChatMessage]:
    roster = "\n".join(
        f"- {item['agentId']} · {item.get('name', item['agentId'])} "
        f"({item.get('role', 'member')})"
        for item in members
    )
    system = (
        "你是团队协调者（supervisor）。请把总任务拆解为可独立执行的子任务，"
        "输出严格 JSON，不要输出解释或 Markdown 以外的内容。\n"
        "JSON schema: {\"summary\":\"...\",\"tasks\":[{\"id\":\"t1\","
        "\"memberAgentId\":\"...\",\"task\":\"...\",\"dependsOn\":[],"
        "\"priority\":0}]}\n"
        f"约束：最多 {budget['maxTasks']} 个子任务；只能使用下列团队成员；"
        "依赖必须引用已存在的任务 id 且不能成环；高风险写操作仍走审批。"
    )
    prompt = f"总任务：{task}\n\n团队成员：\n{roster}"
    if previous_error:
        prompt += f"\n\n上次计划无效，请修正：{previous_error}"
    return (
        gt.ChatMessage(role="system", content=system),
        gt.ChatMessage(role="user", content=prompt),
    )


async def _collect_planner_stream(
    gateway: gt.ModelGateway,
    request: gt.ModelRequest,
    *,
    timeout_seconds: float,
    max_tokens: int,
    conn: sqlite3.Connection | None = None,
    tenant_id: str = "default",
    source: str = "team_planner",
) -> tuple[str, dict[str, int]]:
    usage = {"input_tokens": 0, "output_tokens": 0}
    finish_reason = "error"
    completed = False
    started = time.monotonic()

    async def collect() -> tuple[str, dict[str, int]]:
        nonlocal finish_reason
        parts: list[str] = []
        input_tokens = output_tokens = 0
        async for delta in gateway.stream(request):
            if isinstance(delta, gt.TextDelta):
                parts.append(delta.text)
            elif isinstance(delta, gt.UsageDelta):
                input_tokens += delta.input_tokens
                output_tokens += delta.output_tokens
                usage["input_tokens"] = input_tokens
                usage["output_tokens"] = output_tokens
                if input_tokens + output_tokens > max_tokens:
                    raise PlanError("planner token budget exceeded")
            elif isinstance(delta, gt.FinishDelta):
                finish_reason = str(delta.reason or "stop")
        return "".join(parts), {
            "inputTokens": input_tokens, "outputTokens": output_tokens,
            "tokens": input_tokens + output_tokens,
        }

    try:
        result = await asyncio.wait_for(collect(), timeout=timeout_seconds)
        completed = True
        if finish_reason == "error":
            finish_reason = "stop"
        return result
    except TimeoutError:
        finish_reason = "timeout"
        raise
    finally:
        if conn is not None:
            from polyopus.domains.usage import service as usage_svc

            usage_svc.record_model_attempt(
                conn,
                gateway=gateway,
                request=request,
                source=source,
                tenant_id=tenant_id,
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
                finish_reason=finish_reason,
                attempt_status="completed" if completed else "failed",
                duration_ms=int((time.monotonic() - started) * 1000),
                requested_model=request.model,
            )


def _resolve_lead_gateway(
    conn: sqlite3.Connection, *, tenant_id: str, lead_id: str,
) -> tuple[gt.ModelGateway, str]:
    from polyopus.domains.models.router import ModelRouter

    row = conn.execute(
        "SELECT model FROM agents WHERE tenant_id = ? AND agent_id = ?"
        " AND deleted_at IS NULL", (tenant_id, lead_id),
    ).fetchone()
    model_hint = str(row["model"] or "").strip() if row is not None else ""
    resolved = ModelRouter(conn, tenant_id=tenant_id).resolve(model_hint or None)
    return resolved.gateway, resolved.model


def generate_plan(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    task: str,
    members: list[dict[str, Any]],
    lead_id: str | None,
    budget: dict[str, Any],
    planner_gateway: Any | None = None,
) -> dict[str, Any]:
    """Ask the lead model for a validated plan; deterministic fallback on failure."""
    workers = [str(item["agentId"]) for item in members if item["role"] == "member"]
    fallback_workers = workers or [str(item["agentId"]) for item in members]
    if not fallback_workers:
        raise AppError("VALIDATION_FAILED", details={"field": "members"})
    if not lead_id:
        return fallback_plan(
            worker_ids=fallback_workers, task=task, reason="no_lead",
        )
    rounds = int(budget["maxPlanningRounds"])
    if rounds <= 0:
        return fallback_plan(
            worker_ids=fallback_workers, task=task, reason="planner_disabled",
        )
    started = time.monotonic()
    deadline = started + float(budget["planningTimeoutSeconds"])
    usage: dict[str, Any] = {
        "rounds": 0, "tokens": 0, "inputTokens": 0, "outputTokens": 0,
    }
    last_error = "planner_unavailable"
    for attempt in range(1, rounds + 1):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return fallback_plan(
                worker_ids=fallback_workers, task=task,
                reason="planner_timeout", usage=_finish_usage(usage, started),
            )
        usage["rounds"] = attempt
        try:
            gateway = planner_gateway
            if gateway is None:
                gateway, model = _resolve_lead_gateway(
                    conn, tenant_id=tenant_id, lead_id=lead_id,
                )
            else:
                model = str(getattr(gateway, "model", "") or "planner")
            system_msg, user_msg = _planner_messages(
                task=task, members=members, budget=budget,
                previous_error=last_error if attempt > 1 else "",
            )
            request = gt.ModelRequest(
                model=model,
                messages=(system_msg, user_msg),
                max_output_tokens=min(2000, int(budget["maxPlannerTokens"])),
                tenant_id=tenant_id,
            )
            remaining_tokens = max(
                1, int(budget["maxPlannerTokens"]) - int(usage["tokens"]),
            )
            text, round_usage = asyncio.run(_collect_planner_stream(
                gateway, request, timeout_seconds=max(0.05, remaining),
                max_tokens=remaining_tokens, conn=conn,
                tenant_id=tenant_id, source="team_planner",
            ))
            usage["inputTokens"] += round_usage["inputTokens"]
            usage["outputTokens"] += round_usage["outputTokens"]
            usage["tokens"] += round_usage["tokens"]
            try:
                parsed = parse_plan_text(text)
                normalized = normalize_plan(
                    parsed, member_ids={str(item["agentId"]) for item in members},
                    max_tasks=int(budget["maxTasks"]),
                )
            except PlanError as exc:
                last_error = f"invalid_plan: {exc}"
                continue
            from polyopus.platform.observability import metrics

            finished_usage = _finish_usage(usage, started)
            metrics.planner_duration(
                float(finished_usage.get("elapsedSeconds") or 0.0),
                planner="lead",
            )
            return {
                "planner": "lead",
                "tasks": normalized["tasks"],
                "summary": normalized["summary"],
                "fallbackReason": "",
                "usage": finished_usage,
            }
        except PlanError as exc:
            if str(exc) == "planner token budget exceeded":
                return fallback_plan(
                    worker_ids=fallback_workers, task=task,
                    reason="planner_budget_exceeded",
                    usage=_finish_usage(usage, started),
                )
            last_error = f"plan_error: {exc}"
        except TimeoutError:
            return fallback_plan(
                worker_ids=fallback_workers, task=task,
                reason="planner_timeout", usage=_finish_usage(usage, started),
            )
        except AppError as exc:
            last_error = f"model_error: {exc.code}"
        except Exception as exc:  # noqa: BLE001 - fallback must never block run
            last_error = f"model_error: {type(exc).__name__}"
        if time.monotonic() >= deadline:
            return fallback_plan(
                worker_ids=fallback_workers, task=task,
                reason="planner_timeout", usage=_finish_usage(usage, started),
            )
    reason = (
        "planner_invalid_plan" if last_error.startswith(("invalid_plan", "plan_error"))
        else "planner_unavailable"
    )
    return fallback_plan(
        worker_ids=fallback_workers, task=task, reason=reason,
        usage=_finish_usage(usage, started),
    )


def synthesize_summary(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    task: str,
    results: list[dict[str, Any]],
    lead_id: str | None,
    budget: dict[str, Any],
    gateway: Any | None = None,
) -> dict[str, Any]:
    """Bounded lead-model synthesis over member results; deterministic fallback.

    Returns ``{"text", "synthesized", "reason", "usage"}``. Any model failure,
    timeout or budget overrun yields empty text + a reason so the caller keeps
    its deterministic bullet summary.
    """
    if not lead_id:
        return {
            "text": "", "synthesized": False, "reason": "no_lead", "usage": {},
        }
    timeout = float(budget.get(
        "synthesisTimeoutSeconds", DEFAULT_BUDGET["synthesisTimeoutSeconds"],
    ))
    max_tokens = int(budget.get(
        "maxSynthesisTokens", DEFAULT_BUDGET["maxSynthesisTokens"],
    ))
    if timeout <= 0 or max_tokens <= 0:
        return {
            "text": "", "synthesized": False, "reason": "synthesis_disabled",
            "usage": {},
        }
    system = (
        "你是团队协调者（supervisor）。请基于成员的结构化结果，用简洁中文"
        "总结：关键结论、产物/依据、遗留问题与建议下一步；不要编造未出现的"
        "事实。只输出总结正文。"
    )
    payload = {
        "task": task[:2000],
        "results": results[:32],
    }
    try:
        gw = gateway
        model = "synthesis"
        if gw is None:
            gw, model = _resolve_lead_gateway(
                conn, tenant_id=tenant_id, lead_id=lead_id,
            )
        request = gt.ModelRequest(
            model=model,
            messages=(
                gt.ChatMessage(role="system", content=system),
                gt.ChatMessage(
                    role="user",
                    content=json.dumps(payload, ensure_ascii=False)[:16000],
                ),
            ),
            max_output_tokens=min(1200, max_tokens),
            tenant_id=tenant_id,
        )
        text, usage = asyncio.run(_collect_planner_stream(
            gw, request, timeout_seconds=timeout, max_tokens=max_tokens,
            conn=conn, tenant_id=tenant_id, source="team_synthesis",
        ))
        clean = (text or "").strip()
        return {
            "text": clean,
            "synthesized": bool(clean),
            "reason": "" if clean else "synthesis_empty",
            "usage": usage,
        }
    except Exception as exc:  # noqa: BLE001 - deterministic fallback wins
        return {
            "text": "", "synthesized": False,
            "reason": f"synthesis_failed:{type(exc).__name__}", "usage": {},
        }


def _finish_usage(usage: dict[str, Any], started: float) -> dict[str, Any]:
    return {
        **usage,
        "elapsedSeconds": round(max(0.0, time.monotonic() - started), 4),
    }


# ---- durable team_runs rows ------------------------------------------------


def _run_view(row: sqlite3.Row) -> dict[str, Any]:
    def load(name: str) -> dict[str, Any]:
        try:
            value = json.loads(str(row[name] or "{}"))
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    return {
        "id": row["run_id"],
        "runId": row["run_id"],
        "teamId": row["team_id"],
        "roomThreadId": row["room_thread_id"],
        "task": row["task"],
        "mode": row["mode"],
        "planner": row["planner"],
        "state": row["state"],
        "plan": load("plan_json"),
        "budget": load("budget_json"),
        "usage": load("usage_json"),
        "fallbackReason": row["fallback_reason"],
        "createdBy": row["created_by"],
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
        "endedAt": row["ended_at"],
    }


def create_run(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    run_id: str,
    team_id: str,
    room_thread_id: str,
    task: str,
    mode: str,
    planner: str,
    state: str,
    plan: dict[str, Any],
    budget: dict[str, Any],
    usage: dict[str, Any],
    fallback_reason: str = "",
    by: str = "system",
) -> dict[str, Any]:
    now = int(time.time())
    conn.execute(
        "INSERT INTO team_runs (tenant_id, run_id, team_id, room_thread_id,"
        " task, mode, planner, state, plan_json, budget_json, usage_json,"
        " fallback_reason, created_by, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            tenant_id, run_id, team_id, room_thread_id, task, mode, planner,
            state, json.dumps(plan, ensure_ascii=False),
            json.dumps(budget, ensure_ascii=False),
            json.dumps(usage, ensure_ascii=False), fallback_reason, by, now, now,
        ),
    )
    conn.commit()
    return get_run(conn, tenant_id=tenant_id, run_id=run_id)


def get_run(
    conn: sqlite3.Connection, *, tenant_id: str, run_id: str,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM team_runs WHERE tenant_id = ? AND run_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"runId": run_id})
    return _run_view(row)


def latest_run(
    conn: sqlite3.Connection, *, tenant_id: str, team_id: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM team_runs WHERE tenant_id = ? AND team_id = ?"
        " ORDER BY id DESC LIMIT 1", (tenant_id, team_id),
    ).fetchone()
    return _run_view(row) if row is not None else None


def update_run_plan(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    run_id: str,
    planner: str,
    plan: dict[str, Any],
    usage: dict[str, Any],
    fallback_reason: str = "",
    state: str = "planned",
) -> dict[str, Any]:
    now = int(time.time())
    conn.execute(
        "UPDATE team_runs SET planner = ?, state = ?, plan_json = ?,"
        " usage_json = ?, fallback_reason = ?, updated_at = ?"
        " WHERE tenant_id = ? AND run_id = ?",
        (
            planner, state, json.dumps(plan, ensure_ascii=False),
            json.dumps(usage, ensure_ascii=False), fallback_reason, now,
            tenant_id, run_id,
        ),
    )
    conn.commit()
    return get_run(conn, tenant_id=tenant_id, run_id=run_id)


def finish_run_for_parent(
    conn: sqlite3.Connection, *, tenant_id: str, parent_run_id: str,
    delegation_states: list[str],
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM team_runs WHERE tenant_id = ? AND run_id = ?",
        (tenant_id, parent_run_id),
    ).fetchone()
    if row is None:
        return None
    if str(row["state"]) in ("completed", "degraded", "failed", "cancelled"):
        return _run_view(row)
    if any(state in ("pending", "running") for state in delegation_states):
        return _run_view(row)
    planner = str(row["planner"] or "none")
    if all(state == "ended" for state in delegation_states):
        state = "degraded" if planner == "fallback" else "completed"
    elif any(state == "ended" for state in delegation_states):
        # Partial success: some tasks completed, others failed/stopped.
        state = "degraded"
    else:
        state = "failed"
    now = int(time.time())
    conn.execute(
        "UPDATE team_runs SET state = ?, ended_at = ?, updated_at = ?"
        " WHERE tenant_id = ? AND run_id = ?",
        (state, now, now, tenant_id, parent_run_id),
    )
    conn.commit()
    return get_run(conn, tenant_id=tenant_id, run_id=parent_run_id)


def mark_runs_for_room(
    conn: sqlite3.Connection, *, tenant_id: str, room_thread_id: str,
    state: str = "cancelled",
) -> int:
    now = int(time.time())
    cur = conn.execute(
        "UPDATE team_runs SET state = ?, updated_at = ?,"
        " ended_at = COALESCE(ended_at, ?) WHERE tenant_id = ?"
        " AND room_thread_id = ? AND state NOT IN"
        " ('completed', 'failed', 'cancelled')",
        (state, now, now, tenant_id, room_thread_id),
    )
    conn.commit()
    return int(cur.rowcount)


def mark_runs_for_team(
    conn: sqlite3.Connection, *, tenant_id: str, team_id: str,
    state: str = "cancelled",
) -> int:
    now = int(time.time())
    cur = conn.execute(
        "UPDATE team_runs SET state = ?, updated_at = ?,"
        " ended_at = COALESCE(ended_at, ?) WHERE tenant_id = ? AND team_id = ?"
        " AND state NOT IN ('completed', 'failed', 'cancelled')",
        (state, now, now, tenant_id, team_id),
    )
    conn.commit()
    return int(cur.rowcount)


def mark_run_running(
    conn: sqlite3.Connection, *, tenant_id: str, run_id: str,
) -> None:
    now = int(time.time())
    conn.execute(
        "UPDATE team_runs SET state = 'running', updated_at = ?"
        " WHERE tenant_id = ? AND run_id = ? AND state = 'planned'",
        (now, tenant_id, run_id),
    )
    conn.commit()


def recover_stale_planning_runs(
    conn: sqlite3.Connection, *, tenant_id: str | None = None,
    stale_seconds: int = 120, now: int | None = None,
) -> list[dict[str, Any]]:
    """List stale planning runs that need deterministic fallback recovery."""
    ts = int(now if now is not None else time.time())
    sql = "SELECT * FROM team_runs WHERE state = 'planning' AND created_at <= ?"
    params: list[object] = [ts - max(1, stale_seconds)]
    if tenant_id is not None:
        sql += " AND tenant_id = ?"
        params.append(tenant_id)
    return [_run_view(row) for row in conn.execute(sql, params).fetchall()]


def random_run_id() -> str:
    return "rn_" + secrets.token_hex(8)


__all__ = [
    "DEFAULT_BUDGET",
    "MODES",
    "MODE_FANOUT",
    "MODE_SUPERVISOR",
    "PlanError",
    "create_run",
    "fallback_plan",
    "fallback_tasks",
    "finish_run_for_parent",
    "generate_plan",
    "get_run",
    "latest_run",
    "mark_run_running",
    "mark_runs_for_room",
    "mark_runs_for_team",
    "normalize_budget",
    "normalize_plan",
    "parse_plan_text",
    "random_run_id",
    "recover_stale_planning_runs",
    "synthesize_summary",
    "update_run_plan",
]

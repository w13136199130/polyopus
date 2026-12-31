"""P1-04: automatic dispatch decisions.

Router and planner are deterministic rules here. They only *propose* Plan
tasks; the Plan scheduler is the sole component allowed to create durable
child runs, and high-risk child tools still go through the normal approval
gate. Act turns route automatically by default; an explicit ``off`` remains
available for callers that need to disable routing. Every turn records a
queryable decision, including no-dispatch reasons.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from polyopus.platform.errors import AppError

DEFAULT_BUDGET = {
    "maxTasks": 3,
    "maxTotalSeconds": 120,
    "maxTokens": 8000,
    "maxCostMicros": 0,
}
COMPLEX_WORDS = (
    "并行", "分别", "对比", "调研", "计划", "步骤", "然后", "首先",
    "多个", "分析", "整理", "汇总", "协作", "比较", "分解",
)
SIMPLE_PREFIXES = ("你好", "您好", "hi", "hello", "谢谢", "在吗", "你是谁")
CHAIN_WORDS = ("然后", "再", "最后", "串行", "顺序", "步骤")


def _loads(raw: object, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if raw is None or raw == "":
        return default
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _int(value: object, default: int) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def _thread_settings(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
) -> tuple[dict[str, Any], str, str | None, str | None]:
    row = conn.execute(
        "SELECT settings_json, owner_id, agent_id, agent_version_id FROM threads"
        " WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    if row is None:
        return {}, "", None, None
    settings = _loads(row["settings_json"], {})
    return (
        settings if isinstance(settings, dict) else {},
        str(row["owner_id"] or ""),
        str(row["agent_id"]) if row["agent_id"] else None,
        str(row["agent_version_id"]) if row["agent_version_id"] else None,
    )


def _agent_config(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str | None,
    version_id: str | None,
) -> dict[str, Any]:
    if not agent_id:
        return {}
    if version_id:
        row = conn.execute(
            "SELECT config_json FROM agent_versions WHERE tenant_id = ?"
            " AND agent_id = ? AND id = ?",
            (tenant_id, agent_id, version_id),
        ).fetchone()
        if row is not None:
            config = _loads(row["config_json"], {})
            if isinstance(config, dict):
                return config
    row = conn.execute(
        "SELECT config_json FROM agent_versions WHERE tenant_id = ?"
        " AND agent_id = ? ORDER BY (is_current = 1) DESC, version DESC LIMIT 1",
        (tenant_id, agent_id),
    ).fetchone()
    config = _loads(row["config_json"], {}) if row is not None else {}
    return config if isinstance(config, dict) else {}


def get_policy(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
) -> dict[str, Any]:
    settings, owner_id, agent_id, version_id = _thread_settings(
        conn, tenant_id=tenant_id, thread_id=thread_id,
    )
    agent_cfg = _agent_config(
        conn, tenant_id=tenant_id, agent_id=agent_id, version_id=version_id,
    )
    mode_raw = settings.get("orchestrationMode", agent_cfg.get("orchestrationMode"))
    mode = str(mode_raw or "auto").strip().lower()
    if mode not in ("off", "ask", "auto"):
        mode = "auto"
    raw_budget = settings.get("orchestrationBudget")
    if not isinstance(raw_budget, dict):
        raw_budget = agent_cfg.get("orchestrationBudget")
    raw_budget = raw_budget if isinstance(raw_budget, dict) else {}
    budget = {
        "maxTasks": _int(
            raw_budget.get("maxTasks", raw_budget.get("max_tasks")),
            DEFAULT_BUDGET["maxTasks"],
        ),
        "maxTotalSeconds": _int(
            raw_budget.get(
                "maxTotalSeconds", raw_budget.get("max_total_seconds"),
            ),
            DEFAULT_BUDGET["maxTotalSeconds"],
        ),
        "maxTokens": _int(
            raw_budget.get("maxTokens", raw_budget.get("max_tokens")),
            DEFAULT_BUDGET["maxTokens"],
        ),
        "maxCostMicros": max(
            0,
            _int(
                raw_budget.get(
                    "maxCostMicros", raw_budget.get("max_cost_micros"),
                ),
                DEFAULT_BUDGET["maxCostMicros"],
            ),
        ),
    }
    return {
        "mode": mode,
        "budget": budget,
        "ownerId": owner_id,
        "agentId": agent_id,
        "settings": settings,
        "agentConfig": agent_cfg,
    }


def _candidates(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    agent_id: str | None,
    settings: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    selected = settings.get("subagentIds")
    auto_select = not isinstance(selected, list)
    selected_ids = (
        [str(item) for item in selected if str(item).strip()]
        if isinstance(selected, list) else []
    )
    # An explicit empty list is an opt-out for this conversation. A missing
    # key means the thread predates selection inheritance: let the authorized
    # expert roster participate so automatic routing still works.
    if not auto_select and not selected_ids:
        return [], [], ""
    by_id: dict[str, str] = {}
    filter_error = ""
    try:
        from polyopus.config import load_settings
        from polyopus.domains.capabilities.snapshot import load_snapshot

        snapshot = load_snapshot(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            enabled=load_settings().capability_snapshot_read,
        )
        specs = snapshot.subagent_specs or {}
        for subagent_id, spec in specs.items():
            if isinstance(spec, dict):
                by_id[str(subagent_id)] = str(spec.get("name") or subagent_id)
    except Exception:  # noqa: BLE001 - filtering failure must not hide all
        filter_error = "snapshot_filter_unavailable"
    if by_id:
        candidate_ids = sorted(by_id) if auto_select else selected_ids
        kept = [
            {"subagentId": sid, "name": by_id[sid]}
            for sid in candidate_ids if sid in by_id
        ]
        dropped = [] if auto_select else [
            {"subagentId": sid, "reason": "not_authorized"}
            for sid in selected_ids if sid not in by_id
        ]
        return kept, dropped, filter_error
    # The snapshot service failed or has no specs yet: retain explicit
    # selections that still exist and are enabled for the parent agent.
    if auto_select and agent_id:
        rows = conn.execute(
            "SELECT subagent_id, name FROM subagents WHERE tenant_id = ?"
            " AND agent_id = ? AND enabled = 1"
            " ORDER BY created_at ASC, subagent_id ASC",
            (tenant_id, agent_id),
        ).fetchall()
        names = {str(row["subagent_id"]): str(row["name"]) for row in rows}
        return [
            {"subagentId": sid, "name": names[sid]} for sid in names
        ], [], filter_error
    if agent_id:
        marks = ",".join("?" for _ in selected_ids)
        rows = conn.execute(
            "SELECT subagent_id, name FROM subagents WHERE tenant_id = ?"
            " AND agent_id = ? AND enabled = 1"
            f" AND subagent_id IN ({marks})",
            (tenant_id, agent_id, *selected_ids),
        ).fetchall()
        names = {str(row["subagent_id"]): str(row["name"]) for row in rows}
    else:
        names = {}
    kept = [
        {"subagentId": sid, "name": names.get(sid, sid)}
        for sid in selected_ids if sid in names
    ]
    dropped = [
        {"subagentId": sid, "reason": "not_authorized"}
        for sid in selected_ids if sid not in names
    ]
    return kept, dropped, filter_error


def _plan_tasks(
    content: str,
    kept: list[dict[str, Any]],
    budget: dict[str, int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    max_tasks = max(1, min(int(budget["maxTasks"]), 16))
    chosen = kept[:max_tasks]
    dropped = [
        {"subagentId": item["subagentId"], "reason": "budget_max_tasks"}
        for item in kept[max_tasks:]
    ]
    chain = len(chosen) > 1 and any(word in content for word in CHAIN_WORDS)
    per_tokens = max(1, int(budget["maxTokens"]) // max(1, len(chosen)))
    per_seconds = max(1, int(budget["maxTotalSeconds"]) // max(1, len(chosen)))
    tasks: list[dict[str, Any]] = []
    previous: str | None = None
    for index, item in enumerate(chosen, start=1):
        task_id = f"t{index}"
        deps = [previous] if chain and previous else []
        tasks.append({
            "id": task_id,
            "task": content[:4000],
            "dependsOn": deps,
            "assignee": item["subagentId"],
            "executor": "subagent",
            "subagentId": item["subagentId"],
            "acceptance": ["给出可核验结论"],
            "budget": {
                "maxTokens": per_tokens,
                "maxSeconds": per_seconds,
                "maxRounds": 2,
            },
            "expectedArtifacts": [f"{task_id}.md"],
            "priority": 0,
        })
        previous = task_id
    return tasks, dropped


def record_decision(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str | None,
    run_id: str | None,
    mode: str,
    decision: str,
    reason: str,
    candidates: list[dict[str, Any]] | None = None,
    kept: list[dict[str, Any]] | None = None,
    dropped: list[dict[str, Any]] | None = None,
    plan_id: str | None = None,
    execution_id: str | None = None,
    budget: dict[str, Any] | None = None,
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = int(time.time())
    decision_id = "od_" + secrets.token_hex(8)
    detail = detail or {}
    conn.execute(
        "INSERT INTO orchestration_decisions (tenant_id, decision_id, thread_id,"
        " turn_id, run_id, mode, decision, reason, candidates_json, kept_json,"
        " dropped_json, plan_id, execution_id, budget_json, detail_json,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            tenant_id, decision_id, thread_id, turn_id, run_id, mode, decision,
            reason, _dumps(candidates or []), _dumps(kept or []),
            _dumps(dropped or []), plan_id, execution_id, _dumps(budget or {}),
            _dumps(detail), now,
        ),
    )
    conn.commit()
    payload = {
        "decisionId": decision_id,
        "turnId": turn_id,
        "mode": mode,
        "decision": decision,
        "reason": reason,
        "candidates": candidates or [],
        "kept": kept or [],
        "dropped": dropped or [],
        "planId": plan_id,
        "executionId": execution_id,
        "budget": budget or {},
        "detail": detail,
    }
    if store is not None:
        store.append(
            thread_id, "orchestration.decision", payload,
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            plan_id=plan_id,
        )
    return {
        "decisionId": decision_id,
        "threadId": thread_id,
        "turnId": turn_id,
        "runId": run_id,
        "mode": mode,
        "decision": decision,
        "reason": reason,
        "candidates": candidates or [],
        "kept": kept or [],
        "dropped": dropped or [],
        "planId": plan_id,
        "executionId": execution_id,
        "budget": budget or {},
        "detail": detail,
        "createdAt": now,
    }


def maybe_dispatch(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    owner_id: str,
    content: str,
    workspace: Path | None = None,
    confirmed_decision_id: str | None = None,
) -> dict[str, Any] | None:
    confirmed = None
    if confirmed_decision_id:
        confirmed = conn.execute(
            "SELECT * FROM orchestration_decisions WHERE tenant_id = ?"
            " AND thread_id = ? AND decision_id = ?",
            (tenant_id, thread_id, confirmed_decision_id),
        ).fetchone()
        if confirmed is None:
            raise AppError(
                "NOT_FOUND", details={"decisionId": confirmed_decision_id},
            )
        if str(confirmed["decision"]) != "needs_confirmation":
            raise AppError(
                "CONFLICT", details={"reason": "decision_not_pending"},
            )
        if (
            str(confirmed["turn_id"] or "") != turn_id
            or str(confirmed["thread_id"] or "") != thread_id
            or str(confirmed["run_id"] or "") != run_id
        ):
            raise AppError(
                "CONFLICT", details={"reason": "decision_mismatch"},
            )
    else:
        existing = conn.execute(
            "SELECT * FROM orchestration_decisions WHERE tenant_id = ?"
            " AND thread_id = ? AND turn_id = ? ORDER BY id LIMIT 1",
            (tenant_id, thread_id, turn_id),
        ).fetchone()
        if existing is not None:
            return None
    policy = get_policy(conn, tenant_id=tenant_id, thread_id=thread_id)
    mode = str(policy["mode"])
    budget = dict(policy["budget"])
    settings = policy["settings"]
    agent_id = policy["agentId"]
    candidates, dropped, filter_error = _candidates(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        agent_id=agent_id, settings=settings,
    )
    detail: dict[str, Any] = {
        "router": "rules",
        "planner": "deterministic",
        "decisionModel": "not_used",
        "filterError": filter_error,
    }
    if confirmed is not None:
        detail["confirmedDecisionId"] = confirmed_decision_id
    if mode == "off":
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="no_dispatch", reason="disabled",
            candidates=candidates, dropped=dropped, budget=budget,
            detail=detail,
        )
    if str(settings.get("mode") or "act").lower() != "act":
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="no_dispatch", reason="needs_act_mode",
            candidates=candidates, dropped=dropped, budget=budget,
            detail=detail,
        )
    turn = conn.execute(
        "SELECT mode FROM turns WHERE tenant_id = ? AND turn_id = ?",
        (tenant_id, turn_id),
    ).fetchone()
    if turn is not None and str(turn["mode"] or "act").lower() != "act":
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="no_dispatch", reason="needs_act_mode",
            candidates=candidates, dropped=dropped, budget=budget,
            detail=detail,
        )
    if str(settings.get("permissionMode") or "").strip().lower() == "read":
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="no_dispatch", reason="read_only",
            candidates=candidates, dropped=dropped, budget=budget,
            detail=detail,
        )
    if not candidates:
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="no_dispatch", reason="no_candidates",
            candidates=candidates, dropped=dropped, budget=budget,
            detail=detail,
        )
    text = content.strip()
    lowered = text.lower()
    if not text or any(lowered.startswith(prefix) for prefix in SIMPLE_PREFIXES):
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="no_dispatch", reason="simple_task",
            candidates=candidates, kept=candidates, dropped=dropped,
            budget=budget, detail=detail,
        )
    complex_by_word = any(word in text for word in COMPLEX_WORDS)
    if not complex_by_word and len(text) < 80:
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="no_dispatch", reason="simple_task",
            candidates=candidates, kept=candidates, dropped=dropped,
            budget=budget, detail=detail,
        )
    if budget["maxTasks"] <= 0:
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="no_dispatch", reason="budget_exhausted",
            candidates=candidates, dropped=dropped, budget=budget,
            detail=detail,
        )
    from polyopus.config import load_settings

    cfg = load_settings()
    tenant_limit = max(
        0, int(getattr(cfg, "subagent_max_concurrent_per_tenant", 8) or 0),
    )
    parent_limit = max(
        0, int(getattr(cfg, "subagent_max_concurrent_per_parent", 3) or 0),
    )
    active_tenant = int(conn.execute(
        "SELECT COUNT(*) FROM subagent_runs WHERE tenant_id = ?"
        " AND status IN ('queued', 'running', 'waiting_approval')",
        (tenant_id,),
    ).fetchone()[0])
    active_parent = int(conn.execute(
        "SELECT COUNT(*) FROM subagent_runs WHERE tenant_id = ?"
        " AND parent_turn_id = ? AND status IN"
        " ('queued', 'running', 'waiting_approval')",
        (tenant_id, turn_id),
    ).fetchone()[0])
    if (tenant_limit and active_tenant >= tenant_limit) or (
        parent_limit and active_parent >= parent_limit
    ):
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="no_dispatch", reason="concurrency_limited",
            candidates=candidates, dropped=dropped, budget=budget,
            detail={**detail, "activeTenant": active_tenant,
                    "tenantLimit": tenant_limit, "activeParent": active_parent,
                    "parentLimit": parent_limit},
        )
    tasks, task_dropped = _plan_tasks(text, candidates, budget)
    detail["kept"] = [item["subagentId"] for item in candidates[:len(tasks)]]
    dropped = dropped + task_dropped
    detail["previewTasks"] = tasks
    if mode == "ask" and confirmed is None:
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="needs_confirmation", reason="approval_required",
            candidates=candidates, kept=candidates[:len(tasks)],
            dropped=dropped, budget=budget, detail=detail,
        )
    payload = {
        "title": text.splitlines()[0][:80] or "自动派发计划",
        "summary": text[:4000],
        "budget": budget,
        "tasks": tasks,
    }
    from polyopus.domains.plans import service as plan_service

    try:
        plan = plan_service.submit_plan(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            owner_id=owner_id, payload=payload, by=owner_id,
            source_turn_id=turn_id, run_id=run_id, origin="auto",
        )
        result = plan_service.execute_plan(
            conn, store, tenant_id=tenant_id, plan_id=str(plan["planId"]),
            revision=int(plan["revision"]), by=f"auto:{owner_id}",
            workspace=workspace,
        )
        execution = result.get("execution") or {}
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="dispatch",
            reason=(
                "user_confirmed"
                if mode == "ask" and confirmed is not None
                else "rule_complex_task"
            ),
            candidates=candidates, kept=candidates[:len(tasks)],
            dropped=dropped, plan_id=str(plan["planId"]),
            execution_id=(
                str(execution.get("executionId"))
                if isinstance(execution, dict) and execution.get("executionId")
                else None
            ),
            budget=budget, detail=detail,
        )
    except Exception as exc:  # noqa: BLE001 - dispatch failures are auditable
        return record_decision(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, mode=mode,
            decision="no_dispatch", reason="dispatch_failed",
            candidates=candidates, kept=candidates[:len(tasks)],
            dropped=dropped, budget=budget,
            detail={**detail, "error": str(exc)},
        )


def confirm_decision(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    thread_id: str,
    decision_id: str,
    by: str,
    workspace: Path | None = None,
) -> dict[str, Any]:
    """Confirm one pending ask-mode dispatch and execute the same guarded plan."""
    row = conn.execute(
        "SELECT * FROM orchestration_decisions WHERE tenant_id = ?"
        " AND thread_id = ? AND decision_id = ?",
        (tenant_id, thread_id, decision_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"decisionId": decision_id})
    if str(row["decision"]) != "needs_confirmation":
        raise AppError("CONFLICT", details={"reason": "decision_not_pending"})
    policy = get_policy(conn, tenant_id=tenant_id, thread_id=thread_id)
    if str(policy["mode"]) != "ask":
        raise AppError(
            "CONFLICT", details={"reason": "orchestration_mode_changed"},
        )
    # Confirmation only dispatches in an Act conversation. Ask/Plan are for
    # clarification and planning; neither may create child runs.
    if str(policy["settings"].get("mode") or "act") != "act":
        raise AppError("CONFLICT", details={"reason": "needs_act_mode"})
    turn_id = str(row["turn_id"] or "")
    run_id = str(row["run_id"] or "")
    if not turn_id or not run_id:
        raise AppError("CONFLICT", details={"reason": "decision_missing_source"})
    run = conn.execute(
        "SELECT run_id FROM runs WHERE tenant_id = ? AND turn_id = ?"
        " AND run_id = ? ORDER BY attempt DESC, id DESC LIMIT 1",
        (tenant_id, turn_id, run_id),
    ).fetchone()
    message = conn.execute(
        "SELECT content FROM messages WHERE tenant_id = ? AND thread_id = ?"
        " AND turn_id = ? AND role = 'user' ORDER BY seq LIMIT 1",
        (tenant_id, thread_id, turn_id),
    ).fetchone()
    if run is None or message is None:
        raise AppError("CONFLICT", details={"reason": "decision_missing_source"})
    result = maybe_dispatch(
        conn, store, tenant_id=tenant_id, thread_id=thread_id,
        turn_id=turn_id, run_id=run_id, owner_id=str(policy["ownerId"]),
        content=str(message["content"] or ""), workspace=workspace,
        confirmed_decision_id=decision_id,
    )
    if result is None:
        raise AppError("CONFLICT", details={"reason": "decision_not_pending"})
    detail = _loads(row["detail_json"], {})
    merged = detail if isinstance(detail, dict) else {}
    merged.update({
        "confirmedBy": by,
        "confirmedAt": int(time.time()),
    })
    conn.execute(
        "UPDATE orchestration_decisions SET decision = 'confirmed',"
        " reason = 'user_confirmed', detail_json = ?"
        " WHERE tenant_id = ? AND thread_id = ? AND decision_id = ?",
        (_dumps(merged), tenant_id, thread_id, decision_id),
    )
    conn.commit()
    return {
        "decisionId": decision_id,
        "decision": "confirmed",
        "dispatch": result,
    }


def dismiss_decision(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    thread_id: str,
    decision_id: str,
    by: str,
) -> dict[str, Any]:
    """Dismiss a pending ask-mode proposal without creating tasks or runs."""
    row = conn.execute(
        "SELECT * FROM orchestration_decisions WHERE tenant_id = ?"
        " AND thread_id = ? AND decision_id = ?",
        (tenant_id, thread_id, decision_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"decisionId": decision_id})
    if str(row["decision"]) != "needs_confirmation":
        raise AppError("CONFLICT", details={"reason": "decision_not_pending"})
    detail = _loads(row["detail_json"], {})
    merged = detail if isinstance(detail, dict) else {}
    merged.update({
        "dismissedBy": by,
        "dismissedAt": int(time.time()),
    })
    conn.execute(
        "UPDATE orchestration_decisions SET decision = 'dismissed',"
        " reason = 'user_dismissed', detail_json = ?"
        " WHERE tenant_id = ? AND thread_id = ? AND decision_id = ?",
        (_dumps(merged), tenant_id, thread_id, decision_id),
    )
    conn.commit()
    if store is not None:
        store.append(
            thread_id, "orchestration.decision",
            {
                "decisionId": decision_id,
                "turnId": row["turn_id"],
                "mode": str(row["mode"]),
                "decision": "dismissed",
                "reason": "user_dismissed",
                "detail": merged,
            },
            tenant_id=tenant_id, turn_id=row["turn_id"], run_id=row["run_id"],
        )
    return {
        "decisionId": decision_id,
        "decision": "dismissed",
        "dispatch": {},
    }


def list_decisions(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
    limit: int = 50, cursor: int = 0,
) -> tuple[list[dict[str, Any]], int | None]:
    cap = max(1, min(int(limit), 200))
    offset = max(0, int(cursor))
    rows = conn.execute(
        "SELECT * FROM orchestration_decisions WHERE tenant_id = ?"
        " AND thread_id = ? ORDER BY created_at DESC, id DESC"
        " LIMIT ? OFFSET ?",
        (tenant_id, thread_id, cap + 1, offset),
    ).fetchall()
    items = []
    for row in rows[:cap]:
        items.append({
            "decisionId": str(row["decision_id"]),
            "threadId": str(row["thread_id"]),
            "turnId": row["turn_id"],
            "runId": row["run_id"],
            "mode": str(row["mode"]),
            "decision": str(row["decision"]),
            "reason": str(row["reason"]),
            "candidates": _loads(row["candidates_json"], []),
            "kept": _loads(row["kept_json"], []),
            "dropped": _loads(row["dropped_json"], []),
            "planId": row["plan_id"],
            "executionId": row["execution_id"],
            "budget": _loads(row["budget_json"], {}),
            "detail": _loads(row["detail_json"], {}),
            "createdAt": int(row["created_at"]),
        })
    return items, (offset + cap if len(rows) > cap else None)


def stop_thread_orchestration(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    thread_id: str,
    by: str,
) -> dict[str, Any]:
    from polyopus.domains.plans import service as plan_service

    rows = conn.execute(
        "SELECT DISTINCT p.plan_id, p.current_revision FROM plans p"
        " JOIN plan_executions e ON e.tenant_id = p.tenant_id"
        " AND e.plan_id = p.plan_id"
        " WHERE p.tenant_id = ? AND p.thread_id = ? AND p.origin = 'auto'"
        " AND e.status IN ('queued', 'running')",
        (tenant_id, thread_id),
    ).fetchall()
    stopped = 0
    for row in rows:
        try:
            plan_service.cancel_plan(
                conn, store, tenant_id=tenant_id, plan_id=str(row["plan_id"]),
                revision=int(row["current_revision"]), by=by,
            )
            stopped += 1
        except AppError:
            continue
    if store is not None:
        store.append(
            thread_id, "orchestration.stopped",
            {"by": by, "stoppedPlans": stopped},
            tenant_id=tenant_id,
        )
    return {"stopped": stopped, "planIds": [str(row["plan_id"]) for row in rows]}

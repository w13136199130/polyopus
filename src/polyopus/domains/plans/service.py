"""P1-02: persistent, revisioned Plan / PlanTask and confirmation-driven execution.

The plan itself is data.  Execution never relies on a model switching to Act
and re-reading prose: confirming ``plan_id + revision`` creates ordinary Act
turns per plan task, and each task's status is derived from that turn's real
run/step state.  Only one ready task is started at a time on the plan's
thread, so a model cannot claim the remaining tasks are done by ending one
turn early.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, cast

from polyopus.platform.errors import AppError

PLAN_STATUSES = (
    "pending_confirmation",
    "confirmed",
    "executing",
    "completed",
    "failed",
    "cancelled",
    "superseded",
)
TASK_STATUSES = (
    "pending",
    "running",
    "done",
    "failed",
    "skipped",
    "needs_approval",
)
ACTIVE_EXECUTION_STATUSES = ("queued", "running")
TERMINAL_EXECUTION_STATUSES = ("completed", "failed", "cancelled")
TERMINAL_TASK_STATUSES = ("done", "failed", "skipped")

# ---- validation / normalization -------------------------------------------


def _now() -> int:
    return int(time.time())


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


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _clean_str_list(value: object, *, limit: int = 40) -> list[Any]:
    items = _list(value)
    clean: list[Any] = []
    for item in items[:limit]:
        if isinstance(item, str):
            text = item.strip()
            if text:
                clean.append(text[:1000])
        elif isinstance(item, dict):
            clean.append(item)
    return clean


def _clean_budget(value: object, *, field: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise AppError("VALIDATION_FAILED", details={"field": field})
    raw = _dumps(value)
    if len(raw.encode("utf-8")) > 4000:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": field, "reason": "too_large"},
        )
    return value


def _validate_cycle(tasks: list[dict[str, Any]]) -> None:
    by_id = {task["taskId"]: task for task in tasks}
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(task_id: str) -> None:
        if task_id in done:
            return
        if task_id in visiting:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "tasks.dependsOn", "reason": "cycle"},
            )
        visiting.add(task_id)
        for dep in by_id[task_id]["deps"]:
            visit(dep)
        visiting.remove(task_id)
        done.add(task_id)

    for task_id in by_id:
        visit(task_id)


def validate_plan_payload(payload: object) -> dict[str, Any]:
    """Normalize a submitted plan and reject malformed DAGs."""
    data = payload if isinstance(payload, dict) else {}
    title = str(data.get("title") or "").strip() or "执行计划"
    summary = str(
        data.get("summary") or data.get("goal") or ""
    ).strip()
    if len(title) > 200:
        raise AppError(
            "VALIDATION_FAILED", details={"field": "title", "reason": "too_long"},
        )
    if len(summary) > 4000:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "summary", "reason": "too_long"},
        )
    budget = _clean_budget(data.get("budget"), field="budget")
    raw_tasks = data.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "tasks", "reason": "required"},
        )
    if len(raw_tasks) > 50:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "tasks", "reason": "too_many"},
        )
    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw_tasks, start=1):
        if not isinstance(entry, dict):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": f"tasks[{index}]"},
            )
        task_id = str(
            entry.get("id") or entry.get("taskId") or f"t{index}",
        ).strip()
        if (
            not task_id
            or len(task_id) > 64
            or any(ch.isspace() for ch in task_id)
        ):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": f"tasks[{index}].id"},
            )
        if task_id in seen:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": f"tasks[{index}].id", "reason": "duplicate"},
            )
        seen.add(task_id)
        description = str(
            entry.get("task") or entry.get("description")
            or entry.get("title") or "",
        ).strip()
        if not description:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": f"tasks[{index}].task", "reason": "required"},
            )
        if len(description) > 4000:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": f"tasks[{index}].task", "reason": "too_long"},
            )
        deps_raw = entry.get(
            "dependsOn", entry.get("deps", entry.get("depends_on", [])),
        )
        deps = [
            str(item).strip()
            for item in _list(deps_raw)
            if str(item).strip()
        ]
        assignee = str(
            entry.get("assignee") or entry.get("memberAgentId")
            or entry.get("agentId") or "",
        ).strip()
        executor = str(
            entry.get("executor")
            or (
                "subagent"
                if entry.get("subagentId") or entry.get("subagent_id")
                else "main"
            ),
        ).strip().lower()
        if executor not in ("main", "subagent"):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": f"tasks[{index}].executor"},
            )
        subagent_id = str(
            entry.get("subagentId") or entry.get("subagent_id")
            or (assignee if executor == "subagent" else ""),
        ).strip()
        if executor == "subagent" and not subagent_id:
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": f"tasks[{index}].subagentId", "reason": "required",
                },
            )
        priority_raw = entry.get("priority", 0)
        try:
            priority = int(str(priority_raw or 0))
        except (TypeError, ValueError):
            priority = 0
        tasks.append({
            "taskId": task_id,
            "description": description,
            "deps": deps[:50],
            "assignee": assignee[:128],
            "executor": executor,
            "subagentId": subagent_id[:128],
            "acceptance": _clean_str_list(
                entry.get(
                    "acceptance",
                    entry.get(
                        "acceptanceCriteria",
                        entry.get("acceptance_criteria"),
                    ),
                ),
            ),
            "budget": _clean_budget(
                entry.get("budget"), field=f"tasks[{index}].budget",
            ),
            "expectedArtifacts": _clean_str_list(
                entry.get(
                    "expectedArtifacts", entry.get("expected_artifacts"),
                ),
            ),
            "priority": priority,
        })
    for task in tasks:
        unknown = [dep for dep in task["deps"] if dep not in seen]
        if unknown:
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "field": "tasks.dependsOn",
                    "reason": "unknown_dependency",
                    "taskId": task["taskId"],
                },
            )
        if task["taskId"] in task["deps"]:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "tasks.dependsOn", "reason": "self_dependency"},
            )
    _validate_cycle(tasks)
    return {
        "title": title,
        "summary": summary,
        "budget": budget,
        "tasks": tasks,
    }


# ---- persistence helpers ---------------------------------------------------


def _plan_row(
    conn: sqlite3.Connection, *, tenant_id: str, plan_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM plans WHERE tenant_id = ? AND plan_id = ?",
        (tenant_id, plan_id),
    ).fetchone()
    if row is None:
        raise AppError(
            "NOT_FOUND",
            details={"reason": "plan_not_found", "planId": plan_id},
        )
    return cast(sqlite3.Row, row)


def _revision_row(
    conn: sqlite3.Connection, *, tenant_id: str, plan_id: str, revision: int,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM plan_revisions WHERE tenant_id = ? AND plan_id = ?"
        " AND revision = ?",
        (tenant_id, plan_id, revision),
    ).fetchone()
    if row is None:
        raise AppError(
            "NOT_FOUND",
            details={"reason": "plan_revision_not_found", "planId": plan_id},
        )
    return cast(sqlite3.Row, row)


def _task_rows(
    conn: sqlite3.Connection, *, tenant_id: str, plan_id: str, revision: int,
) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM plan_tasks WHERE tenant_id = ? AND plan_id = ?"
        " AND revision = ? ORDER BY seq, id",
        (tenant_id, plan_id, revision),
    ).fetchall()


def _execution_row(
    conn: sqlite3.Connection, *, tenant_id: str, execution_id: str,
) -> sqlite3.Row | None:
    row = conn.execute(
        "SELECT * FROM plan_executions WHERE tenant_id = ? AND execution_id = ?",
        (tenant_id, execution_id),
    ).fetchone()
    return row if isinstance(row, sqlite3.Row) else None


def _health_plan_status(
    conn: sqlite3.Connection, *, execution: sqlite3.Row,
    status: str, now: int,
) -> None:
    """Mirror an execution state into its revision and (if current) plan."""
    revision_status = {
        "queued": "confirmed",
        "running": "executing",
    }.get(status, status)
    conn.execute(
        "UPDATE plan_executions SET status = ?, updated_at = ?, ended_at = ?"
        " WHERE tenant_id = ? AND execution_id = ?",
        (
            status, now,
            now if status in TERMINAL_EXECUTION_STATUSES else None,
            str(execution["tenant_id"]), str(execution["execution_id"]),
        ),
    )
    conn.execute(
        "UPDATE plan_revisions SET status = ?, updated_at = ?"
        " WHERE tenant_id = ? AND plan_id = ? AND revision = ?",
        (
            revision_status, now, str(execution["tenant_id"]),
            str(execution["plan_id"]), int(execution["revision"]),
        ),
    )
    plan = conn.execute(
        "SELECT current_revision, status FROM plans"
        " WHERE tenant_id = ? AND plan_id = ?",
        (str(execution["tenant_id"]), str(execution["plan_id"])),
    ).fetchone()
    if plan is None:
        return
    if int(plan["current_revision"]) != int(execution["revision"]):
        return
    if str(plan["status"]) in ("superseded", "cancelled") and status not in (
        "cancelled",
    ):
        return
    if revision_status == "cancelled":
        conn.execute(
            "UPDATE plans SET status = ?, updated_at = ?,"
            " cancelled_at = COALESCE(cancelled_at, ?)"
            " WHERE tenant_id = ? AND plan_id = ?",
            (
                revision_status, now, now, str(execution["tenant_id"]),
                str(execution["plan_id"]),
            ),
        )
    else:
        conn.execute(
            "UPDATE plans SET status = ?, updated_at = ?"
            " WHERE tenant_id = ? AND plan_id = ?",
            (
                revision_status, now, str(execution["tenant_id"]),
                str(execution["plan_id"]),
            ),
        )


def _emit_plan_updated(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    thread_id: str,
    plan_id: str,
    revision: int,
    task_id: str | None = None,
    turn_id: str | None = None,
    run_id: str | None = None,
    execution_id: str | None = None,
) -> None:
    if store is None:
        return
    snapshot = _plan_view(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision,
    )
    payload: dict[str, Any] = {
        "planId": plan_id,
        "revision": revision,
        "status": snapshot["status"],
        "planStatus": snapshot["planStatus"],
        "title": snapshot["title"],
        "summary": snapshot["summary"],
        "executionId": execution_id,
        "taskId": task_id,
        "tasks": snapshot["tasks"],
    }
    store.append(
        thread_id,
        "plan.updated",
        payload,
        tenant_id=tenant_id,
        turn_id=turn_id,
        run_id=run_id,
        task_id=task_id,
        plan_id=plan_id,
    )


def _insert_revision(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plan_id: str,
    revision: int,
    normalized: dict[str, Any],
    created_by: str,
    source_turn_id: str | None,
    now: int,
) -> None:
    conn.execute(
        "INSERT INTO plan_revisions (tenant_id, plan_id, revision, title,"
        " summary, budget_json, source_turn_id, created_by, created_at,"
        " updated_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
        " 'pending_confirmation')",
        (
            tenant_id, plan_id, revision, normalized["title"],
            normalized["summary"], _dumps(normalized["budget"]),
            source_turn_id, created_by, now, now,
        ),
    )
    for seq, task in enumerate(normalized["tasks"], start=1):
        conn.execute(
            "INSERT INTO plan_tasks (tenant_id, plan_id, revision, task_id,"
            " seq, description, deps_json, assignee, acceptance_json,"
            " budget_json, expected_artifacts_json, priority, status,"
            " updated_at, executor, subagent_id) VALUES (?, ?, ?, ?, ?, ?,"
            " ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
            (
                tenant_id, plan_id, revision, task["taskId"], seq,
                task["description"], _dumps(task["deps"]), task["assignee"],
                _dumps(task["acceptance"]), _dumps(task["budget"]),
                _dumps(task["expectedArtifacts"]), int(task["priority"]),
                now, task["executor"], task["subagentId"] or None,
            ),
        )


# ---- views -----------------------------------------------------------------


def _task_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "taskId": str(row["task_id"]),
        "seq": int(row["seq"]),
        "description": str(row["description"]),
        "deps": _loads(row["deps_json"], []),
        "assignee": str(row["assignee"] or ""),
        "executor": str(row["executor"] or "main"),
        "subagentId": row["subagent_id"],
        "subagentRunId": row["subagent_run_id"],
        "acceptance": _loads(row["acceptance_json"], []),
        "budget": _loads(row["budget_json"], {}),
        "expectedArtifacts": _loads(row["expected_artifacts_json"], []),
        "priority": int(row["priority"] or 0),
        "status": str(row["status"]),
        "executionId": row["execution_id"],
        "turnId": row["turn_id"],
        "runId": row["run_id"],
        "result": _loads(row["result_json"], None),
        "error": _loads(row["error_json"], None),
        "artifacts": _loads(row["artifacts_json"], []),
        "usage": _loads(row["usage_json"], {}),
        "startedAt": row["started_at"],
        "endedAt": row["ended_at"],
        "updatedAt": int(row["updated_at"]),
    }


def _execution_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "executionId": str(row["execution_id"]),
        "planId": str(row["plan_id"]),
        "revision": int(row["revision"]),
        "threadId": str(row["thread_id"]),
        "status": str(row["status"]),
        "createdBy": str(row["created_by"]),
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
        "endedAt": row["ended_at"],
    }


def _revision_meta(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "revision": int(row["revision"]),
        "status": str(row["status"]),
        "title": str(row["title"]),
        "summary": str(row["summary"]),
        "createdAt": int(row["created_at"]),
        "confirmedBy": row["confirmed_by"],
        "confirmedAt": row["confirmed_at"],
    }


def _plan_view(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plan_id: str,
    revision: int | None = None,
) -> dict[str, Any]:
    plan = _plan_row(conn, tenant_id=tenant_id, plan_id=plan_id)
    selected = int(revision or plan["current_revision"])
    rev = _revision_row(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=selected,
    )
    tasks = [
        _task_view(row)
        for row in _task_rows(
            conn, tenant_id=tenant_id, plan_id=plan_id, revision=selected,
        )
    ]
    executions = [
        _execution_view(row)
        for row in conn.execute(
            "SELECT * FROM plan_executions WHERE tenant_id = ? AND plan_id = ?"
            " AND revision = ? ORDER BY id",
            (tenant_id, plan_id, selected),
        ).fetchall()
    ]
    revisions = [
        _revision_meta(row)
        for row in conn.execute(
            "SELECT * FROM plan_revisions WHERE tenant_id = ? AND plan_id = ?"
            " ORDER BY revision",
            (tenant_id, plan_id),
        ).fetchall()
    ]
    return {
        "planId": plan_id,
        "threadId": str(plan["thread_id"]),
        "currentRevision": int(plan["current_revision"]),
        "revision": selected,
        "status": str(rev["status"]),
        "planStatus": str(plan["status"]),
        "title": str(rev["title"]),
        "summary": str(rev["summary"]),
        "budget": _loads(rev["budget_json"], {}),
        "sourceTurnId": rev["source_turn_id"],
        "createdBy": str(rev["created_by"]),
        "createdAt": int(rev["created_at"]),
        "updatedAt": int(rev["updated_at"]),
        "confirmedBy": rev["confirmed_by"],
        "confirmedAt": rev["confirmed_at"],
        "origin": str(plan["origin"] or "user"),
        "tasks": tasks,
        "executions": executions,
        "revisions": revisions,
    }


def get_plan(
    conn: sqlite3.Connection, *, tenant_id: str, plan_id: str,
    revision: int | None = None,
) -> dict[str, Any]:
    return _plan_view(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision,
    )


def list_plans(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
    limit: int = 50, cursor: int = 0,
) -> tuple[list[dict[str, Any]], int | None]:
    cap = max(1, min(int(limit), 200))
    offset = max(0, int(cursor))
    rows = conn.execute(
        "SELECT plan_id FROM plans WHERE tenant_id = ? AND thread_id = ?"
        " ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?",
        (tenant_id, thread_id, cap + 1, offset),
    ).fetchall()
    items = [
        _plan_view(conn, tenant_id=tenant_id, plan_id=str(row["plan_id"]))
        for row in rows[:cap]
    ]
    return items, (offset + cap if len(rows) > cap else None)


def _find_plan_for_turn(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
    source_turn_id: str,
) -> sqlite3.Row | None:
    row = conn.execute(
        "SELECT p.* FROM plans p JOIN plan_revisions r"
        " ON r.tenant_id = p.tenant_id AND r.plan_id = p.plan_id"
        " WHERE p.tenant_id = ? AND p.thread_id = ?"
        " AND r.source_turn_id = ? ORDER BY r.id DESC LIMIT 1",
        (tenant_id, thread_id, source_turn_id),
    ).fetchone()
    return row if isinstance(row, sqlite3.Row) else None


# ---- submission / revision -------------------------------------------------


def submit_plan(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    thread_id: str,
    owner_id: str,
    payload: object,
    by: str | None = None,
    source_turn_id: str | None = None,
    run_id: str | None = None,
    origin: str = "user",
) -> dict[str, Any]:
    normalized = validate_plan_payload(payload)
    now = _now()
    creator = by or owner_id
    existing = (
        _find_plan_for_turn(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            source_turn_id=source_turn_id,
        )
        if source_turn_id else None
    )
    if existing is not None:
        plan_id = str(existing["plan_id"])
        current = int(existing["current_revision"])
        current_rev = _revision_row(
            conn, tenant_id=tenant_id, plan_id=plan_id, revision=current,
        )
        current_tasks = [
            _task_view(row)
            for row in _task_rows(
                conn, tenant_id=tenant_id, plan_id=plan_id, revision=current,
            )
        ]
        same = (
            str(current_rev["title"]) == normalized["title"]
            and str(current_rev["summary"]) == normalized["summary"]
            and _loads(current_rev["budget_json"], {}) == normalized["budget"]
            and [
                {
                    "taskId": task["taskId"],
                    "description": task["description"],
                    "deps": task["deps"],
                    "acceptance": task["acceptance"],
                    "budget": task["budget"],
                    "expectedArtifacts": task["expectedArtifacts"],
                    "assignee": task["assignee"],
                    "priority": task["priority"],
                }
                for task in normalized["tasks"]
            ] == [
                {
                    "taskId": task["taskId"],
                    "description": task["description"],
                    "deps": task["deps"],
                    "acceptance": task["acceptance"],
                    "budget": task["budget"],
                    "expectedArtifacts": task["expectedArtifacts"],
                    "assignee": task["assignee"],
                    "priority": task["priority"],
                }
                for task in current_tasks
            ]
        )
        if same and str(current_rev["status"]) == "pending_confirmation":
            return _plan_view(
                conn, tenant_id=tenant_id, plan_id=plan_id, revision=current,
            )
        revision = current + 1
        if str(current_rev["status"]) == "pending_confirmation":
            conn.execute(
                "UPDATE plan_revisions SET status = 'superseded', updated_at = ?"
                " WHERE tenant_id = ? AND plan_id = ? AND revision = ?",
                (now, tenant_id, plan_id, current),
            )
        _insert_revision(
            conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision,
            normalized=normalized, created_by=creator,
            source_turn_id=source_turn_id, now=now,
        )
        conn.execute(
            "UPDATE plans SET current_revision = ?, status ="
            " 'pending_confirmation', updated_at = ?, cancelled_at = NULL"
            " WHERE tenant_id = ? AND plan_id = ?",
            (revision, now, tenant_id, plan_id),
        )
    else:
        plan_id = "pl_" + secrets.token_hex(8)
        revision = 1
        conn.execute(
            "INSERT INTO plans (tenant_id, plan_id, thread_id, created_by,"
            " current_revision, status, created_at, updated_at, origin)"
            " VALUES (?, ?, ?, ?, 1, 'pending_confirmation', ?, ?, ?)",
            (tenant_id, plan_id, thread_id, creator, now, now, origin),
        )
        _insert_revision(
            conn, tenant_id=tenant_id, plan_id=plan_id, revision=1,
            normalized=normalized, created_by=creator,
            source_turn_id=source_turn_id, now=now,
        )
    conn.commit()
    _emit_plan_updated(
        conn, store, tenant_id=tenant_id, thread_id=thread_id,
        plan_id=plan_id, revision=revision, turn_id=source_turn_id,
        run_id=run_id,
    )
    return _plan_view(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision,
    )


def revise_plan(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    plan_id: str,
    base_revision: int,
    payload: object,
    by: str,
) -> dict[str, Any]:
    plan = _plan_row(conn, tenant_id=tenant_id, plan_id=plan_id)
    current = int(plan["current_revision"])
    if int(base_revision) != current:
        raise AppError(
            "CONFLICT",
            details={
                "reason": "stale_revision", "planId": plan_id,
                "revision": base_revision, "currentRevision": current,
            },
        )
    normalized = validate_plan_payload(payload)
    old = _revision_row(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=current,
    )
    now = _now()
    if str(old["status"]) == "pending_confirmation":
        conn.execute(
            "UPDATE plan_revisions SET status = 'superseded', updated_at = ?"
            " WHERE tenant_id = ? AND plan_id = ? AND revision = ?",
            (now, tenant_id, plan_id, current),
        )
    revision = current + 1
    _insert_revision(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision,
        normalized=normalized, created_by=by, source_turn_id=None, now=now,
    )
    conn.execute(
        "UPDATE plans SET current_revision = ?, status ="
        " 'pending_confirmation', updated_at = ?, cancelled_at = NULL"
        " WHERE tenant_id = ? AND plan_id = ?",
        (revision, now, tenant_id, plan_id),
    )
    conn.commit()
    _emit_plan_updated(
        conn, store, tenant_id=tenant_id, thread_id=str(plan["thread_id"]),
        plan_id=plan_id, revision=revision,
    )
    return _plan_view(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision,
    )


# ---- execution -------------------------------------------------------------


def _thread_owner(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
) -> str:
    row = conn.execute(
        "SELECT owner_id FROM threads WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    return str(row["owner_id"]) if row is not None else "system"


def _task_prompt(
    conn: sqlite3.Connection,
    *,
    execution: sqlite3.Row,
    task: sqlite3.Row,
    tasks: list[sqlite3.Row],
    revision: sqlite3.Row,
) -> str:
    def _deps_section() -> str:
        deps = _loads(task["deps_json"], [])
        by_id = {str(item["task_id"]): item for item in tasks}
        lines: list[str] = []
        for dep_id in deps:
            dep = by_id.get(str(dep_id))
            if dep is None:
                continue
            result = _loads(dep["result_json"], {})
            summary = ""
            if isinstance(result, dict):
                summary = str(result.get("summary") or "")
            if not summary:
                summary = str(result or "")
            lines.append(f"- {dep_id}: {summary[:800] or '已完成'}")
        return "\n".join(lines)

    deps_text = _deps_section()
    acceptance = _loads(task["acceptance_json"], [])
    expected = _loads(task["expected_artifacts_json"], [])
    parts = [
        "【执行已确认计划】",
        f"计划：{str(revision['title'])}（plan_id={str(execution['plan_id'])},"
        f" revision={int(execution['revision'])}）",
    ]
    summary = str(revision["summary"] or "").strip()
    if summary:
        parts.append(f"目标：{summary}")
    parts.append(
        f"当前任务：{str(task['task_id'])} · {str(task['description'])}"
    )
    if acceptance:
        parts.append(
            "验收标准：" + "；".join(
                str(item) if isinstance(item, str)
                else _dumps(item)
                for item in acceptance
            )
        )
    if expected:
        parts.append(
            "预期产物：" + "；".join(
                str(item) if isinstance(item, str) else _dumps(item)
                for item in expected
            )
        )
    if deps_text:
        parts.append("上游任务结果：\n" + deps_text)
    parts.append(
        "请只执行当前任务并给出可核验的结果与产物；完成后正常结束本轮。"
        "不要臆测后续任务已完成，后续任务会由系统按依赖继续调度。"
    )
    return "\n\n".join(parts)[:4000]


def _run_view_for_task(
    conn: sqlite3.Connection, *, tenant_id: str, run_id: str,
) -> dict[str, Any] | None:
    try:
        from polyopus.domains.orchestration import agent_runs

        return agent_runs.get_agent_run(
            conn, tenant_id=tenant_id, run_id=run_id,
        )
    except Exception:  # noqa: BLE001 - projection must not block task sync
        return None


def _latest_message_summary(
    conn: sqlite3.Connection, *, turn_id: str,
) -> str:
    row = conn.execute(
        "SELECT content FROM messages WHERE turn_id = ? AND role = 'assistant'"
        " AND deleted_at IS NULL ORDER BY seq DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    return str(row["content"] or "")[:6000] if row is not None else ""


def _sync_task_from_turn(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    task: sqlite3.Row,
    now: int,
) -> bool:
    turn_id = str(task["turn_id"] or "")
    if not turn_id or str(task["status"]) in TERMINAL_TASK_STATUSES:
        return False
    turn = conn.execute(
        "SELECT status, started_at, finished_at FROM turns"
        " WHERE tenant_id = ? AND turn_id = ?",
        (tenant_id, turn_id),
    ).fetchone()
    if turn is None:
        return False
    turn_status = str(turn["status"])
    run_row = conn.execute(
        "SELECT run_id, status FROM runs WHERE turn_id = ?"
        " ORDER BY attempt DESC, id DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    run_id = str(run_row["run_id"]) if run_row is not None else str(
        task["run_id"] or "",
    )
    run_status = str(run_row["status"]) if run_row is not None else ""
    mapped = "running"
    if turn_status == "waiting_approval":
        mapped = "needs_approval"
    elif turn_status == "waiting_input":
        mapped = "needs_approval"
    elif turn_status == "completed":
        mapped = "done" if run_status == "completed" else "failed"
    elif turn_status in ("failed", "cancelled"):
        mapped = "failed"
    elif turn_status in ("queued", "running", "cancel_requested", "picking"):
        mapped = "running"
    terminal = mapped in ("done", "failed")
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    artifacts: list[Any] = []
    usage: dict[str, Any] = {}
    if terminal or mapped == "running":
        view = (
            _run_view_for_task(
                conn, tenant_id=tenant_id, run_id=run_id,
            )
            if run_id else None
        )
        if view is not None:
            artifacts = list(view.get("artifacts") or [])
            usage = dict(view.get("usage") or {})
            error = view.get("error")
        if mapped == "done":
            result = {
                "status": "done",
                "summary": _latest_message_summary(conn, turn_id=turn_id),
                "runId": run_id,
            }
        elif mapped == "failed":
            if error is None:
                code = (
                    "turn_cancelled" if turn_status == "cancelled"
                    else "run_not_completed" if turn_status == "completed"
                    else "turn_failed"
                )
                error = {"code": code, "message": turn_status}
            result = {
                "status": "failed",
                "summary": _latest_message_summary(conn, turn_id=turn_id),
                "runId": run_id,
            }
        elif mapped == "running":
            result = {"status": "running", "runId": run_id or None}
        else:
            result = {"status": "needs_approval", "runId": run_id or None}
    started = turn["started_at"] or task["started_at"] or now
    ended = (
        (turn["finished_at"] or now) if terminal else None
    )
    result_json = _dumps(result) if result is not None else _dumps(
        _loads(task["result_json"], None),
    )
    error_json = _dumps(error) if error is not None else None
    existing_result = _loads(task["result_json"], None)
    existing_error = _loads(task["error_json"], None)
    existing_artifacts = _loads(task["artifacts_json"], [])
    existing_usage = _loads(task["usage_json"], {})
    if (
        str(task["status"]) == mapped
        and str(task["run_id"] or "") == run_id
        and existing_result == result
        and existing_error == error
        and existing_artifacts == artifacts
        and existing_usage == usage
        and (ended is None or task["ended_at"] is not None)
    ):
        return False
    conn.execute(
        "UPDATE plan_tasks SET status = ?, run_id = ?, result_json = ?,"
        " error_json = ?, artifacts_json = ?, usage_json = ?,"
        " started_at = COALESCE(started_at, ?), ended_at = ?,"
        " updated_at = ? WHERE id = ?",
        (
            mapped, run_id or None, result_json, error_json,
            _dumps(artifacts), _dumps(usage), started, ended, now,
            int(task["id"]),
        ),
    )
    return True


def _sync_task_from_subagent(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    task: sqlite3.Row,
    now: int,
) -> bool:
    run_id = str(task["subagent_run_id"] or "")
    if not run_id or str(task["status"]) in TERMINAL_TASK_STATUSES:
        return False
    row = conn.execute(
        "SELECT * FROM subagent_runs WHERE tenant_id = ? AND delegation_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    if row is None:
        return False
    raw_status = str(row["status"])
    mapped = {
        "queued": "running",
        "running": "running",
        "waiting_approval": "needs_approval",
        "completed": "done",
        "failed": "failed",
        "cancelled": "failed",
    }.get(raw_status, "running")
    result_raw = _loads(row["result_json"], None)
    result: dict[str, Any] | None = (
        result_raw if isinstance(result_raw, dict) else None
    )
    if mapped == "done":
        if result is None:
            result = {"status": "done", "runId": run_id}
        result = {**result, "status": "done", "runId": run_id}
    elif mapped == "failed":
        error = _loads(row["error_json"], None)
        if not isinstance(error, dict):
            error = {"code": "SUBAGENT_FAILED", "message": raw_status}
        if result is None:
            result = {"status": "failed", "runId": run_id}
        else:
            result = {**result, "status": "failed", "runId": run_id}
    elif mapped == "needs_approval":
        result = {
            "status": "needs_approval", "runId": run_id,
            "summary": (
                str(result.get("summary") or "")
                if isinstance(result, dict) else ""
            ),
        }
    else:
        result = {"status": "running", "runId": run_id}
    error = _loads(row["error_json"], None)
    artifacts = _loads(row["artifacts_json"], []) if "artifacts_json" in row.keys() else []
    if not artifacts and isinstance(result_raw, dict):
        artifacts = result_raw.get("artifacts") or []
    usage = _loads(row["usage_json"], {})
    ended = now if mapped in ("done", "failed") else None
    if (
        str(task["status"]) == mapped
        and str(task["run_id"] or "") == run_id
        and _loads(task["result_json"], None) == result
        and _loads(task["error_json"], None) == error
        and _loads(task["artifacts_json"], []) == artifacts
        and _loads(task["usage_json"], {}) == usage
    ):
        return False
    conn.execute(
        "UPDATE plan_tasks SET status = ?, run_id = ?, result_json = ?,"
        " error_json = ?, artifacts_json = ?, usage_json = ?,"
        " started_at = COALESCE(started_at, ?), ended_at = ?,"
        " updated_at = ? WHERE id = ?",
        (
            mapped, run_id, _dumps(result) if result is not None else None,
            _dumps(error) if isinstance(error, dict) else None,
            _dumps(artifacts), _dumps(usage), now, ended, now,
            int(task["id"]),
        ),
    )
    return True


def _cascade_skip(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plan_id: str,
    revision: int,
    now: int,
) -> bool:
    changed_any = False
    while True:
        rows = _task_rows(
            conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision,
        )
        by_id = {str(row["task_id"]): row for row in rows}
        changed = False
        for row in rows:
            if str(row["status"]) != "pending":
                continue
            deps = _loads(row["deps_json"], [])
            bad = []
            for dep in deps:
                dep_row = by_id.get(str(dep))
                if (
                    dep_row is not None
                    and str(dep_row["status"]) in ("failed", "skipped")
                ):
                    bad.append(str(dep))
            if not bad:
                continue
            conn.execute(
                "UPDATE plan_tasks SET status = 'skipped', error_json = ?,"
                " ended_at = ?, updated_at = ? WHERE id = ?",
                (
                    _dumps({
                        "code": "dependency_failed",
                        "message": "依赖任务未完成: " + ", ".join(bad),
                    }),
                    now, now, int(row["id"]),
                ),
            )
            changed = True
            changed_any = True
        if not changed:
            return changed_any


def _execution_active(conn: sqlite3.Connection, *, tenant_id: str, plan_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM plan_executions WHERE tenant_id = ? AND plan_id = ?"
        " AND status IN ('queued', 'running') LIMIT 1",
        (tenant_id, plan_id),
    ).fetchone()
    return row is not None


def _start_subagent_task(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    execution: sqlite3.Row,
    task: sqlite3.Row,
    revision: sqlite3.Row,
    workspace: Path | None,
) -> str:
    """Create a durable child run for a plan task with executor=subagent."""
    import asyncio
    import json

    source_turn_id = str(revision["source_turn_id"] or "")
    if not source_turn_id:
        raise AppError(
            "CONFLICT",
            details={"reason": "plan_no_source_turn", "taskId": str(task["task_id"])},
        )
    run_row = conn.execute(
        "SELECT run_id FROM runs WHERE tenant_id = ? AND turn_id = ?"
        " ORDER BY attempt DESC, id DESC LIMIT 1",
        (tenant_id, source_turn_id),
    ).fetchone()
    if run_row is None:
        raise AppError(
            "CONFLICT",
            details={"reason": "plan_no_parent_run", "taskId": str(task["task_id"])},
        )
    thread = conn.execute(
        "SELECT agent_id FROM threads WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, str(execution["thread_id"])),
    ).fetchone()
    parent_agent_id = (
        str(thread["agent_id"]) if thread is not None and thread["agent_id"] else None
    )
    if not parent_agent_id:
        raise AppError(
            "CONFLICT",
            details={"reason": "plan_no_parent_agent", "taskId": str(task["task_id"])},
        )
    subagent_id = str(
        task["subagent_id"] or task["assignee"] or "",
    ).strip()
    if not subagent_id:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "subagentId", "reason": "required"},
        )
    from polyopus.domains.models.router import ModelRouter
    from polyopus.workers import delegation as delegation_worker
    from polyopus.workers.engine_common import EngineConfig

    arguments_json = json.dumps({
        "agent_id": subagent_id,
        "task": str(task["description"]),
    }, ensure_ascii=False)
    handle = asyncio.run(delegation_worker._delegate_to_subagent(
        conn, store,
        tenant_id=tenant_id, thread_id=str(execution["thread_id"]),
        parent_turn_id=source_turn_id, run_id=str(run_row["run_id"]),
        call_id="plan_" + str(task["task_id"]),
        owner="plan-executor", parent_agent_id=parent_agent_id,
        arguments_json=arguments_json,
        parent_user=str(revision["summary"] or task["description"]),
    workspace=workspace, registry=ModelRouter(conn, tenant_id=tenant_id),
        cfg=EngineConfig(
            workspace=workspace, workspace_scoped=False,
            durable_subagents=True,
        ),
    ))
    delegation_id = str(handle.get("delegationId") or "")
    if not delegation_id:
        raise AppError(
            "CONFLICT",
            details={"reason": "plan_subagent_not_started"},
        )
    budget = _loads(task["budget_json"], {})
    if isinstance(budget, dict) and budget:
        conn.execute(
            "UPDATE subagent_runs SET budget_json = ? WHERE tenant_id = ?"
            " AND delegation_id = ?",
            (_dumps(budget), tenant_id, delegation_id),
        )
    return delegation_id


def advance_execution(
    conn: sqlite3.Connection, store: Any, *, tenant_id: str, execution_id: str,
    workspace: Path | None = None,
) -> dict[str, Any] | None:
    """Sync task states from real turns and start the next ready task."""
    execution = _execution_row(
        conn, tenant_id=tenant_id, execution_id=execution_id,
    )
    if execution is None or str(execution["status"]) in (
        TERMINAL_EXECUTION_STATUSES
    ):
        return (
            _execution_view(execution) if execution is not None else None
        )
    plan_id = str(execution["plan_id"])
    revision = int(execution["revision"])
    thread_id = str(execution["thread_id"])
    now = _now()
    rows = _task_rows(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision,
    )
    changed_tasks: list[str] = []
    for row in rows:
        synced = (
            _sync_task_from_subagent(
                conn, tenant_id=tenant_id, task=row, now=now,
            )
            if str(row["subagent_run_id"] or "")
            else _sync_task_from_turn(
                conn, tenant_id=tenant_id, task=row, now=now,
            )
        )
        if synced:
            changed_tasks.append(str(row["task_id"]))
    if _cascade_skip(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision, now=now,
    ):
        rows = _task_rows(
            conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision,
        )
        changed_tasks = [str(row["task_id"]) for row in rows]
    conn.commit()
    if changed_tasks:
        for task_id in changed_tasks[:50]:
            _emit_plan_updated(
                conn, store, tenant_id=tenant_id, thread_id=thread_id,
                plan_id=plan_id, revision=revision, task_id=task_id,
                execution_id=execution_id,
            )
    rows = _task_rows(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision,
    )
    active = [
        row for row in rows
        if str(row["status"]) in ("running", "needs_approval")
    ]
    if active:
        if str(execution["status"]) != "running":
            _health_plan_status(
                conn, execution=execution, status="running", now=now,
            )
            conn.commit()
            _emit_plan_updated(
                conn, store, tenant_id=tenant_id, thread_id=thread_id,
                plan_id=plan_id, revision=revision, execution_id=execution_id,
                task_id=str(active[0]["task_id"]),
            )
        return _execution_view(execution)
    pending = [row for row in rows if str(row["status"]) == "pending"]
    if pending:
        by_id = {str(item["task_id"]): item for item in rows}
        ready: list[sqlite3.Row] = []
        for row in pending:
            ok = True
            for dep in _loads(row["deps_json"], []):
                dep_row = by_id.get(str(dep))
                if dep_row is None or str(dep_row["status"]) != "done":
                    ok = False
                    break
            if ok:
                ready.append(row)
        if ready:
            task = sorted(ready, key=lambda row: (int(row["seq"]), int(row["id"])))[0]
            task_id = str(task["task_id"])
            revision_row = _revision_row(
                conn, tenant_id=tenant_id, plan_id=plan_id, revision=revision,
            )
            if str(task["executor"] or "main") == "subagent":
                try:
                    child_run_id = _start_subagent_task(
                        conn, store, tenant_id=tenant_id,
                        execution=execution, task=task,
                        revision=revision_row, workspace=workspace,
                    )
                except Exception as exc:  # noqa: BLE001 - explicit task failure
                    code = str(
                        getattr(exc, "code", None)
                        or getattr(exc, "normalized_code", lambda: "PLAN_DISPATCH_FAILED")()
                    )
                    message = str(
                        getattr(exc, "message", "") or exc,
                    )
                    conn.execute(
                        "UPDATE plan_tasks SET status = 'failed', error_json = ?,"
                        " ended_at = ?, updated_at = ? WHERE id = ?"
                        " AND status = 'pending'",
                        (
                            _dumps({"code": code, "message": message}),
                            now, now, int(task["id"]),
                        ),
                    )
                    conn.commit()
                    _emit_plan_updated(
                        conn, store, tenant_id=tenant_id,
                        thread_id=thread_id, plan_id=plan_id,
                        revision=revision, task_id=task_id,
                        execution_id=execution_id,
                    )
                    return _execution_view(execution)
                updated = conn.execute(
                    "UPDATE plan_tasks SET status = 'running',"
                    " execution_id = ?, subagent_run_id = ?, run_id = ?,"
                    " started_at = COALESCE(started_at, ?), updated_at = ?"
                    " WHERE id = ? AND status = 'pending'",
                    (
                        execution_id, child_run_id, child_run_id,
                        now, now, int(task["id"]),
                    ),
                ).rowcount
                if updated:
                    _health_plan_status(
                        conn, execution=execution, status="running", now=now,
                    )
                    conn.commit()
                    _emit_plan_updated(
                        conn, store, tenant_id=tenant_id,
                        thread_id=thread_id, plan_id=plan_id,
                        revision=revision, task_id=task_id,
                        execution_id=execution_id,
                    )
                return _execution_view(execution)
            from polyopus.domains.conversations import service as conversations

            turn_id, _message_id = conversations.post_turn(
                conn, store,
                tenant_id=tenant_id,
                owner_id=_thread_owner(
                    conn, tenant_id=tenant_id, thread_id=thread_id,
                ),
                thread_id=thread_id,
                content=_task_prompt(
                    conn, execution=execution, task=task, tasks=rows,
                    revision=revision_row,
                ),
                idempotency_key=f"plan:{execution_id}:{task_id}",
                mode="act",
                plan_id=plan_id,
                plan_revision=revision,
                plan_task_id=task_id,
            )
            updated = conn.execute(
                "UPDATE plan_tasks SET status = 'running', execution_id = ?,"
                " turn_id = ?, started_at = COALESCE(started_at, ?),"
                " updated_at = ? WHERE id = ? AND status = 'pending'",
                (execution_id, turn_id, now, now, int(task["id"])),
            ).rowcount
            if updated:
                _health_plan_status(
                    conn, execution=execution, status="running", now=now,
                )
                conn.commit()
                _emit_plan_updated(
                    conn, store, tenant_id=tenant_id, thread_id=thread_id,
                    plan_id=plan_id, revision=revision, task_id=task_id,
                    turn_id=turn_id, execution_id=execution_id,
                )
            return _execution_view(execution)
        # Pending tasks exist but their dependencies are not done: this can
        # only be a transient cross-task state; leave the execution running.
        if str(execution["status"]) != "running":
            _health_plan_status(
                conn, execution=execution, status="running", now=now,
            )
            conn.commit()
        return _execution_view(execution)
    failed = any(
        str(row["status"]) in ("failed", "skipped") for row in rows
    )
    final = "failed" if failed else "completed"
    _health_plan_status(conn, execution=execution, status=final, now=now)
    conn.commit()
    _emit_plan_updated(
        conn, store, tenant_id=tenant_id, thread_id=thread_id,
        plan_id=plan_id, revision=revision, execution_id=execution_id,
    )
    return _execution_view(execution)


def execute_plan(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    plan_id: str,
    revision: int,
    by: str,
    workspace: Path | None = None,
) -> dict[str, Any]:
    plan = _plan_row(conn, tenant_id=tenant_id, plan_id=plan_id)
    current = int(plan["current_revision"])
    if int(revision) != current:
        raise AppError(
            "CONFLICT",
            details={
                "reason": "stale_revision", "planId": plan_id,
                "revision": revision, "currentRevision": current,
            },
        )
    rev = _revision_row(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=int(revision),
    )
    existing = conn.execute(
        "SELECT * FROM plan_executions WHERE tenant_id = ? AND plan_id = ?"
        " AND revision = ?",
        (tenant_id, plan_id, int(revision)),
    ).fetchone()
    if existing is not None:
        return {
            "plan": _plan_view(
                conn, tenant_id=tenant_id, plan_id=plan_id, revision=int(revision),
            ),
            "execution": _execution_view(existing),
        }
    if str(rev["status"]) != "pending_confirmation":
        raise AppError(
            "CONFLICT",
            details={
                "reason": "invalid_state", "planId": plan_id,
                "revision": revision, "status": str(rev["status"]),
            },
        )
    if _execution_active(conn, tenant_id=tenant_id, plan_id=plan_id):
        raise AppError(
            "CONFLICT",
            details={"reason": "plan_executing", "planId": plan_id},
        )
    now = _now()
    execution_id = "px_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO plan_executions (tenant_id, execution_id, plan_id,"
        " revision, thread_id, status, created_by, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?)",
        (
            tenant_id, execution_id, plan_id, int(revision),
            str(plan["thread_id"]), by, now, now,
        ),
    )
    conn.execute(
        "UPDATE plan_revisions SET status = 'confirmed', confirmed_by = ?,"
        " confirmed_at = ?, updated_at = ? WHERE tenant_id = ? AND plan_id = ?"
        " AND revision = ?",
        (by, now, now, tenant_id, plan_id, int(revision)),
    )
    conn.execute(
        "UPDATE plans SET status = 'confirmed', updated_at = ?,"
        " cancelled_at = NULL WHERE tenant_id = ? AND plan_id = ?",
        (now, tenant_id, plan_id),
    )
    conn.commit()
    _emit_plan_updated(
        conn, store, tenant_id=tenant_id, thread_id=str(plan["thread_id"]),
        plan_id=plan_id, revision=int(revision), execution_id=execution_id,
    )
    advance_execution(
        conn, store, tenant_id=tenant_id, execution_id=execution_id,
        workspace=workspace,
    )
    execution = _execution_row(
        conn, tenant_id=tenant_id, execution_id=execution_id,
    )
    return {
        "plan": _plan_view(
            conn, tenant_id=tenant_id, plan_id=plan_id, revision=int(revision),
        ),
        "execution": _execution_view(execution) if execution is not None else None,
    }


def cancel_plan(
    conn: sqlite3.Connection,
    store: Any,
    *,
    tenant_id: str,
    plan_id: str,
    revision: int | None = None,
    by: str | None = None,
) -> dict[str, Any]:
    plan = _plan_row(conn, tenant_id=tenant_id, plan_id=plan_id)
    target = int(revision or plan["current_revision"])
    if target != int(plan["current_revision"]):
        raise AppError(
            "CONFLICT",
            details={
                "reason": "stale_revision", "planId": plan_id,
                "revision": target, "currentRevision": int(plan["current_revision"]),
            },
        )
    rev = _revision_row(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=target,
    )
    now = _now()
    current_exec = conn.execute(
        "SELECT * FROM plan_executions WHERE tenant_id = ? AND plan_id = ?"
        " AND revision = ?",
        (tenant_id, plan_id, target),
    ).fetchone()
    if current_exec is not None and str(current_exec["status"]) == "cancelled":
        return _plan_view(
            conn, tenant_id=tenant_id, plan_id=plan_id, revision=target,
        )
    active_executions = conn.execute(
        "SELECT * FROM plan_executions WHERE tenant_id = ? AND plan_id = ?"
        " AND status IN ('queued', 'running') ORDER BY id",
        (tenant_id, plan_id),
    ).fetchall()
    if not active_executions and str(rev["status"]) in (
        "completed", "failed", "cancelled",
    ):
        if str(rev["status"]) == "cancelled":
            return _plan_view(
                conn, tenant_id=tenant_id, plan_id=plan_id, revision=target,
            )
        raise AppError(
            "CONFLICT",
            details={
                "reason": "invalid_state", "planId": plan_id,
                "status": str(rev["status"]),
            },
        )
    owner = _thread_owner(
        conn, tenant_id=tenant_id, thread_id=str(plan["thread_id"]),
    )
    from polyopus.domains.conversations import service as conversations

    cancelled: list[tuple[int, str]] = []
    for execution in active_executions:
        execution_id = str(execution["execution_id"])
        execution_revision = int(execution["revision"])
        active = conn.execute(
            "SELECT * FROM plan_tasks WHERE tenant_id = ? AND plan_id = ?"
            " AND revision = ? AND status IN ('running', 'needs_approval')"
            " AND turn_id IS NOT NULL",
            (tenant_id, plan_id, execution_revision),
        ).fetchall()
        for task in active:
            try:
                conversations.stop_turn(
                    conn, store,
                    tenant_id=tenant_id, owner_id=owner,
                    thread_id=str(plan["thread_id"]),
                    turn_id=str(task["turn_id"]),
                )
            except AppError:
                pass
        child_rows = conn.execute(
            "SELECT subagent_run_id FROM plan_tasks WHERE tenant_id = ?"
            " AND plan_id = ? AND revision = ?"
            " AND subagent_run_id IS NOT NULL AND subagent_run_id <> ''"
            " AND status IN ('running', 'needs_approval')",
            (tenant_id, plan_id, execution_revision),
        ).fetchall()
        if child_rows:
            from polyopus.workers.subagent_runtime import cancel_subagent_run

            for child in child_rows:
                cancel_subagent_run(
                    conn, store, tenant_id=tenant_id,
                    delegation_id=str(child["subagent_run_id"]),
                    reason="execution_cancelled",
                )
        conn.execute(
            "UPDATE plan_tasks SET status = 'skipped', error_json = ?,"
            " ended_at = ?, updated_at = ? WHERE tenant_id = ? AND plan_id = ?"
            " AND revision = ? AND status IN"
            " ('pending', 'running', 'needs_approval')",
            (
                _dumps({
                    "code": "execution_cancelled",
                    "message": "计划执行已取消",
                }),
                now, now, tenant_id, plan_id, execution_revision,
            ),
        )
        conn.execute(
            "UPDATE plan_executions SET status = 'cancelled', updated_at = ?,"
            " ended_at = ? WHERE tenant_id = ? AND execution_id = ?",
            (now, now, tenant_id, execution_id),
        )
        conn.execute(
            "UPDATE plan_revisions SET status = 'cancelled', updated_at = ?"
            " WHERE tenant_id = ? AND plan_id = ? AND revision = ?",
            (now, tenant_id, plan_id, execution_revision),
        )
        cancelled.append((execution_revision, execution_id))
    if current_exec is None and str(rev["status"]) not in (
        "completed", "failed", "cancelled",
    ):
        conn.execute(
            "UPDATE plan_revisions SET status = 'cancelled', updated_at = ?"
            " WHERE tenant_id = ? AND plan_id = ? AND revision = ?",
            (now, tenant_id, plan_id, target),
        )
    conn.execute(
        "UPDATE plans SET status = 'cancelled', updated_at = ?,"
        " cancelled_at = COALESCE(cancelled_at, ?)"
        " WHERE tenant_id = ? AND plan_id = ?",
        (now, now, tenant_id, plan_id),
    )
    conn.commit()
    for execution_revision, execution_id in cancelled:
        _emit_plan_updated(
            conn, store, tenant_id=tenant_id,
            thread_id=str(plan["thread_id"]), plan_id=plan_id,
            revision=execution_revision, execution_id=execution_id,
        )
    if not cancelled:
        _emit_plan_updated(
            conn, store, tenant_id=tenant_id,
            thread_id=str(plan["thread_id"]), plan_id=plan_id,
            revision=target,
        )
    return _plan_view(
        conn, tenant_id=tenant_id, plan_id=plan_id, revision=target,
    )


def advance_after_turn(
    conn: sqlite3.Connection, store: Any, *, tenant_id: str, turn_id: str,
    workspace: Path | None = None,
) -> None:
    """Advance every execution whose task turn just reached any state."""
    rows = conn.execute(
        "SELECT e.execution_id FROM plan_executions e JOIN plan_tasks t"
        " ON t.tenant_id = e.tenant_id AND t.plan_id = e.plan_id"
        " AND t.revision = e.revision AND t.execution_id = e.execution_id"
        " WHERE e.tenant_id = ? AND t.turn_id = ?"
        " AND e.status IN ('queued', 'running')",
        (tenant_id, turn_id),
    ).fetchall()
    for row in rows:
        try:
            advance_execution(
                conn, store, tenant_id=tenant_id,
                execution_id=str(row["execution_id"]),
                workspace=workspace,
            )
        except Exception:  # noqa: BLE001 - one plan must not wedge a turn
            continue


def advance_active_executions(
    conn: sqlite3.Connection, store: Any, *, workspace: Path | None = None,
) -> int:
    rows = conn.execute(
        "SELECT tenant_id, execution_id FROM plan_executions"
        " WHERE status IN ('queued', 'running') ORDER BY updated_at LIMIT 100",
    ).fetchall()
    for row in rows:
        try:
            advance_execution(
                conn, store, tenant_id=str(row["tenant_id"]),
                execution_id=str(row["execution_id"]),
                workspace=workspace,
            )
        except Exception:  # noqa: BLE001 - recovery sweep must survive
            continue
    return len(rows)

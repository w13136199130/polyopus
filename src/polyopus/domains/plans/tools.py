"""Domain handler for the plan.submit tool (P1-02)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, cast

from polyopus.kernel.tools.fs_read import ToolError, ToolResult
from polyopus.platform.errors import AppError


def execute_plan_submit(
    _root: Path,
    arguments_json: str,
    *,
    conn: object | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
    turn_id: str | None = None,
    run_id: str | None = None,
    **_context: object,
) -> ToolResult:
    if conn is None:
        raise ToolError("TOOL_CONTEXT", "plan.submit needs a database connection")
    if not thread_id or not turn_id:
        raise ToolError("TOOL_CONTEXT", "plan.submit needs the current turn")
    try:
        args: Any = json.loads(arguments_json or "{}")
    except json.JSONDecodeError as exc:
        raise ToolError("TOOL_ARGS_INVALID", str(exc)) from exc
    if not isinstance(args, dict):
        raise ToolError("TOOL_ARGS_INVALID", "plan.submit expects a JSON object")
    from polyopus.platform.events.store import EventStore

    db = cast(sqlite3.Connection, conn)
    turn = db.execute(
        "SELECT mode, thread_id FROM turns WHERE tenant_id = ? AND turn_id = ?",
        (tenant_id, turn_id),
    ).fetchone()
    if turn is None or str(turn["thread_id"]) != thread_id:
        raise ToolError("TOOL_CONTEXT", "plan.submit cannot locate the current turn")
    if str(turn["mode"]) != "plan":
        raise ToolError(
            "TOOL_NOT_ALLOWED", "plan.submit 只能在 Plan 模式提交计划",
        )
    thread = db.execute(
        "SELECT owner_id FROM threads WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    owner_id = str(thread["owner_id"]) if thread is not None else "system"
    from polyopus.domains.plans import service as plans

    try:
        plan = plans.submit_plan(
            db, EventStore(db),
            tenant_id=tenant_id, thread_id=thread_id, owner_id=owner_id,
            payload=args, by=owner_id, source_turn_id=turn_id,
            run_id=run_id,
        )
    except AppError as exc:
        raise ToolError(
            exc.normalized_code(), exc.message or "计划校验失败",
        ) from exc
    return ToolResult(ok=True, output={
        "planId": plan["planId"],
        "revision": plan["revision"],
        "status": plan["status"],
        "taskCount": len(plan["tasks"]),
        "message": "计划已提交，等待用户确认后执行。",
    })

from __future__ import annotations

import json
import secrets
import sqlite3
from pathlib import Path
from typing import Any

from polyopus.domains.tickets import external as ticket_external
from polyopus.kernel.executor import (
    Delta,
    ErrorEvent,
    Heartbeat,
    MandateRef,
    Progress,
    Reasoning,
    ReportEvent,
    ToolCall,
    ToolResult,
)


async def run_external_turn(
    conn: sqlite3.Connection,
    store: Any,
    turn_id: str,
    *,
    owner: str = "engine",
    workspace: Path | None = None,
) -> str:
    """Execute one queued ticket turn through its external ACP executor."""
    from polyopus.config import load_settings
    from polyopus.kernel.executor import Report as ReportModel
    from polyopus.platform.db.tx import transaction
    from polyopus.platform.errors import AppError
    from polyopus.platform.events import projection
    from polyopus.platform.queue import lease
    from polyopus.workers import turn_checkpoint
    from polyopus.workers.engine_common import _now, _set_turn_status
    from polyopus.workers.engine_context import _scoped_workspace
    from polyopus.workers.stream_runner import _user_content
    from polyopus.workers.turn_finalize import _finish

    turn = conn.execute(
        "SELECT * FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    if turn is None:
        raise AppError("TURN_NOT_FOUND", details={"turnId": turn_id})
    tenant_id = str(turn["tenant_id"])
    thread_id = str(turn["thread_id"])
    ticket_id = str(turn["ticket_id"]) if turn["ticket_id"] else None
    if not ticket_id:
        raise AppError(
            "SERVICE_UNAVAILABLE",
            details={"reason": "external_executor_requires_ticket"},
        )
    assignment = conn.execute(
        "SELECT * FROM assignments WHERE ticket_id = ?"
        " ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    if assignment is None or str(assignment["executor"] or "") not in ticket_external.EXTERNAL_KINDS:
        raise AppError(
            "SERVICE_UNAVAILABLE",
            details={"reason": "external_assignment_missing"},
        )
    assignment_id = str(assignment["assignment_id"])
    kind = str(assignment["executor"])
    executor = ticket_external._build_executor(kind)

    existing = conn.execute(
        "SELECT status, attempt FROM runs WHERE turn_id = ?"
        " ORDER BY attempt DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    if existing is not None and str(existing["status"]) in (
        "leased", "running", "waiting",
    ):
        raise AppError(
            "THREAD_TURN_ACTIVE",
            details={"turn_id": turn_id, "status": str(existing["status"])},
        )
    attempt = 1 if existing is None else int(existing["attempt"]) + 1
    run_id = "run_" + secrets.token_hex(8)
    now = _now()
    try:
        with transaction(conn):
            conn.execute(
                """
                INSERT INTO runs
                  (tenant_id, run_id, turn_id, attempt, status, lease_owner,
                   lease_until, heartbeat_at, last_step_idx, started_at,
                   capabilities_hash)
                VALUES (?, ?, ?, ?, 'leased', ?, ?, ?, -1, ?, ?)
                """,
                (
                    tenant_id, run_id, turn_id, attempt, owner,
                    now + turn_checkpoint.LEASE_TTL_SECONDS, now, now,
                    f"external:{kind}",
                ),
            )
    except sqlite3.IntegrityError as exc:
        raise AppError(
            "THREAD_TURN_ACTIVE", details={"turn_id": turn_id, "status": "race"},
        ) from exc
    conn.commit()
    lease_token = lease.claim(
        conn, run_id, owner, turn_checkpoint.LEASE_TTL_SECONDS,
    )
    if not lease_token:
        raise lease.LeaseLost(f"run {run_id} is owned by another worker")
    lease.start_heartbeat(
        conn, run_id, owner, lease_token,
        ttl=turn_checkpoint.LEASE_TTL_SECONDS,
        interval=turn_checkpoint.HEARTBEAT_INTERVAL_SECONDS,
    )
    _set_turn_status(conn, turn_id, "running", now)
    store.append(
        thread_id,
        "turn.started",
        {
            "turn_id": turn_id, "run_id": run_id, "attempt": attempt,
            "model": kind, "mode": str(turn["mode"] or "act"),
            "executor": kind,
        },
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )

    message_id = "msg_" + secrets.token_hex(8)
    projection.apply(conn, store.append(
        thread_id,
        "message.started",
        {"message_id": message_id, "role": "assistant", "index": 0},
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    ))
    conn.commit()

    settings = load_settings()
    base_ws = workspace or Path(settings.workspace_dir)
    scoped_workspace = _scoped_workspace(
        conn, tenant_id=tenant_id, thread_id=thread_id, base=base_ws,
    )
    scoped_workspace.mkdir(parents=True, exist_ok=True)

    mandate_row = conn.execute(
        "SELECT policy_version, scope_json FROM mandates WHERE ticket_id = ?"
        " ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    mandate: MandateRef | None = None
    if mandate_row is not None:
        try:
            scope_raw = json.loads(str(mandate_row["scope_json"] or "[]"))
        except (TypeError, ValueError):
            scope_raw = []
        scope = tuple(str(item) for item in scope_raw) if isinstance(scope_raw, list) else ()
        mandate = MandateRef(
            ticket_id=ticket_id,
            policy_version=int(mandate_row["policy_version"] or 1),
            scope=scope,
        )
    ticket_row = conn.execute(
        "SELECT budget_json FROM tickets WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()
    budget_micros: int | None = None
    if ticket_row is not None and ticket_row["budget_json"]:
        try:
            budget_doc = json.loads(str(ticket_row["budget_json"]))
        except (TypeError, ValueError):
            budget_doc = {}
        if isinstance(budget_doc, dict):
            raw_budget = budget_doc.get("max_cost_micros")
            if raw_budget is not None:
                try:
                    budget_micros = int(raw_budget)
                except (TypeError, ValueError):
                    budget_micros = None
    prompt = _user_content(conn, turn_id) or str(ticket_id)
    ctx = ticket_external.make_execution_context(
        tenant_id=tenant_id,
        turn_id=turn_id,
        ticket_id=ticket_id,
        workspace=scoped_workspace,
        trace_id=run_id,
        mandate=mandate,
        budget_micros=budget_micros,
        prompt=prompt,
    )

    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    report: ReportModel | None = None
    delta_index = 0
    cancelled = False
    tool_names: dict[str, str] = {}
    try:
        async for event in executor.execute(ctx):
            turn_status = conn.execute(
                "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
            ).fetchone()
            if turn_status is not None and str(turn_status[0]) == "cancel_requested":
                cancelled = True
                await executor.cancel(turn_id)
                break
            if isinstance(event, Delta):
                text_parts.append(event.content)
                store.append(
                    thread_id,
                    "message.delta",
                    {
                        "message_id": message_id,
                        "index": delta_index,
                        "text": event.content,
                    },
                    tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                )
                delta_index += 1
            elif isinstance(event, Reasoning):
                reasoning_parts.append(event.content)
                store.append(
                    thread_id,
                    "message.reasoning",
                    {"message_id": message_id, "text": event.content},
                    tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                )
            elif isinstance(event, ToolCall):
                call_id = "acp_" + secrets.token_hex(5)
                tool_names[call_id] = event.tool_key
                try:
                    args_preview = json.dumps(
                        dict(event.args), ensure_ascii=False,
                    )[:500]
                except (TypeError, ValueError):
                    args_preview = "{}"
                store.append(
                    thread_id,
                    "tool.started",
                    {
                        "tool_call_id": call_id,
                        "name": event.tool_key,
                        "tool_key": f"external.{kind}.{event.tool_key}",
                        "source": "external",
                        "risk": "high",
                        "args_digest": str(len(args_preview)),
                        "args_preview": args_preview,
                    },
                    tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                )
            elif isinstance(event, ToolResult):
                call_id = event.ref.removeprefix("acp:")
                store.append(
                    thread_id,
                    "tool.completed",
                    {
                        "tool_call_id": call_id,
                        "name": tool_names.get(call_id, "acp.tool"),
                        "ok": True,
                        "summary": f"ACP tool result {call_id}",
                    },
                    tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                )
            elif isinstance(event, Progress):
                try:
                    conn.execute(
                        "UPDATE assignments SET progress = ?"
                        " WHERE assignment_id = ?",
                        (max(0.0, min(1.0, float(event.pct))), assignment_id),
                    )
                    conn.commit()
                except sqlite3.Error:
                    pass
            elif isinstance(event, Heartbeat):
                conn.execute(
                    "UPDATE assignments SET heartbeat_at = ?"
                    " WHERE assignment_id = ?",
                    (_now(), assignment_id),
                )
                conn.commit()
            elif isinstance(event, ReportEvent):
                report = event.report
            elif isinstance(event, ErrorEvent):
                code = str(event.code or "")
                if code == "EXTERNAL_EXECUTOR_TIMEOUT":
                    raise AppError(
                        "SERVICE_UNAVAILABLE",
                        message=event.message or "外部执行器超时",
                        details={
                            "reason": "external_executor_timeout",
                            "executor": kind,
                            "retryable": event.retryable,
                        },
                    )
                raise AppError(
                    "SERVICE_UNAVAILABLE",
                    message=event.message or "外部执行器失败",
                    details={
                        "reason": "external_executor_failed",
                        "executor": kind,
                        "executorCode": code,
                        "retryable": event.retryable,
                    },
                )
    except (AppError, lease.LeaseLost):
        raise
    except Exception as exc:  # noqa: BLE001 - terminalize unexpected failures
        raise AppError(
            "SERVICE_UNAVAILABLE",
            message=f"外部执行器异常：{exc}",
            details={"reason": "external_executor_error", "executor": kind},
        ) from exc

    state = turn_checkpoint._StreamState(
        text="".join(text_parts),
        reasoning="".join(reasoning_parts),
    )
    if cancelled:
        projection.apply(conn, store.append(
            thread_id,
            "message.failed",
            {
                "message_id": message_id,
                "blocks": turn_checkpoint._message_blocks(state),
                "reason": "cancelled",
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        ))
        _finish(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, status="cancelled",
            note=f"external:{kind}", owner=owner, lease_token=lease_token,
        )
        return "cancelled"
    if report is None:
        raise AppError(
            "SERVICE_UNAVAILABLE",
            message="外部执行器未返回 Report",
            details={"reason": "external_executor_no_report", "executor": kind},
        )
    final_text = state.text.strip() or report.summary
    state.text = final_text
    if report.state == "ready":
        turn_status = "completed"
    elif report.state == "dropped":
        turn_status = "cancelled"
    else:
        turn_status = "failed"
    if turn_status == "completed":
        projection.apply(conn, store.append(
            thread_id,
            "message.completed",
            {
                "message_id": message_id,
                "blocks": turn_checkpoint._message_blocks(state),
                "finish_reason": "stop",
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        ))
    else:
        projection.apply(conn, store.append(
            thread_id,
            "message.failed",
            {
                "message_id": message_id,
                "blocks": turn_checkpoint._message_blocks(state),
                "reason": (
                    "cancelled" if turn_status == "cancelled"
                    else str(report.state)
                ),
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        ))
    conn.commit()
    facts = {
        **dict(report.facts),
        "executor": kind,
        "reportState": report.state,
        "usage": {
            "tokens": report.usage.tokens,
            "costMicros": report.usage.cost_micros,
        },
        "artifacts": [
            {"kind": item.kind, "url": item.url, "ref": item.ref}
            for item in report.artifacts
        ],
        "assignmentId": assignment_id,
    }
    if facts["usage"]["tokens"] or facts["usage"]["costMicros"]:
        conn.execute(
            "INSERT INTO usage_ledger"
            " (tenant_id, entry_id, ticket_id, turn_id, model, provider, source,"
            "  input_tokens, output_tokens, cost_micros, currency,"
            "  price_version, created_at, run_id, requested_model,"
            "  finish_reason, attempt_status)"
            " VALUES (?, ?, ?, ?, ?, ?, 'executor', 0, ?, ?, 'CNY', 'acp',"
            "         ?, ?, ?, ?, ?)",
            (
                tenant_id, "us_" + secrets.token_hex(8), ticket_id, turn_id,
                kind, kind, int(report.usage.tokens),
                int(report.usage.cost_micros), _now(),
                run_id, kind,
                "stop" if turn_status == "completed" else
                ("cancelled" if turn_status == "cancelled" else "error"),
                turn_status,
            ),
        )
        from polyopus.domains.usage import service as usage_svc

        usage_svc.refresh_ticket_cost(conn, ticket_id, tenant_id=tenant_id)
        conn.commit()
    store.append(
        thread_id,
        "executor.reported",
        {
            "executor": kind,
            "assignment_id": assignment_id,
            "state": report.state,
            "summary": report.summary,
            "facts": facts,
        },
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    if turn_status == "failed":
        fail_message = report.summary or "外部执行器报告失败"
        turn_checkpoint.fail_turn(
            conn, store, turn_id,
            code="SERVICE_UNAVAILABLE", message=fail_message,
        )
        return "failed"
    if turn_status == "cancelled":
        _finish(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, status="cancelled",
            note=f"external:{kind}", owner=owner, lease_token=lease_token,
        )
        return "cancelled"
    _finish(
        conn, store, tenant_id=tenant_id, thread_id=thread_id,
        turn_id=turn_id, run_id=run_id, status="completed",
        note=f"external:{kind}", owner=owner, lease_token=lease_token,
    )
    return "completed"



__all__ = ["run_external_turn"]

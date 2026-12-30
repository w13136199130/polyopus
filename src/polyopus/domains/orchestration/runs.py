"""Durable team run creation, supervisor recovery and delegation execution.

Split out of ``orchestration/service.py`` (LV3-02 size discipline): the service
module keeps roster/delegation CRUD and thin re-export wrappers, while this
module owns run startup, dependency-aware claiming, child start/observe and
stale-planning recovery.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any

from polyopus.domains.audit import service as audit
from polyopus.domains.orchestration import supervisor
from polyopus.domains.orchestration.service import (
    DELEGATION_LEASE_SECONDS,
    TEAM_RUN_MODE,
    _delegation_payload,
    _delegation_row,
    _delegation_view,
    _depends_on,
    _execution_meta,
    _finish_delegation,
    _members,
    _now,
    _require_member,
    _routing_of,
    _save_payload,
    _team_row,
    create_delegation,
)
from polyopus.platform.errors import AppError


def start_team_run(
    conn: sqlite3.Connection, store: Any, *,
    tenant_id: str,
    team_id: str,
    task: str,
    by: str,
    member_ids: list[str] | None = None,
    plan: list[dict[str, object]] | None = None,
    mode: str | None = None,
    budget: dict[str, Any] | None = None,
    planner_gateway: Any | None = None,
) -> dict[str, Any]:
    """Create a durable room/run and pending member subtasks.

    Default is the existing deterministic parallel fan-out. Team/routing or
    per-run `mode="supervisor"` uses the lead model to produce a bounded,
    validated task DAG (with deterministic fallback on planner failure).
    Subtasks/dependencies are persisted in `delegations`; run plans/budgets in
    `team_runs`. High-risk child tool calls still pass through the normal
    policy/approval gate in the turn engine.
    """
    from polyopus.domains.conversations import service as conversations

    team = _team_row(conn, tenant_id, team_id)
    clean_task = task.strip()
    if not clean_task:
        raise AppError("VALIDATION_FAILED", details={"field": "task"})
    routing = _routing_of(team)
    requested_mode = mode or str(routing.get("mode") or TEAM_RUN_MODE)
    if requested_mode not in supervisor.MODES:
        raise AppError("VALIDATION_FAILED", details={"field": "mode"})
    run_budget = supervisor.normalize_budget(routing, budget)
    from polyopus.config import load_settings

    team_cfg = load_settings()
    pending_limit = max(
        0, int(getattr(team_cfg, "team_max_pending_per_tenant", 100) or 0),
    )
    if pending_limit:
        active_delegations = int(conn.execute(
            "SELECT COUNT(*) FROM delegations WHERE tenant_id = ?"
            " AND state IN ('pending', 'running')", (tenant_id,),
        ).fetchone()[0])
        if active_delegations >= pending_limit:
            retry_after = max(
                1, int(getattr(team_cfg, "queue_retry_after_seconds", 5) or 5),
            )
            raise AppError(
                "QUEUE_FULL",
                message="团队任务队列已满，请稍后重试",
                details={
                    "reason": "team_queue_full",
                    "scope": "tenant",
                    "pending": active_delegations,
                    "limit": pending_limit,
                    "retryAfterSeconds": retry_after,
                },
                retry_after=retry_after,
            )
    members = _members(conn, tenant_id, team_id)
    member_ids_all = {str(item["agentId"]) for item in members}
    workers = [item for item in members if item["role"] == "member"]
    lead_id = next(
        (str(item["agentId"]) for item in members if item["role"] == "lead"),
        None,
    )
    if member_ids:
        selected = [str(agent_id) for agent_id in member_ids]
        for agent_id in selected:
            _require_member(conn, tenant_id, team_id, agent_id)
        workers = [item for item in workers if item["agentId"] in selected]
        if not workers:
            workers = [item for item in members if item["agentId"] in selected]
        if not workers:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "memberIds", "reason": "team_has_no_members"},
            )
    room_title = clean_task.replace("\n", " ")[:40]
    room = conversations.create_thread(
        conn, tenant_id=tenant_id, owner_id=by, title=f"团队 · {room_title}",
        agent_id=lead_id,
    )
    parent_run_id = "rn_" + secrets.token_hex(8)
    plan_data: dict[str, Any] | None = None
    if requested_mode == supervisor.MODE_SUPERVISOR:
        supervisor.create_run(
            conn, tenant_id=tenant_id, run_id=parent_run_id, team_id=team_id,
            room_thread_id=room.thread_id, task=clean_task,
            mode=requested_mode, planner="lead", state="planning",
            plan={}, budget=run_budget, usage={}, by=by,
        )
        if plan:
            raw_tasks = []
            for index, entry in enumerate(plan, start=1):
                if not isinstance(entry, dict):
                    raise AppError("VALIDATION_FAILED", details={"field": "plan"})
                raw_tasks.append({
                    "id": str(entry.get("id") or f"t{index}"),
                    "memberAgentId": str(
                        entry.get("memberAgentId") or entry.get("agentId") or ""
                    ),
                    "task": str(entry.get("task") or clean_task).strip(),
                    "dependsOn": entry.get("dependsOn", entry.get("depends_on", [])),
                    "priority": entry.get("priority", 0),
                })
            try:
                normalized = supervisor.normalize_plan(
                    {"tasks": raw_tasks, "summary": ""},
                    member_ids=member_ids_all,
                    max_tasks=run_budget["maxTasks"],
                )
            except supervisor.PlanError as exc:
                supervisor.update_run_plan(
                    conn, tenant_id=tenant_id, run_id=parent_run_id,
                    planner="caller", plan={}, usage={},
                    fallback_reason="invalid_caller_plan", state="failed",
                )
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "plan", "reason": str(exc)[:200]},
                ) from exc
            plan_data = {
                "planner": "caller", "tasks": normalized["tasks"],
                "summary": normalized["summary"], "fallbackReason": "",
                "usage": {},
            }
        else:
            plan_members = [
                item for item in members
                if not member_ids or item["agentId"] in member_ids
                or item["role"] == "lead"
            ]
            plan_data = supervisor.generate_plan(
                conn, tenant_id=tenant_id, task=clean_task,
                members=plan_members, lead_id=lead_id, budget=run_budget,
                planner_gateway=planner_gateway,
            )
    else:
        if plan:
            tasks = []
            for index, entry in enumerate(plan, start=1):
                if not isinstance(entry, dict):
                    raise AppError("VALIDATION_FAILED", details={"field": "plan"})
                agent_id = str(
                    entry.get("memberAgentId") or entry.get("agentId") or ""
                )
                sub_task = str(entry.get("task") or clean_task).strip()
                if not agent_id:
                    raise AppError(
                        "VALIDATION_FAILED", details={"field": "plan.memberAgentId"},
                    )
                _require_member(conn, tenant_id, team_id, agent_id)
                deps = entry.get("dependsOn", entry.get("depends_on", []))
                try:
                    priority = int(str(entry.get("priority") or 0))
                except (TypeError, ValueError):
                    priority = 0
                tasks.append({
                    "id": str(entry.get("id") or f"t{index}"),
                    "memberAgentId": agent_id, "task": sub_task,
                    "dependsOn": [str(item) for item in deps]
                    if isinstance(deps, list) else [],
                    "priority": priority,
                })
            try:
                normalized = supervisor.normalize_plan(
                    {"tasks": tasks, "summary": ""},
                    member_ids=member_ids_all,
                    max_tasks=int(run_budget["maxTasks"]),
                )
            except supervisor.PlanError as exc:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "plan", "reason": str(exc)[:200]},
                ) from exc
            plan_data = {
                "planner": "caller", "tasks": normalized["tasks"], "summary": "",
                "fallbackReason": "", "usage": {},
            }
        else:
            selected_items = workers or [item for item in members if item["role"] == "member"]
            if member_ids:
                selected_items = workers
            if not selected_items:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "memberIds", "reason": "team_has_no_members"},
                )
            plan_data = {
                "planner": "none",
                "tasks": supervisor.fallback_tasks(
                    worker_ids=[str(item["agentId"]) for item in selected_items],
                    task=clean_task,
                ),
                "summary": "", "fallbackReason": "", "usage": {},
            }
        supervisor.create_run(
            conn, tenant_id=tenant_id, run_id=parent_run_id, team_id=team_id,
            room_thread_id=room.thread_id, task=clean_task,
            mode=requested_mode, planner=str(plan_data["planner"]),
            state="planned", plan={"tasks": plan_data["tasks"],
                                   "summary": plan_data["summary"]},
            budget=run_budget, usage=plan_data["usage"], by=by,
        )
    delegations = [
        create_delegation(
            conn, tenant_id=tenant_id, team_id=team_id,
            parent_run_id=parent_run_id,
            member_agent_id=task_item["memberAgentId"],
            task=task_item["task"], by=by, room_thread_id=room.thread_id,
            task_id=task_item["id"],
            depends_on=task_item["dependsOn"],
            priority=int(task_item["priority"]),
        )
        for task_item in plan_data["tasks"]
    ]
    plan_view = {
        "planner": plan_data["planner"],
        "tasks": plan_data["tasks"],
        "summary": plan_data["summary"],
        "fallbackReason": plan_data["fallbackReason"],
        "usage": plan_data["usage"],
    }
    if requested_mode == supervisor.MODE_SUPERVISOR:
        supervisor.update_run_plan(
            conn, tenant_id=tenant_id, run_id=parent_run_id,
            planner=str(plan_data["planner"]),
            plan={"tasks": plan_data["tasks"], "summary": plan_data["summary"]},
            usage=plan_data["usage"],
            fallback_reason=str(plan_data["fallbackReason"]),
            state="planned",
        )
        store.append(
            room.thread_id, "team.plan",
            {
                "run_id": parent_run_id, "plan_id": parent_run_id,
                "planner": plan_data["planner"],
                "tasks": plan_data["tasks"],
                "fallback_reason": plan_data["fallbackReason"],
            },
            tenant_id=tenant_id,
        )
    if requested_mode != supervisor.MODE_SUPERVISOR:
        store.append(
            room.thread_id, "team.plan",
            {
                "run_id": parent_run_id, "plan_id": parent_run_id,
                "planner": plan_data["planner"],
                "tasks": plan_data["tasks"],
                "fallback_reason": plan_data["fallbackReason"],
            },
            tenant_id=tenant_id,
        )
    audit.record(
        conn, tenant_id=tenant_id, action="team.run", result="ok",
        actor_id=by, resource_type="team", resource_id=str(team["team_id"]),
        detail={
            "parentRunId": parent_run_id,
            "members": len(delegations),
            "tasks": len(plan_data["tasks"]),
            "roomThreadId": room.thread_id,
            "mode": requested_mode,
            "planner": plan_data["planner"],
            "fallbackReason": plan_data["fallbackReason"],
            "budget": run_budget,
        },
    )
    return {
        "runId": parent_run_id,
        "parentRunId": parent_run_id,
        "roomThreadId": room.thread_id,
        "task": clean_task,
        "plan": plan_view,
        "budget": run_budget,
        "usage": plan_data["usage"],
        "fallbackReason": plan_data["fallbackReason"],
        "delegations": delegations,
        **_execution_meta(
            planner=str(plan_data["planner"]), mode=requested_mode,
        ),
    }


def _dependency_block(
    conn: sqlite3.Connection, row: sqlite3.Row,
) -> tuple[str, str]:
    """Return ('', '') when claimable, ('wait', '') or ('dead', reason)."""
    deps = _depends_on(row)
    if not deps:
        return "", ""
    placeholders = ",".join("?" for _ in deps)
    dep_rows = conn.execute(
        "SELECT task_id, state, payload_json FROM delegations"
        " WHERE tenant_id = ?"
        f" AND parent_run_id = ? AND task_id IN ({placeholders})",
        (row["tenant_id"], row["parent_run_id"], *deps),
    ).fetchall()
    states = {
        str(dep["task_id"]): (
            str(dep["state"]),
            str(_delegation_payload(dep).get("reason") or ""),
        )
        for dep in dep_rows
    }
    for dep_id in deps:
        state, reason = states.get(dep_id, ("", ""))
        if state == "ended":
            if reason.startswith(("stopped_", "cancelled")):
                return "dead", "dependency_cancelled"
            continue
        if not state or state == "dead":
            if state == "dead" and reason.startswith(("stopped_", "cancelled")):
                return "dead", "dependency_cancelled"
            return "dead", "dependency_failed"
        if state != "ended":
            return "wait", ""
    return "", ""


def _task_with_dependency_results(
    conn: sqlite3.Connection, row: sqlite3.Row, task: str,
) -> str:
    """Append explicit upstream task results/artifact refs to the child task."""
    deps = _depends_on(row)
    if not deps:
        return task
    placeholders = ",".join("?" for _ in deps)
    dep_rows = conn.execute(
        "SELECT * FROM delegations WHERE tenant_id = ?"
        f" AND parent_run_id = ? AND task_id IN ({placeholders})",
        (row["tenant_id"], row["parent_run_id"], *deps),
    ).fetchall()
    by_task = {str(dep["task_id"]): dep for dep in dep_rows}
    sections: list[str] = []
    for dep_id in deps:
        dep = by_task.get(dep_id)
        if dep is None or str(dep["state"]) != "ended":
            continue
        payload = _delegation_payload(dep)
        raw_result = payload.get("result")
        result: dict[str, Any] = (
            raw_result if isinstance(raw_result, dict) else {}
        )
        speaker = str(payload.get("speaker") or dep["member_agent_id"])
        summary = str(
            result.get("summary") or payload.get("summary") or ""
        ).strip()
        line = (
            f"- {dep_id}（{speaker}）状态={result.get('status') or 'completed'}: "
            f"{summary or '无摘要'}"
        )
        artifacts = result.get("artifacts")
        if isinstance(artifacts, list) and artifacts:
            ids = [
                str(item.get("artifactId"))
                for item in artifacts
                if isinstance(item, dict) and item.get("artifactId")
            ]
            if ids:
                line += "\n  产物: " + ", ".join(ids)
        sections.append(line)
    if not sections:
        return task
    return task + "\n\n【上游任务结果】\n" + "\n".join(sections)


def claim_pending(
    conn: sqlite3.Connection, *, limit: int = 5, store: Any | None = None,
    tenant_id: str | None = None, after_id: int = 0,
) -> list[sqlite3.Row]:
    """CAS pending -> running with a lease; enforce persisted dependencies.

    Higher-priority tasks are claimed first. A task starts only after all
    `depends_on` tasks ended; failed/missing dependencies mark it dead with
    `dependency_failed` (or `dependency_cancelled` when the upstream was
    stopped) so downstream tasks fail fast without wedging.
    """
    now = _now()
    where = [
        "state = 'pending'",
        "(next_retry_at IS NULL OR next_retry_at <= ?)",
        "id > ?",
    ]
    params: list[object] = [now, max(0, int(after_id))]
    if tenant_id is not None:
        where.insert(0, "tenant_id = ?")
        params.insert(0, tenant_id)
    from polyopus.config import load_settings

    cfg = load_settings()
    max_run = max(0, int(getattr(cfg, "team_max_concurrent_per_run", 4) or 0))
    max_tenant = max(0, int(getattr(cfg, "team_max_concurrent_per_tenant", 8) or 0))
    rows = conn.execute(
        "SELECT d.* FROM delegations d WHERE " + " AND ".join(where)
        # O-15 tenant fairness: fewer running tasks first, then rotate away
        # from the tenant most recently served, then priority/id.
        + " ORDER BY ("
        "   SELECT COUNT(*) FROM delegations r WHERE r.tenant_id = d.tenant_id"
        "    AND r.state = 'running'"
        " ) ASC, COALESCE(("
        "   SELECT MAX(COALESCE(x.ended_at, x.last_heartbeat_at, x.created_at))"
        "    FROM delegations x WHERE x.tenant_id = d.tenant_id"
        " ), 0) ASC, priority DESC, id ASC",
        tuple(params),
    ).fetchall()
    active_store = store
    claimed: list[sqlite3.Row] = []
    for row in rows:
        if len(claimed) >= max(1, limit):
            break
        blocked, reason = _dependency_block(conn, row)
        if blocked == "wait":
            continue
        if blocked == "dead":
            if active_store is None:
                from polyopus.platform.events.store import EventStore

                active_store = EventStore(conn)
            _finish_delegation(
                conn, active_store, row, state="dead", reason=reason, summary="",
            )
            continue
        row_tenant = str(row["tenant_id"])
        parent_run = str(row["parent_run_id"] or "")
        if max_run:
            running_run = int(conn.execute(
                "SELECT COUNT(*) FROM delegations WHERE tenant_id = ?"
                " AND parent_run_id = ? AND state = 'running'",
                (row_tenant, parent_run),
            ).fetchone()[0])
            if running_run >= max_run:
                continue
        if max_tenant:
            running_tenant = int(conn.execute(
                "SELECT COUNT(*) FROM delegations WHERE tenant_id = ?"
                " AND state = 'running'", (row_tenant,),
            ).fetchone()[0])
            if running_tenant >= max_tenant:
                continue
        changed = conn.execute(
            "UPDATE delegations SET state = 'running', attempts = attempts + 1,"
            " lease_until = ?, last_heartbeat_at = ?"
            " WHERE delegation_id = ? AND state = 'pending'",
            (now + DELEGATION_LEASE_SECONDS, now, row["delegation_id"]),
        ).rowcount
        if changed:
            run_id = str(row["parent_run_id"] or "")
            if run_id:
                supervisor.mark_run_running(
                    conn, tenant_id=str(row["tenant_id"]), run_id=run_id,
                )
            claimed.append(_delegation_row(
                conn, str(row["tenant_id"]), str(row["delegation_id"]),
            ))
        else:
            from polyopus.platform.observability import metrics

            metrics.duplicate_claim("delegation")
    conn.commit()
    return claimed


def start_claimed(
    conn: sqlite3.Connection, store: Any, row: sqlite3.Row,
) -> None:
    """Create the member's child thread/turn (the turn worker executes it)."""
    from polyopus.domains.conversations import service as conversations

    tenant_id = str(row["tenant_id"])
    payload = _delegation_payload(row)
    task = str(payload.get("task") or "")
    speaker = str(payload.get("speaker") or row["member_agent_id"])
    by = str(payload.get("by") or "system")
    room = str(payload.get("room_thread_id") or "")
    try:
        child = str(row["child_thread_id"] or payload.get("child_thread_id") or "")
        if not child:
            thread = conversations.create_thread(
                conn, tenant_id=tenant_id, owner_id=by,
                title=f"成员 · {speaker}"[:60],
                agent_id=str(row["member_agent_id"]),
                agent_version_id=(
                    str(payload.get("agent_version_id") or "") or None
                ),
            )
            child = thread.thread_id
            payload["child_thread_id"] = child
            _save_payload(conn, str(row["delegation_id"]), payload)
            conn.execute(
                "UPDATE delegations SET child_thread_id = ? WHERE delegation_id = ?",
                (child, row["delegation_id"]),
            )
            conn.commit()
        from polyopus.domains.conversations import context_envelope

        envelope = context_envelope.build_envelope(
            conn, tenant_id=tenant_id, thread_id=room, kind="team_member",
            scope_id=str(row["delegation_id"]),
            parent_scope_id=str(row["parent_run_id"]),
            goal=task, task_id=str(row["task_id"] or ""), query=task,
            include_thread_history=False,
        )
        briefing = context_envelope.render_envelope(
            envelope, max_tokens=3000,
        )
        thread_row = conn.execute(
            "SELECT settings_json FROM threads"
            " WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, child),
        ).fetchone()
        try:
            settings = json.loads(str(thread_row[0] or "{}")) if thread_row else {}
        except ValueError:
            settings = {}
        if not isinstance(settings, dict):
            settings = {}
        settings["dispatchBriefing"] = briefing
        conn.execute(
            "UPDATE threads SET settings_json = ?, updated_at = ?"
            " WHERE tenant_id = ? AND thread_id = ?",
            (json.dumps(settings, ensure_ascii=False), _now(), tenant_id, child),
        )
        conn.commit()
        turn_id = str(payload.get("child_turn_id") or "")
        if not turn_id:
            dispatch_task = _task_with_dependency_results(conn, row, task)
            turn_id, _ = conversations.post_turn(
                conn, store, tenant_id=tenant_id, owner_id=by,
                thread_id=child, content=dispatch_task, mode="act",
            )
            payload["child_turn_id"] = turn_id
            _save_payload(conn, str(row["delegation_id"]), payload)
            conn.commit()
    except Exception as exc:  # noqa: BLE001 - one bad dispatch must not wedge
        _finish_delegation(
            conn, store, row, state="dead", reason=f"start_failed: {exc}",
            summary="",
        )
        return
    if room:
        base = {
            "delegation_id": str(row["delegation_id"]),
            "run_id": str(row["delegation_id"]),
            "parent_run_id": str(row["parent_run_id"]),
            "plan_id": str(row["parent_run_id"]),
            "room_thread_id": room,
            "child_thread_id": child,
            "member_agent_id": str(row["member_agent_id"]),
            "speaker": speaker,
            "task_id": str(row["task_id"] or payload.get("task_id") or ""),
        }
        store.append(
            room,
            "delegation.started",
            {
                "delegation_id": str(row["delegation_id"]),
                "run_id": str(row["delegation_id"]),
                "team_id": str(row["team_id"]),
                "parent_run_id": str(row["parent_run_id"]),
                "plan_id": str(row["parent_run_id"]),
                "task_id": str(row["task_id"] or payload.get("task_id") or ""),
                "member_agent_id": str(row["member_agent_id"]),
                "child_thread_id": child,
                "dedupe_key": str(row["dedupe_key"]),
                "speaker": speaker,
            },
            tenant_id=tenant_id,
        )
        store.append(
            room, "delegation.progress",
            {**base, "state": "running", "phase": "started"},
            tenant_id=tenant_id,
        )


def observe_running(
    conn: sqlite3.Connection, store: Any, *, limit: int = 20,
    tenant_id: str | None = None, after_id: int = 0,
) -> int:
    """Finalize running delegations whose child turn reached a terminal state.

    Candidate selection joins the child turn so active rows cannot starve
    finished ones behind the ``limit`` window; active rows still get their
    lease heartbeat refreshed in bulk. ``tenant_id``/``after_id`` allow
    tenant-scoped paging.
    """
    now = _now()
    update_sql = (
        "UPDATE delegations SET lease_until = ?, last_heartbeat_at = ?"
        " WHERE state = 'running'"
    )
    update_params: list[object] = [now + DELEGATION_LEASE_SECONDS, now]
    if tenant_id is not None:
        update_sql += " AND tenant_id = ?"
        update_params.append(tenant_id)
    conn.execute(update_sql, tuple(update_params))
    where = [
        "d.state = 'running'",
        "d.id > ?",
        "json_extract(d.payload_json, '$.child_turn_id') IS NOT NULL",
        "json_extract(d.payload_json, '$.child_turn_id') <> ''",
        "(t.turn_id IS NULL OR t.status IN ('completed', 'failed', 'cancelled'))",
    ]
    params: list[object] = [max(0, int(after_id))]
    if tenant_id is not None:
        where.insert(0, "d.tenant_id = ?")
        params.insert(0, tenant_id)
    params.append(max(1, int(limit)))
    rows = conn.execute(
        "SELECT d.*, t.status AS child_turn_status FROM delegations d"
        " LEFT JOIN turns t ON t.tenant_id = d.tenant_id"
        " AND t.turn_id = json_extract(d.payload_json, '$.child_turn_id')"
        " WHERE " + " AND ".join(where)
        + " ORDER BY d.id LIMIT ?",
        tuple(params),
    ).fetchall()
    finished = 0
    for row in rows:
        status = row["child_turn_status"]
        if status is None:
            _finish_delegation(
                conn, store, row, state="dead", reason="missing_turn", summary="",
            )
            finished += 1
            continue
        status_text = str(status)
        if status_text == "completed":
            _finish_delegation(
                conn, store, row, state="ended", reason="",
                summary=_latest_answer(conn, str(row["child_thread_id"] or "")),
            )
            finished += 1
        elif status_text in ("failed", "cancelled"):
            _finish_delegation(
                conn, store, row, state="dead", reason=f"turn_{status_text}",
                summary=_latest_answer(conn, str(row["child_thread_id"] or "")),
            )
            finished += 1
    conn.commit()
    return finished


def _stop_child_turn(conn: sqlite3.Connection, store: Any, row: sqlite3.Row,
                     *, by: str = "system") -> None:
    payload = _delegation_payload(row)
    turn_id = str(payload.get("child_turn_id") or "")
    thread_id = str(row["child_thread_id"] or payload.get("child_thread_id") or "")
    if not turn_id or not thread_id:
        return
    from polyopus.domains.conversations import service as conversations

    try:
        conversations.stop_turn(
            conn, store, tenant_id=str(row["tenant_id"]),
            owner_id=str(payload.get("by") or by),
            thread_id=thread_id, turn_id=turn_id,
        )
    except Exception:  # noqa: BLE001 - stopping is best effort
        pass


def reclaim_expired_delegations(
    conn: sqlite3.Connection, store: Any, *,
    now: int | None = None, tenant_id: str | None = None,
) -> int:
    """Reclaim running delegations whose lease expired without a heartbeat."""
    ts = _now() if now is None else int(now)
    sql = (
        "SELECT * FROM delegations WHERE state = 'running'"
        " AND lease_until IS NOT NULL AND lease_until < ?"
    )
    params: list[object] = [ts]
    if tenant_id is not None:
        sql += " AND tenant_id = ?"
        params.append(tenant_id)
    rows = conn.execute(sql + " ORDER BY id", tuple(params)).fetchall()
    reclaimed = 0
    for row in rows:
        payload = _delegation_payload(row)
        turn_id = str(payload.get("child_turn_id") or "")
        if turn_id:
            turn = conn.execute(
                "SELECT status FROM turns WHERE tenant_id = ? AND turn_id = ?",
                (str(row["tenant_id"]), turn_id),
            ).fetchone()
            if turn is not None and str(turn["status"]) in (
                "completed", "failed", "cancelled",
            ):
                # Terminal child turns are finalized by observe_running.
                continue
        _stop_child_turn(conn, store, row)
        _finish_delegation(
            conn, store, row, state="dead", reason="lease_expired", summary="",
        )
        reclaimed += 1
    if reclaimed:
        from polyopus.platform.observability import metrics

        metrics.recovery("delegation", reclaimed)
        metrics.lease_event("delegation", "lost", reclaimed)
    return reclaimed


def enforce_run_deadlines(
    conn: sqlite3.Connection, store: Any, *,
    now: int | None = None, tenant_id: str | None = None,
) -> int:
    """Fail runs that exceeded their persisted maxTotalSeconds deadline."""
    ts = _now() if now is None else int(now)
    sql = (
        "SELECT * FROM team_runs WHERE state IN ('planning', 'planned', 'running')"
    )
    params: list[object] = []
    if tenant_id is not None:
        sql += " AND tenant_id = ?"
        params.append(tenant_id)
    expired = 0
    for run in conn.execute(sql + " ORDER BY id", tuple(params)).fetchall():
        try:
            budget = json.loads(str(run["budget_json"] or "{}"))
        except ValueError:
            budget = {}
        try:
            limit = int(budget.get(
                "maxTotalSeconds", supervisor.DEFAULT_BUDGET["maxTotalSeconds"],
            ))
        except (TypeError, ValueError):
            limit = int(supervisor.DEFAULT_BUDGET["maxTotalSeconds"])
        started_at = int(run["updated_at"] or run["created_at"] or 0)
        if ts - started_at < max(1, limit):
            continue
        run_tenant = str(run["tenant_id"])
        run_id = str(run["run_id"])
        rows = conn.execute(
            "SELECT * FROM delegations WHERE tenant_id = ? AND parent_run_id = ?"
            " AND state IN ('pending', 'running') ORDER BY id",
            (run_tenant, run_id),
        ).fetchall()
        for row in rows:
            if str(row["state"]) == "running":
                _stop_child_turn(conn, store, row)
            _finish_delegation(
                conn, store, row, state="dead", reason="run_timeout", summary="",
            )
        conn.execute(
            "UPDATE team_runs SET state = 'failed',"
            " ended_at = COALESCE(ended_at, ?), updated_at = ?"
            " WHERE tenant_id = ? AND run_id = ?"
            " AND state IN ('planning', 'planned', 'running')",
            (ts, ts, run_tenant, run_id),
        )
        conn.commit()
        expired += 1
    return expired


def _latest_answer(conn: sqlite3.Connection, thread_id: str) -> str:
    if not thread_id:
        return ""
    row = conn.execute(
        "SELECT content FROM messages WHERE thread_id = ? AND role = 'assistant'"
        " AND content <> '' ORDER BY seq DESC LIMIT 1", (thread_id,),
    ).fetchone()
    return str(row[0] or "").strip() if row is not None else ""


def recover_stale_runs(
    conn: sqlite3.Connection, store: Any, *,
    tenant_id: str | None = None,
    stale_seconds: int = 120,
    now: int | None = None,
) -> list[dict[str, Any]]:
    """Recover crashed `planning` runs with a deterministic fallback plan."""
    stale = supervisor.recover_stale_planning_runs(
        conn, tenant_id=tenant_id, stale_seconds=stale_seconds, now=now,
    )
    recovered: list[dict[str, Any]] = []
    for run in stale:
        run_id = str(run["runId"])
        meta = conn.execute(
            "SELECT tenant_id, team_id, task, room_thread_id, planner, budget_json,"
            " usage_json FROM team_runs WHERE run_id = ?", (run_id,),
        ).fetchone()
        if meta is None:
            continue
        run_tenant = str(meta["tenant_id"])
        team_id = str(meta["team_id"])
        existing = conn.execute(
            "SELECT 1 FROM delegations WHERE tenant_id = ? AND parent_run_id = ?"
            " LIMIT 1", (run_tenant, run_id),
        ).fetchone()
        if existing is None:
            members = _members(conn, run_tenant, team_id)
            workers = [item for item in members if item["role"] == "member"]
            if not workers:
                workers = members
            if not workers:
                supervisor.update_run_plan(
                    conn, tenant_id=run_tenant, run_id=run_id,
                    planner="fallback", plan={}, usage=run.get("usage") or {},
                    fallback_reason="recovered_no_members", state="failed",
                )
                continue
            tasks = supervisor.fallback_tasks(
                worker_ids=[str(item["agentId"]) for item in workers],
                task=str(meta["task"]),
            )
            delegations = [
                create_delegation(
                    conn, tenant_id=run_tenant, team_id=team_id,
                    parent_run_id=run_id,
                    member_agent_id=item["memberAgentId"],
                    task=item["task"], by=str(run.get("createdBy") or "system"),
                    room_thread_id=str(meta["room_thread_id"]),
                    task_id=item["id"], depends_on=item["dependsOn"],
                    priority=int(item["priority"]),
                )
                for item in tasks
            ]
            plan = {"tasks": tasks, "summary": ""}
            planner = "fallback"
            reason = "recovered_stale_planning"
        else:
            rows = conn.execute(
                "SELECT * FROM delegations WHERE tenant_id = ? AND parent_run_id = ?"
                " ORDER BY id", (run_tenant, run_id),
            ).fetchall()
            plan = {
                "tasks": [
                    {
                        "id": str(row["task_id"]),
                        "memberAgentId": str(row["member_agent_id"]),
                        "task": str(_delegation_payload(row).get("task") or ""),
                        "dependsOn": _depends_on(row),
                        "priority": int(row["priority"] or 0),
                    }
                    for row in rows
                ],
                "summary": "",
            }
            delegations = [_delegation_view(conn, row) for row in rows]
            planner = str(meta["planner"] or "fallback")
            if planner == "lead":
                planner = "fallback"
            reason = "recovered_stale_planning"
        updated = supervisor.update_run_plan(
            conn, tenant_id=run_tenant, run_id=run_id, planner=planner,
            plan=plan, usage=run.get("usage") or {},
            fallback_reason=reason, state="planned",
        )
        store.append(
            str(meta["room_thread_id"]), "team.plan",
            {
                "run_id": run_id, "plan_id": run_id, "planner": planner,
                "tasks": plan["tasks"], "fallback_reason": reason,
                "recovered": True,
            },
            tenant_id=run_tenant,
        )
        recovered.append({
            "run": updated,
            "delegations": delegations,
        })
    if recovered:
        from polyopus.platform.observability import metrics

        metrics.recovery("team_run", len(recovered))
        metrics.team_fallback("recovered_stale_planning")
    return recovered

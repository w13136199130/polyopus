"""P1-01: unified read-only AgentRun / Plan / PlanTask projection.

AgentRun is a semantic view over the existing durable execution rows
(``runs``, ``subagent_runs``, ``team_runs``, ``delegations``).  It is
deliberately read-only: there is no fourth execution state machine here.
Callers are responsible for thread/team authorization before calling these
functions, exactly like the rest of the orchestration domain.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from polyopus.platform.errors import AppError

KINDS = ("main", "subagent", "team", "team_member")
STATES = (
    "pending",
    "running",
    "waiting_approval",
    "waiting_input",
    "completed",
    "failed",
    "cancelled",
)
MAX_LIST_LIMIT = 200
MAX_CURSOR = 10_000
_CHUNK = 500

_STATE_MAP = {
    "queued": "pending",
    "pending": "pending",
    "planned": "pending",
    "leased": "pending",
    "planning": "running",
    "running": "running",
    "waiting": "waiting_approval",
    "waiting_approval": "waiting_approval",
    "waiting_input": "waiting_input",
    "ended": "completed",
    "completed": "completed",
    "degraded": "failed",
    "failed": "failed",
    "dead": "failed",
    "cancelled": "cancelled",
    "stopped": "cancelled",
}

# SQL mirrors of the mappings above so pagination happens in the database.
_MAIN_STATE_SQL = (
    "(CASE"
    " WHEN r.status IN ('completed', 'failed', 'cancelled') THEN r.status"
    " WHEN t.status IN ('waiting_approval', 'waiting_input') THEN t.status"
    " WHEN t.status = 'waiting_children' THEN 'running'"
    " WHEN t.status IN ('completed', 'failed', 'cancelled') THEN t.status"
    " WHEN r.status = 'running' OR t.status = 'running' THEN 'running'"
    " WHEN r.status = 'waiting' THEN 'waiting_approval'"
    " ELSE 'pending' END)"
)
_SUB_STATE_SQL = (
    "(CASE WHEN status IN ('completed', 'failed', 'cancelled',"
    " 'waiting_approval', 'waiting_input') THEN status"
    " WHEN status = 'running' THEN 'running' ELSE 'pending' END)"
)
_TEAM_STATE_SQL = (
    "(CASE WHEN state = 'planning' THEN 'running'"
    " WHEN state = 'planned' THEN 'pending'"
    " WHEN state IN ('completed', 'failed', 'cancelled', 'running')"
    " THEN state"
    " WHEN state = 'degraded' THEN 'failed' ELSE 'pending' END)"
)


def normalize_state(raw: object) -> str:
    value = str(raw or "").strip().lower()
    return _STATE_MAP.get(value, value or "pending")


def _int(value: object) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def _load_json(raw: object, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if raw is None or raw == "":
        return default
    try:
        return json.loads(str(raw))
    except (TypeError, ValueError):
        return default


def _chunks(values: list[str]) -> list[list[str]]:
    return [values[index:index + _CHUNK] for index in range(0, len(values), _CHUNK)]


def _limit(value: int) -> int:
    return max(1, min(int(value), MAX_LIST_LIMIT))


def _cursor(value: object) -> int:
    if isinstance(value, int):
        offset = max(0, value)
    else:
        text = str(value or "").strip()
        offset = int(text) if text.isdigit() else 0
    if offset > MAX_CURSOR:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "cursor", "reason": "cursor_too_large"},
        )
    return offset


def _validate(kind: str | None, state: str | None) -> None:
    if kind is not None and kind not in KINDS:
        raise AppError("VALIDATION_FAILED", details={"field": "kind"})
    if state is not None and state not in STATES:
        raise AppError("VALIDATION_FAILED", details={"field": "state"})


# ---- usage -----------------------------------------------------------------


def _empty_usage() -> dict[str, Any]:
    return {
        "inputTokens": 0,
        "outputTokens": 0,
        "cacheReadTokens": 0,
        "cacheWriteTokens": 0,
        "reasoningTokens": 0,
        "totalTokens": 0,
        "costMicros": 0,
        "models": [],
        "lastModel": "",
    }


def _usage_from_mapping(raw: object) -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    input_tokens = _int(data.get("inputTokens", data.get("input_tokens", 0)))
    output_tokens = _int(data.get("outputTokens", data.get("output_tokens", 0)))
    cache_read = _int(data.get(
        "cacheReadTokens",
        data.get(
            "cache_read",
            data.get("cached_tokens", data.get("cachedTokens", 0)),
        ),
    ))
    usage = {
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
        "cacheReadTokens": cache_read,
        "cacheWriteTokens": _int(data.get(
            "cacheWriteTokens", data.get("cache_write", 0),
        )),
        "reasoningTokens": _int(data.get(
            "reasoningTokens", data.get("reasoning", 0),
        )),
        "totalTokens": _int(data.get("totalTokens", 0)),
        "costMicros": _int(data.get("costMicros", data.get("cost_micros", 0))),
        "models": [],
    }
    if usage["totalTokens"] == 0:
        usage["totalTokens"] = input_tokens + output_tokens
    if usage["totalTokens"] == 0:
        usage["totalTokens"] = _int(data.get("tokens", 0))
    models = data.get("models")
    if isinstance(models, list):
        usage["models"] = [str(item) for item in models if item]
    else:
        model = data.get("model")
        usage["models"] = [str(model)] if model else []
    usage["lastModel"] = str(
        data.get("lastModel", data.get("last_model", "")) or ""
    )
    return usage


def _merge_usage(*usages: object) -> dict[str, Any]:
    total = _empty_usage()
    models: set[str] = set()
    for raw in usages:
        if not isinstance(raw, dict):
            continue
        for key in (
            "inputTokens", "outputTokens", "cacheReadTokens",
            "cacheWriteTokens", "reasoningTokens", "totalTokens",
            "costMicros",
        ):
            total[key] += _int(raw.get(key))
        for model in raw.get("models") or []:
            if model:
                models.add(str(model))
    total["models"] = sorted(models)
    for raw in reversed(usages):
        if isinstance(raw, dict) and raw.get("lastModel"):
            total["lastModel"] = str(raw["lastModel"])
            break
    return total


def _ledger_usage(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    column: str,
    values: list[str],
    exclude_subagents: bool = False,
) -> dict[str, dict[str, Any]]:
    """Aggregate usage_ledger by one attribution column and model."""
    if column not in ("run_id", "turn_id", "delegation_id"):
        raise ValueError(f"unsupported usage column: {column}")
    clean = sorted({str(value) for value in values if value})
    keyed: dict[str, dict[str, Any]] = {}
    for chunk in _chunks(clean):
        marks = ",".join("?" for _ in chunk)
        where = f"{column} IN ({marks})"
        if exclude_subagents:
            where += " AND COALESCE(delegation_id, '') = ''"
        rows = conn.execute(
            f"SELECT {column} AS scope_key, model,"
            " SUM(input_tokens) AS input_tokens,"
            " SUM(output_tokens) AS output_tokens,"
            " SUM(cache_read) AS cache_read,"
            " SUM(cache_write) AS cache_write,"
            " SUM(reasoning) AS reasoning,"
            " SUM(cost_micros) AS cost_micros"
            f" FROM usage_ledger WHERE tenant_id = ? AND {where}"
            f" GROUP BY {column}, model",
            (tenant_id, *chunk),
        ).fetchall()
        for row in rows:
            usage = _usage_from_mapping({
                "input_tokens": row["input_tokens"],
                "output_tokens": row["output_tokens"],
                "cache_read": row["cache_read"],
                "cache_write": row["cache_write"],
                "reasoning": row["reasoning"],
                "cost_micros": row["cost_micros"],
                "model": row["model"],
            })
            key = str(row["scope_key"])
            keyed[key] = _merge_usage(
                keyed.get(key, _empty_usage()), usage,
            )
        latest_rows = conn.execute(
            f"SELECT {column} AS scope_key, model FROM usage_ledger"
            f" WHERE tenant_id = ? AND {where} ORDER BY id DESC",
            (tenant_id, *chunk),
        ).fetchall()
        latest: dict[str, str] = {}
        for row in latest_rows:
            latest.setdefault(
                str(row["scope_key"]), str(row["model"] or ""),
            )
        for key, usage in keyed.items():
            if latest.get(key):
                usage["lastModel"] = latest[key]
    return keyed


# ---- shared helpers --------------------------------------------------------


def _agent_names(
    conn: sqlite3.Connection, tenant_id: str, agent_ids: list[str],
) -> dict[str, str]:
    names: dict[str, str] = {}
    clean = sorted({str(item) for item in agent_ids if item})
    for chunk in _chunks(clean):
        marks = ",".join("?" for _ in chunk)
        rows = conn.execute(
            "SELECT agent_id, name FROM agents"
            f" WHERE tenant_id = ? AND agent_id IN ({marks})",
            (tenant_id, *chunk),
        ).fetchall()
        for row in rows:
            names[str(row["agent_id"])] = str(row["name"])
    return names


def _artifact_view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "artifactId": str(row["artifact_id"]),
        "kind": str(row["kind"]),
        "ref": str(row["ref"]),
        "mime": row["mime"],
        "size": row["size"],
        "sha256": row["sha256"],
        "createdAt": int(row["created_at"]),
    }


def _merge_artifacts(views: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    merged: list[dict[str, Any]] = []
    for view in views:
        for item in view.get("artifacts") or []:
            if not isinstance(item, dict):
                continue
            key = str(
                item.get("artifactId") or item.get("artifact_id")
                or item.get("ref") or "",
            )
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            merged.append(item)
    return merged


# ---- main runs -------------------------------------------------------------


def _fetch_main_rows(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str | None = None,
    turn_id: str | None = None,
    run_id: str | None = None,
    state: str | None = None,
    limit: int | None = None,
    exclude_chat: bool = False,
) -> list[sqlite3.Row]:
    sql = (
        "SELECT r.run_id, r.turn_id, r.attempt, r.status AS run_status,"
        " r.started_at, r.finished_at, r.version AS run_version,"
        " t.thread_id, t.status AS turn_status, t.mode, t.model,"
        " t.agent_version_id, t.updated_at AS turn_updated_at,"
        " t.finished_at AS turn_finished_at, t.plan_id, t.plan_task_id,"
        " t.plan_revision"
        " FROM runs r JOIN turns t"
        " ON t.tenant_id = r.tenant_id AND t.turn_id = r.turn_id"
        " WHERE r.tenant_id = ?"
    )
    params: list[object] = [tenant_id]
    if thread_id:
        sql += " AND t.thread_id = ?"
        params.append(thread_id)
    if turn_id:
        sql += " AND r.turn_id = ?"
        params.append(turn_id)
    if run_id:
        sql += " AND r.run_id = ?"
        params.append(run_id)
    if state:
        sql += f" AND {_MAIN_STATE_SQL} = ?"
        params.append(state)
    if exclude_chat:
        # Ordinary chat turns are the conversation itself, not background
        # work. Plan-task turns remain visible in the activity panel.
        sql += " AND t.plan_id IS NOT NULL"
    sql += " ORDER BY r.started_at DESC, r.run_id DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return conn.execute(sql, params).fetchall()


def _main_state(run_status: str, turn_status: str) -> str:
    if run_status in ("completed", "failed", "cancelled"):
        return normalize_state(run_status)
    if turn_status == "waiting_children":
        return "running"
    if turn_status in ("waiting_approval", "waiting_input"):
        return normalize_state(turn_status)
    if turn_status in ("completed", "failed", "cancelled"):
        return normalize_state(turn_status)
    if run_status == "running" or turn_status == "running":
        return "running"
    if run_status == "waiting":
        return "waiting_approval"
    return "pending"


def _main_artifacts(
    conn: sqlite3.Connection, tenant_id: str, rows: list[sqlite3.Row],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    by_run: dict[str, list[dict[str, Any]]] = {}
    by_turn: dict[str, list[dict[str, Any]]] = {}
    run_ids = sorted({str(row["run_id"]) for row in rows})
    turn_ids = sorted({str(row["turn_id"]) for row in rows})
    for chunk in _chunks(run_ids):
        marks = ",".join("?" for _ in chunk)
        found = conn.execute(
            "SELECT artifact_id, kind, ref, mime, size, sha256, run_id,"
            " turn_id, created_at FROM artifacts"
            f" WHERE tenant_id = ? AND run_id IN ({marks}) ORDER BY id",
            (tenant_id, *chunk),
        ).fetchall()
        for row in found:
            by_run.setdefault(str(row["run_id"]), []).append(
                _artifact_view(row)
            )
    for chunk in _chunks(turn_ids):
        marks = ",".join("?" for _ in chunk)
        found = conn.execute(
            "SELECT artifact_id, kind, ref, mime, size, sha256, run_id,"
            " turn_id, created_at FROM artifacts"
            " WHERE tenant_id = ? AND COALESCE(run_id, '') = ''"
            f" AND turn_id IN ({marks}) ORDER BY id",
            (tenant_id, *chunk),
        ).fetchall()
        for row in found:
            by_turn.setdefault(str(row["turn_id"]), []).append(
                _artifact_view(row)
            )
    return by_run, by_turn


def _main_errors(
    conn: sqlite3.Connection, rows: list[sqlite3.Row],
) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    run_ids = sorted({str(row["run_id"]) for row in rows})
    for chunk in _chunks(run_ids):
        marks = ",".join("?" for _ in chunk)
        found = conn.execute(
            "SELECT run_id, output_json FROM steps"
            f" WHERE run_id IN ({marks}) AND kind = 'tool'"
            " AND status = 'failed' ORDER BY idx DESC, id DESC",
            tuple(chunk),
        ).fetchall()
        for row in found:
            key = str(row["run_id"])
            if key in out:
                continue
            output = _load_json(row["output_json"], {})
            if not isinstance(output, dict):
                output = {}
            out[key] = {
                "code": str(
                    output.get("error")
                    or ("denied" if output.get("denied") else "TOOL_FAILED")
                ),
                "message": str(
                    output.get("message") or output.get("denied") or ""
                ),
            }
    return out


def _main_view(
    row: sqlite3.Row,
    *,
    usage: dict[str, Any],
    artifacts: list[dict[str, Any]],
    error: dict[str, str] | None,
) -> dict[str, Any]:
    run_status = str(row["run_status"])
    turn_status = str(row["turn_status"])
    state = _main_state(run_status, turn_status)
    model = str(usage.get("lastModel") or row["model"] or "")
    if model and not usage.get("models"):
        usage["models"] = [model]
    terminal = state in ("completed", "failed", "cancelled")
    ended = row["finished_at"]
    if ended is None and terminal:
        ended = row["turn_finished_at"]
    if state == "failed" and error is None:
        error = {"code": "RUN_FAILED", "message": ""}
    return {
        "runId": str(row["run_id"]),
        "kind": "main",
        "parentRunId": None,
        "source": "chat",
        "state": state,
        "sourceState": run_status,
        "threadId": str(row["thread_id"]),
        "turnId": str(row["turn_id"]),
        "teamId": None,
        "taskId": row["plan_task_id"] or None,
        "planId": row["plan_id"] or None,
        "model": model or None,
        "usage": usage,
        "result": None,
        "error": error,
        "artifacts": artifacts,
        "startedAt": int(row["started_at"]),
        "endedAt": ended,
        "updatedAt": int(row["turn_updated_at"]),
        "attempt": int(row["attempt"]),
        "turnStatus": turn_status,
        "mode": str(row["mode"]),
        "planRevision": row["plan_revision"],
    }


def _project_main(
    conn: sqlite3.Connection, tenant_id: str, rows: list[sqlite3.Row],
) -> list[dict[str, Any]]:
    if not rows:
        return []
    run_ids = [str(row["run_id"]) for row in rows]
    turn_ids = [str(row["turn_id"]) for row in rows]
    usage_by_run = _ledger_usage(
        conn, tenant_id=tenant_id, column="run_id", values=run_ids,
        exclude_subagents=True,
    )
    usage_by_turn = _ledger_usage(
        conn, tenant_id=tenant_id, column="turn_id", values=turn_ids,
        exclude_subagents=True,
    )
    artifacts_by_run, artifacts_by_turn = _main_artifacts(
        conn, tenant_id, rows,
    )
    errors = _main_errors(conn, rows)
    views: list[dict[str, Any]] = []
    for row in rows:
        run_id = str(row["run_id"])
        turn_id = str(row["turn_id"])
        usage = (
            usage_by_run.get(run_id)
            or usage_by_turn.get(turn_id)
            or _empty_usage()
        )
        artifacts = artifacts_by_run.get(run_id)
        if not artifacts:
            artifacts = artifacts_by_turn.get(turn_id, [])
        views.append(_main_view(
            row, usage=usage, artifacts=artifacts,
            error=errors.get(run_id),
        ))
    return views


# ---- inline subagent runs --------------------------------------------------


def _fetch_subagent_rows(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str | None = None,
    turn_id: str | None = None,
    run_id: str | None = None,
    state: str | None = None,
    limit: int | None = None,
) -> list[sqlite3.Row]:
    sql = "SELECT * FROM subagent_runs WHERE tenant_id = ?"
    params: list[object] = [tenant_id]
    if thread_id:
        sql += " AND thread_id = ?"
        params.append(thread_id)
    if turn_id:
        sql += " AND parent_turn_id = ?"
        params.append(turn_id)
    if run_id:
        sql += " AND delegation_id = ?"
        params.append(run_id)
    if state:
        sql += f" AND {_SUB_STATE_SQL} = ?"
        params.append(state)
    sql += " ORDER BY created_at DESC, delegation_id DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return conn.execute(sql, params).fetchall()


def _subagent_errors(
    conn: sqlite3.Connection, tenant_id: str, call_ids: list[str],
) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for chunk in _chunks(sorted({str(item) for item in call_ids if item})):
        marks = ",".join("?" for _ in chunk)
        found = conn.execute(
            "SELECT task_id, type, payload_json FROM events"
            " WHERE tenant_id = ?"
            f" AND task_id IN ({marks})"
            " AND type IN ('subagent.failed', 'subagent.cancelled')"
            " ORDER BY seq DESC",
            (tenant_id, *chunk),
        ).fetchall()
        for row in found:
            key = str(row["task_id"])
            if key in out:
                continue
            payload = _load_json(row["payload_json"], {})
            if not isinstance(payload, dict):
                payload = {}
            cancelled = str(row["type"]).endswith(".cancelled")
            out[key] = {
                "code": str(
                    payload.get("code")
                    or ("cancelled" if cancelled else "SUBAGENT_FAILED")
                ),
                "message": str(payload.get("message") or ""),
            }
    return out


def _final_assistant_text(raw: object) -> str:
    messages = _load_json(raw, [])
    if not isinstance(messages, list):
        return ""
    for message in reversed(messages):
        if (
            isinstance(message, dict)
            and message.get("role") == "assistant"
            and str(message.get("content") or "").strip()
        ):
            return str(message["content"])
    return ""


def _subagent_view(
    row: sqlite3.Row,
    *,
    usage: dict[str, Any],
    error: dict[str, str] | None,
) -> dict[str, Any]:
    state = normalize_state(row["status"])
    model = str(usage.get("lastModel") or row["child_model"] or "")
    if model and not usage.get("models"):
        usage["models"] = [model]
    tools = _load_json(row["tools_json"], [])
    if not isinstance(tools, list):
        tools = []
    rounds = int(row["rounds"] or 0)
    result = {
        "status": state,
        "summary": _final_assistant_text(row["messages_json"]),
        "tools": tools,
        "rounds": rounds,
    }
    if state == "failed" and error is None:
        error = {"code": "SUBAGENT_FAILED", "message": ""}
    if state == "cancelled" and error is None:
        error = {"code": "cancelled", "message": ""}
    terminal = state in ("completed", "failed", "cancelled")
    return {
        "runId": str(row["delegation_id"]),
        "kind": "subagent",
        "parentRunId": str(row["parent_run_id"]),
        "source": "subagent",
        "state": state,
        "sourceState": str(row["status"]),
        "threadId": str(row["thread_id"]),
        "turnId": str(row["parent_turn_id"]),
        "teamId": None,
        "taskId": str(row["parent_call_id"]),
        "planId": None,
        "model": model or None,
        "usage": usage,
        "result": result,
        "error": error,
        "artifacts": [],
        "startedAt": int(row["created_at"]),
        "endedAt": int(row["updated_at"]) if terminal else None,
        "updatedAt": int(row["updated_at"]),
        "agentId": str(row["agent_id"]),
        "agentName": str(row["agent_name"]),
        "parentCallId": str(row["parent_call_id"]),
        "rounds": rounds,
        "tools": tools,
        "task": str(row["task"]),
    }


def _project_subagents(
    conn: sqlite3.Connection, tenant_id: str, rows: list[sqlite3.Row],
) -> list[dict[str, Any]]:
    if not rows:
        return []
    run_ids = [str(row["delegation_id"]) for row in rows]
    call_ids = [str(row["parent_call_id"]) for row in rows]
    usage_by_delegation = _ledger_usage(
        conn, tenant_id=tenant_id, column="delegation_id", values=run_ids,
    )
    errors = _subagent_errors(conn, tenant_id, call_ids)
    views: list[dict[str, Any]] = []
    for row in rows:
        run_id = str(row["delegation_id"])
        usage = usage_by_delegation.get(run_id)
        if not usage:
            usage = _usage_from_mapping(
                _load_json(row["usage_json"], {}),
            )
        views.append(_subagent_view(
            row, usage=usage,
            error=errors.get(str(row["parent_call_id"])),
        ))
    return views


# ---- team member runs (delegations) ---------------------------------------


def _fetch_delegation_rows_by_thread(
    conn: sqlite3.Connection,
    tenant_id: str,
    thread_id: str,
    *,
    run_id: str | None = None,
) -> list[sqlite3.Row]:
    sql = (
        "SELECT d.* FROM delegations d WHERE d.tenant_id = ?"
        " AND (d.child_thread_id = ? OR EXISTS ("
        "SELECT 1 FROM team_runs tr WHERE tr.tenant_id = d.tenant_id"
        " AND tr.run_id = d.parent_run_id AND tr.room_thread_id = ?))"
    )
    params: list[object] = [tenant_id, thread_id, thread_id]
    if run_id:
        sql += " AND d.delegation_id = ?"
        params.append(run_id)
    sql += " ORDER BY d.created_at DESC, d.delegation_id DESC"
    return conn.execute(sql, params).fetchall()


def _fetch_delegation_row(
    conn: sqlite3.Connection, tenant_id: str, run_id: str,
) -> sqlite3.Row | None:
    row = conn.execute(
        "SELECT * FROM delegations WHERE tenant_id = ? AND delegation_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    return row if isinstance(row, sqlite3.Row) else None


def _delegation_payload(row: sqlite3.Row) -> dict[str, Any]:
    payload = _load_json(row["payload_json"], {})
    return payload if isinstance(payload, dict) else {}


def _delegation_state(row: sqlite3.Row, payload: dict[str, Any]) -> str:
    raw_state = str(row["state"])
    state = normalize_state(raw_state)
    if raw_state == "ended":
        result = payload.get("result")
        if isinstance(result, dict):
            outcome = str(result.get("status") or "")
            if outcome in ("failed", "cancelled"):
                state = outcome
    return state


def _delegation_error(
    state: str, payload: dict[str, Any],
) -> dict[str, str] | None:
    if state not in ("failed", "cancelled"):
        return None
    result = payload.get("result")
    result = result if isinstance(result, dict) else {}
    summary = str(result.get("summary") or "")
    reason = str(payload.get("reason") or "")
    code = reason or (
        "TASK_CANCELLED" if state == "cancelled" else "TASK_FAILED"
    )
    return {"code": code, "message": summary or reason}


def _delegation_view(
    row: sqlite3.Row,
    *,
    payload: dict[str, Any],
    usage: dict[str, Any],
    agent_names: dict[str, str],
) -> dict[str, Any]:
    run_id = str(row["delegation_id"])
    state = _delegation_state(row, payload)
    raw_result = payload.get("result")
    result: dict[str, Any] | None = (
        raw_result if isinstance(raw_result, dict) else None
    )
    if result is None and payload.get("summary"):
        result = {
            "status": state,
            "summary": str(payload.get("summary") or ""),
        }
    artifacts = (
        list(result.get("artifacts") or [])
        if isinstance(result, dict)
        and isinstance(result.get("artifacts"), list)
        else []
    )
    model = str(usage.get("lastModel") or payload.get("model") or "")
    if model and not usage.get("models"):
        usage["models"] = [model]
    agent_id = str(row["member_agent_id"])
    agent_name = agent_names.get(agent_id, agent_id)
    speaker = str(payload.get("speaker") or agent_name)
    child_thread = str(
        row["child_thread_id"] or payload.get("child_thread_id") or ""
    )
    return {
        "runId": run_id,
        "kind": "team_member",
        "parentRunId": str(row["parent_run_id"]),
        "source": "team",
        "state": state,
        "sourceState": str(row["state"]),
        "threadId": child_thread or None,
        "turnId": None,
        "childTurnId": str(payload.get("child_turn_id") or "") or None,
        "teamId": str(row["team_id"]),
        "taskId": str(row["task_id"] or payload.get("task_id") or ""),
        "planId": str(row["parent_run_id"]),
        "model": model or None,
        "usage": usage,
        "result": result,
        "error": _delegation_error(state, payload),
        "artifacts": artifacts,
        "startedAt": int(row["created_at"]),
        "endedAt": row["ended_at"],
        "updatedAt": int(
            row["ended_at"] or row["last_heartbeat_at"] or row["created_at"]
        ),
        "agentId": agent_id,
        "agentName": agent_name,
        "speaker": speaker,
        "task": str(payload.get("task") or ""),
        "dependsOn": [
            str(item)
            for item in _load_json(row["depends_on_json"], [])
            if item is not None
        ],
        "priority": int(row["priority"] or payload.get("priority") or 0),
        "attempts": int(row["attempts"] or 0),
        "maxAttempts": int(row["max_attempts"] or 0),
        "childThreadId": child_thread or None,
        "roomThreadId": str(payload.get("room_thread_id") or "") or None,
    }


def _project_delegations(
    conn: sqlite3.Connection, tenant_id: str, rows: list[sqlite3.Row],
) -> list[dict[str, Any]]:
    if not rows:
        return []
    run_ids = [str(row["delegation_id"]) for row in rows]
    payloads = {
        str(row["delegation_id"]): _delegation_payload(row) for row in rows
    }
    usage_by_delegation = _ledger_usage(
        conn, tenant_id=tenant_id, column="delegation_id", values=run_ids,
    )
    child_turns = [
        str(payload.get("child_turn_id") or "")
        for payload in payloads.values()
    ]
    usage_by_turn = _ledger_usage(
        conn, tenant_id=tenant_id, column="turn_id", values=child_turns,
    )
    names = _agent_names(
        conn, tenant_id, [str(row["member_agent_id"]) for row in rows],
    )
    views: list[dict[str, Any]] = []
    for row in rows:
        run_id = str(row["delegation_id"])
        payload = payloads[run_id]
        usage = usage_by_delegation.get(run_id)
        if not usage:
            usage = usage_by_turn.get(
                str(payload.get("child_turn_id") or ""),
            )
        if not usage:
            result = payload.get("result")
            result = result if isinstance(result, dict) else {}
            usage = _usage_from_mapping(result.get("usage"))
        views.append(_delegation_view(
            row, payload=payload, usage=usage, agent_names=names,
        ))
    return views


# ---- team runs / plans -----------------------------------------------------


def _fetch_team_rows(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str | None = None,
    team_id: str | None = None,
    run_id: str | None = None,
    state: str | None = None,
    limit: int | None = None,
) -> list[sqlite3.Row]:
    sql = "SELECT * FROM team_runs WHERE tenant_id = ?"
    params: list[object] = [tenant_id]
    if thread_id:
        sql += " AND room_thread_id = ?"
        params.append(thread_id)
    if team_id:
        sql += " AND team_id = ?"
        params.append(team_id)
    if run_id:
        sql += " AND run_id = ?"
        params.append(run_id)
    if state:
        sql += f" AND {_TEAM_STATE_SQL} = ?"
        params.append(state)
    sql += " ORDER BY created_at DESC, run_id DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(int(limit))
    return conn.execute(sql, params).fetchall()


def _delegations_by_parent(
    conn: sqlite3.Connection, tenant_id: str, run_ids: list[str],
) -> dict[str, list[sqlite3.Row]]:
    grouped: dict[str, list[sqlite3.Row]] = {}
    clean = sorted({str(item) for item in run_ids if item})
    for chunk in _chunks(clean):
        marks = ",".join("?" for _ in chunk)
        rows = conn.execute(
            "SELECT * FROM delegations WHERE tenant_id = ?"
            f" AND parent_run_id IN ({marks})"
            " ORDER BY priority DESC, id ASC",
            (tenant_id, *chunk),
        ).fetchall()
        for row in rows:
            grouped.setdefault(str(row["parent_run_id"]), []).append(row)
    return grouped


def _plan_status(raw_state: str) -> str:
    return {
        "planning": "planning",
        "planned": "planned",
        "running": "executing",
        "completed": "completed",
        "degraded": "partial",
        "failed": "failed",
        "cancelled": "cancelled",
    }.get(raw_state, raw_state or "planned")


def _build_plan(
    row: sqlite3.Row,
    delegations: list[sqlite3.Row],
    views_by_id: dict[str, dict[str, Any]],
    payloads: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    raw = _load_json(row["plan_json"], {})
    raw = raw if isinstance(raw, dict) else {}
    run_id = str(row["run_id"])
    by_task: dict[str, sqlite3.Row] = {
        str(item["task_id"]): item
        for item in delegations
        if str(item["task_id"] or "")
    }
    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    raw_tasks = raw.get("tasks")
    if not isinstance(raw_tasks, list):
        raw_tasks = []
    for entry in raw_tasks:
        if not isinstance(entry, dict):
            continue
        task_id = str(entry.get("id") or entry.get("taskId") or "")
        if not task_id or task_id in seen:
            continue
        seen.add(task_id)
        row_d = by_task.get(task_id)
        view = (
            views_by_id.get(str(row_d["delegation_id"]))
            if row_d is not None else None
        )
        payload = (
            payloads.get(str(row_d["delegation_id"]), {})
            if row_d is not None else {}
        )
        deps_raw = entry.get("dependsOn")
        if not isinstance(deps_raw, list):
            deps_raw = (
                _load_json(row_d["depends_on_json"], [])
                if row_d is not None else []
            )
        assignee = str(
            entry.get("memberAgentId")
            or entry.get("assignee")
            or (row_d["member_agent_id"] if row_d is not None else "")
        )
        budget_raw = entry.get("budget")
        tasks.append({
            "taskId": task_id,
            "planId": run_id,
            "description": str(
                entry.get("task") or payload.get("task") or ""
            ),
            "assignee": assignee,
            "deps": [str(item) for item in deps_raw],
            "acceptance": entry.get("acceptance")
            or entry.get("acceptanceCriteria")
            or entry.get("acceptance_criteria")
            or [],
            "budget": budget_raw if isinstance(budget_raw, dict) else {},
            "expectedArtifacts": entry.get("expectedArtifacts")
            or entry.get("expected_artifacts")
            or [],
            "priority": _int(
                entry.get(
                    "priority",
                    row_d["priority"] if row_d is not None else 0,
                )
            ),
            "status": view["state"] if view else "pending",
            "runId": view["runId"] if view else None,
            "childThreadId": view.get("childThreadId") if view else None,
            "result": view["result"] if view else None,
            "error": view["error"] if view else None,
            "usage": view["usage"] if view else _empty_usage(),
            "artifacts": view["artifacts"] if view else [],
        })
    for item in delegations:
        task_id = str(item["task_id"] or "")
        if not task_id or task_id in seen:
            continue
        seen.add(task_id)
        view = views_by_id.get(str(item["delegation_id"]))
        payload = payloads.get(str(item["delegation_id"]), {})
        deps_raw = _load_json(item["depends_on_json"], [])
        tasks.append({
            "taskId": task_id,
            "planId": run_id,
            "description": str(payload.get("task") or ""),
            "assignee": str(item["member_agent_id"]),
            "deps": [str(dep) for dep in deps_raw],
            "acceptance": [],
            "budget": {},
            "expectedArtifacts": [],
            "priority": int(item["priority"] or 0),
            "status": view["state"] if view else "pending",
            "runId": view["runId"] if view else None,
            "childThreadId": view.get("childThreadId") if view else None,
            "result": view["result"] if view else None,
            "error": view["error"] if view else None,
            "usage": view["usage"] if view else _empty_usage(),
            "artifacts": view["artifacts"] if view else [],
        })
    return {
        "planId": run_id,
        "revision": 1,
        "status": _plan_status(str(row["state"])),
        "summary": str(raw.get("summary") or ""),
        "planner": str(row["planner"] or "none"),
        "fallbackReason": str(row["fallback_reason"] or ""),
        "budget": _load_json(row["budget_json"], {}),
        "tasks": tasks,
    }


def _team_view(
    row: sqlite3.Row,
    *,
    plan: dict[str, Any],
    members: list[dict[str, Any]],
    include_children: bool,
) -> dict[str, Any]:
    run_id = str(row["run_id"])
    state = normalize_state(row["state"])
    usage = _usage_from_mapping(_load_json(row["usage_json"], {}))
    usage = _merge_usage(usage, *[member["usage"] for member in members])
    error: dict[str, Any] | None = None
    if state == "failed":
        failed_member = next(
            (member for member in members if member.get("error")), None,
        )
        if failed_member is not None:
            error = {
                **failed_member["error"],
                "runId": failed_member["runId"],
                "taskId": failed_member["taskId"],
            }
        else:
            error = {
                "code": "TEAM_RUN_FAILED",
                "message": str(row["fallback_reason"] or ""),
            }
    view: dict[str, Any] = {
        "runId": run_id,
        "kind": "team",
        "parentRunId": None,
        "source": "team",
        "state": state,
        "sourceState": str(row["state"]),
        "threadId": str(row["room_thread_id"]),
        "turnId": None,
        "teamId": str(row["team_id"]),
        "taskId": None,
        "planId": run_id,
        "model": None,
        "usage": usage,
        "result": None,
        "error": error,
        "artifacts": _merge_artifacts(members),
        "startedAt": int(row["created_at"]),
        "endedAt": row["ended_at"],
        "updatedAt": int(row["updated_at"]),
        "task": str(row["task"]),
        "mode": str(row["mode"]),
        "planner": str(row["planner"]),
        "fallbackReason": str(row["fallback_reason"]),
        "budget": _load_json(row["budget_json"], {}),
        "createdBy": str(row["created_by"]),
        "plan": plan,
    }
    if include_children:
        view["children"] = members
    return view


def _project_teams(
    conn: sqlite3.Connection,
    tenant_id: str,
    rows: list[sqlite3.Row],
    *,
    include_children: bool = False,
) -> list[dict[str, Any]]:
    if not rows:
        return []
    run_ids = [str(row["run_id"]) for row in rows]
    by_parent = _delegations_by_parent(conn, tenant_id, run_ids)
    all_rows = [
        item for group in by_parent.values() for item in group
    ]
    member_views = _project_delegations(conn, tenant_id, all_rows)
    parent_of = {
        str(item["delegation_id"]): str(item["parent_run_id"])
        for item in all_rows
    }
    views_by_id = {view["runId"]: view for view in member_views}
    by_parent_views: dict[str, list[dict[str, Any]]] = {}
    for view in member_views:
        by_parent_views.setdefault(parent_of[view["runId"]], []).append(view)
    rendered: list[dict[str, Any]] = []
    for row in rows:
        run_id = str(row["run_id"])
        delegations = by_parent.get(run_id, [])
        members = sorted(
            by_parent_views.get(run_id, []),
            key=lambda item: (int(item["startedAt"] or 0), item["runId"]),
        )
        payloads = {
            str(item["delegation_id"]): _delegation_payload(item)
            for item in delegations
        }
        plan = _build_plan(row, delegations, views_by_id, payloads)
        rendered.append(_team_view(
            row, plan=plan, members=members,
            include_children=include_children,
        ))
    return rendered


# ---- public queries --------------------------------------------------------


def _page(
    items: list[dict[str, Any]], *, offset: int, limit: int,
) -> tuple[list[dict[str, Any]], int | None]:
    items.sort(
        key=lambda item: (int(item.get("startedAt") or 0), str(item["runId"])),
        reverse=True,
    )
    page = items[offset:offset + limit]
    has_more = len(items) > offset + limit
    return page, (offset + limit if has_more else None)


def list_thread_agent_runs(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str | None = None,
    run_id: str | None = None,
    kind: str | None = None,
    state: str | None = None,
    limit: int = 50,
    cursor: object = 0,
    exclude_chat: bool = False,
) -> tuple[list[dict[str, Any]], int | None]:
    """List every run projection visible in one thread, newest first."""
    _validate(kind, state)
    cap = _limit(limit)
    offset = _cursor(cursor)
    window = offset + cap + 1
    items: list[dict[str, Any]] = []
    if kind in (None, "main"):
        rows = _fetch_main_rows(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, state=state, limit=window,
            exclude_chat=exclude_chat,
        )
        items.extend(_project_main(conn, tenant_id, rows))
    if kind in (None, "subagent"):
        rows = _fetch_subagent_rows(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, state=state, limit=window,
        )
        items.extend(_project_subagents(conn, tenant_id, rows))
    if kind in (None, "team") and turn_id is None:
        rows = _fetch_team_rows(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            run_id=run_id, state=state, limit=window,
        )
        items.extend(_project_teams(conn, tenant_id, rows))
    if kind in (None, "team_member") and turn_id is None:
        rows = _fetch_delegation_rows_by_thread(
            conn, tenant_id, thread_id, run_id=run_id,
        )
        views = _project_delegations(conn, tenant_id, rows)
        if state:
            views = [view for view in views if view["state"] == state]
        if run_id:
            views = [view for view in views if view["runId"] == run_id]
        items.extend(views)
    return _page(items, offset=offset, limit=cap)


def list_team_runs(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    team_id: str,
    state: str | None = None,
    limit: int = 50,
    cursor: object = 0,
) -> tuple[list[dict[str, Any]], int | None]:
    """List durable team runs (supervisor/fan-out) for one team."""
    _validate(None, state)
    cap = _limit(limit)
    offset = _cursor(cursor)
    rows = _fetch_team_rows(
        conn, tenant_id=tenant_id, team_id=team_id, state=state,
        limit=offset + cap + 1,
    )
    items = _project_teams(conn, tenant_id, rows)
    return _page(items, offset=offset, limit=cap)


def get_team_run(
    conn: sqlite3.Connection, *, tenant_id: str, run_id: str,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM team_runs WHERE tenant_id = ? AND run_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    if row is None:
        raise AppError(
            "NOT_FOUND",
            details={"reason": "run_not_found", "runId": run_id},
        )
    return _project_teams(
        conn, tenant_id, [row], include_children=True,
    )[0]


def locate_run(
    conn: sqlite3.Connection, *, tenant_id: str, run_id: str,
) -> dict[str, Any] | None:
    """Return access hints for a run id across the four source tables."""
    row = conn.execute(
        "SELECT team_id, room_thread_id FROM team_runs"
        " WHERE tenant_id = ? AND run_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    if row is not None:
        return {
            "kind": "team",
            "teamId": str(row["team_id"]),
            "threadId": str(row["room_thread_id"]),
        }
    row = conn.execute(
        "SELECT team_id, child_thread_id, parent_run_id FROM delegations"
        " WHERE tenant_id = ? AND delegation_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    if row is not None:
        child = str(row["child_thread_id"] or "")
        return {
            "kind": "team_member",
            "teamId": str(row["team_id"]),
            "threadId": child or None,
            "parentRunId": str(row["parent_run_id"]),
        }
    row = conn.execute(
        "SELECT thread_id FROM subagent_runs"
        " WHERE tenant_id = ? AND delegation_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    if row is not None:
        return {
            "kind": "subagent",
            "teamId": None,
            "threadId": str(row["thread_id"]),
        }
    row = conn.execute(
        "SELECT t.thread_id FROM runs r JOIN turns t"
        " ON t.tenant_id = r.tenant_id AND t.turn_id = r.turn_id"
        " WHERE r.tenant_id = ? AND r.run_id = ?",
        (tenant_id, run_id),
    ).fetchone()
    if row is not None:
        return {
            "kind": "main",
            "teamId": None,
            "threadId": str(row["thread_id"]),
        }
    return None


def get_agent_run(
    conn: sqlite3.Connection, *, tenant_id: str, run_id: str,
) -> dict[str, Any]:
    """Project one run of any kind.  ACL must be enforced by the caller."""
    located = locate_run(conn, tenant_id=tenant_id, run_id=run_id)
    if located is None:
        raise AppError(
            "NOT_FOUND",
            details={"reason": "run_not_found", "runId": run_id},
        )
    kind = located["kind"]
    if kind == "team":
        return get_team_run(conn, tenant_id=tenant_id, run_id=run_id)
    if kind == "team_member":
        row = _fetch_delegation_row(conn, tenant_id, run_id)
        if row is None:
            raise AppError(
                "NOT_FOUND",
                details={"reason": "run_not_found", "runId": run_id},
            )
        return _project_delegations(conn, tenant_id, [row])[0]
    if kind == "subagent":
        rows = _fetch_subagent_rows(
            conn, tenant_id=tenant_id, run_id=run_id, limit=1,
        )
        if not rows:
            raise AppError(
                "NOT_FOUND",
                details={"reason": "run_not_found", "runId": run_id},
            )
        return _project_subagents(conn, tenant_id, rows)[0]
    rows = _fetch_main_rows(conn, tenant_id=tenant_id, run_id=run_id, limit=1)
    if not rows:
        raise AppError(
            "NOT_FOUND",
            details={"reason": "run_not_found", "runId": run_id},
        )
    return _project_main(conn, tenant_id, rows)[0]

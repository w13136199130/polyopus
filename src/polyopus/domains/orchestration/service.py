"""Teams, rosters and delegation runs (v1.1 orchestration).

A team is a tenant-scoped roster of existing experts (`agent_id`) with an
optional lead (`role=lead`) and zero or more `member`s. Team runs default to
the deterministic parallel fan-out (same task to every selected member, or a
caller-supplied plan), each member works in their own child thread, and the
room thread receives `delegation.started/ended` events plus a deterministic
summary. Opt-in `mode=supervisor` adds a bounded lead-model planner (see
`supervisor.py`) with persisted `team_runs` plans/budgets/usage and
dependency-aware subtasks in `delegations`, falling back deterministically on
planner failure. There is no negotiation loop.

Delegation execution is split across two workers: this module claims pending
rows (respecting persisted DAG dependencies/priority) and posts one child turn
per member; the existing turn worker runs the turn (policy/approval included),
and `observe_running` finalizes the row when the turn is terminal.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from typing import Any, cast

from polyopus.domains.audit import service as audit
from polyopus.domains.orchestration import supervisor
from polyopus.platform.errors import AppError
from polyopus.platform.events import projection

DELEGATION_MAX_ATTEMPTS = 3
DELEGATION_LEASE_SECONDS = 120
TEAM_RUN_MODE = supervisor.MODE_FANOUT
TEAM_SUMMARY_MODE = "deterministic"

ROLES = ("lead", "member")
_NAME_MAX = 100
_DESCRIPTION_MAX = 500


def _execution_meta(
    *, planner: str = "none", mode: str = TEAM_RUN_MODE,
) -> dict[str, Any]:
    """Execution capability metadata for a fan-out or supervisor run."""
    return {
        "mode": mode,
        "planner": planner,
        "summaryMode": TEAM_SUMMARY_MODE,
        "negotiation": False,
    }


def _routing_of(row: sqlite3.Row) -> dict[str, Any]:
    try:
        value = json.loads(str(row["routing_json"] or "{}"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _clean_routing(
    *, mode: str | None = None, routing: dict[str, Any] | None = None,
    current: dict[str, Any] | None = None,
) -> dict[str, Any]:
    merged = dict(current or {})
    if routing is not None:
        if not isinstance(routing, dict):
            raise AppError("VALIDATION_FAILED", details={"field": "routing"})
        merged.update(routing)
    if mode is not None:
        if mode not in supervisor.MODES:
            raise AppError(
                "VALIDATION_FAILED", details={"field": "mode"},
            )
        merged["mode"] = mode
    configured = merged.get("mode")
    if configured is not None and configured not in supervisor.MODES:
        raise AppError("VALIDATION_FAILED", details={"field": "mode"})
    return merged


def _now() -> int:
    return int(time.time())


def _team_row(
    conn: sqlite3.Connection, tenant_id: str, team_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM teams WHERE tenant_id = ? AND team_id = ?"
        " AND deleted_at IS NULL", (tenant_id, team_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"teamId": team_id})
    return cast(sqlite3.Row, row)


def _agent_row(
    conn: sqlite3.Connection, tenant_id: str, agent_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT agent_id, name, status, published_version FROM agents"
        " WHERE tenant_id = ? AND agent_id = ? AND deleted_at IS NULL",
        (tenant_id, agent_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"agentId": agent_id})
    return cast(sqlite3.Row, row)


def _members(
    conn: sqlite3.Connection, tenant_id: str, team_id: str,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT m.agent_id, m.role, a.name, a.status, a.published_version"
        " FROM team_members m"
        " LEFT JOIN agents a ON a.agent_id = m.agent_id AND a.tenant_id = m.tenant_id"
        " WHERE m.tenant_id = ? AND m.team_id = ?"
        " ORDER BY CASE m.role WHEN 'lead' THEN 0 ELSE 1 END, m.id",
        (tenant_id, team_id),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        published = row["published_version"] is not None
        out.append({
            "agentId": str(row["agent_id"]),
            "name": str(row["name"] or row["agent_id"]),
            "role": str(row["role"]),
            "status": (
                "disabled" if str(row["status"] or "") == "disabled"
                else "published" if published else "draft"
            ),
            "version": int(row["published_version"] or 0),
        })
    return out


def _view(
    conn: sqlite3.Connection, row: sqlite3.Row, *,
    with_members: bool = True,
) -> dict[str, Any]:
    team_id = str(row["team_id"])
    members = (
        _members(conn, str(row["tenant_id"]), team_id) if with_members else []
    )
    routing = _routing_of(row)
    mode = str(routing.get("mode") or TEAM_RUN_MODE)
    if mode not in supervisor.MODES:
        mode = TEAM_RUN_MODE
    latest = supervisor.latest_run(
        conn, tenant_id=str(row["tenant_id"]), team_id=team_id,
    )
    latest_delegations: list[dict[str, Any]] = []
    if latest and latest.get("runId"):
        try:
            dep_rows = conn.execute(
                "SELECT * FROM delegations WHERE tenant_id = ?"
                " AND parent_run_id = ? ORDER BY priority DESC, id ASC",
                (str(row["tenant_id"]), str(latest["runId"])),
            ).fetchall()
            latest_delegations = _delegation_views(conn, dep_rows)
        except sqlite3.Error:
            latest_delegations = []
    return {
        "id": team_id,
        "teamId": team_id,
        "name": row["name"],
        "description": row["description"],
        "routing": routing,
        "memberCount": len(members),
        "members": members,
        "createdBy": row["created_by"],
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
        "version": int(row["version"]),
        **_execution_meta(
            planner="none" if mode == TEAM_RUN_MODE else "lead", mode=mode,
        ),
        "latestRun": latest,
        "latestDelegations": latest_delegations,
    }


def get_team(
    conn: sqlite3.Connection, *, tenant_id: str, team_id: str,
) -> dict[str, Any]:
    return _view(conn, _team_row(conn, tenant_id, team_id))


def ensure_access(
    conn: sqlite3.Connection, *, tenant_id: str, team_id: str, user_id: str,
) -> sqlite3.Row:
    row = _team_row(conn, tenant_id, team_id)
    if str(row["created_by"] or "") != user_id:
        raise AppError("NOT_FOUND", details={"teamId": team_id})
    return row


def list_teams(
    conn: sqlite3.Connection, *, tenant_id: str,
    q: str | None = None, limit: int = 100, owner_id: str | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM teams WHERE tenant_id = ? AND deleted_at IS NULL"
    params: list[object] = [tenant_id]
    if owner_id is not None:
        sql += " AND created_by = ?"
        params.append(owner_id)
    if q:
        sql += " AND (name LIKE ? OR COALESCE(description, '') LIKE ?)"
        params.extend([f"%{q}%", f"%{q}%"])
    sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
    params.append(max(1, min(limit, 200)))
    return [_view(conn, row) for row in conn.execute(sql, params).fetchall()]


def _clean_name(name: str) -> str:
    clean = name.strip()
    if not clean:
        raise AppError("VALIDATION_FAILED", details={"field": "name"})
    if len(clean) > _NAME_MAX:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "name", "reason": "too_long"},
        )
    return clean


def _clean_description(description: str | None) -> str | None:
    if description is None:
        return None
    clean = description.strip()
    if len(clean) > _DESCRIPTION_MAX:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "description", "reason": "too_long"},
        )
    return clean or None


def create_team(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    created_by: str,
    name: str,
    description: str | None = None,
    lead_id: str | None = None,
    member_ids: list[str] | None = None,
    mode: str | None = None,
    routing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    clean = _clean_name(name)
    routing_cfg = _clean_routing(mode=mode, routing=routing)
    roster: list[tuple[str, str]] = []
    seen: set[str] = set()
    if lead_id:
        _agent_row(conn, tenant_id, lead_id)
        roster.append((lead_id, "lead"))
        seen.add(lead_id)
    for agent_id in member_ids or []:
        clean_id = str(agent_id).strip()
        if not clean_id or clean_id in seen:
            continue
        _agent_row(conn, tenant_id, clean_id)
        roster.append((clean_id, "member"))
        seen.add(clean_id)

    team_id = "tm_" + secrets.token_hex(8)
    now = _now()
    try:
        conn.execute(
            "INSERT INTO teams (tenant_id, team_id, name, description,"
            " routing_json, created_by, created_at, updated_at, version)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (tenant_id, team_id, clean, _clean_description(description),
             json.dumps(routing_cfg, ensure_ascii=False), created_by, now, now),
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise AppError(
            "CONFLICT", details={"reason": "team_name_taken"},
        ) from exc
    for agent_id, role in roster:
        conn.execute(
            "INSERT INTO team_members (tenant_id, team_id, agent_id, role,"
            " created_at) VALUES (?, ?, ?, ?, ?)",
            (tenant_id, team_id, agent_id, role, now),
        )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="team.create", result="ok",
        actor_id=created_by, resource_type="team", resource_id=team_id,
        detail={"name": clean, "members": len(roster)},
    )
    return get_team(conn, tenant_id=tenant_id, team_id=team_id)


def update_team(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    team_id: str,
    name: str | None = None,
    description: str | None = None,
    mode: str | None = None,
    routing: dict[str, Any] | None = None,
    by: str = "system",
) -> dict[str, Any]:
    row = _team_row(conn, tenant_id, team_id)
    updates: list[str] = []
    params: list[object] = []
    details: dict[str, Any] = {}
    if mode is not None or routing is not None:
        merged = _clean_routing(
            mode=mode, routing=routing, current=_routing_of(row),
        )
        updates.append("routing_json = ?")
        params.append(json.dumps(merged, ensure_ascii=False))
        details["mode"] = str(merged.get("mode") or TEAM_RUN_MODE)
    if name is not None:
        clean = _clean_name(name)
        updates.append("name = ?")
        params.append(clean)
        details["name"] = clean
    if description is not None:
        updates.append("description = ?")
        params.append(_clean_description(description))
        details["descriptionChanged"] = True
    if not updates:
        return _view(conn, row)
    updates.extend(["updated_at = ?", "version = version + 1"])
    params.extend([_now(), tenant_id, team_id])
    try:
        conn.execute(
            f"UPDATE teams SET {', '.join(updates)}"
            " WHERE tenant_id = ? AND team_id = ? AND deleted_at IS NULL",
            params,
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise AppError(
            "CONFLICT", details={"reason": "team_name_taken"},
        ) from exc
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="team.update", result="ok",
        actor_id=by, resource_type="team", resource_id=team_id, detail=details,
    )
    return get_team(conn, tenant_id=tenant_id, team_id=team_id)


def delete_team(
    conn: sqlite3.Connection, *, tenant_id: str, team_id: str,
    by: str = "system",
) -> None:
    _team_row(conn, tenant_id, team_id)
    conn.execute(
        "UPDATE teams SET deleted_at = ?, updated_at = ?,"
        " version = version + 1 WHERE tenant_id = ? AND team_id = ?",
        (_now(), _now(), tenant_id, team_id),
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="team.delete", result="ok",
        actor_id=by, resource_type="team", resource_id=team_id,
    )


def add_member(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    team_id: str,
    agent_id: str,
    role: str = "member",
    by: str = "system",
) -> dict[str, Any]:
    _team_row(conn, tenant_id, team_id)
    if role not in ROLES:
        raise AppError("VALIDATION_FAILED", details={"field": "role"})
    clean_id = str(agent_id).strip()
    agent = _agent_row(conn, tenant_id, clean_id)
    try:
        conn.execute(
            "INSERT INTO team_members (tenant_id, team_id, agent_id, role,"
            " created_at) VALUES (?, ?, ?, ?, ?)",
            (tenant_id, team_id, clean_id, role, _now()),
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise AppError(
            "CONFLICT", details={"reason": "member_exists"},
        ) from exc
    conn.execute(
        "UPDATE teams SET updated_at = ?, version = version + 1"
        " WHERE tenant_id = ? AND team_id = ?",
        (_now(), tenant_id, team_id),
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="team.member_add", result="ok",
        actor_id=by, resource_type="team", resource_id=team_id,
        detail={"agentId": clean_id, "role": role,
                "name": str(agent["name"] or clean_id)},
    )
    return get_team(conn, tenant_id=tenant_id, team_id=team_id)


def remove_member(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    team_id: str,
    agent_id: str,
    by: str = "system",
) -> dict[str, Any]:
    _team_row(conn, tenant_id, team_id)
    clean_id = str(agent_id).strip()
    deleted = conn.execute(
        "DELETE FROM team_members WHERE tenant_id = ? AND team_id = ?"
        " AND agent_id = ?", (tenant_id, team_id, clean_id),
    ).rowcount
    if not deleted:
        conn.rollback()
        raise AppError(
            "NOT_FOUND", details={"agentId": clean_id, "reason": "member_missing"},
        )
    conn.execute(
        "UPDATE teams SET updated_at = ?, version = version + 1"
        " WHERE tenant_id = ? AND team_id = ?",
        (_now(), tenant_id, team_id),
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="team.member_remove", result="ok",
        actor_id=by, resource_type="team", resource_id=team_id,
        detail={"agentId": clean_id},
    )
    return get_team(conn, tenant_id=tenant_id, team_id=team_id)


# ---- delegations (team runs) ------------------------------------------------


def _delegation_payload(row: sqlite3.Row) -> dict[str, Any]:
    try:
        value = json.loads(str(row["payload_json"] or "{}"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _save_payload(
    conn: sqlite3.Connection, delegation_id: str, payload: dict[str, Any],
) -> None:
    conn.execute(
        "UPDATE delegations SET payload_json = ? WHERE delegation_id = ?",
        (json.dumps(payload, ensure_ascii=False), delegation_id),
    )


def _depends_on(row: sqlite3.Row) -> list[str]:
    try:
        keys = row.keys()
        raw = row["depends_on_json"] if "depends_on_json" in keys else "[]"
        parsed = json.loads(str(raw or "[]"))
    except (ValueError, IndexError):
        return []
    if isinstance(parsed, list):
        return [str(item) for item in parsed if str(item).strip()]
    return []


def _agent_names(
    conn: sqlite3.Connection, tenant_id: str, agent_ids: list[str],
) -> dict[str, str]:
    ids = sorted({str(item) for item in agent_ids if item})
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    rows = conn.execute(
        "SELECT agent_id, name FROM agents"
        f" WHERE tenant_id = ? AND agent_id IN ({marks})",
        (tenant_id, *ids),
    ).fetchall()
    return {
        str(row[0]): str(row[1]) if row[1] is not None else ""
        for row in rows
    }


def _delegation_views(
    conn: sqlite3.Connection, rows: list[sqlite3.Row],
) -> list[dict[str, Any]]:
    """O-17: batch agent-name lookup for delegation lists (no N+1)."""
    if not rows:
        return []
    names = _agent_names(
        conn, str(rows[0]["tenant_id"]),
        [str(row["member_agent_id"]) for row in rows],
    )
    return [_delegation_view(conn, row, agent_names=names) for row in rows]


def _delegation_view(
    conn: sqlite3.Connection, row: sqlite3.Row,
    *, agent_names: dict[str, str] | None = None,
) -> dict[str, Any]:
    payload = _delegation_payload(row)
    agent_name: str | None = None
    if agent_names is not None:
        agent_name = agent_names.get(str(row["member_agent_id"]))
    else:
        agent = conn.execute(
            "SELECT name FROM agents WHERE tenant_id = ? AND agent_id = ?",
            (row["tenant_id"], row["member_agent_id"]),
        ).fetchone()
        if agent is not None:
            agent_name = str(agent["name"])
    speaker = str(
        payload.get("speaker")
        or (agent_name if agent_name is not None else row["member_agent_id"])
    )
    return {
        "id": row["delegation_id"],
        "delegationId": row["delegation_id"],
        "teamId": row["team_id"],
        "parentRunId": row["parent_run_id"],
        "parentTicketId": row["parent_ticket_id"],
        "memberAgentId": row["member_agent_id"],
        "speaker": speaker,
        "childThreadId": row["child_thread_id"],
        "state": row["state"],
        "taskId": str(row["task_id"] or payload.get("task_id") or ""),
        "task": str(payload.get("task") or ""),
        "dependsOn": _depends_on(row),
        "priority": int(row["priority"] or payload.get("priority") or 0),
        "summary": payload.get("summary"),
        "result": payload.get("result"),
        "reason": payload.get("reason"),
        "roomThreadId": payload.get("room_thread_id"),
        "agentVersionId": payload.get("agent_version_id"),
        "capabilitiesHash": payload.get("capabilities_hash"),
        "attempts": int(row["attempts"] or 0),
        "maxAttempts": int(row["max_attempts"] or DELEGATION_MAX_ATTEMPTS),
        "leaseUntil": row["lease_until"],
        "lastHeartbeatAt": row["last_heartbeat_at"],
        "nextRetryAt": row["next_retry_at"],
        "createdAt": int(row["created_at"]),
        "endedAt": row["ended_at"],
    }


def _delegation_row(
    conn: sqlite3.Connection, tenant_id: str, delegation_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM delegations WHERE tenant_id = ? AND delegation_id = ?",
        (tenant_id, delegation_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"delegationId": delegation_id})
    return cast(sqlite3.Row, row)


def _require_member(
    conn: sqlite3.Connection, tenant_id: str, team_id: str, agent_id: str,
) -> str:
    members = {item["agentId"]: item for item in _members(conn, tenant_id, team_id)}
    member = members.get(agent_id)
    if member is None:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "memberAgentId", "reason": "not_in_team"},
        )
    return str(member["name"])


def create_delegation(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    team_id: str,
    parent_run_id: str,
    member_agent_id: str,
    task: str,
    dedupe_key: str | None = None,
    parent_ticket_id: str | None = None,
    room_thread_id: str = "",
    agent_version_id: str | None = None,
    capabilities_hash: str | None = None,
    task_id: str = "",
    depends_on: list[str] | None = None,
    priority: int = 0,
    by: str = "system",
) -> dict[str, Any]:
    """Persist one dispatch; `(tenant, dedupe_key)` makes retries idempotent."""
    _team_row(conn, tenant_id, team_id)
    clean_task = task.strip()
    if not clean_task:
        raise AppError("VALIDATION_FAILED", details={"field": "task"})
    speaker = _require_member(conn, tenant_id, team_id, member_agent_id)
    key = dedupe_key or hashlib.sha256(
        f"{parent_run_id}:{member_agent_id}:{task_id}:{clean_task}".encode()
    ).hexdigest()
    existing = conn.execute(
        "SELECT * FROM delegations WHERE tenant_id = ? AND dedupe_key = ?",
        (tenant_id, key),
    ).fetchone()
    if existing is not None:
        return _delegation_view(conn, existing)

    delegation_id = "dg_" + secrets.token_hex(8)
    now = _now()
    from polyopus.domains.agents import service as agents_service
    from polyopus.domains.capabilities.snapshot import agent_capability_hash

    frozen_version = agent_version_id or agents_service.pin_version(
        conn, tenant_id=tenant_id, agent_id=member_agent_id,
    )
    frozen_hash = capabilities_hash or agent_capability_hash(
        conn, tenant_id=tenant_id, agent_id=member_agent_id,
        version_id=frozen_version,
    )
    deps = [str(item) for item in (depends_on or []) if str(item).strip()]
    payload = {
        "task": clean_task,
        "task_id": task_id,
        "depends_on": deps,
        "priority": int(priority),
        "speaker": speaker,
        "by": by,
        "room_thread_id": room_thread_id,
        "agent_version_id": frozen_version,
        "capabilities_hash": frozen_hash,
    }
    conn.execute(
        "INSERT INTO delegations (delegation_id, tenant_id, team_id,"
        " parent_ticket_id, parent_run_id, member_agent_id, dedupe_key, state,"
        " payload_json, attempts, max_attempts, created_at, task_id,"
        " depends_on_json, priority)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, 0, ?, ?, ?, ?, ?)",
        (delegation_id, tenant_id, team_id, parent_ticket_id, parent_run_id,
         member_agent_id, key, json.dumps(payload, ensure_ascii=False),
         DELEGATION_MAX_ATTEMPTS, now, task_id,
         json.dumps(deps, ensure_ascii=False), int(priority)),
    )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="delegation.create", result="ok",
        actor_id=by, resource_type="delegation", resource_id=delegation_id,
        detail={"teamId": team_id, "memberAgentId": member_agent_id},
    )
    return _delegation_view(
        conn, _delegation_row(conn, tenant_id, delegation_id),
    )


def list_delegations(
    conn: sqlite3.Connection, *, tenant_id: str,
    team_id: str | None = None,
    state: str | None = None,
    parent_run_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT delegation_id, tenant_id, team_id, parent_ticket_id,"
        " parent_run_id, member_agent_id, child_thread_id, dedupe_key, state,"
        " payload_json, attempts, max_attempts, lease_until, last_heartbeat_at,"
        " next_retry_at, created_at, ended_at, task_id, depends_on_json,"
        " priority FROM delegations WHERE tenant_id = ?"
    )
    params: list[object] = [tenant_id]
    if team_id:
        sql += " AND team_id = ?"
        params.append(team_id)
    if state:
        sql += " AND state = ?"
        params.append(state)
    if parent_run_id:
        sql += " AND parent_run_id = ?"
        params.append(parent_run_id)
    sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params.extend([max(1, min(limit, 200)), max(0, offset)])
    return _delegation_views(conn, conn.execute(sql, params).fetchall())


def retry_delegation(
    conn: sqlite3.Connection, *, tenant_id: str, delegation_id: str,
    by: str = "system",
) -> dict[str, Any]:
    row = _delegation_row(conn, tenant_id, delegation_id)
    if str(row["state"]) != "dead":
        raise AppError("CONFLICT", details={"reason": "delegation_not_dead"})
    if int(row["attempts"] or 0) >= int(row["max_attempts"] or 0):
        raise AppError("CONFLICT", details={"reason": "attempts_exhausted"})
    payload = _delegation_payload(row)
    for key in (
        "child_turn_id", "child_thread_id", "summary", "reason", "result",
    ):
        payload.pop(key, None)
    conn.execute(
        "UPDATE delegations SET state = 'pending', next_retry_at = NULL,"
        " lease_until = NULL, last_heartbeat_at = NULL, payload_json = ?"
        " WHERE delegation_id = ?",
        (json.dumps(payload, ensure_ascii=False), delegation_id),
    )
    reset_dependents = _reset_dependency_blocked(
        conn, tenant_id=tenant_id, row=row,
    )
    run_id = str(row["parent_run_id"] or "")
    if run_id:
        conn.execute(
            "UPDATE team_runs SET state = 'planned', ended_at = NULL,"
            " updated_at = ? WHERE tenant_id = ? AND run_id = ?"
            " AND state IN ('failed', 'degraded', 'completed')",
            (_now(), tenant_id, run_id),
        )
    conn.commit()
    audit.record(
        conn, tenant_id=tenant_id, action="delegation.retry", result="ok",
        actor_id=by, resource_type="delegation", resource_id=delegation_id,
        detail={
            "attempts": int(row["attempts"] or 0),
            "resetDependents": reset_dependents,
        },
    )
    return _delegation_view(conn, _delegation_row(conn, tenant_id, delegation_id))


def _reset_dependency_blocked(
    conn: sqlite3.Connection, *, tenant_id: str, row: sqlite3.Row,
) -> int:
    task_id = str(row["task_id"] or "").strip()
    parent_run_id = str(row["parent_run_id"] or "")
    if not task_id or not parent_run_id:
        return 0
    rows = conn.execute(
        "SELECT * FROM delegations WHERE tenant_id = ? AND parent_run_id = ?"
        " AND state = 'dead'", (tenant_id, parent_run_id),
    ).fetchall()
    frontier = {task_id}
    reset = 0
    progressed = True
    while progressed:
        progressed = False
        for candidate in rows:
            candidate_task = str(candidate["task_id"] or "").strip()
            if not candidate_task or candidate_task in frontier:
                continue
            payload = _delegation_payload(candidate)
            if str(payload.get("reason") or "") != "dependency_failed":
                continue
            deps = _depends_on(candidate)
            if not any(dep in frontier for dep in deps):
                continue
            for key in (
                "reason", "summary", "child_turn_id", "child_thread_id",
                "result",
            ):
                payload.pop(key, None)
            conn.execute(
                "UPDATE delegations SET state = 'pending', next_retry_at = NULL,"
                " lease_until = NULL, last_heartbeat_at = NULL, payload_json = ?"
                " WHERE delegation_id = ? AND state = 'dead'",
                (json.dumps(payload, ensure_ascii=False),
                 candidate["delegation_id"]),
            )
            frontier.add(candidate_task)
            reset += 1
            progressed = True
    return reset


def stop_team(
    conn: sqlite3.Connection, store: Any, *,
    tenant_id: str, team_id: str, scope: str, by: str = "system",
) -> dict[str, Any]:
    """Stop pending dispatches (`coordinator`, legacy scope name) or the room."""
    if scope not in ("coordinator", "room"):
        raise AppError("VALIDATION_FAILED", details={"field": "scope"})
    _team_row(conn, tenant_id, team_id)
    if scope == "room":
        supervisor.mark_runs_for_team(
            conn, tenant_id=tenant_id, team_id=team_id, state="cancelled",
        )
    states = ("pending",) if scope == "coordinator" else ("pending", "running")
    placeholders = ",".join("?" for _ in states)
    rows = conn.execute(
        "SELECT * FROM delegations WHERE tenant_id = ? AND team_id = ?"
        f" AND state IN ({placeholders}) ORDER BY id",
        (tenant_id, team_id, *states),
    ).fetchall()
    for row in rows:
        _stop_delegation(conn, store, row, scope=scope, by=by)
    audit.record(
        conn, tenant_id=tenant_id, action="team.stop", result="ok",
        actor_id=by, resource_type="team", resource_id=team_id,
        detail={"scope": scope, "stopped": len(rows)},
    )
    return {"scope": scope, "stopped": len(rows)}


def _stop_delegation(
    conn: sqlite3.Connection, store: Any, row: sqlite3.Row, *,
    scope: str, by: str,
) -> None:
    payload = _delegation_payload(row)
    if str(row["state"]) == "running":
        turn_id = str(payload.get("child_turn_id") or "")
        thread_id = str(row["child_thread_id"] or payload.get("child_thread_id") or "")
        if turn_id and thread_id:
            from polyopus.domains.conversations import service as conversations

            try:
                conversations.stop_turn(
                    conn, store, tenant_id=str(row["tenant_id"]),
                    owner_id=str(payload.get("by") or by),
                    thread_id=thread_id, turn_id=turn_id,
                )
            except Exception:  # noqa: BLE001 - stopping is best effort
                pass
    _finish_delegation(
        conn, store, row, state="ended", reason=f"stopped_{scope}", summary="",
    )


def _build_delegation_result(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    thread_id: str,
    state: str,
    reason: str,
    summary: str,
) -> dict[str, Any]:
    """Structured per-task result persisted in the delegation payload."""
    artifacts: list[dict[str, Any]] = []
    if thread_id:
        try:
            rows = conn.execute(
                "SELECT artifact_id, kind, mime, size, ref FROM artifacts"
                " WHERE tenant_id = ? AND thread_id = ? ORDER BY id DESC LIMIT 20",
                (tenant_id, thread_id),
            ).fetchall()
            artifacts = [
                {
                    "artifactId": str(row["artifact_id"]),
                    "kind": str(row["kind"]),
                    "mime": row["mime"],
                    "size": row["size"],
                    "ref": row["ref"],
                }
                for row in rows
            ]
        except sqlite3.Error:
            artifacts = []
    reason_text = str(reason or "")
    if reason_text.startswith("stopped_") or reason_text in (
        "cancelled", "turn_cancelled", "dependency_cancelled",
    ):
        status = "cancelled"
    elif state == "ended":
        status = "completed"
    else:
        status = "failed"
    return {
        "summary": summary[:6000],
        "facts": [],
        "artifacts": artifacts,
        "citations": [],
        "openIssues": [] if status == "completed" else [reason or "failed"],
        "status": status,
    }


def _finish_delegation(
    conn: sqlite3.Connection, store: Any, row: sqlite3.Row, *,
    state: str, reason: str, summary: str,
) -> None:
    now = _now()
    payload = _delegation_payload(row)
    if summary:
        payload["summary"] = summary
    if reason:
        payload["reason"] = reason
    child_thread = str(
        row["child_thread_id"] or payload.get("child_thread_id") or ""
    )
    payload["result"] = _build_delegation_result(
        conn, tenant_id=str(row["tenant_id"]), thread_id=child_thread,
        state=state, reason=reason, summary=summary,
    )
    changed = conn.execute(
        "UPDATE delegations SET state = ?, ended_at = ?, payload_json = ?,"
        " lease_until = NULL, last_heartbeat_at = NULL"
        " WHERE delegation_id = ? AND state IN ('pending', 'running')",
        (state, now, json.dumps(payload, ensure_ascii=False),
         row["delegation_id"]),
    ).rowcount
    conn.commit()
    if not changed:
        return
    from polyopus.platform.observability import metrics

    result_status = str(
        (payload.get("result") or {}).get("status")
        if isinstance(payload.get("result"), dict) else ""
    ) or ("completed" if state == "ended" else "failed")
    metrics.subagent_run(result_status)
    speaker = str(payload.get("speaker") or row["member_agent_id"])
    room = str(payload.get("room_thread_id") or "")
    if room:
        raw_result = payload.get("result")
        result: dict[str, Any] = (
            raw_result if isinstance(raw_result, dict) else {}
        )
        base = {
            "delegation_id": str(row["delegation_id"]),
            "run_id": str(row["delegation_id"]),
            "parent_run_id": str(row["parent_run_id"]),
            "plan_id": str(row["parent_run_id"]),
            "room_thread_id": room,
            "child_thread_id": child_thread,
            "member_agent_id": str(row["member_agent_id"]),
            "speaker": speaker,
            "task_id": str(row["task_id"] or payload.get("task_id") or ""),
        }
        final_status = str(result.get("status") or (
            "completed" if state == "ended" else "failed"
        ))
        store.append(
            room,
            "delegation.summary",
            {
                **base,
                "summary": summary or str(result.get("summary") or ""),
                "status": final_status,
                "artifacts": result.get("artifacts") or [],
                "result": result,
            },
            tenant_id=str(row["tenant_id"]),
        )
        store.append(
            room,
            "delegation.progress",
            {
                **base,
                "state": "ended" if state == "ended" else "dead",
                "phase": "finished",
                "summary": summary or str(result.get("summary") or ""),
                "result": result,
            },
            tenant_id=str(row["tenant_id"]),
        )
        store.append(
            room,
            "delegation.ended",
            {
                "delegation_id": str(row["delegation_id"]),
                "run_id": str(row["delegation_id"]),
                "plan_id": str(row["parent_run_id"]),
                "task_id": str(row["task_id"] or payload.get("task_id") or ""),
                "state": state,
                "reason": reason or state,
                "speaker": speaker,
            },
            tenant_id=str(row["tenant_id"]),
        )
        _maybe_summarize(
            conn, store, str(row["tenant_id"]), str(row["parent_run_id"]), room,
        )


def _maybe_summarize(
    conn: sqlite3.Connection, store: Any,
    tenant_id: str, parent_run_id: str, room: str,
) -> None:
    """Write the room's closing message once every delegation is terminal.

    In supervisor mode a bounded lead-model synthesis is attempted over the
    structured results; its text is appended above the deterministic bullets
    so failures never lose the per-member evidence. The closing message is
    emitted through the EventStore projection (SSE-visible), not raw SQL.
    """
    rows = conn.execute(
        "SELECT * FROM delegations WHERE tenant_id = ? AND parent_run_id = ?"
        " ORDER BY id", (tenant_id, parent_run_id),
    ).fetchall()
    if not rows:
        return
    if any(str(row["state"]) in ("pending", "running") for row in rows):
        return
    exists = conn.execute(
        "SELECT 1 FROM messages WHERE thread_id = ? AND role = 'assistant'"
        " AND turn_id IS NULL AND content LIKE '【总结】%' LIMIT 1", (room,),
    ).fetchone()
    if exists is not None:
        return
    run_row = conn.execute(
        "SELECT * FROM team_runs WHERE tenant_id = ? AND run_id = ?",
        (tenant_id, parent_run_id),
    ).fetchone()
    run_task = str(run_row["task"] or "") if run_row is not None else ""
    task = run_task[:80] or str(
        _delegation_payload(rows[0]).get("task") or ""
    )[:80]
    lines = [f"【总结】{task}" if task else "【总结】"]
    structured: list[dict[str, Any]] = []
    for row in rows:
        payload = _delegation_payload(row)
        speaker = str(payload.get("speaker") or row["member_agent_id"])
        state = str(row["state"])
        raw_result = payload.get("result")
        result: dict[str, Any] = (
            raw_result if isinstance(raw_result, dict) else {}
        )
        summary = str(result.get("summary") or payload.get("summary") or "")
        structured.append({
            "taskId": str(row["task_id"] or ""),
            "speaker": speaker,
            "state": state,
            "status": result.get("status") or state,
            "summary": summary[:2000],
            "artifacts": result.get("artifacts") or [],
            "openIssues": result.get("openIssues") or [],
        })
        if state == "ended":
            lines.append(f"- {speaker}：{summary or '已完成'}")
        else:
            reason = str(payload.get("reason") or "失败")
            lines.append(f"- {speaker}：未完成（{reason}）")
    lead_text = ""
    if run_row is not None and str(run_row["mode"]) == supervisor.MODE_SUPERVISOR:
        try:
            budget = json.loads(str(run_row["budget_json"] or "{}"))
        except ValueError:
            budget = {}
        lead_row = conn.execute(
            "SELECT agent_id FROM team_members WHERE tenant_id = ? AND team_id = ?"
            " AND role = 'lead' ORDER BY id LIMIT 1",
            (tenant_id, str(run_row["team_id"])),
        ).fetchone()
        if lead_row is not None:
            synth = supervisor.synthesize_summary(
                conn, tenant_id=tenant_id, task=run_task or task,
                results=structured, lead_id=str(lead_row["agent_id"]),
                budget=budget,
            )
            lead_text = str(synth.get("text") or "").strip()
    content = "\n".join(lines)
    if lead_text:
        content = f"【总结】{task}\n{lead_text[:2000]}\n\n" + "\n".join(lines[1:])
    content = content[:4000]
    now = _now()
    message_id = "msg_" + secrets.token_hex(8)
    event = store.append(
        room,
        "message.completed",
        {
            "message_id": message_id,
            "blocks": [{"type": "text", "text": content}],
            "finish_reason": "stop",
        },
        tenant_id=tenant_id,
        turn_id=None,
    )
    projection.apply(conn, event)
    conn.execute(
        "UPDATE threads SET last_message_at = ?, updated_at = ? WHERE thread_id = ?",
        (now, now, room),
    )
    conn.commit()
    supervisor.finish_run_for_parent(
        conn, tenant_id=tenant_id, parent_run_id=parent_run_id,
        delegation_states=[str(row["state"]) for row in rows],
    )

# ---- durable run/worker wrappers (implemented in runs.py) -------------------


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
    """Create durable room/run/subtasks (fan-out or supervisor)."""
    from polyopus.domains.orchestration import runs

    return runs.start_team_run(
        conn, store, tenant_id=tenant_id, team_id=team_id, task=task, by=by,
        member_ids=member_ids, plan=plan, mode=mode, budget=budget,
        planner_gateway=planner_gateway,
    )


def claim_pending(
    conn: sqlite3.Connection, *, limit: int = 5, store: Any | None = None,
    tenant_id: str | None = None, after_id: int = 0,
) -> list[sqlite3.Row]:
    """CAS pending -> running with a lease; enforce persisted dependencies."""
    from polyopus.domains.orchestration import runs

    return runs.claim_pending(
        conn, limit=limit, store=store, tenant_id=tenant_id,
        after_id=after_id,
    )


def start_claimed(
    conn: sqlite3.Connection, store: Any, row: sqlite3.Row,
) -> None:
    """Create the member's child thread/turn (the turn worker executes it)."""
    from polyopus.domains.orchestration import runs

    return runs.start_claimed(conn, store, row)


def observe_running(
    conn: sqlite3.Connection, store: Any, *, limit: int = 20,
    tenant_id: str | None = None, after_id: int = 0,
) -> int:
    """Finalize running delegations whose child turn reached a terminal state."""
    from polyopus.domains.orchestration import runs

    return runs.observe_running(
        conn, store, limit=limit, tenant_id=tenant_id, after_id=after_id,
    )


def reclaim_expired_delegations(
    conn: sqlite3.Connection, store: Any, *,
    now: int | None = None, tenant_id: str | None = None,
) -> int:
    """Mark running delegations with expired leases dead."""
    from polyopus.domains.orchestration import runs

    return runs.reclaim_expired_delegations(
        conn, store, now=now, tenant_id=tenant_id,
    )


def enforce_run_deadlines(
    conn: sqlite3.Connection, store: Any, *,
    now: int | None = None, tenant_id: str | None = None,
) -> int:
    """Fail runs that exceeded maxTotalSeconds."""
    from polyopus.domains.orchestration import runs

    return runs.enforce_run_deadlines(
        conn, store, now=now, tenant_id=tenant_id,
    )


def recover_stale_runs(
    conn: sqlite3.Connection, store: Any, *,
    tenant_id: str | None = None,
    stale_seconds: int = 120,
    now: int | None = None,
) -> list[dict[str, Any]]:
    """Recover crashed `planning` runs with a deterministic fallback plan."""
    from polyopus.domains.orchestration import runs

    return runs.recover_stale_runs(
        conn, store, tenant_id=tenant_id, stale_seconds=stale_seconds, now=now,
    )

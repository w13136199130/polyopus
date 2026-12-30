"""Unified read-only AgentRun lookup endpoints (P1-01)."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.conversations import service as conversations
from polyopus.domains.identity.service import User
from polyopus.domains.orchestration import agent_runs
from polyopus.domains.orchestration import service as orchestration
from polyopus.platform.errors import AppError

router = APIRouter(tags=["agent-runs"])


def _thread_allowed(
    conn: Connection, *, tenant_id: str, thread_id: str, user_id: str,
) -> bool:
    try:
        conversations.ensure_access(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            user_id=user_id, write=False,
        )
        return True
    except AppError:
        return False


def _team_allowed(
    conn: Connection, *, tenant_id: str, team_id: str, user_id: str,
) -> bool:
    try:
        orchestration.ensure_access(
            conn, tenant_id=tenant_id, team_id=team_id, user_id=user_id,
        )
        return True
    except AppError:
        return False


def _authorized_run(
    conn: Connection, *, tenant_id: str, run_id: str, user_id: str,
) -> dict[str, Any]:
    """Locate a run and enforce thread/team access (no existence leak)."""
    located = agent_runs.locate_run(
        conn, tenant_id=tenant_id, run_id=run_id,
    )
    if located is None:
        raise AppError(
            "NOT_FOUND",
            details={"reason": "run_not_found", "runId": run_id},
        )
    kind = str(located["kind"])
    thread_id = located.get("threadId")
    team_id = located.get("teamId")
    allowed = False
    if kind in ("main", "subagent"):
        allowed = bool(thread_id) and _thread_allowed(
            conn, tenant_id=tenant_id, thread_id=str(thread_id),
            user_id=user_id,
        )
    elif kind == "team":
        allowed = bool(team_id) and _team_allowed(
            conn, tenant_id=tenant_id, team_id=str(team_id), user_id=user_id,
        )
        if not allowed and thread_id:
            allowed = _thread_allowed(
                conn, tenant_id=tenant_id, thread_id=str(thread_id),
                user_id=user_id,
            )
    else:  # team_member: child thread read or the owning team
        if thread_id:
            allowed = _thread_allowed(
                conn, tenant_id=tenant_id, thread_id=str(thread_id),
                user_id=user_id,
            )
        if not allowed and team_id:
            allowed = _team_allowed(
                conn, tenant_id=tenant_id, team_id=str(team_id),
                user_id=user_id,
            )
    if not allowed:
        raise AppError(
            "NOT_FOUND",
            details={"reason": "run_not_found", "runId": run_id},
        )
    return located


@router.get("/agent-runs/{run_id}")
def get_agent_run(
    run_id: str,
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Look up any main/subagent/team/team-member run by its id."""
    _authorized_run(
        conn, tenant_id=user.tenant_id, run_id=run_id, user_id=user.user_id,
    )
    return agent_runs.get_agent_run(
        conn, tenant_id=user.tenant_id, run_id=run_id,
    )


@router.get("/team-runs/{run_id}")
def get_team_run(
    run_id: str,
    user: User = Depends(require_permission("team:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Team run detail including plan tasks and member runs."""
    located = agent_runs.locate_run(
        conn, tenant_id=user.tenant_id, run_id=run_id,
    )
    if located is None or located.get("kind") != "team":
        raise AppError(
            "NOT_FOUND",
            details={"reason": "run_not_found", "runId": run_id},
        )
    allowed = _team_allowed(
        conn, tenant_id=user.tenant_id, team_id=str(located["teamId"]),
        user_id=user.user_id,
    )
    if not allowed:
        raise AppError(
            "NOT_FOUND",
            details={"reason": "run_not_found", "runId": run_id},
        )
    return agent_runs.get_team_run(
        conn, tenant_id=user.tenant_id, run_id=run_id,
    )

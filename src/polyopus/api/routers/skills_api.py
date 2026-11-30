"""Tenant-wide skill catalog for the 技能包 page."""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends, Request

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.agents import skills as skills_service
from polyopus.domains.identity.service import User

router = APIRouter(prefix="/skills", tags=["skills"])


@router.get("")
def list_skills(
    request: Request,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {"items": skills_service.catalog(
        conn, tenant_id=user.tenant_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )}

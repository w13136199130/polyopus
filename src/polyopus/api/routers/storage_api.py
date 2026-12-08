"""Safe storage backend options for expert editors."""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends, Request

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.storage import service as storage_service

router = APIRouter(prefix="/storage", tags=["storage"])


@router.get("/backends")
def storage_options(
    request: Request,
    user: User = Depends(require_permission("agent:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    items = storage_service.list_backends(
        conn, tenant_id=user.tenant_id, workspace_dir=settings.workspace_dir,
    )
    return {
        "items": [
            {
                "backendId": item["backendId"],
                "name": item["name"],
                "kind": item["kind"],
                "status": item["status"],
                "isDefault": item["isDefault"],
                "rootHint": item["rootHint"],
            }
            for item in items
        ]
    }

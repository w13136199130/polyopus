"""Group-based read grants for agents, connectors, skill packs and KBs."""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.agents import service as agents_service
from polyopus.domains.connectors import service as connectors_service
from polyopus.domains.identity import grants
from polyopus.domains.identity.service import User
from polyopus.domains.knowledge import service as knowledge_service
from polyopus.domains.skills import service as skills_service
from polyopus.platform.errors import AppError

router = APIRouter(prefix="/resource-grants", tags=["grants"])


class GrantSetBody(BaseModel):
    resource_type: str = Field(
        validation_alias=AliasChoices("resourceType", "resource_type"),
    )
    resource_key: str = Field(
        validation_alias=AliasChoices("resourceKey", "resource_key"),
    )
    group_ids: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("groupIds", "group_ids"),
    )


def _check_type(resource_type: str) -> str:
    if resource_type not in grants.RESOURCE_TYPES:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "resourceType", "reason": "unsupported"},
        )
    return resource_type


def _ensure_resource_access(
    request: Request,
    conn: Connection,
    user: User,
    resource_type: str,
    resource_key: str,
    *,
    write: bool,
) -> None:
    kind = _check_type(resource_type)
    if kind == "agent":
        agents_service.ensure_access(
            conn, tenant_id=user.tenant_id, agent_id=resource_key,
            user_id=user.user_id, write=write,
        )
    elif kind == "connector":
        connectors_service.ensure_access(
            conn, tenant_id=user.tenant_id, instance_id=resource_key,
            user_id=user.user_id, write=write,
        )
    elif kind == "knowledge_base":
        knowledge_service.ensure_access(
            conn, resource_key, tenant_id=user.tenant_id,
            user_id=user.user_id, write=write,
        )
    else:
        skills_service.ensure_access(
            request.app.state.settings.workspace_dir,
            tenant_id=user.tenant_id, pack_id=resource_key,
            user_id=user.user_id, write=write, conn=conn,
        )


@router.get("")
def list_resource_grants(
    request: Request,
    resource_type: str = Query(alias="resourceType"),
    resource_key: str = Query(alias="resourceKey"),
    user: User = Depends(require_permission("settings:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _ensure_resource_access(
        request, conn, user, resource_type, resource_key, write=False,
    )
    return {
        "items": grants.list_for_resource(
            conn, tenant_id=user.tenant_id, resource_type=resource_type,
            resource_key=resource_key,
        )
    }


@router.put("")
def set_resource_grants(
    body: GrantSetBody,
    request: Request,
    user: User = Depends(require_permission("settings:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _ensure_resource_access(
        request, conn, user, body.resource_type, body.resource_key, write=True,
    )
    return {
        "items": grants.set_for_resource(
            conn, tenant_id=user.tenant_id,
            resource_type=body.resource_type, resource_key=body.resource_key,
            group_ids=body.group_ids, by=user.user_id,
        )
    }

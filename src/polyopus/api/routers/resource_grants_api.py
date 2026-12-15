"""Principal-based read grants and visibility for shareable resources."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Literal, cast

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
Visibility = Literal["owner", "groups", "all"]


class GrantSetBody(BaseModel):
    resource_type: str = Field(
        validation_alias=AliasChoices("resourceType", "resource_type"),
    )
    resource_key: str = Field(
        validation_alias=AliasChoices("resourceKey", "resource_key"),
    )
    user_ids: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("userIds", "user_ids"),
    )
    group_ids: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("groupIds", "group_ids"),
    )
    visibility: Visibility | None = None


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


def _current_visibility(
    request: Request,
    conn: Connection,
    tenant_id: str,
    resource_type: str,
    resource_key: str,
) -> str:
    kind = _check_type(resource_type)
    if kind == "agent":
        row = conn.execute(
            "SELECT visibility FROM agents WHERE tenant_id = ? AND agent_id = ?",
            (tenant_id, resource_key),
        ).fetchone()
        shared_all = row is not None and str(row["visibility"]) == "all"
    elif kind == "connector":
        row = conn.execute(
            "SELECT shared FROM connector_instances"
            " WHERE tenant_id = ? AND instance_id = ?",
            (tenant_id, resource_key),
        ).fetchone()
        shared_all = row is not None and bool(row["shared"])
    elif kind == "knowledge_base":
        row = conn.execute(
            "SELECT visibility FROM knowledge_bases"
            " WHERE tenant_id = ? AND kb_id = ?",
            (tenant_id, resource_key),
        ).fetchone()
        shared_all = row is not None and str(row["visibility"]) in ("tenant", "public")
    else:
        pack = skills_service.get_pack(
            request.app.state.settings.workspace_dir,
            tenant_id=tenant_id, pack_id=resource_key,
        )
        shared_all = bool(pack.get("shared"))
    if shared_all:
        return "all"
    items = grants.list_for_resource(
        conn, tenant_id=tenant_id, resource_type=kind,
        resource_key=resource_key,
    )
    return "groups" if items else "owner"


def _set_visibility(
    request: Request,
    conn: Connection,
    tenant_id: str,
    resource_type: str,
    resource_key: str,
    visibility: Visibility,
) -> None:
    kind = _check_type(resource_type)
    if kind == "agent":
        conn.execute(
            "UPDATE agents SET visibility = ? WHERE tenant_id = ?"
            " AND agent_id = ?",
            ("all" if visibility == "all" else "private",
             tenant_id, resource_key),
        )
        conn.commit()
    elif kind == "connector":
        conn.execute(
            "UPDATE connector_instances SET shared = ? WHERE tenant_id = ?"
            " AND instance_id = ?",
            (1 if visibility == "all" else 0, tenant_id, resource_key),
        )
        conn.commit()
    elif kind == "knowledge_base":
        conn.execute(
            "UPDATE knowledge_bases SET visibility = ? WHERE tenant_id = ?"
            " AND kb_id = ?",
            ("tenant" if visibility == "all" else "private",
             tenant_id, resource_key),
        )
        conn.commit()
    else:
        skills_service.update_pack(
            request.app.state.settings.workspace_dir,
            tenant_id=tenant_id, pack_id=resource_key,
            name=None, description=None,
            shared=visibility == "all",
        )


@router.get("/principals")
def list_principals(
    user: User = Depends(require_permission("settings:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Users and groups offered by the resource sharing picker."""
    return cast(dict[str, object], grants.principal_options(conn, user.tenant_id))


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
        "visibility": _current_visibility(
            request, conn, user.tenant_id, resource_type, resource_key,
        ),
        "items": grants.list_for_resource(
            conn, tenant_id=user.tenant_id, resource_type=resource_type,
            resource_key=resource_key,
        ),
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
    visibility = body.visibility
    user_ids = list(body.user_ids)
    group_ids = list(body.group_ids)
    if visibility == "groups" and not user_ids and not group_ids:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "principals", "reason": "required_for_groups"},
        )
    if visibility in ("owner", "all"):
        user_ids = []
        group_ids = []
    if visibility is not None:
        _set_visibility(
            request, conn, user.tenant_id,
            body.resource_type, body.resource_key, visibility,
        )
    items = grants.set_for_resource(
        conn, tenant_id=user.tenant_id,
        resource_type=body.resource_type, resource_key=body.resource_key,
        group_ids=group_ids, user_ids=user_ids, by=user.user_id,
    )
    return {
        "visibility": (
            visibility
            if visibility is not None
            else _current_visibility(
                request, conn, user.tenant_id,
                body.resource_type, body.resource_key,
            )
        ),
        "items": items,
    }

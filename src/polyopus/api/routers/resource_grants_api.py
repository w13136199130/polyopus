"""Principal-based read grants and visibility for shareable resources."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Literal, cast

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.agents import service as agents_service
from polyopus.domains.channels import service as channels_service
from polyopus.domains.connectors import service as connectors_service
from polyopus.domains.conversations import service as conversations_service
from polyopus.domains.identity import grants
from polyopus.domains.identity.service import User
from polyopus.domains.intake import access as source_access
from polyopus.domains.intake import schedule as schedule_service
from polyopus.domains.knowledge import service as knowledge_service
from polyopus.domains.skills import service as skills_service
from polyopus.domains.tickets import access as ticket_access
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
    expires_at: int | None = Field(
        default=None,
        validation_alias=AliasChoices("expiresAt", "expires_at"),
    )


class GrantRevokeBody(BaseModel):
    grant_ids: list[str] = Field(
        min_length=1, max_length=200,
        validation_alias=AliasChoices("grantIds", "grant_ids"),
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
    elif kind == "channel":
        channels_service.ensure_access(
            conn, tenant_id=user.tenant_id, channel_id=resource_key,
            user_id=user.user_id, write=write,
        )
    elif kind == "thread":
        conversations_service.ensure_access(
            conn, tenant_id=user.tenant_id, thread_id=resource_key,
            user_id=user.user_id, write=write,
        )
    elif kind == "ticket":
        ticket_access.check_access(
            conn, tenant_id=user.tenant_id, ticket_id=resource_key,
            user_id=user.user_id, is_admin="*" in user.permissions,
            mode="share" if write else "read",
        )
    elif kind == "source":
        source_access.ensure_access(
            conn, tenant_id=user.tenant_id, source_id=resource_key,
            user_id=user.user_id, write=write,
        )
    elif kind == "cron_job":
        schedule_service.ensure_job_access(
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
    elif kind in ("channel", "thread", "ticket", "source", "cron_job"):
        table, key_column = {
            "channel": ("channels", "channel_id"),
            "thread": ("threads", "thread_id"),
            "ticket": ("tickets", "ticket_id"),
            "source": ("sources", "source_id"),
            "cron_job": ("cron_jobs", "cron_job_id"),
        }[kind]
        row = conn.execute(
            f"SELECT visibility FROM {table}"
            f" WHERE tenant_id = ? AND {key_column} = ?",
            (tenant_id, resource_key),
        ).fetchone()
        mode = str(row["visibility"] or "owner") if row is not None else "owner"
        if mode in ("owner", "groups", "all"):
            return mode
        shared_all = False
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
    elif kind in ("channel", "thread", "ticket", "source", "cron_job"):
        table, key_column = {
            "channel": ("channels", "channel_id"),
            "thread": ("threads", "thread_id"),
            "ticket": ("tickets", "ticket_id"),
            "source": ("sources", "source_id"),
            "cron_job": ("cron_jobs", "cron_job_id"),
        }[kind]
        conn.execute(
            f"UPDATE {table} SET visibility = ? WHERE tenant_id = ?"
            f" AND {key_column} = ?",
            (visibility, tenant_id, resource_key),
        )
        conn.commit()
    else:
        skills_service.update_pack(
            request.app.state.settings.workspace_dir,
            tenant_id=tenant_id, pack_id=resource_key,
            name=None, description=None,
            shared=visibility == "all",
        )


def _resource_owner(
    request: Request,
    conn: Connection,
    tenant_id: str,
    resource_type: str,
    resource_key: str,
) -> str | None:
    kind = _check_type(resource_type)
    queries = {
        "agent": ("SELECT created_by FROM agents"
                  " WHERE tenant_id = ? AND agent_id = ? AND deleted_at IS NULL",
                  "created_by"),
        "connector": ("SELECT owner_id FROM connector_instances"
                      " WHERE tenant_id = ? AND instance_id = ?", "owner_id"),
        "knowledge_base": ("SELECT owner_id FROM knowledge_bases"
                           " WHERE tenant_id = ? AND kb_id = ?", "owner_id"),
        "channel": ("SELECT created_by FROM channels"
                    " WHERE tenant_id = ? AND channel_id = ?", "created_by"),
        "thread": ("SELECT owner_id FROM threads"
                   " WHERE tenant_id = ? AND thread_id = ?", "owner_id"),
        "ticket": ("SELECT owner_id FROM tickets"
                   " WHERE tenant_id = ? AND ticket_id = ?", "owner_id"),
        "source": ("SELECT created_by FROM sources"
                   " WHERE tenant_id = ? AND source_id = ?", "created_by"),
        "cron_job": ("SELECT created_by FROM cron_jobs"
                     " WHERE tenant_id = ? AND cron_job_id = ?", "created_by"),
    }
    if kind in queries:
        sql, column = queries[kind]
        row = conn.execute(sql, (tenant_id, resource_key)).fetchone()
        if row is None:
            return None
        value = row[column]
        return str(value) if value else None
    pack = skills_service.get_pack(
        request.app.state.settings.workspace_dir,
        tenant_id=tenant_id, pack_id=resource_key,
    )
    owner = str(pack.get("ownerId") or "")
    return owner or None


def _is_admin(user: User) -> bool:
    return "*" in user.permissions or "admin:write" in user.permissions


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
    expires_at = body.expires_at
    if visibility in ("owner", "all"):
        user_ids = []
        group_ids = []
        expires_at = None
    if visibility is not None:
        _set_visibility(
            request, conn, user.tenant_id,
            body.resource_type, body.resource_key, visibility,
        )
    items = grants.set_for_resource(
        conn, tenant_id=user.tenant_id,
        resource_type=body.resource_type, resource_key=body.resource_key,
        group_ids=group_ids, user_ids=user_ids, by=user.user_id,
        expires_at=expires_at,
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


@router.get("/access")
def get_resource_access(
    request: Request,
    resource_type: str = Query(alias="resourceType"),
    resource_key: str = Query(alias="resourceKey"),
    user: User = Depends(require_permission("settings:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Owner-facing access diagnostics: who can access and why."""
    _ensure_resource_access(
        request, conn, user, resource_type, resource_key, write=True,
    )
    visibility = _current_visibility(
        request, conn, user.tenant_id, resource_type, resource_key,
    )
    owner_id = _resource_owner(
        request, conn, user.tenant_id, resource_type, resource_key,
    )
    write_reasons: list[tuple[str, dict[str, object]]] = []
    if resource_type == "ticket":
        row = conn.execute(
            "SELECT assignee_id FROM tickets WHERE tenant_id = ? AND ticket_id = ?",
            (user.tenant_id, resource_key),
        ).fetchone()
        assignee = str(row["assignee_id"] or "") if row is not None else ""
        if assignee and assignee != owner_id:
            write_reasons.append((assignee, {"kind": "assignee"}))
    return grants.access_diagnostics(
        conn, tenant_id=user.tenant_id, resource_type=resource_type,
        resource_key=resource_key, owner_id=owner_id,
        visibility=visibility, write_reasons=write_reasons,
    )


@router.post("/revoke")
def revoke_resource_grants(
    body: GrantRevokeBody,
    request: Request,
    user: User = Depends(require_permission("settings:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Batch revoke grant ids. Owners revoke their resources; admins govern."""
    rows = grants.fetch_by_ids(conn, user.tenant_id, body.grant_ids)
    if not _is_admin(user):
        for row in rows:
            _ensure_resource_access(
                request, conn, user, str(row["resource_type"]),
                str(row["resource_key"]), write=True,
            )
    affected = sorted({
        (str(row["resource_type"]), str(row["resource_key"])) for row in rows
    })
    revoked = grants.revoke_by_ids(
        conn, tenant_id=user.tenant_id, grant_ids=body.grant_ids,
        by=user.user_id,
    )
    for kind, key in affected:
        remaining = conn.execute(
            "SELECT 1 FROM resource_grants WHERE tenant_id = ?"
            " AND resource_type = ? AND resource_key = ?"
            " AND permission = 'view' LIMIT 1",
            (user.tenant_id, kind, key),
        ).fetchone()
        if remaining is None and _current_visibility(
            request, conn, user.tenant_id, kind, key,
        ) == "groups":
            _set_visibility(
                request, conn, user.tenant_id, kind, key, "owner",
            )
    return {
        "revoked": len(revoked),
        "grantIds": [str(row["grant_id"]) for row in revoked],
    }

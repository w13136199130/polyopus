"""Role catalog (V1-04): builtin roles + custom role templates.

Builtin roles are materialized lazily and their permission sets are owned by
`rbac.BUILTIN`, so they cannot be edited or deleted here. Custom roles are
plain templates: changing one updates the effective permissions of its
members immediately (unlike Octop, which snapshots permissions per user).
"""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity import rbac
from polyopus.domains.identity.service import User

router = APIRouter(prefix="/roles", tags=["roles"])


class RoleCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=500)
    permissions: list[str] = Field(min_length=1)
    max_agents: int | None = Field(
        default=None, ge=0,
        validation_alias=AliasChoices("maxAgents", "max_agents"),
    )
    monthly_token_limit: int | None = Field(
        default=None, ge=0,
        validation_alias=AliasChoices("monthlyTokenLimit", "monthly_token_limit"),
    )
    allowed_backend_types: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "allowedBackendTypes", "allowed_backend_types",
        ),
    )
    storage_roots: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("storageRoots", "storage_roots"),
    )


class RoleUpdateBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=500)
    permissions: list[str] | None = Field(default=None, min_length=1)
    max_agents: int | None = Field(
        default=None, ge=0,
        validation_alias=AliasChoices("maxAgents", "max_agents"),
    )
    monthly_token_limit: int | None = Field(
        default=None, ge=0,
        validation_alias=AliasChoices("monthlyTokenLimit", "monthly_token_limit"),
    )
    allowed_backend_types: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "allowedBackendTypes", "allowed_backend_types",
        ),
    )
    storage_roots: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("storageRoots", "storage_roots"),
    )


@router.get("")
def list_roles(
    user: User = Depends(require_permission("role:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    rbac.ensure_builtin_roles(conn, user.tenant_id)
    rows = conn.execute(
        "SELECT r.*, (SELECT COUNT(DISTINCT ur.user_id) FROM user_roles ur "
        " JOIN users u ON u.user_id = ur.user_id "
        " WHERE ur.role_id = r.role_id AND u.deleted_at IS NULL) AS user_count "
        "FROM roles r WHERE r.tenant_id = ? ORDER BY r.id",
        (user.tenant_id,),
    ).fetchall()
    return {
        "items": [
            rbac.role_view(row, int(row["user_count"] or 0)) for row in rows
        ],
        "catalog": list(rbac.ALL_PERMISSIONS),
    }


@router.post("", status_code=201)
def create_role(
    body: RoleCreateBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return rbac.create_role(
        conn, tenant_id=user.tenant_id, name=body.name,
        description=body.description, permissions=body.permissions,
        max_agents=body.max_agents,
        monthly_token_limit=body.monthly_token_limit,
        allowed_backend_types=body.allowed_backend_types,
        storage_roots=body.storage_roots,
        by=user.user_id,
    )


@router.get("/{role_id}")
def get_role(
    role_id: str,
    user: User = Depends(require_permission("role:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return rbac.get_role(conn, tenant_id=user.tenant_id, role_id=role_id)


@router.patch("/{role_id}")
def update_role(
    role_id: str,
    body: RoleUpdateBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    policy: dict[str, object] = {}
    for field in (
        "max_agents", "monthly_token_limit",
        "allowed_backend_types", "storage_roots",
    ):
        if field in body.model_fields_set:
            policy[field] = getattr(body, field)
    return rbac.update_role(
        conn, tenant_id=user.tenant_id, role_id=role_id,
        name=body.name, description=body.description,
        permissions=body.permissions, by=user.user_id,
        **policy,
    )


@router.delete("/{role_id}")
def delete_role(
    role_id: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    rbac.delete_role(
        conn, tenant_id=user.tenant_id, role_id=role_id, by=user.user_id,
    )
    return {"roleId": role_id, "deleted": True}

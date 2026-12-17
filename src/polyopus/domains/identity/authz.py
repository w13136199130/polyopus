"""Lightweight authorization helpers (P0-04).

Keeps resource checks consistent without introducing an external policy
engine: tenant match first, then explicit admin, owner, shared/grants checks.
Callers should hide resource existence behind NOT_FOUND where the original
API does so.
"""

from __future__ import annotations

import sqlite3

from polyopus.domains.identity.service import User
from polyopus.platform.errors import AppError


def is_admin(user: User) -> bool:
    return bool(user.is_owner) or "*" in user.permissions


def require_tenant(user: User, tenant_id: str, *, field: str = "resource") -> None:
    if user.tenant_id != tenant_id:
        raise AppError("NOT_FOUND", details={"reason": field})


def require_owner_or_admin(
    user: User,
    *,
    owner_id: str,
    resource_type: str,
    resource_key: str,
    tenant_id: str | None = None,
    hide: bool = True,
) -> None:
    """Writes require owner or admin; mismatches fail closed."""
    if tenant_id is not None:
        require_tenant(user, tenant_id)
    if is_admin(user) or (owner_id and owner_id == user.user_id):
        return
    if hide:
        raise AppError(
            "NOT_FOUND", details={f"{resource_type}Id": resource_key}
        )
    raise AppError(
        "FORBIDDEN",
        details={"resourceType": resource_type, "resourceKey": resource_key},
    )


def require_read_access(
    conn: sqlite3.Connection | None,
    user: User,
    *,
    owner_id: str,
    resource_type: str,
    resource_key: str,
    shared: bool = False,
    tenant_id: str | None = None,
) -> None:
    if tenant_id is not None:
        require_tenant(user, tenant_id)
    if is_admin(user) or (owner_id and owner_id == user.user_id) or shared:
        return
    if conn is not None:
        from polyopus.domains.identity import grants as grant_service

        if grant_service.has_view(
            conn, tenant_id=user.tenant_id, resource_type=resource_type,
            resource_key=resource_key, user_id=user.user_id,
        ):
            return
    raise AppError("NOT_FOUND", details={f"{resource_type}Id": resource_key})


__all__ = [
    "is_admin",
    "require_owner_or_admin",
    "require_read_access",
    "require_tenant",
]

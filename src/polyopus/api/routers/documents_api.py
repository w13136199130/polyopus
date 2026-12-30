"""P1-11: unified document metadata and reference ACL."""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.documents import access as document_access
from polyopus.domains.identity.service import User

router = APIRouter(prefix="/documents", tags=["documents"])


@router.get("/{document_id}")
def get_document(
    document_id: str,
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return document_access.get_visible_document(
        conn,
        tenant_id=user.tenant_id,
        user_id=user.user_id,
        document_id=document_id,
    )


__all__ = ["router"]

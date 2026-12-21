"""Admin managed-secret rotation (LV1-03, OPS-005)."""

from __future__ import annotations

import time
from sqlite3 import Connection

from fastapi import APIRouter, Depends, Request
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.audit import service as audit
from polyopus.domains.identity.service import User
from polyopus.domains.secrets import service as secrets_service
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox
from polyopus.platform.security.keyring_rotation import rotate_database_secrets

router = APIRouter(prefix="/admin/secrets", tags=["admin"])

_KEYRING_IDS = frozenset({"all", "*", "keyring"})


class SecretRotateBody(BaseModel):
    new_value_cipher: str = Field(
        min_length=1,
        max_length=65536,
        validation_alias=AliasChoices("newValueCipher", "new_value_cipher"),
    )


@router.post("/{secret_id}/rotate")
def rotate_secret(
    secret_id: str,
    body: SecretRotateBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    keyring = secretbox.resolve_keyring(request.app.state.settings.secret_key)
    if secret_id in _KEYRING_IDS:
        report = rotate_database_secrets(
            conn, request.app.state.settings.secret_key,
        )
        audit.record(
            conn,
            action="secret.rotated",
            result="ok" if not report["errors"] else "error",
            tenant_id=user.tenant_id,
            actor_id=user.user_id,
            resource_type="secret",
            resource_id=secret_id,
            detail={
                "scope": "all",
                "activeKeyId": report["activeKeyId"],
                "activeKeyVersion": report["activeKeyVersion"],
                "scanned": report["scanned"],
                "rotated": report["rotated"],
                "skipped": report["skipped"],
                "errorCount": len(report["errors"]),
            },
            trace_id=getattr(request.state, "trace_id", None),
        )
        conn.commit()
        return {
            "id": secret_id,
            "name": "all-stored-secrets",
            "version": keyring.active.version,
            "rotatedAt": int(time.time()),
            "previousVersionKept": True,
        }

    try:
        result = secrets_service.rotate_secret(
            conn,
            tenant_id=user.tenant_id,
            secret_id=secret_id,
            new_value=body.new_value_cipher,
            secret_key=request.app.state.settings.secret_key,
        )
    except AppError as exc:
        audit.record(
            conn,
            action="secret.rotated",
            result="error",
            tenant_id=user.tenant_id,
            actor_id=user.user_id,
            resource_type="secret",
            resource_id=secret_id[:128],
            detail={"scope": "secret", "errorCode": exc.code},
            trace_id=getattr(request.state, "trace_id", None),
        )
        conn.commit()
        raise
    audit.record(
        conn,
        action="secret.rotated",
        result="ok",
        tenant_id=user.tenant_id,
        actor_id=user.user_id,
        resource_type="secret",
        resource_id=secret_id,
        detail={
            "scope": "secret",
            "version": result["version"],
            "previousVersionKept": result["previousVersionKept"],
            "activeKeyId": keyring.active.kid,
            "activeKeyVersion": keyring.active.version,
        },
        trace_id=getattr(request.state, "trace_id", None),
    )
    conn.commit()
    return result

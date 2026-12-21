"""Model catalog for the composer's model picker (prototype `模型` chip).

The engine resolves models settings-first (env provider wins over the DB),
so this endpoint mirrors that order instead of listing rows the runtime
would ignore. It never leaks provider credentials.
"""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends, Request

from polyopus.api.deps import get_db, require_permission
from polyopus.config import is_dev_env
from polyopus.domains.identity.service import User

router = APIRouter(tags=["models"])


@router.get("/models")
def list_models(
    request: Request,
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    env_model = (settings.model_name or "").strip()

    rows = conn.execute(
        """
        SELECT m.model_id, m.name, m.is_default, p.name AS provider, p.status
        FROM models m JOIN providers p ON p.provider_id = m.provider_id
        WHERE m.enabled = 1 AND p.enabled = 1 AND p.status != 'error'
          AND p.tenant_id = ?
        ORDER BY p.name, m.name
        """,
        (user.tenant_id,),
    ).fetchall()
    items = [
        {
            "modelId": str(row["model_id"]),
            "name": str(row["name"]),
            "provider": str(row["provider"]),
            "isDefault": bool(row["is_default"]),
            # `status != error` is what Registry accepts; unconfigured
            # providers still resolve, so mark them rather than hiding them.
            "configured": str(row["status"]) != "error",
        }
        for row in rows
    ]
    if items:
        preferred = next(
            (item for item in items if item.get("isDefault")),
            items[0],
        )
        return {
            "source": "registry",
            "defaultModel": preferred["name"],
            "items": items,
        }

    if settings.model_base_url:
        # Env vars are the fallback when the database has no usable provider.
        return {
            "source": "env",
            "defaultModel": env_model or "default",
            "items": [{
                "modelId": env_model or "default",
                "name": env_model or "环境默认模型",
                "provider": "env",
                "configured": bool(settings.model_api_key),
            }],
        }
    if settings.allow_fake_model and is_dev_env(settings.env):
        return {
            "source": "fake",
            "defaultModel": "fake",
            "items": [],
        }
    return {
        "source": "none",
        "defaultModel": "",
        "items": [],
    }

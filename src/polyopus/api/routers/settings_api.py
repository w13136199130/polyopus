"""Read-only instance settings for the settings page (V1-16)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from polyopus import __version__
from polyopus.api.deps import get_db, require_permission
from polyopus.config import is_dev_env
from polyopus.domains.identity.service import User

router = APIRouter(prefix="/admin/settings", tags=["admin"])


@router.get("")
def get_settings(
    request: Request,
    user: User = Depends(require_permission("settings:read")),
    conn: object = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    admin = "*" in user.permissions
    row = conn.execute(  # type: ignore[attr-defined]
        """
        SELECT m.name, p.api_key_enc
        FROM models m JOIN providers p ON p.provider_id = m.provider_id
        WHERE m.enabled = 1 AND p.enabled = 1 AND p.status != 'error'
          AND p.tenant_id = ?
        ORDER BY m.is_default DESC, m.id LIMIT 1
        """,
        (user.tenant_id,),
    ).fetchone()
    model_name = settings.model_name or None
    if row is not None:
        model_name = str(row["name"])
        model_source = "registry"
    elif settings.model_base_url:
        model_source = "env"
    elif settings.allow_fake_model and is_dev_env(settings.env):
        model_source = "fake"
    else:
        model_source = "none"
    model_configured = model_source == "registry" or (
        model_source == "env"
        and bool(settings.model_base_url and settings.model_api_key)
    )
    payload: dict[str, object] = {
        "environment": settings.env,
        "version": __version__,
        "modelName": model_name,
        "modelConfigured": model_configured,
        "modelSource": model_source,
        "readOnly": True,
    }
    if admin:
        payload.update({
            "dataDir": str(settings.data_dir),
            "workspaceDir": str(settings.workspace_dir),
            "publicBaseUrl": settings.public_base_url,
            "auditRetentionDays": settings.audit_retention_days,
            "dailyCostBudgetMicros": settings.daily_cost_budget_micros,
        })
    else:
        # Members may see model/version, not instance paths or budgets.
        payload.update({
            "dataDir": None,
            "workspaceDir": None,
            "publicBaseUrl": None,
            "auditRetentionDays": None,
            "dailyCostBudgetMicros": None,
        })
    return payload

"""Read-only instance settings for the settings page (V1-16)."""

from __future__ import annotations

from sqlite3 import Connection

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
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    admin = "*" in user.permissions
    row = conn.execute(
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
        from polyopus.config import deployment_diagnostics
        from polyopus.domains.knowledge import retrieval as knowledge_retrieval
        from polyopus.domains.memory import service as memory_service

        payload.update({
            "dataDir": str(settings.data_dir),
            "workspaceDir": str(settings.workspace_dir),
            "publicBaseUrl": settings.public_base_url,
            "auditRetentionDays": settings.audit_retention_days,
            "dailyCostBudgetMicros": settings.daily_cost_budget_micros,
            "deployment": deployment_diagnostics(settings),
        })
        try:
            memory_caps = memory_service.retrieval_capabilities(
                conn, tenant_id=user.tenant_id,
            )
            knowledge_caps = knowledge_retrieval.retrieval_capabilities(
                conn, tenant_id=user.tenant_id, settings=settings,
            )
            quality = memory_service.quality_metrics(conn, user.tenant_id)
            payload["retrieval"] = {
                "memory": {
                    "mode": memory_caps.get("mode"),
                    "label": memory_caps.get("label"),
                    "description": memory_caps.get("description"),
                    "scoring": memory_caps.get("scoring"),
                    "rerank": memory_caps.get("rerank"),
                },
                "knowledge": {
                    "defaultMode": knowledge_caps.get("defaultMode"),
                    "modes": knowledge_caps.get("modes"),
                    "embeddingConfigured": knowledge_caps.get(
                        "embeddingConfigured",
                    ),
                    "embeddingStrategy": knowledge_caps.get(
                        "embeddingStrategy",
                    ),
                    "embeddingSemantic": knowledge_caps.get(
                        "embeddingSemantic",
                    ),
                    "vectorBackend": knowledge_caps.get("vectorBackend"),
                    "rerank": knowledge_caps.get("rerank"),
                    "ocr": knowledge_caps.get("ocr"),
                },
            }
            payload["memoryQuality"] = {
                "total": quality.get("total"),
                "active": quality.get("active"),
                "conflictCount": quality.get("conflictCount"),
                "conflictRate": quality.get("conflictRate"),
                "staleCount": quality.get("staleCount"),
                "staleRate": quality.get("staleRate"),
                "pollutionCount": quality.get("pollutionCount"),
                "pollutionRate": quality.get("pollutionRate"),
                "probe": quality.get("probe"),
                "probeVersion": quality.get("probeVersion"),
            }
        except Exception:  # noqa: BLE001 - diagnostics must not fail settings
            payload["retrieval"] = None
            payload["memoryQuality"] = None
    else:
        # Members may see model/version, not instance paths or budgets.
        payload.update({
            "dataDir": None,
            "workspaceDir": None,
            "publicBaseUrl": None,
            "auditRetentionDays": None,
            "dailyCostBudgetMicros": None,
            "deployment": None,
            "retrieval": None,
            "memoryQuality": None,
        })
    return payload

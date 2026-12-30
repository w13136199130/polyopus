"""Admin provider/model endpoints (model config page)."""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends, Request
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.config import is_dev_env
from polyopus.domains.identity.service import User
from polyopus.domains.models import service

router = APIRouter(prefix="/admin/providers", tags=["admin"])


class ProviderBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    base_url: str = Field(
        min_length=1, max_length=500,
        validation_alias=AliasChoices("baseUrl", "base_url"),
    )
    api_key: str = Field(
        default="", max_length=500,
        validation_alias=AliasChoices("apiKey", "api_key"),
    )
    models: list[str] = Field(default_factory=list)
    disabled_models: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("disabledModels", "disabled_models"),
    )
    note: str = Field(default="", max_length=500)
    default_model: str | None = Field(
        default=None, max_length=200,
        validation_alias=AliasChoices("defaultModel", "default_model"),
    )
    fallback_chain: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices(
            "fallbackChain", "fallback_chain", "fallbackProviderIds",
        ),
    )
    rate_limit_per_minute: int = Field(
        default=0, ge=0,
        validation_alias=AliasChoices(
            "rateLimitPerMinute", "rate_limit_per_minute",
        ),
    )
    max_concurrency: int = Field(
        default=0, ge=0,
        validation_alias=AliasChoices("maxConcurrency", "max_concurrency"),
    )


class ProviderPatchBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    base_url: str | None = Field(
        default=None, min_length=1, max_length=500,
        validation_alias=AliasChoices("baseUrl", "base_url"),
    )
    api_key: str | None = Field(
        default=None, max_length=500,
        validation_alias=AliasChoices("apiKey", "api_key"),
    )
    models: list[str] | None = None
    disabled_models: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices("disabledModels", "disabled_models"),
    )
    status: str | None = None
    enabled: bool | None = None
    note: str | None = Field(default=None, max_length=500)
    default_model: str | None = Field(
        default=None, max_length=200,
        validation_alias=AliasChoices("defaultModel", "default_model"),
    )
    clear_api_key: bool = Field(
        default=False,
        validation_alias=AliasChoices("clearApiKey", "clear_api_key"),
    )
    fallback_chain: list[str] | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "fallbackChain", "fallback_chain", "fallbackProviderIds",
        ),
    )
    rate_limit_per_minute: int | None = Field(
        default=None, ge=0,
        validation_alias=AliasChoices(
            "rateLimitPerMinute", "rate_limit_per_minute",
        ),
    )
    max_concurrency: int | None = Field(
        default=None, ge=0,
        validation_alias=AliasChoices("maxConcurrency", "max_concurrency"),
    )


class ProviderProbeBody(BaseModel):
    provider_id: str | None = Field(
        default=None, validation_alias=AliasChoices("providerId", "provider_id"),
    )
    base_url: str | None = Field(
        default=None, max_length=500,
        validation_alias=AliasChoices("baseUrl", "base_url"),
    )
    api_key: str | None = Field(
        default=None, max_length=500,
        validation_alias=AliasChoices("apiKey", "api_key"),
    )
    model: str | None = Field(default=None, max_length=200)


class ProviderFetchModelsBody(BaseModel):
    provider_id: str | None = Field(
        default=None, validation_alias=AliasChoices("providerId", "provider_id"),
    )
    base_url: str | None = Field(
        default=None, max_length=500,
        validation_alias=AliasChoices("baseUrl", "base_url"),
    )
    api_key: str | None = Field(
        default=None, max_length=500,
        validation_alias=AliasChoices("apiKey", "api_key"),
    )


class ModelPatchBody(BaseModel):
    enabled: bool | None = None
    is_default: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("isDefault", "is_default"),
    )
    display_name: str | None = Field(
        default=None, max_length=200,
        validation_alias=AliasChoices("displayName", "display_name"),
    )
    caps: dict[str, object] | None = None


class ModelsEnabledBody(BaseModel):
    enabled: bool


def _secret(request: Request) -> str:
    return str(request.app.state.settings.secret_key)


@router.get("")
def list_providers(
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    env_configured = bool(settings.model_base_url)
    items = service.list_providers(conn, user.tenant_id)
    db_usable = any(
        row["enabled"] and row["status"] != "error"
        and any(model["enabled"] for model in row["models"])
        for row in items
    )
    if db_usable and env_configured:
        note = "已配置数据库供应商，优先于环境变量 provider 生效"
    elif env_configured:
        note = "环境变量 provider 作为兜底生效；配置并启用数据库供应商后将优先使用"
    elif db_usable:
        note = "数据库 provider 生效"
    elif settings.allow_fake_model and is_dev_env(settings.env):
        note = "未配置任何 provider；当前使用 FakeModel 模拟输出（仅开发/测试）"
    else:
        note = "未配置可用 provider；调用模型会返回 MODEL_NOT_CONFIGURED"
    from polyopus.kernel.models.health import health_snapshot

    snapshot = health_snapshot()
    for item in items:
        provider_id = str(item.get("providerId") or "")
        item["health"] = snapshot.get(provider_id) or {
            "providerId": provider_id,
            "state": "healthy",
        }
    return {
        "env": {
            "configured": env_configured,
            "active": env_configured and not db_usable,
            "modelName": settings.model_name or None,
            "baseUrl": settings.model_base_url or None,
            "note": note,
        },
        "items": items,
    }


@router.post("", status_code=201)
def create_provider(
    body: ProviderBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.create_provider(
        conn, tenant_id=user.tenant_id, name=body.name,
        base_url=body.base_url, api_key=body.api_key, models=body.models,
        disabled_models=body.disabled_models,
        note=body.note, default_model=body.default_model,
        fallback_chain=body.fallback_chain,
        rate_limit_per_minute=body.rate_limit_per_minute,
        max_concurrency=body.max_concurrency,
        secret_key=_secret(request),
    )


@router.patch("/{provider_id}")
def update_provider(
    provider_id: str,
    body: ProviderPatchBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.update_provider(
        conn, tenant_id=user.tenant_id, provider_id=provider_id,
        name=body.name, base_url=body.base_url, api_key=body.api_key,
        models=body.models, disabled_models=body.disabled_models,
        status=body.status, enabled=body.enabled,
        note=body.note, default_model=body.default_model,
        update_default_model="default_model" in body.model_fields_set,
        clear_api_key=body.clear_api_key,
        fallback_chain=body.fallback_chain,
        rate_limit_per_minute=body.rate_limit_per_minute,
        max_concurrency=body.max_concurrency,
        secret_key=_secret(request),
    )


@router.patch("/{provider_id}/models")
def set_models_enabled(
    provider_id: str,
    body: ModelsEnabledBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.set_models_enabled(
        conn, tenant_id=user.tenant_id, provider_id=provider_id,
        enabled=body.enabled,
    )


@router.patch("/{provider_id}/models/{model_id}")
def update_model(
    provider_id: str,
    model_id: str,
    body: ModelPatchBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.update_model(
        conn, tenant_id=user.tenant_id, provider_id=provider_id,
        model_id=model_id, enabled=body.enabled,
        is_default=body.is_default,
        display_name=body.display_name,
        update_display_name="display_name" in body.model_fields_set,
        caps=body.caps,
        updated_by=user.user_id,
    )


@router.post("/probe")
def probe_config(
    body: ProviderProbeBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.probe_config(
        conn, tenant_id=user.tenant_id, provider_id=body.provider_id,
        base_url=body.base_url, api_key=body.api_key, model=body.model,
    )


@router.post("/fetch-models")
def fetch_models(
    body: ProviderFetchModelsBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.fetch_models_config(
        conn, tenant_id=user.tenant_id, provider_id=body.provider_id,
        base_url=body.base_url, api_key=body.api_key,
    )


@router.delete("/{provider_id}")
def delete_provider(
    provider_id: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.delete_provider(
        conn, tenant_id=user.tenant_id, provider_id=provider_id
    )
    return {"ok": True, "providerId": provider_id}


@router.post("/{provider_id}/reveal-key")
def reveal_api_key(
    provider_id: str,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.reveal_api_key(
        conn, tenant_id=user.tenant_id, provider_id=provider_id,
        secret_key=_secret(request),
    )


@router.post("/{provider_id}/probe")
def probe_provider(
    provider_id: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.probe_provider(
        conn, tenant_id=user.tenant_id, provider_id=provider_id
    )


@router.post("/{provider_id}/models/{model_id}/probe")
def probe_model(
    provider_id: str,
    model_id: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.probe_model(
        conn, tenant_id=user.tenant_id, provider_id=provider_id, model_id=model_id
    )

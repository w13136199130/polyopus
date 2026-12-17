"""Admin model-family services: embedding / generation / voice / decision / search."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.models import families

router = APIRouter(prefix="/admin/model-services", tags=["admin"])


class ServiceCreateBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=120)
    kind: str = Field(default="custom", max_length=64)
    base_url: str = Field(
        default="", max_length=500,
        validation_alias=AliasChoices("baseUrl", "base_url"),
    )
    api_key: str = Field(
        default="", max_length=500,
        validation_alias=AliasChoices("apiKey", "api_key"),
    )
    config: dict[str, Any] = Field(default_factory=dict)


class ServiceUpdateBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str | None = Field(default=None, max_length=120)
    base_url: str | None = Field(
        default=None, max_length=500,
        validation_alias=AliasChoices("baseUrl", "base_url"),
    )
    api_key: str | None = Field(
        default=None, max_length=500,
        validation_alias=AliasChoices("apiKey", "api_key"),
    )
    config: dict[str, Any] | None = None
    enabled: bool | None = None
    clear_api_key: bool = Field(
        default=False,
        validation_alias=AliasChoices("clearApiKey", "clear_api_key"),
    )


class ServiceTestBody(BaseModel):
    model: str | None = None
    capability: str | None = None
    input: str = Field(default="ping", max_length=500)


class FetchModelsBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    service_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("serviceId", "service_id"),
    )
    base_url: str | None = Field(
        default=None, max_length=500,
        validation_alias=AliasChoices("baseUrl", "base_url"),
    )
    api_key: str | None = Field(
        default=None, max_length=500,
        validation_alias=AliasChoices("apiKey", "api_key"),
    )


class SettingsBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    enabled: bool | None = None
    default_service_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("defaultServiceId", "default_service_id"),
    )
    config: dict[str, Any] | None = None


def _secret(request: Request) -> str:
    return str(request.app.state.settings.secret_key)


@router.get("/{family}")
def list_services(
    family: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return families.list_services(conn, user.tenant_id, family)


@router.post("/fetch-models")
def fetch_models(
    body: FetchModelsBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return families.fetch_models(
        conn, tenant_id=user.tenant_id, service_id=body.service_id,
        base_url=body.base_url, api_key=body.api_key,
        secret_key=_secret(request),
    )


@router.post("/{family}", status_code=201)
def create_service(
    family: str,
    body: ServiceCreateBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return families.create_service(
        conn, tenant_id=user.tenant_id, family=family, name=body.name,
        kind=body.kind, base_url=body.base_url, api_key=body.api_key,
        config=body.config, secret_key=_secret(request),
    )


@router.put("/{family}/settings")
def save_settings(
    family: str,
    body: SettingsBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    saved = families.save_settings(
        conn, tenant_id=user.tenant_id, family=family,
        enabled=body.enabled,
        default_service_id=body.default_service_id,
        update_default="default_service_id" in body.model_fields_set,
        config=body.config,
        actor_id=user.user_id,
    )
    return {"family": family, "settings": saved}


@router.patch("/{service_id}")
def update_service(
    service_id: str,
    body: ServiceUpdateBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return families.update_service(
        conn, tenant_id=user.tenant_id, service_id=service_id,
        name=body.name, base_url=body.base_url, api_key=body.api_key,
        config=body.config, enabled=body.enabled,
        clear_api_key=body.clear_api_key,
        secret_key=_secret(request),
    )


@router.post("/{service_id}/reveal-key")
def reveal_api_key(
    service_id: str,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return families.reveal_api_key(
        conn, tenant_id=user.tenant_id, service_id=service_id,
        secret_key=_secret(request),
    )


@router.post("/{service_id}/test")
def test_service(
    service_id: str,
    body: ServiceTestBody,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    from polyopus.domains.models import runtime

    return runtime.test_service(
        conn, tenant_id=user.tenant_id, service_id=service_id,
        model=body.model, capability=body.capability, input_text=body.input,
    )


@router.delete("/{service_id}")
def delete_service(
    service_id: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    families.delete_service(
        conn, tenant_id=user.tenant_id, service_id=service_id,
    )
    return {"serviceId": service_id, "deleted": True}

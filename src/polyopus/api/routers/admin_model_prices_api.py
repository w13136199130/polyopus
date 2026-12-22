"""Admin model price table (LV2-05 / price governance)."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.audit import service as audit
from polyopus.domains.identity.service import User
from polyopus.domains.models import service as model_service
from polyopus.domains.usage import service as usage
from polyopus.platform.errors import AppError

router = APIRouter(prefix="/admin/model-prices", tags=["admin"])


class ModelPriceUpsertBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    model: str = Field(min_length=1, max_length=200)
    currency: Literal["CNY", "USD"] = "CNY"
    input_per_mtok: float = Field(
        ge=0,
        validation_alias=AliasChoices("inputPerMtok", "input_per_mtok"),
    )
    output_per_mtok: float = Field(
        ge=0,
        validation_alias=AliasChoices("outputPerMtok", "output_per_mtok"),
    )
    cached_per_mtok: float = Field(
        default=0.0, ge=0,
        validation_alias=AliasChoices("cachedPerMtok", "cached_per_mtok"),
    )
    effective_from: int | None = Field(
        default=None, ge=0,
        validation_alias=AliasChoices("effectiveFrom", "effective_from"),
    )


@router.get("")
def list_model_prices(
    currency: str | None = Query(default=None, pattern="^(CNY|USD)$"),
    model: str | None = Query(default=None, max_length=200),
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    rows = usage.list_prices(conn, currency=currency, model=model)
    return {"items": [model_service.model_price_view(row) for row in rows]}


@router.put("")
def upsert_model_price(
    body: ModelPriceUpsertBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    clean_model = body.model.strip()
    if not clean_model:
        raise AppError("VALIDATION_FAILED", details={"field": "model"})
    version = usage.upsert_price(
        conn,
        model=clean_model,
        currency=body.currency,
        input_per_mtok=float(body.input_per_mtok),
        output_per_mtok=float(body.output_per_mtok),
        cached_per_mtok=float(body.cached_per_mtok),
        effective_from=body.effective_from,
    )
    row = usage.price_for(conn, clean_model)
    assert row is not None
    audit.record(
        conn,
        action="model.price_upsert",
        result="ok",
        tenant_id=user.tenant_id,
        actor_id=user.user_id,
        resource_type="model_price",
        resource_id=clean_model,
        detail={
            "model": clean_model,
            "currency": body.currency,
            "version": version,
            "inputPerMtok": float(body.input_per_mtok),
            "outputPerMtok": float(body.output_per_mtok),
            "cachedPerMtok": float(body.cached_per_mtok),
        },
        trace_id=getattr(request.state, "trace_id", None),
    )
    conn.commit()
    return model_service.model_price_view(row)

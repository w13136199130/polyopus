"""Proactive care endpoints: settings, delivery log and a manual trigger."""

from __future__ import annotations

from sqlite3 import Connection

from fastapi import APIRouter, Depends, Query
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.proactive import service

router = APIRouter(prefix="/proactive", tags=["proactive"])


class ProactiveSettingsBody(BaseModel):
    enabled: bool = False
    schedule_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("scheduleEnabled", "schedule_enabled"),
    )
    daily_time: str = Field(
        default="09:00",
        validation_alias=AliasChoices("dailyTime", "daily_time"),
    )
    idle_hours: int = Field(
        default=0,
        validation_alias=AliasChoices("idleHours", "idle_hours"),
    )
    emotion_trigger: bool = Field(
        default=True,
        validation_alias=AliasChoices("emotionTrigger", "emotion_trigger"),
    )
    conversation_trigger: bool = Field(
        default=True,
        validation_alias=AliasChoices(
            "conversationTrigger", "conversation_trigger",
        ),
    )
    cooldown_hours: int = Field(
        default=4,
        validation_alias=AliasChoices("cooldownHours", "cooldown_hours"),
    )
    model_enabled: bool = Field(
        default=True,
        validation_alias=AliasChoices("modelEnabled", "model_enabled"),
    )
    agent_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("agentId", "agent_id"),
    )


class ProactiveRunBody(BaseModel):
    agent_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("agentId", "agent_id"),
    )


@router.get("/settings")
def get_settings(
    agent_id: str | None = Query(default=None, alias="agentId"),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.get_settings(
        conn, user.tenant_id, user.user_id, agent_id or "",
    )


@router.put("/settings")
def set_settings(
    body: ProactiveSettingsBody,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.set_settings(
        conn, user.tenant_id, user.user_id,
        enabled=body.enabled,
        schedule_enabled=body.schedule_enabled,
        daily_time=body.daily_time,
        idle_hours=body.idle_hours,
        emotion_trigger=body.emotion_trigger,
        conversation_trigger=body.conversation_trigger,
        cooldown_hours=body.cooldown_hours,
        model_enabled=body.model_enabled,
        agent_id=body.agent_id or "",
    )


@router.get("/events")
def list_events(
    agent_id: str | None = Query(default=None, alias="agentId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": service.list_events(
            conn, user.tenant_id, user.user_id,
            agent_id=agent_id or "", limit=limit, offset=offset,
        ),
    }


@router.post("/run")
def run_now(
    body: ProactiveRunBody | None = None,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.manual_run(
        conn, user.tenant_id, user.user_id,
        agent_id=(body.agent_id if body else None) or "",
    )

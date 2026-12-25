"""Composer helpers: slash command registry and text assistance (G-CHAT-01/02)."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.conversations import slash as slash_service
from polyopus.domains.conversations import text_assist as text_assist_service
from polyopus.domains.identity.service import User

router = APIRouter(tags=["chat"])


@router.get("/slash/commands")
def list_slash_commands(
    request: Request,
    locale: str | None = Query(default=None),
    _user: User = Depends(require_permission("chat:read")),
) -> dict[str, object]:
    """Available composer commands; the UI builds its menu and help from this."""
    requested = locale or request.headers.get("Accept-Language")
    return slash_service.slash_command_list(requested)


class TextAssistRequest(BaseModel):
    text: str = Field(min_length=1, max_length=text_assist_service.MAX_TEXT_CHARS)
    action: Literal["polish", "shorten", "expand", "formal", "casual"] = "polish"
    locale: str | None = None


@router.post("/text-assist")
async def text_assist(
    body: TextAssistRequest,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Rewrite the composer draft with the configured model."""
    return await text_assist_service.assist(
        conn, tenant_id=user.tenant_id, text=body.text,
        action=body.action, locale=body.locale,
    )

"""Runtime endpoints backed by configured model-family services."""

from __future__ import annotations

import base64
import binascii
from sqlite3 import Connection

from fastapi import APIRouter, Depends
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.models import runtime
from polyopus.platform.errors import AppError

router = APIRouter(tags=["models"])


class SearchWebBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    query: str = Field(min_length=1, max_length=1000)
    max_results: int = Field(
        default=5, ge=1, le=20,
        validation_alias=AliasChoices("maxResults", "max_results"),
    )


class TranscribeBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    audio_base64: str = Field(
        min_length=1,
        validation_alias=AliasChoices("audioBase64", "audio_base64"),
    )
    filename: str = "audio.webm"
    content_type: str = Field(
        default="audio/webm",
        validation_alias=AliasChoices("contentType", "content_type"),
    )
    model: str | None = None


class SpeechBody(BaseModel):
    text: str = Field(min_length=1, max_length=10000)
    voice: str | None = None
    model: str | None = None


class MediaBody(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)
    model: str | None = None
    size: str | None = None
    count: int = Field(default=1, ge=1, le=4)


class DecisionItem(BaseModel):
    id: str = Field(min_length=1, max_length=200)
    name: str = ""
    description: str = ""


class DecisionScoreBody(BaseModel):
    query: str = ""
    items: list[DecisionItem] = Field(default_factory=list)
    service_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("serviceId", "service_id"),
    )


@router.post("/search/web")
def search_web(
    body: SearchWebBody,
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return runtime.web_search(
        conn, user.tenant_id, body.query, max_results=body.max_results,
    )


@router.post("/voice/transcribe")
def transcribe(
    body: TranscribeBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    try:
        audio = base64.b64decode(body.audio_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "audioBase64", "reason": "invalid base64"},
        ) from exc
    return runtime.transcribe_audio(
        conn, user.tenant_id, audio,
        filename=body.filename, content_type=body.content_type, model=body.model,
    )


@router.post("/voice/speech")
def speech(
    body: SpeechBody,
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return runtime.synthesize_speech(
        conn, user.tenant_id, body.text, voice=body.voice, model=body.model,
    )


@router.post("/generation/image")
def generation_image(
    body: MediaBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return runtime.generate_media(
        conn, user.tenant_id, "image", body.prompt,
        model=body.model, size=body.size, count=body.count,
    )


@router.post("/generation/video")
def generation_video(
    body: MediaBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return runtime.generate_media(
        conn, user.tenant_id, "video", body.prompt,
        model=body.model, size=body.size, count=body.count,
    )


@router.post("/decision/score")
def decision_score(
    body: DecisionScoreBody,
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    diagnostics: dict[str, object] = {}
    scores = runtime.decision_scores(
        conn, user.tenant_id,
        [
            {"id": item.id, "name": item.name, "description": item.description}
            for item in body.items
        ],
        query=body.query, service_id=body.service_id,
        diagnostics=diagnostics,
    )
    return {
        "enabled": scores is not None,
        "scores": scores or {},
        "degraded": bool(diagnostics.get("degraded", False)),
        "degradedReason": diagnostics.get("degradedReason"),
        "provider": diagnostics.get("provider"),
        "serviceId": diagnostics.get("serviceId"),
        "model": diagnostics.get("model"),
        "mode": diagnostics.get("mode"),
    }

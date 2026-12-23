"""Memory endpoints (MEM-004..008): personalization list, correction, export."""

from __future__ import annotations

from sqlite3 import Connection
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.memory import api as service
from polyopus.domains.memory import extraction_jobs
from polyopus.domains.memory import extractor as memory_extractor
from polyopus.domains.memory import service as memory_service
from polyopus.domains.memory import topics as topic_service
from polyopus.platform.errors import AppError

router = APIRouter(prefix="/memories", tags=["memory"])

MemoryKind = Literal["fact", "preference", "episode", "profile", "skill"]
MemoryStatus = Literal["active", "retired", "pending_review"]


class MemoryCreateBody(BaseModel):
    kind: MemoryKind
    text: str = Field(min_length=1, max_length=2000)
    confidence: float = Field(default=1.0, ge=0, le=1)
    evidence: dict[str, object] | None = None
    agent_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("agentId", "agent_id"),
    )


class MemoryPatchBody(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=2000)
    status: MemoryStatus | None = None
    reason: str | None = None


class MemoryPauseBody(BaseModel):
    paused: bool
    until: str | None = None


class EmotionCreateBody(BaseModel):
    mood: str = Field(min_length=1, max_length=32)
    note: str = Field(min_length=1, max_length=2000)
    agent_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("agentId", "agent_id"),
    )


class MemorySettingsBody(BaseModel):
    enabled: bool = True
    capture_mode: Literal["turn_end", "idle", "interval"] = Field(
        default="turn_end",
        validation_alias=AliasChoices("captureMode", "capture_mode"),
    )
    idle_minutes: int = Field(
        default=15,
        validation_alias=AliasChoices("idleMinutes", "idle_minutes"),
    )
    interval_minutes: int = Field(
        default=60,
        validation_alias=AliasChoices("intervalMinutes", "interval_minutes"),
    )
    extractor_model: str = Field(
        default="",
        validation_alias=AliasChoices("extractorModel", "extractor_model"),
    )
    agent_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("agentId", "agent_id"),
    )


class ConflictResolveBody(BaseModel):
    keep: Literal["new", "old"]


class TopicRebuildBody(BaseModel):
    agent_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("agentId", "agent_id"),
    )


class TopicPatchBody(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=80)
    summary: str | None = Field(default=None, max_length=500)


@router.get("")
def list_memories(
    kind: MemoryKind | None = Query(default=None),
    status: MemoryStatus | None = Query(default=None),
    source: str | None = Query(default=None),
    agent_id: str | None = Query(default=None, alias="agentId"),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    items, next_cursor = service.list_atoms(
        conn, user.tenant_id, kind=kind, status=status, source=source,
        agent_id=agent_id, owner_id=user.user_id, cursor=cursor, limit=limit,
    )
    return {"items": items, "nextCursor": next_cursor}


@router.post("", status_code=201)
def create_memory(
    body: MemoryCreateBody,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.create_atom(
        conn, user.tenant_id, kind=body.kind, text=body.text,
        confidence=body.confidence, evidence=body.evidence,
        agent_id=body.agent_id or "*", owner_id=user.user_id, by=user.user_id,
    )


@router.get("/search")
def search_memories(
    q: str = Query(min_length=1),
    agent_id: str | None = Query(default=None, alias="agentId"),
    limit: int = Query(default=20, ge=1, le=50),
    rerank: bool | None = Query(default=None),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    result = service.search_atoms_with_meta(
        conn, user.tenant_id, q, agent_id=agent_id,
        owner_id=user.user_id, limit=limit, rerank=rerank,
    )
    return {
        "query": q,
        "retrieval": memory_service.retrieval_capabilities(
            conn, tenant_id=user.tenant_id,
        ),
        "rerank": result["rerank"],
        "items": result["items"],
    }


@router.get("/export")
def export_memories(
    format: Literal["jsonl", "json"] = Query(default="json"),
    user: User = Depends(require_permission("memory:export")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {"format": format, "items": service.export_atoms(conn, user.tenant_id, owner_id=user.user_id)}


@router.get("/pause")
def get_pause(
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.pause_state(conn, user.user_id)


@router.post("/pause")
def pause_memory(
    body: MemoryPauseBody,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.set_pause(
        conn, user.user_id, paused=body.paused, until=body.until,
    )


@router.get("/summary")
def memory_summary(
    agent_id: str | None = Query(default=None, alias="agentId"),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    summary = service.summary(
        conn, user.tenant_id, agent_id=agent_id, owner_id=user.user_id,
    )
    summary["retrieval"] = memory_service.retrieval_capabilities(
        conn, tenant_id=user.tenant_id,
    )
    return summary


@router.get("/events")
def memory_events(
    agent_id: str | None = Query(default=None, alias="agentId"),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": service.list_events(
            conn, user.tenant_id, agent_id=agent_id, owner_id=user.user_id,
            limit=limit, offset=offset,
        )
    }


@router.get("/emotions")
def list_emotions(
    agent_id: str | None = Query(default=None, alias="agentId"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": service.list_emotions(
            conn, user.tenant_id, user.user_id, agent_id=agent_id,
            limit=limit, offset=offset,
        )
    }


@router.post("/emotions", status_code=201)
def create_emotion(
    body: EmotionCreateBody,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.create_emotion(
        conn, user.tenant_id, user.user_id,
        mood=body.mood, note=body.note, agent_id=body.agent_id,
    )


@router.delete("/emotions/{entry_id}")
def delete_emotion(
    entry_id: str,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if not service.delete_emotion(
        conn, user.tenant_id, user.user_id, entry_id,
    ):
        raise AppError("MEMORY_NOT_FOUND", details={"entryId": entry_id})
    return {"ok": True, "entryId": entry_id}


@router.get("/settings")
def get_memory_settings(
    agent_id: str | None = Query(default=None, alias="agentId"),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.get_settings(
        conn, user.tenant_id, user.user_id, agent_id or "",
    )


@router.put("/settings")
def set_memory_settings(
    body: MemorySettingsBody,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.set_settings(
        conn, user.tenant_id, user.user_id,
        enabled=body.enabled,
        capture_mode=body.capture_mode,
        idle_minutes=body.idle_minutes,
        interval_minutes=body.interval_minutes,
        extractor_model=body.extractor_model,
        agent_id=body.agent_id or "",
    )


@router.get("/topics")
def list_memory_topics(
    agent_id: str | None = Query(default=None, alias="agentId"),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": topic_service.list_topics(
            conn, user.tenant_id, owner_id=user.user_id, agent_id=agent_id,
            limit=limit, offset=offset,
        ),
    }


@router.post("/topics/rebuild")
def rebuild_memory_topics(
    body: TopicRebuildBody | None = None,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": topic_service.rebuild_topics(
            conn, user.tenant_id, owner_id=user.user_id,
            agent_id=(body.agent_id if body else None),
        ),
    }


@router.patch("/topics/{topic_id}")
def update_memory_topic(
    topic_id: str,
    body: TopicPatchBody,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    topic = topic_service.update_topic(
        conn, user.tenant_id, topic_id, owner_id=user.user_id,
        title=body.title, summary=body.summary,
    )
    if topic is None:
        raise AppError("MEMORY_NOT_FOUND", details={"topicId": topic_id})
    return topic


@router.delete("/topics/{topic_id}")
def delete_memory_topic(
    topic_id: str,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if not topic_service.delete_topic(
        conn, user.tenant_id, topic_id, owner_id=user.user_id,
    ):
        raise AppError("MEMORY_NOT_FOUND", details={"topicId": topic_id})
    return {"ok": True, "topicId": topic_id}


@router.get("/extraction-jobs")
def list_extraction_jobs(
    status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if status is not None and status not in extraction_jobs.STATUSES:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "status", "allowed": list(extraction_jobs.STATUSES)},
        )
    return {
        "items": extraction_jobs.list_jobs(
            conn, user.tenant_id, owner_id=user.user_id,
            status=status, limit=limit,
        ),
        "stats": extraction_jobs.stats(
            conn, user.tenant_id, owner_id=user.user_id,
        ),
    }


@router.post("/extraction-jobs/{job_id}/retry")
async def retry_extraction_job(
    job_id: str,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return await memory_extractor.retry_extraction_job(
        conn, user.tenant_id, job_id, owner_id=user.user_id,
    )


@router.get("/{memory_id}")
def get_memory(
    memory_id: str,
    user: User = Depends(require_permission("memory:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    atom = service.get_atom(conn, user.tenant_id, memory_id, owner_id=user.user_id)
    if atom is None:
        raise AppError("MEMORY_NOT_FOUND", details={"memoryId": memory_id})
    return atom


@router.patch("/{memory_id}")
def update_memory(
    memory_id: str,
    body: MemoryPatchBody,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    atom = service.update_atom(
        conn, user.tenant_id, memory_id, owner_id=user.user_id,
        text=body.text, status=body.status, reason=body.reason, by=user.user_id,
    )
    if atom is None:
        raise AppError("MEMORY_NOT_FOUND", details={"memoryId": memory_id})
    return atom


@router.post("/{memory_id}/resolve")
def resolve_memory_conflict(
    memory_id: str,
    body: ConflictResolveBody,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    atom = service.resolve_conflict(
        conn, user.tenant_id, memory_id, keep=body.keep, owner_id=user.user_id, by=user.user_id,
    )
    if atom is None:
        raise AppError("MEMORY_NOT_FOUND", details={"memoryId": memory_id})
    return atom


@router.delete("/{memory_id}")
def delete_memory(
    memory_id: str,
    user: User = Depends(require_permission("memory:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    if not service.delete_atom(conn, user.tenant_id, memory_id, owner_id=user.user_id, by=user.user_id):
        raise AppError("MEMORY_NOT_FOUND", details={"memoryId": memory_id})
    return {"ok": True, "memoryId": memory_id}

"""Thread/turn endpoints + SSE replay (slice ①)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from sqlite3 import Connection
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import AliasChoices, BaseModel, Field, field_validator

from polyopus.api.deps import get_db, get_store, require_permission
from polyopus.api.pagination import PageParams, page_params
from polyopus.domains.capabilities.snapshot import thread_capability_state
from polyopus.domains.conversations import compaction, context_usage, service
from polyopus.domains.conversations import context as context_svc
from polyopus.domains.conversations import export as export_svc
from polyopus.domains.identity.service import User
from polyopus.platform.db.connection import connect_runtime
from polyopus.platform.events.store import EventStore

router = APIRouter(prefix="/threads", tags=["threads"])

# V05-22: an idle follow stream emits a comment heartbeat so proxies and
# EventSource clients do not consider it dead. Tests patch this value.
SSE_PING_SECONDS = 15.0
# LV2-07: bounded batches + slow-consumer detection. A blocked client applies
# natural backpressure (the generator stops reading the DB while ASGI send is
# awaiting); a slow send is counted instead of buffering unbounded events.
SSE_MAX_BATCH = 200
SSE_SLOW_CONSUMER_SECONDS = 5.0


class CreateThreadBody(BaseModel):
    title: str = Field(default="新对话", max_length=200)
    agent_id: str | None = Field(
        default=None, validation_alias=AliasChoices("agentId", "agent_id")
    )


class PostTurnBody(BaseModel):
    content: str = ""
    clientMessageId: str | None = None
    mode: Literal["act", "ask", "plan"] = "act"
    attachments: list[str] = Field(default_factory=list)
    attachmentIds: list[str] | None = None


class PatchThreadBody(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    pinned: bool | None = None
    status: Literal["active", "archived"] | None = None
    # Full replacement of the composer state; the UI always sends the whole
    # object so removing the last KB/connector is expressible.
    settings: dict[str, Any] | None = None

    @field_validator("settings")
    @classmethod
    def _validate_settings(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        """Bound the blob and the shapes the engine reads.

        The engine trusts `kbIds`/`model`/`approvalPolicy`; rejecting bad
        shapes here keeps a malformed client from turning into a turn-time
        surprise. Unknown keys pass through (forward compatibility)."""
        if value is None:
            return value
        if len(json.dumps(value, ensure_ascii=False)) > 8_192:
            raise ValueError("settings too large")
        for key in ("kbIds", "connectorIds", "subagentIds"):
            if key not in value:
                continue
            items = value[key]
            if (
                not isinstance(items, list)
                or len(items) > 50
                or not all(isinstance(item, str) for item in items)
            ):
                raise ValueError(f"{key} must be a list of up to 50 ids")
        if "model" in value and not isinstance(value["model"], str):
            raise ValueError("model must be a string")
        if "mode" in value and value["mode"] not in ("act", "ask", "plan"):
            raise ValueError("mode must be act|ask|plan")
        if value.get("approvalPolicy") not in (None, "ask", "auto"):
            raise ValueError("approvalPolicy must be ask or auto")
        if value.get("permissionMode") not in (None, "read", "workspace", "full"):
            raise ValueError("permissionMode must be read, workspace or full")
        if value.get("orchestrationMode") not in (None, "off", "ask", "auto"):
            raise ValueError("orchestrationMode must be off, ask or auto")
        budget = value.get("orchestrationBudget")
        if budget is not None:
            if not isinstance(budget, dict):
                raise ValueError("orchestrationBudget must be an object")
            for key in (
                "maxTasks", "maxTotalSeconds", "maxTokens", "maxCostMicros",
            ):
                if key not in budget:
                    continue
                raw = budget[key]
                if (
                    isinstance(raw, bool)
                    or not isinstance(raw, (int, float))
                    or raw < 0
                ):
                    raise ValueError(f"orchestrationBudget.{key} must be >= 0")
        return value


class ThreadBulkBody(BaseModel):
    action: Literal["archive", "unarchive", "delete"]
    thread_ids: list[str] = Field(
        min_length=1, max_length=500,
        validation_alias=AliasChoices("threadIds", "thread_ids"),
    )
    compact: bool = False


class BranchThreadBody(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    message_id: str | None = Field(
        default=None, validation_alias=AliasChoices("messageId", "message_id")
    )


class EditTurnBody(BaseModel):
    content: str = Field(min_length=1, max_length=20_000)


class CompactThreadBody(BaseModel):
    strategy: Literal["auto", "clear", "compress"] = "auto"


def _compaction_summarizer(
    conn: Connection,
    request: Request,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str = "",
) -> Any:
    """Best-effort sync model summarizer for manual context compaction."""
    from polyopus.domains.conversations.summarizer import (
        build_model_summarizer,
        usage_recorder,
    )
    from polyopus.domains.models.router import ModelRouter

    settings = request.app.state.settings
    try:
        agent_ctx = context_svc.agent_context(
            conn, tenant_id=tenant_id, thread_id=thread_id,
            workspace_root=Path(settings.workspace_dir),
        )
        row = conn.execute(
            "SELECT settings_json FROM threads"
            " WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        ).fetchone()
        hint = ""
        if row is not None and row["settings_json"]:
            try:
                parsed = json.loads(str(row["settings_json"]))
            except ValueError:
                parsed = {}
            if isinstance(parsed, dict):
                hint = str(parsed.get("model") or "")
        resolved = ModelRouter(
            conn, tenant_id=tenant_id,
            allow_fake_model=bool(getattr(settings, "allow_fake_model", False)),
        ).resolve(hint or agent_ctx.model)
    except Exception:  # noqa: BLE001 - fallback placeholder summary
        return None
    return build_model_summarizer(
        resolved.gateway,
        model=resolved.model,
        provider=resolved.provider_id,
        caps=resolved.caps,
        tenant_id=tenant_id,
        requested_model=resolved.model,
        turn_id=turn_id or None,
        on_attempt=usage_recorder(conn, tenant_id=tenant_id),
    )


def _thread_payload(
    thread: service.Thread, viewer_id: str | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "threadId": thread.thread_id,
        "title": thread.title,
        "status": thread.status,
        "lastMessageAt": thread.last_message_at,
        "unreadCount": thread.unread_count,
        "createdAt": thread.created_at,
        "agentId": thread.agent_id,
        "agentVersionId": thread.agent_version_id,
        "pinned": thread.pinned,
        "branchOf": thread.branch_of,
        "branchMeta": thread.branch_meta or {},
        "settings": thread.settings,
        "preview": thread.preview,
        "ownerId": thread.owner_id,
        "visibility": thread.visibility,
        "source": thread.source,
        "sourceLabel": thread.source_label,
    }
    if viewer_id is not None:
        payload["readOnly"] = thread.owner_id != viewer_id
    return payload


@router.get("")
def list_threads(
    page: PageParams = Depends(page_params),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    items = service.list_threads(
        conn, tenant_id=user.tenant_id, owner_id=user.user_id,
        viewer_id=user.user_id, limit=page.limit, offset=page.offset,
    )
    return {
        "items": [_thread_payload(t, user.user_id) for t in items],
    }


@router.post("", status_code=201)
def create_thread(
    body: CreateThreadBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    thread = service.create_thread(
        conn, tenant_id=user.tenant_id, owner_id=user.user_id, title=body.title,
        agent_id=body.agent_id, viewer_id=user.user_id,
    )
    return _thread_payload(thread, user.user_id)


@router.patch("/{thread_id}")
def patch_thread(
    thread_id: str,
    body: PatchThreadBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Rename, pin, or replace the composer chips for one session."""
    thread = service.update_thread(
        conn, tenant_id=user.tenant_id, owner_id=user.user_id,
        thread_id=thread_id, title=body.title, pinned=body.pinned,
        status=body.status, settings=body.settings, viewer_id=user.user_id,
    )
    return _thread_payload(thread, user.user_id)


@router.post("/bulk")
def bulk_threads(
    body: ThreadBulkBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Batch archive/unarchive/delete conversations (management list)."""
    return service.bulk_update_threads(
        conn, tenant_id=user.tenant_id, owner_id=user.user_id,
        thread_ids=body.thread_ids, action=body.action, compact=body.compact,
    )


@router.delete("/{thread_id}")
def delete_thread(
    thread_id: str,
    compact: bool = Query(False),
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return service.delete_thread(
        conn, tenant_id=user.tenant_id, owner_id=user.user_id,
        thread_id=thread_id, compact=compact,
    )


@router.post("/{thread_id}/upgrade-agent-version")
def upgrade_thread_agent_version(
    thread_id: str,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """D-12: explicitly switch future turns to the latest published expert."""
    thread = service.upgrade_thread_agent_version(
        conn, tenant_id=user.tenant_id, owner_id=user.user_id,
        thread_id=thread_id, by=user.user_id,
    )
    return _thread_payload(thread, user.user_id)


@router.post("/{thread_id}/read")
def mark_thread_read(
    thread_id: str,
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Idempotently clear the unread badge when a session is opened."""
    thread = service.mark_thread_read(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id,
    )
    return _thread_payload(thread, user.user_id)


@router.get("/{thread_id}/capabilities")
def get_thread_capabilities(
    thread_id: str,
    request: Request,
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    # Read access includes explicitly shared conversations (read-only).
    service.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    return thread_capability_state(
        conn,
        tenant_id=user.tenant_id,
        thread_id=thread_id,
        workspace_root=request.app.state.settings.workspace_dir,
    )


@router.get("/{thread_id}/context")
def get_thread_context(
    thread_id: str,
    request: Request,
    turn_id: str | None = Query(default=None, alias="turnId"),
    round_no: int | None = Query(default=None, alias="round"),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    settings = request.app.state.settings
    return context_usage.context_usage(
        conn,
        tenant_id=user.tenant_id,
        thread_id=thread_id,
        data_dir=Path(settings.data_dir),
        workspace_root=Path(settings.workspace_dir),
        turn_id=turn_id,
        round_no=round_no,
    )


@router.post("/{thread_id}/compact")
def compact_thread(
    thread_id: str,
    request: Request,
    body: CompactThreadBody | None = None,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=True,
    )
    settings = request.app.state.settings
    data_dir = Path(settings.data_dir)
    workspace_root = Path(settings.workspace_dir)
    usage, max_input, other_tokens, _recent, reserve = (
        context_usage.compaction_inputs(
            conn, tenant_id=user.tenant_id, thread_id=thread_id,
            data_dir=data_dir, workspace_root=workspace_root,
        )
    )
    turn_row = conn.execute(
        "SELECT turn_id FROM turns WHERE tenant_id = ? AND thread_id = ?"
        " ORDER BY id DESC LIMIT 1",
        (user.tenant_id, thread_id),
    ).fetchone()
    turn_id = str(turn_row["turn_id"]) if turn_row is not None else ""
    strategy = body.strategy if body is not None else "auto"
    summarizer = _compaction_summarizer(
        conn, request, tenant_id=user.tenant_id, thread_id=thread_id,
        turn_id=turn_id,
    )
    return compaction.compact_thread(
        conn, store,
        tenant_id=user.tenant_id,
        thread_id=thread_id,
        turn_id=turn_id,
        max_input_tokens=max_input,
        mode=strategy,
        before_tokens=int(usage["used"]),
        other_tokens=other_tokens,
        output_reserve=reserve,
        summarizer=summarizer,
        data_dir=data_dir,
    )


@router.post("/{thread_id}/branch", status_code=201)
def branch_thread(
    thread_id: str,
    body: BranchThreadBody,
    request: Request,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Fork a session: copies the visible history into a new conversation."""
    thread = service.branch_thread(
        conn, tenant_id=user.tenant_id, owner_id=user.user_id,
        thread_id=thread_id, title=body.title,
        up_to_message_id=body.message_id,
        data_dir=request.app.state.settings.data_dir,
        settings=request.app.state.settings,
    )
    return _thread_payload(thread, user.user_id)


@router.post("/{thread_id}/turns/{turn_id}/stop")
def stop_turn(
    thread_id: str,
    turn_id: str,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    status = service.stop_turn(
        conn, store, tenant_id=user.tenant_id, owner_id=user.user_id,
        thread_id=thread_id, turn_id=turn_id,
    )
    return {"turnId": turn_id, "status": status}


@router.post("/{thread_id}/turns/{turn_id}/regenerate", status_code=202)
def regenerate_turn(
    thread_id: str,
    turn_id: str,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    _turn_id, event_seq = service.requeue_turn_event(
        conn, store, tenant_id=user.tenant_id, owner_id=user.user_id,
        thread_id=thread_id, turn_id=turn_id,
    )
    return {"turnId": turn_id, "status": "queued", "eventSeq": event_seq}


@router.post("/{thread_id}/turns/{turn_id}/edit", status_code=202)
def edit_turn(
    thread_id: str,
    turn_id: str,
    body: EditTurnBody,
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    _turn_id, event_seq = service.requeue_turn_event(
        conn, store, tenant_id=user.tenant_id, owner_id=user.user_id,
        thread_id=thread_id, turn_id=turn_id, content=body.content,
    )
    return {"turnId": turn_id, "status": "queued", "eventSeq": event_seq}


@router.get("/{thread_id}/trace")
def thread_trace(
    thread_id: str,
    limit: int = Query(default=200, ge=1, le=500),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Event tail for the Dock (prototype 轨迹/终端); access-checked."""
    service.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    return {"items": service.list_trace(conn, thread_id=thread_id, limit=limit)}


@router.get("/{thread_id}/agent-runs")
def list_thread_agent_runs(
    thread_id: str,
    turn_id: str | None = Query(default=None, alias="turnId"),
    run_id: str | None = Query(default=None, alias="runId"),
    kind: str | None = Query(
        default=None, pattern="^(main|subagent|team|team_member)$",
    ),
    state: str | None = Query(
        default=None,
        pattern=(
            "^(pending|running|waiting_approval|waiting_input|completed"
            "|failed|cancelled)$"
        ),
    ),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
    exclude_chat: bool = Query(default=False, alias="excludeChat"),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Unified AgentRun projection for one thread (P1-01)."""
    service.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    from polyopus.domains.orchestration import agent_runs

    items, next_cursor = agent_runs.list_thread_agent_runs(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        turn_id=turn_id, run_id=run_id, kind=kind, state=state,
        limit=limit, cursor=cursor, exclude_chat=exclude_chat,
    )
    return {
        "items": items,
        "nextCursor": str(next_cursor) if next_cursor is not None else None,
    }


@router.get("/{thread_id}/messages")
def list_messages(
    thread_id: str,
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    return {
        "items": service.list_messages(
            conn, thread_id=thread_id, tenant_id=user.tenant_id,
        )
    }


@router.get("/{thread_id}/export")
def export_thread(
    thread_id: str,
    fmt: Literal["markdown", "json"] = Query(default="markdown", alias="format"),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> Response:
    """Download the conversation (Markdown or JSON) as an attachment.

    Carries what a reader of the thread sees — messages, each turn's tool
    calls and knowledge citations — with tool arguments and outputs passed
    through the tenant's secret redaction."""
    service.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    result = export_svc.build_export(
        conn, tenant_id=user.tenant_id, thread_id=thread_id, fmt=fmt,
    )
    from polyopus.domains.audit import service as audit

    audit.record(
        conn, tenant_id=user.tenant_id, action="thread.export", result="ok",
        actor_id=user.user_id, resource_type="thread", resource_id=thread_id,
        detail={"format": fmt, "bytes": len(result["body"])},
    )
    conn.commit()
    extension = "md" if fmt == "markdown" else "json"
    return Response(
        content=result["body"],
        media_type=result["contentType"],
        headers={
            "Content-Disposition": (
                f'attachment; filename="polyopus-conversation.{extension}"; '
                f"filename*=UTF-8''{quote(str(result['filename']))}"
            ),
            # An export holds conversation content: never let a shared cache
            # keep it.
            "Cache-Control": "no-store",
        },
    )


@router.post("/{thread_id}/turns", status_code=202)
def post_turn(
    thread_id: str,
    body: PostTurnBody,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    user: User = Depends(require_permission("chat:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    turn_id, message_id = service.post_turn(
        conn,
        store,
        tenant_id=user.tenant_id,
        owner_id=user.user_id,
        thread_id=thread_id,
        content=body.content,
        idempotency_key=idempotency_key or body.clientMessageId,
        mode=body.mode,
        attachments=list(body.attachmentIds or body.attachments or []),
    )
    return {"turnId": turn_id, "messageId": message_id, "status": "queued"}


@router.get("/{thread_id}/events")
def replay_events(
    thread_id: str,
    request: Request,
    after_seq: int = Query(default=0, alias="after_seq", ge=0),
    follow: bool = Query(default=False),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    user: User = Depends(require_permission("chat:read")),
    conn: Connection = Depends(get_db),
) -> StreamingResponse:
    service.ensure_access(
        conn, tenant_id=user.tenant_id, thread_id=thread_id,
        user_id=user.user_id, write=False,
    )
    target = request.app.state.settings.resolved_database_target()
    stream_conn: Connection | None = None

    def _read_batch(cursor_value: int) -> list[dict[str, Any]]:
        if stream_conn is None:
            return []
        rows = stream_conn.execute(
            "SELECT seq, type, ts, turn_id, run_id, task_id, plan_id,"
            " payload_json FROM events"
            " WHERE thread_id = ? AND seq > ? ORDER BY seq LIMIT ?",
            (thread_id, cursor_value, SSE_MAX_BATCH),
        ).fetchall()
        return [
            {
                "seq": int(row["seq"]),
                "type": str(row["type"]),
                "ts": int(row["ts"]),
                "turnId": row["turn_id"],
                "runId": row["run_id"],
                "taskId": row["task_id"],
                "planId": row["plan_id"],
                "payload": json.loads(str(row["payload_json"] or "{}")),
            }
            for row in rows
        ]

    async def frames() -> AsyncIterator[str]:
        nonlocal stream_conn
        # P1-01: DB I/O happens in a worker thread; in-process EventBus
        # notifications wake followers immediately, with a bounded 0.5s poll
        # for cross-process writers.
        stream_conn = await asyncio.to_thread(connect_runtime, target, readonly=True)
        from polyopus.platform.events.bus import bus
        from polyopus.platform.observability import metrics

        cursor = after_seq
        if cursor == 0 and last_event_id and last_event_id.isdigit():
            cursor = max(0, int(last_event_id))
        loop, event = bus.subscribe(thread_id)
        metrics.sse_stream_opened()
        close_reason = "closed"
        last_ping = time.monotonic()
        try:
            while True:
                if await request.is_disconnected():
                    close_reason = "disconnected"
                    return
                batch = await asyncio.to_thread(_read_batch, cursor)
                wrote = False
                for item in batch:
                    cursor = int(str(item["seq"]))
                    wrote = True
                    data = json.dumps(item, ensure_ascii=False)
                    yielded_at = time.monotonic()
                    yield f"id: {cursor}\ndata: {data}\n\n"
                    if time.monotonic() - yielded_at > SSE_SLOW_CONSUMER_SECONDS:
                        metrics.sse_slow_consumer()
                if not follow:
                    if len(batch) < SSE_MAX_BATCH:
                        return
                    continue
                now = time.monotonic()
                if wrote:
                    last_ping = now
                elif now - last_ping >= SSE_PING_SECONDS:
                    yielded_at = time.monotonic()
                    yield ": ping\n\n"
                    if time.monotonic() - yielded_at > SSE_SLOW_CONSUMER_SECONDS:
                        metrics.sse_slow_consumer()
                    last_ping = now
                wait_for = 0.05 if wrote else 0.5
                try:
                    await asyncio.wait_for(event.wait(), timeout=wait_for)
                except TimeoutError:
                    pass
                event.clear()
        except asyncio.CancelledError:
            close_reason = "disconnected"
            raise
        finally:
            metrics.sse_stream_closed(close_reason)
            bus.unsubscribe(thread_id, loop, event)
            if stream_conn is not None:
                stream_conn.close()

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={
            "X-Accel-Buffering": "no",
            "Cache-Control": "no-cache",
        },
    )

"""Webhook entrypoint (public, HMAC) + source management (session)."""

from __future__ import annotations

import json
import secrets
import time
from sqlite3 import Connection
from typing import Literal

from fastapi import APIRouter, Body, Depends, Header, Query, Request
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from polyopus.api.deps import get_db, get_store, require_permission
from polyopus.config import is_dev_env
from polyopus.domains.identity.service import User
from polyopus.domains.intake import service
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

router = APIRouter(tags=["intake"])


class CreateSourceBody(BaseModel):
    """Accepts snake_case and the repo-wide camelCase wire convention:
    the SPA sends camelCase (docs/29); silently defaulting `generateSecret`
    to true once caused unsigned demo webhooks to 401 (V05-04 e2e catch)."""

    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(min_length=1, max_length=100)
    allow_actors: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("allow_actors", "allowActors"),
    )
    explicit_patterns: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("explicit_patterns", "explicitPatterns"),
    )
    default_scope: list[str] = Field(
        default_factory=lambda: ["workspace:default"],
        validation_alias=AliasChoices("default_scope", "defaultScope"),
    )
    max_total_tokens: int | None = Field(
        default=None,
        gt=0,
        validation_alias=AliasChoices("max_total_tokens", "maxTotalTokens"),
    )
    max_cost_micros: int | None = Field(
        default=None,
        gt=0,
        description="V05-18 per-ticket cost cap (micros)",
        validation_alias=AliasChoices("max_cost_micros", "maxCostMicros"),
    )
    max_cost_micros_per_day: int | None = Field(
        default=None,
        gt=0,
        description="V05-18 per-source daily cost cap (micros)",
        validation_alias=AliasChoices(
            "max_cost_micros_per_day", "maxCostMicrosPerDay"
        ),
    )
    callback_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices("callback_url", "callbackUrl"),
    )
    reply_style: Literal["structured", "full"] = Field(
        default="structured",
        description="V05-15 reply shaping: structured = webhook payload, "
        "full = web markdown",
        validation_alias=AliasChoices("reply_style", "replyStyle"),
    )
    auto_approve_tools: list[str] = Field(
        default_factory=list,
        description="V05-16 explicit tool whitelist; empty = every ask "
        "still needs a human",
        validation_alias=AliasChoices("auto_approve_tools", "autoApproveTools"),
    )
    auto_approve_max_risk: Literal["low", "medium", "high"] = Field(
        default="high",
        description="critical tools are never auto-approved",
        validation_alias=AliasChoices(
            "auto_approve_max_risk", "autoApproveMaxRisk"
        ),
    )
    assessment: Literal["off", "dry_run", "auto"] = Field(
        default="off",
        description="model-based admission (V05-13): off = rule Gate only",
    )
    generate_secret: bool = Field(
        default=True,
        validation_alias=AliasChoices("generate_secret", "generateSecret"),
    )


def _view(
    source_id: str, name: str, status: str,
    *, created_by: str = "", visibility: str = "owner",
) -> dict[str, str]:
    return {
        "sourceId": source_id,
        "kind": "webhook",
        "name": name,
        "status": status,
        "webhookUrl": f"/api/v1/webhooks/{source_id}",
        "createdBy": created_by,
        "visibility": visibility,
    }


@router.post("/sources", status_code=201)
def create_source(
    body: CreateSourceBody,
    request: Request,
    user: User = Depends(require_permission("source:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    source_id = "src_" + secrets.token_hex(8)
    secret = secrets.token_urlsafe(24) if body.generate_secret else ""
    if not secret and not is_dev_env(request.app.state.settings.env):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "generateSecret", "reason": "required in production"},
        )
    config: dict[str, object] = {
        "secret": secret,
        "allow_actors": body.allow_actors,
        "explicit_patterns": body.explicit_patterns,
        "default_scope": body.default_scope,
    }
    if body.max_total_tokens is not None:
        config["max_total_tokens"] = body.max_total_tokens
    if body.max_cost_micros is not None:
        config["max_cost_micros"] = body.max_cost_micros
    if body.max_cost_micros_per_day is not None:
        config["max_cost_micros_per_day"] = body.max_cost_micros_per_day
    if body.callback_url:
        from polyopus.domains.outbound import service as outbound

        config["callback_url"] = outbound.validate_callback_url(body.callback_url)
    if body.assessment != "off":
        config["assessment"] = body.assessment
    if body.reply_style != "structured":
        config["reply_style"] = body.reply_style
    if body.auto_approve_tools:
        config["auto_approve_tools"] = body.auto_approve_tools
        if body.auto_approve_max_risk != "high":
            config["auto_approve_max_risk"] = body.auto_approve_max_risk
    now = int(time.time())
    conn.execute(
        """
        INSERT INTO sources
          (tenant_id, source_id, kind, name, config_json, status, created_by,
           created_at, updated_at)
        VALUES (?, ?, 'webhook', ?, ?, 'active', ?, ?, ?)
        """,
        (user.tenant_id, source_id, body.name,
         json.dumps(config, ensure_ascii=False), user.user_id, now, now),
    )
    conn.commit()
    out: dict[str, object] = dict(
        _view(
            source_id, body.name, "active",
            created_by=user.user_id, visibility="owner",
        )
    )
    if secret:
        out["secret"] = secret  # shown exactly once, like the admin password
        out["secretNote"] = "store this now; it will not be shown again"
    return out


@router.get("/triggers")
def list_triggers(
    source_id: str | None = Query(default=None, alias="sourceId"),
    status: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(require_permission("source:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    """Debug listing of intake triggers (contract TriggerList)."""
    from polyopus.domains.identity import grants

    granted = grants.viewable_keys(
        conn, tenant_id=user.tenant_id, resource_type="source",
        user_id=user.user_id,
    )
    source_rows = conn.execute(
        "SELECT source_id, kind, created_by, visibility FROM sources"
        " WHERE tenant_id = ?",
        (user.tenant_id,),
    ).fetchall()
    accessible: dict[str, str] = {}
    for row in source_rows:
        visibility = str(row["visibility"] or "owner")
        if (
            str(row["created_by"] or "") == user.user_id
            or visibility == "all"
            or str(row["source_id"]) in granted
        ):
            accessible[str(row["source_id"])] = str(row["kind"] or "webhook")
    if source_id:
        if source_id not in accessible:
            return {"items": [], "nextCursor": None}
        targets = [source_id]
    else:
        targets = list(accessible)
    if not targets:
        return {"items": [], "nextCursor": None}
    placeholders = ",".join("?" for _ in targets)
    clauses = [
        "t.tenant_id = ?",
        f"t.source_id IN ({placeholders})",
    ]
    params: list[object] = [user.tenant_id, *targets]
    if source_id:
        clauses.append("t.source_id = ?")
        params.append(source_id)
    if status:
        if status == "received":
            clauses.append(
                "(t.disposition IS NULL OR t.disposition IN"
                " ('accepted', 'duplicate', 'unavailable', 'received'))"
            )
        elif status == "filtered":
            clauses.append("t.disposition = 'filtered'")
        elif status == "fanned_out":
            clauses.append("t.disposition = 'fanned_out'")
        else:
            clauses.append("t.disposition = ?")
            params.append(status)
    if cursor:
        try:
            cursor_id = int(cursor)
        except ValueError as exc:
            raise AppError(
                "VALIDATION_FAILED", details={"field": "cursor"},
            ) from exc
        clauses.append("t.id < ?")
        params.append(cursor_id)
    params.append(limit + 1)
    rows = conn.execute(
        "SELECT t.* FROM triggers t"
        f" WHERE {' AND '.join(clauses)}"
        " ORDER BY t.id DESC LIMIT ?",
        tuple(params),
    ).fetchall()
    has_more = len(rows) > limit
    rows = rows[:limit]
    items: list[dict[str, object]] = []
    for row in rows:
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        disposition = row["disposition"]
        if disposition in (None, "", "pending", "accepted", "duplicate", "unavailable", "received"):
            mapped_status = "received"
        elif disposition == "filtered":
            mapped_status = "filtered"
        elif disposition == "fanned_out":
            mapped_status = "fanned_out"
        else:
            mapped_status = str(disposition)
        items.append({
            "id": row["trigger_id"],
            "triggerId": row["trigger_id"],
            "sourceId": row["source_id"],
            "kind": str(payload.get("kind") or accessible.get(str(row["source_id"]), "webhook")),
            "status": mapped_status,
            "disposition": disposition,
            "dedupeKey": row["dedupe_key"],
            "threadKey": row["thread_key"],
            "actorId": row["actor_id"],
            "actorKind": row["actor_kind"],
            "receivedAt": row["received_at"],
            "payload": payload,
        })
    next_cursor = str(rows[-1]["id"]) if has_more and rows else None
    return {"items": items, "nextCursor": next_cursor}


@router.get("/sources")
def list_sources(
    user: User = Depends(require_permission("source:read")), conn: Connection = Depends(get_db)
) -> dict[str, object]:
    from polyopus.domains.identity import grants
    from polyopus.domains.intake import schedule as schedule_svc
    from polyopus.domains.intake import service as intake

    granted = grants.viewable_keys(
        conn, tenant_id=user.tenant_id, resource_type="source",
        user_id=user.user_id,
    )
    rows = conn.execute(
        "SELECT source_id, tenant_id, kind, name, config_json, status,"
        " created_at, updated_at, created_by, visibility"
        " FROM sources WHERE tenant_id = ? ORDER BY id LIMIT 500",
        (user.tenant_id,),
    ).fetchall()
    # P1-08: batch latest cron job lookups instead of one query per source.
    latest_schedule: dict[str, dict[str, object]] = {}
    if any(str(row["kind"]) == "schedule" for row in rows):
        job_rows = conn.execute(
            "SELECT j.*, s.name AS source_name, s.status AS source_status, "
            "json_extract(j.payload_json, '$.source_id') AS source_id, "
            "json_extract(j.payload_json, '$.text') AS text "
            "FROM cron_jobs j LEFT JOIN sources s "
            "ON s.source_id = json_extract(j.payload_json, '$.source_id') "
            "WHERE j.tenant_id = ? ORDER BY j.id DESC",
            (user.tenant_id,),
        ).fetchall()
        for job_row in job_rows:
            sid = str(job_row["source_id"] or "")
            if sid and sid not in latest_schedule:
                latest_schedule[sid] = schedule_svc.job_view(job_row)

    items: list[dict[str, object]] = []
    for row in rows:
        visibility = (
            str(row["visibility"] or "owner")
            if "visibility" in row.keys() else "owner"
        )
        if (
            str(row["created_by"] or "") != user.user_id
            and visibility != "all"
            and str(row["source_id"]) not in granted
        ):
            continue
        cfg = intake.config_of(row)
        item: dict[str, object] = {
            "sourceId": row["source_id"],
            "kind": row["kind"],
            "name": row["name"],
            "status": row["status"],
            "createdBy": row["created_by"],
            "visibility": visibility,
            "createdAt": row["created_at"],
            "callbackUrl": cfg.callback_url or None,
            "assessment": cfg.assessment,
            "replyStyle": cfg.reply_style,
            "allowActors": list(cfg.allow_actors),
            "explicitPatterns": list(cfg.explicit_patterns),
            "schedule": None,
        }
        if str(row["kind"]) == "schedule":
            item["schedule"] = latest_schedule.get(str(row["source_id"]))
        items.append(item)
    return {"items": items}


@router.post("/sources/{source_id}/pause")
def pause_source(
    source_id: str,
    user: User = Depends(require_permission("source:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return _set_source_status(
        conn, user.tenant_id, user.user_id, source_id, "paused",
    )


@router.post("/sources/{source_id}/resume")
def resume_source(
    source_id: str,
    user: User = Depends(require_permission("source:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return _set_source_status(
        conn, user.tenant_id, user.user_id, source_id, "active",
    )


@router.delete("/sources/{source_id}")
def delete_source(
    source_id: str,
    user: User = Depends(require_permission("source:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    row = conn.execute(
        "SELECT kind FROM sources WHERE tenant_id = ? AND source_id = ?"
        " AND created_by = ?",
        (user.tenant_id, source_id, user.user_id),
    ).fetchone()
    if row is None:
        raise AppError("SOURCE_NOT_FOUND")
    conn.execute(
        "DELETE FROM cron_jobs WHERE tenant_id = ? "
        "AND json_extract(payload_json, '$.source_id') = ?",
        (user.tenant_id, source_id),
    )
    conn.execute(
        "DELETE FROM sources WHERE tenant_id = ? AND source_id = ?",
        (user.tenant_id, source_id),
    )
    conn.commit()
    return {"sourceId": source_id, "deleted": True}


def _set_source_status(
    conn: Connection, tenant_id: str, owner_id: str, source_id: str, status: str
) -> dict[str, object]:
    row = conn.execute(
        "SELECT kind FROM sources WHERE tenant_id = ? AND source_id = ?"
        " AND created_by = ?",
        (tenant_id, source_id, owner_id),
    ).fetchone()
    if row is None:
        raise AppError("SOURCE_NOT_FOUND")
    now = int(time.time())
    conn.execute(
        "UPDATE sources SET status = ?, updated_at = ? "
        "WHERE tenant_id = ? AND source_id = ? AND created_by = ?",
        (status, now, tenant_id, source_id, owner_id),
    )
    if str(row["kind"]) == "schedule":
        conn.execute(
            "UPDATE cron_jobs SET enabled = ? "
            "WHERE tenant_id = ? AND created_by = ? "
            "AND json_extract(payload_json, '$.source_id') = ?",
            (1 if status == "active" else 0, tenant_id, owner_id, source_id),
        )
    conn.commit()
    return {"sourceId": source_id, "status": status}


@router.post("/webhooks/{source_id}", status_code=202)
async def receive_webhook(
    source_id: str,
    request: Request,
    payload: dict[str, object] = Body(...),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
    signature: str | None = Header(default=None, alias="X-Signature"),
    signature_v2: str | None = Header(default=None, alias="X-Signature-V2"),
    timestamp: str | None = Header(default=None, alias="X-Timestamp"),
    actor_hint: str | None = Header(default=None, alias="X-Actor"),
) -> dict[str, object]:
    raw = await request.body()
    source = service.get_source(conn, source_id)
    cfg = service.config_of(source)
    if cfg.secret:
        service.verify_request_signature(
            cfg.secret, raw, payload,
            signature=signature, signature_v2=signature_v2,
            timestamp=timestamp,
        )
    elif not is_dev_env(request.app.state.settings.env):
        raise AppError("UNAUTHORIZED", details={"reason": "source_secret_required"})

    synchronous = cfg.assessment == "off"
    trigger_id, dedupe, duplicate = service.receive(
        conn, store, source, payload, actor_hint,
        initial_disposition="processing" if synchronous else "pending",
    )
    ticket_id: str | None = None
    if not duplicate and synchronous:
        # Claim the trigger as `processing` in the same INSERT so the async
        # intake loop cannot pick the same trigger while this request runs
        # the rule-only pipeline (double processing would fan out a second
        # turn onto the new ticket). Release back to pending on failure.
        try:
            ticket_id = service.process(conn, store, source, trigger_id)
        except Exception:
            conn.execute(
                "UPDATE triggers SET disposition = 'pending'"
                " WHERE trigger_id = ? AND disposition = 'processing'",
                (trigger_id,),
            )
            conn.commit()
            raise

    disposition = None
    row = conn.execute(
        "SELECT disposition FROM triggers WHERE trigger_id = ?", (trigger_id,)
    ).fetchone()
    if row is not None:
        disposition = str(row[0])
    return {
        "triggerId": trigger_id,
        "dedupeKey": dedupe,
        "duplicate": duplicate,
        "ticketId": ticket_id,
        "disposition": disposition,
    }

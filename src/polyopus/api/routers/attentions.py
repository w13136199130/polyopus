"""Attention inbox endpoints (slice ①): list + answer (drives resume)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from sqlite3 import Connection
from typing import cast

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from polyopus.api.deps import get_db, get_store, require_permission
from polyopus.domains.attention import service as attention
from polyopus.domains.conversations import service as conversations
from polyopus.domains.identity.service import User
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine

router = APIRouter(prefix="/attentions", tags=["attentions"])


class AnswerBody(BaseModel):
    decision: str | None = None  # approve | approve_session | deny | answer
    answer: str | None = Field(default=None, max_length=4000)


class SnoozeBody(BaseModel):
    until: int = Field(gt=0)


class BatchAnswerBody(BaseModel):
    """V05-16: answer selected approvals of the same action class."""

    model_config = ConfigDict(populate_by_name=True)

    attention_ids: list[str] = Field(
        min_length=1,
        max_length=100,
        validation_alias=AliasChoices("attention_ids", "attentionIds"),
    )
    decision: str  # approve | approve_session | deny


_DECISIONS = {
    "approve": "approved",
    "approve_session": "approved_session",
    "deny": "denied",
}


def _decision_of(raw: str) -> str:
    decision = _DECISIONS.get(raw)
    if decision is None:
        raise AppError("DECISION_INVALID", details={"decision": raw})
    return decision


def _pending_approval(
    conn: sqlite3.Connection, tenant_id: str, attention_id: str
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM attentions WHERE tenant_id = ? AND attention_id = ?",
        (tenant_id, attention_id),
    ).fetchone()
    if row is None:
        raise AppError("ATTENTION_NOT_FOUND", details={"attentionId": attention_id})
    if row["status"] != "pending":
        raise AppError(
            "ATTENTION_ALREADY_RESOLVED",
            details={"attentionId": attention_id, "status": row["status"]},
        )
    if row["source_type"] != "approval":
        raise AppError(
            "DECISION_INVALID",
            details={"attentionId": attention_id,
                     "source_type": row["source_type"]},
        )
    return cast(sqlite3.Row, row)


def _action_class(row: sqlite3.Row) -> tuple[str, str]:
    """Batch grouping key: the same tool at the same risk, never a mix."""
    payload = json.loads(row["payload_json"] or "{}")
    actions = payload.get("actions") or []
    action = actions[0] if actions else {}
    return str(action.get("tool", "")), str(action.get("risk", ""))


def _resolve_and_resume(
    conn: Connection,
    store: EventStore,
    request: Request,
    user: User,
    row: sqlite3.Row,
    decision: str,
) -> tuple[str, str]:
    """Resolve one approval and resume its turn. Returns (decision, status):
    an already-expired approval resolves to denied, and that denied decision
    is what the engine must see (never the caller's approve)."""
    turn_id = str(row["turn_id"])
    turn_row = conn.execute(
        "SELECT thread_id FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    if turn_row is None:
        raise AppError("TURN_NOT_FOUND", details={"turn_id": turn_id})
    thread_id = str(turn_row["thread_id"])

    actual = attention.resolve(
        conn, store,
        tenant_id=user.tenant_id,
        thread_id=thread_id,
        approval_id=str(row["source_id"]),
        decision=decision,
        by=user.user_id,
    )
    # resume must write into THIS app instance's workspace (tests isolate
    # it per tmp_path; the engine would otherwise fall back to global settings)
    workspace = Path(request.app.state.settings.workspace_dir)
    workspace.mkdir(parents=True, exist_ok=True)
    durable_child = conn.execute(
        "SELECT * FROM subagent_runs WHERE tenant_id = ? AND approval_id = ?"
        " AND status = 'waiting_approval'",
        (user.tenant_id, str(row["source_id"])),
    ).fetchone()
    parent = conn.execute(
        "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
    ).fetchone()
    if (
        durable_child is not None
        and int(durable_child["durable"] or 0)
        and parent is not None
        and str(parent["status"]) == "waiting_children"
    ):
        # P1-03: the parent is parked on durable children. Resume only the
        # approved child; it requeues the parent when all children settle.
        from polyopus.workers.subagent_loop import resume_child_on_approval

        resumed = resume_child_on_approval(
            conn, store, durable_child, decision=actual, workspace=workspace,
        )
    else:
        resumed = engine.resume_after_approval(
            conn, store, turn_id, decision=actual,
            config=engine.EngineConfig(
                workspace=workspace, workspace_scoped=True,
            ),
        )
    try:
        from polyopus.domains.plans import service as plan_service

        plan_service.advance_after_turn(
            conn, store, tenant_id=user.tenant_id, turn_id=turn_id,
        )
    except Exception:  # noqa: BLE001 - plan sync must not break approval
        pass
    # 交互还原 (prototype task-q): an approval answered on a TICKET turn must
    # also close the ticket — the resume path never re-enters the assignment
    # tail, so without this the ticket parks in `attention` orphaned.
    # A delegated child may have paused on ANOTHER approval: leave the ticket
    # open for that one instead of closing it early.
    if row["ticket_id"] and resumed != "waiting_approval":
        from polyopus.domains.tickets import service as tickets

        try:
            tickets.finish_after_attention(
                conn, store, str(row["ticket_id"]), decision=actual,
                execution_failed=(resumed == "failed"),
            )
        except AppError as exc:
            if exc.normalized_code() != "TICKET_NOT_FOUND":
                raise
    status_row = conn.execute(
        "SELECT status FROM attentions WHERE attention_id = ?",
        (row["attention_id"],),
    ).fetchone()
    status = str(status_row["status"]) if status_row is not None else "answered"
    return actual, status


def _is_admin(user: User) -> bool:
    return "*" in user.permissions


def _ticket_row(
    conn: Connection, tenant_id: str, ticket_id: object,
) -> sqlite3.Row | None:
    value = str(ticket_id or "")
    if not value:
        return None
    row = conn.execute(
        "SELECT owner_id, assignee_id, visibility FROM tickets"
        " WHERE tenant_id = ? AND ticket_id = ?",
        (tenant_id, value),
    ).fetchone()
    return cast(sqlite3.Row, row) if row is not None else None


def _thread_row(
    conn: Connection, tenant_id: str, turn_id: object,
) -> sqlite3.Row | None:
    value = str(turn_id or "")
    if not value:
        return None
    row = conn.execute(
        "SELECT th.thread_id, th.owner_id, th.visibility FROM turns t"
        " JOIN threads th ON th.thread_id = t.thread_id"
        " WHERE t.tenant_id = ? AND t.turn_id = ?",
        (tenant_id, value),
    ).fetchone()
    return cast(sqlite3.Row, row) if row is not None else None


def _attention_modes(
    conn: Connection, user: User, row: sqlite3.Row,
) -> tuple[bool, bool]:
    """Return (can_read, can_write) from the owning task/conversation."""
    admin = _is_admin(user)
    ticket = _ticket_row(conn, user.tenant_id, row["ticket_id"])
    if ticket is not None:
        ticket_id = str(row["ticket_id"])
        owner = str(ticket["owner_id"] or "")
        assignee = str(ticket["assignee_id"] or "")
        write = user.user_id in (owner, assignee) or (not owner and admin)
        read = write
        if not read:
            if str(ticket["visibility"] or "owner") == "all":
                read = True
            else:
                from polyopus.domains.identity import grants as grant_service

                read = grant_service.has_view(
                    conn, tenant_id=user.tenant_id, resource_type="ticket",
                    resource_key=ticket_id, user_id=user.user_id,
                )
        return read, write
    thread = _thread_row(conn, user.tenant_id, row["turn_id"])
    if thread is not None:
        owner = str(thread["owner_id"] or "")
        write = owner == user.user_id or (owner == "system" and admin)
        read = write
        if not read:
            if str(thread["visibility"] or "owner") == "all":
                read = True
            else:
                from polyopus.domains.identity import grants as grant_service

                read = grant_service.has_view(
                    conn, tenant_id=user.tenant_id, resource_type="thread",
                    resource_key=str(thread["thread_id"]),
                    user_id=user.user_id,
                )
        return read, write
    # Orphan attentions are system notifications, visible to admins only.
    return admin, admin


def _attention_access(
    conn: Connection, user: User, attention_id: str, *, write: bool = False,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM attentions WHERE tenant_id = ? AND attention_id = ?",
        (user.tenant_id, attention_id),
    ).fetchone()
    if row is None:
        raise AppError(
            "ATTENTION_NOT_FOUND", details={"attentionId": attention_id},
        )
    can_read, can_write = _attention_modes(conn, user, row)
    if not can_read or (write and not can_write):
        raise AppError(
            "ATTENTION_NOT_FOUND", details={"attentionId": attention_id},
        )
    return cast(sqlite3.Row, row)


def _visible_rows(
    conn: Connection,
    user: User,
    *,
    include_snoozed: int,
    include_resolved: bool = False,
    read_only: bool = False,
    writable_only: bool = False,
) -> list[tuple[sqlite3.Row, bool]]:
    now = int(__import__("time").time())
    sql = (
        "SELECT a.* FROM attentions a"
        " WHERE a.tenant_id = ?"
    )
    params: list[object] = [user.tenant_id]
    if include_resolved:
        sql += (
            " AND (a.status != 'pending' OR a.snoozed_until IS NULL"
            " OR a.snoozed_until <= ?)"
        )
        params.append(now)
    else:
        sql += " AND a.status = 'pending'"
        if not include_snoozed:
            sql += " AND (a.snoozed_until IS NULL OR a.snoozed_until <= ?)"
            params.append(now)
    if read_only:
        sql += " AND a.read_at IS NULL"
    if include_resolved:
        sql += " ORDER BY COALESCE(a.resolved_at, a.created_at) DESC, a.id DESC"
    else:
        sql += " ORDER BY a.created_at"
    rows = conn.execute(sql, params).fetchall()
    out: list[tuple[sqlite3.Row, bool]] = []
    for raw in rows:
        row = cast(sqlite3.Row, raw)
        can_read, can_write = _attention_modes(conn, user, row)
        if not can_read:
            continue
        if writable_only and not can_write:
            continue
        out.append((row, not can_write))
    return out


def _attention_decision(conn: Connection, row: sqlite3.Row) -> str | None:
    """Human-readable outcome for history rows (approved/denied/expired)."""
    if str(row["source_type"]) == "approval":
        approval = conn.execute(
            "SELECT status, decisions_json FROM approvals"
            " WHERE tenant_id = ? AND approval_id = ?",
            (row["tenant_id"], row["source_id"]),
        ).fetchone()
        if approval is not None:
            raw = approval["decisions_json"]
            if raw:
                try:
                    value = json.loads(str(raw)).get("decision")
                    if value:
                        return str(value)
                except (TypeError, ValueError):
                    pass
            if approval["status"] != "pending":
                return str(approval["status"])
    if str(row["kind"]) == "question":
        try:
            payload = json.loads(str(row["payload_json"] or "{}"))
        except ValueError:
            payload = {}
        if payload.get("answer"):
            return "answered"
    return None


def _payload(
    conn: Connection, row: sqlite3.Row, *, read_only: bool = False,
) -> dict[str, object]:
    thread_id = None
    if row["turn_id"]:
        turn = conn.execute(
            "SELECT thread_id FROM turns WHERE turn_id = ?",
            (row["turn_id"],),
        ).fetchone()
        if turn is not None:
            thread_id = str(turn["thread_id"])
    return {
        "attentionId": row["attention_id"],
        "kind": row["kind"],
        "sourceType": row["source_type"],
        "sourceId": row["source_id"],
        "payload": json.loads(row["payload_json"]),
        "status": row["status"],
        "decision": _attention_decision(conn, row),
        "turnId": row["turn_id"],
        "threadId": thread_id,
        "ticketId": row["ticket_id"],
        "expiresAt": row["expires_at"],
        "readAt": row["read_at"],
        "snoozedUntil": row["snoozed_until"],
        "createdAt": row["created_at"],
        "resolvedAt": row["resolved_at"],
        "readOnly": read_only,
    }


@router.get("")
def list_attentions(
    include_snoozed: int = 0,
    include_resolved: int = Query(default=0, alias="includeResolved"),
    limit: int = Query(default=100, ge=1, le=300),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_permission("attention:read")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    visible = _visible_rows(
        conn, user,
        include_snoozed=include_snoozed,
        include_resolved=bool(include_resolved),
    )
    return {
        "items": [
            _payload(conn, row, read_only=read_only)
            for row, read_only in visible[offset:offset + limit]
        ],
    }


@router.post("/{attention_id}/answer")
def answer(
    attention_id: str,
    body: AnswerBody,
    request: Request,
    user: User = Depends(require_permission("attention:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    _attention_access(conn, user, attention_id, write=True)
    row = conn.execute(
        "SELECT * FROM attentions WHERE tenant_id = ? AND attention_id = ?",
        (user.tenant_id, attention_id),
    ).fetchone()
    if row is None:
        raise AppError("ATTENTION_NOT_FOUND", details={"attentionId": attention_id})
    if str(row["kind"]) == "question":
        text = (body.answer or "").strip()
        if not text:
            raise AppError("VALIDATION_FAILED", details={"field": "answer"})
        result = attention.answer_question(
            conn, store, tenant_id=user.tenant_id, attention_id=attention_id,
            answer=text, by=user.user_id,
        )
        turn = conn.execute(
            "SELECT thread_id FROM turns WHERE turn_id = ?", (row["turn_id"],),
        ).fetchone()
        if turn is not None:
            conversations.post_turn(
                conn, store, tenant_id=user.tenant_id, owner_id=user.user_id,
                thread_id=str(turn["thread_id"]), content=text,
            )
        return result
    decision = _decision_of(body.decision or "")
    row = _pending_approval(conn, user.tenant_id, attention_id)
    actual, status = _resolve_and_resume(conn, store, request, user, row, decision)
    return {"attentionId": attention_id, "status": status, "decision": actual}


@router.post("/answer-batch")
def answer_batch(
    body: BatchAnswerBody,
    request: Request,
    user: User = Depends(require_permission("attention:write")),
    conn: Connection = Depends(get_db),
    store: EventStore = Depends(get_store),
) -> dict[str, object]:
    """V05-16: batch confirm/reject selected approvals.

    All selected attentions must be pending approvals of the same action
    class (tool + risk); unselected items are never touched. Validation
    happens before any resolution, so a bad list changes nothing.
    """
    decision = _decision_of(body.decision)
    ids = list(dict.fromkeys(body.attention_ids))
    for aid in ids:
        _attention_access(conn, user, aid, write=True)
    rows = [_pending_approval(conn, user.tenant_id, aid) for aid in ids]

    classes = {_action_class(row) for row in rows}
    if len(classes) > 1:
        raise AppError(
            "DECISION_INVALID",
            details={"reason": "batch must contain one action class",
                     "classes": sorted(classes)},
        )

    items = []
    for row in rows:
        actual, status = _resolve_and_resume(
            conn, store, request, user, row, decision
        )
        items.append(
            {"attentionId": row["attention_id"],
             "status": status, "decision": actual}
        )
    return {"items": items, "count": len(items)}


@router.post("/{attention_id}/read")
def mark_read(
    attention_id: str,
    user: User = Depends(require_permission("attention:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _attention_access(conn, user, attention_id, write=True)
    attention.mark_read(
        conn, tenant_id=user.tenant_id, attention_id=attention_id,
    )
    row = conn.execute(
        "SELECT * FROM attentions WHERE tenant_id = ? AND attention_id = ?",
        (user.tenant_id, attention_id),
    ).fetchone()
    return _payload(conn, row)


@router.post("/read-all")
def mark_all_read(
    user: User = Depends(require_permission("attention:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    rows = _visible_rows(
        conn, user, include_snoozed=1, read_only=True, writable_only=True,
    )
    ids = [str(row["attention_id"]) for row, _ in rows]
    updated = attention.mark_all_read(
        conn, tenant_id=user.tenant_id, attention_ids=ids,
    )
    return {"updated": updated}


@router.post("/{attention_id}/snooze")
def snooze(
    attention_id: str,
    body: SnoozeBody,
    user: User = Depends(require_permission("attention:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    _attention_access(conn, user, attention_id, write=True)
    attention.snooze(
        conn, tenant_id=user.tenant_id, attention_id=attention_id, until=body.until,
    )
    row = conn.execute(
        "SELECT * FROM attentions WHERE tenant_id = ? AND attention_id = ?",
        (user.tenant_id, attention_id),
    ).fetchone()
    return _payload(conn, row)

"""Approval lifecycle owned by the attention domain (ADR-001).

The kernel never writes `approvals` itself: it calls `request()` here,
which opens an approval row + an attention row + two events in one
transaction, then releases the run lease. Resuming is triggered by
`attention.resolved`, never by polling.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from dataclasses import dataclass

from polyopus.domains.notifications import service as notifications
from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

DEFAULT_TTL_SECONDS = 30 * 60
_ARGS_PREVIEW_MAX_CHARS = 32_000


def approval_args_sha256(arguments_json: str) -> str:
    """Stable digest bound to the exact arguments a human approves."""
    return hashlib.sha256(str(arguments_json or "").encode("utf-8")).hexdigest()


def _display_args(
    conn: sqlite3.Connection, tenant_id: str, arguments_json: str,
) -> tuple[str, bool]:
    """Full argument view with secrets/PII redacted, bounded only at 32K.

    The old 200-char preview hid the tail that the engine later executed.
    Normal tool calls are shown in full; pathological payloads carry an
    explicit truncation flag so the UI can never imply it saw everything.
    """
    raw = str(arguments_json or "")
    try:
        normalized = json.dumps(
            json.loads(raw), sort_keys=True, ensure_ascii=False, indent=2,
        )
    except (TypeError, ValueError):
        normalized = raw
    try:
        from polyopus.domains.security import service as security_service

        display = security_service.redact_arguments_json(
            conn, tenant_id, normalized,
        )
    except Exception:  # noqa: BLE001 - redaction failure must not expose raw secrets
        display = ""
    if len(display) <= _ARGS_PREVIEW_MAX_CHARS:
        return display, False
    marker = f"\n… 已截断：共 {len(display)} 字符，展示前 {_ARGS_PREVIEW_MAX_CHARS} 字符"
    return display[:_ARGS_PREVIEW_MAX_CHARS] + marker, True


def _approval_ttl(override: int | None) -> int:
    """Caller override > POLY_APPROVAL_TTL_SECONDS > DEFAULT_TTL_SECONDS."""
    if override is not None and override > 0:
        return override
    try:
        from polyopus.config import load_settings

        configured = int(load_settings().approval_ttl_seconds)
    except Exception:  # noqa: BLE001 - a bad config must not block approvals
        configured = 0
    return configured if configured > 0 else DEFAULT_TTL_SECONDS


@dataclass(frozen=True)
class ApprovalRequest:
    tool: str
    args_preview: str
    risk: str = "high"
    summary: str = ""
    # Human-readable name for the approval card (MCP tools are stored under a
    # machine key like `mcp.ci_x.server.weather`; the label is `天气 · Fake MCP`).
    tool_label: str = ""
    source: str = "builtin"
    args_json: str = ""  # full arguments; resume executes from these
    # The provider's tool-call id. One call = one approval; older/adhoc callers
    # may leave this empty and get a unique synthetic key.
    call_id: str = ""
    # thinking-model reasoning for this tool call; must be replayed on resume
    reasoning: str = ""
    allowed_decisions: tuple[str, ...] = ("approve", "approve_session", "deny")


def request(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    step_idx: int,
    req: ApprovalRequest,
    ticket_id: str | None = None,
    ttl_seconds: int | None = None,
    now: int | None = None,
) -> tuple[str, str]:
    """Create approval + attention rows and emit events. Returns (approval_id, attention_id)."""
    ts = now or int(time.time())
    ttl = _approval_ttl(ttl_seconds)
    approval_id = "ap_" + secrets.token_hex(8)
    attention_id = "at_" + secrets.token_hex(8)
    arguments_json = str(req.args_json or req.args_preview or "{}")
    args_sha256 = approval_args_sha256(arguments_json)
    args_preview, args_truncated = _display_args(conn, tenant_id, arguments_json)
    call_id = str(req.call_id or "").strip() or f"adhoc:{approval_id}"
    request_json = json.dumps(
        {
            "actions": [
                {
                    "tool": req.tool,
                    "tool_label": req.tool_label or req.tool,
                    "source": req.source,
                    "args_preview": args_preview,
                    "args_truncated": args_truncated,
                    "args_sha256": args_sha256,
                    "call_id": call_id,
                    "risk": req.risk,
                    "args_json": req.args_json,
                }
            ],
            "call_id": call_id,
            "allowed_decisions": list(req.allowed_decisions),
            "reasoning_content": req.reasoning,
        },
        ensure_ascii=False,
    )

    try:
        with transaction(conn):
            conn.execute(
                """
                INSERT INTO approvals
                  (tenant_id, approval_id, turn_id, run_id, step_idx, call_id,
                   args_sha256, request_json, status, expires_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (tenant_id, approval_id, turn_id, run_id, step_idx, call_id,
                 args_sha256, request_json, ts + ttl, ts),
            )
            conn.execute(
                """
                INSERT INTO attentions
                  (tenant_id, attention_id, ticket_id, turn_id, kind, source_type,
                   source_id, payload_json, status, expires_at, created_at)
                VALUES (?, ?, ?, ?, 'approval', 'approval', ?, ?, 'pending', ?, ?)
                """,
                (tenant_id, attention_id, ticket_id, turn_id, approval_id,
                 json.dumps(
                     {
                         "summary": req.summary or req.tool,
                         # the inbox must answer "what exactly needs approval"
                         # without a second round-trip to the approval row
                         "actions": [
                             {
                         "tool": req.tool,
                         "tool_label": req.tool_label or req.tool,
                         "source": req.source,
                         "args_preview": args_preview,
                         "args_truncated": args_truncated,
                         "args_sha256": args_sha256,
                         "call_id": call_id,
                         "risk": req.risk,
                             }
                         ],
                     },
                     ensure_ascii=False,
                 ),
                 ts + ttl, ts),
            )
    except sqlite3.IntegrityError:
        existing = conn.execute(
            "SELECT approval_id, status FROM approvals"
            " WHERE run_id = ? AND call_id = ?",
            (run_id, call_id),
        ).fetchone()
        if existing is None:
            raise AppError("CONFLICT") from None
        # Retrying the same still-pending call must be idempotent and return
        # the existing card. A resolved row cannot satisfy a new request: the
        # caller must not silently "reuse" an approval the human already gave
        # to an earlier invocation.
        if str(existing["status"]) != "pending":
            raise AppError(
                "CONFLICT",
                details={
                    "approvalId": str(existing["approval_id"]),
                    "callId": call_id,
                    "status": str(existing["status"]),
                },
            ) from None
        existing_attention = conn.execute(
            "SELECT attention_id FROM attentions WHERE source_type = 'approval'"
            " AND source_id = ? ORDER BY id DESC LIMIT 1",
            (str(existing["approval_id"]),),
        ).fetchone()
        return (
            str(existing["approval_id"]),
            str(existing_attention["attention_id"]) if existing_attention else "",
        )

    store.append(
        thread_id,
        "approval.requested",
        {
            "approval_id": approval_id,
            "actions": [
                {
                    "tool": req.tool,
                    "tool_label": req.tool_label or req.tool,
                    "source": req.source,
                    "args_preview": args_preview[:1000],
                    "args_truncated": args_truncated or len(args_preview) > 1000,
                    "args_sha256": args_sha256,
                    "call_id": call_id,
                    "risk": req.risk,
                }
            ],
            "allowed_decisions": list(req.allowed_decisions),
            "expires_at": ts + ttl,
            "summary": req.summary or req.tool,
        },
        tenant_id=tenant_id,
        turn_id=turn_id,
        run_id=run_id,
    )
    from polyopus.domains.notifications import service as notifications

    notifications.notify_thread(
        conn, tenant_id=tenant_id, thread_id=thread_id, kind="task",
        title=f"需要审批：{req.summary or req.tool_label or req.tool}",
        body=f"{req.tool_label or req.tool} · 风险 {req.risk}",
        link="/chat", dedupe_key=f"approval:{approval_id}",
    )
    return approval_id, attention_id


def _remember_session_approval(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    request_json: str,
    now: int,
) -> None:
    """Persist one tool key into the thread's session approval list.

    The composer sends the whole settings object, so this must read-modify-write
    instead of replacing it. Malformed JSON degrades to `{}` (old threads keep
    working) and duplicate approvals are idempotent."""
    try:
        payload = json.loads(request_json)
        action = (payload.get("actions") or [{}])[0]
        tool = str(action.get("tool") or "")
        risk = str(action.get("risk") or "high")
    except (ValueError, TypeError, IndexError, AttributeError):
        return
    # A session-wide grant by tool name is only safe for calls that do not
    # write/mutate. High-risk side-effect calls (fs.write, connectors, MCP)
    # must be approved again with their concrete arguments.
    if not tool or risk in ("high", "critical"):
        return
    row = conn.execute(
        "SELECT settings_json FROM threads WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    if row is None:
        return
    try:
        settings = json.loads(str(row["settings_json"] or "{}"))
    except (ValueError, TypeError):
        settings = {}
    if not isinstance(settings, dict):
        settings = {}
    approved = settings.get("approvedTools")
    tools = [str(item) for item in approved] if isinstance(approved, list) else []
    if tool not in tools:
        tools.append(tool)
    settings["approvedTools"] = tools
    conn.execute(
        "UPDATE threads SET settings_json = ?, updated_at = ?, version = version + 1 "
        "WHERE tenant_id = ? AND thread_id = ?",
        (json.dumps(settings, ensure_ascii=False), now, tenant_id, thread_id),
    )


def resolve(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    approval_id: str,
    decision: str,
    by: str,
    now: int | None = None,
) -> str:
    """CAS pending -> terminal; emits approval.resolved + attention.resolved."""
    if decision not in ("approved", "approved_session", "denied"):
        raise AppError("DECISION_INVALID", details={"decision": decision})
    ts = now or int(time.time())

    expired_turn_id: str | None = None
    turn_id = ""
    run_id = ""
    with transaction(conn):
        row = conn.execute(
            "SELECT status, turn_id, run_id, expires_at, request_json, created_at"
            " FROM approvals WHERE tenant_id = ? AND approval_id = ?",
            (tenant_id, approval_id),
        ).fetchone()
        if row is None:
            raise AppError("ATTENTION_NOT_FOUND")
        status = str(row["status"])
        if status != "pending":
            raise AppError("ATTENTION_ALREADY_RESOLVED", details={"status": status})
        turn_id = str(row["turn_id"])
        run_id = str(row["run_id"])
        if row["expires_at"] and int(row["expires_at"]) < ts:
            expired_turn_id = turn_id
        else:
            conn.execute(
                "UPDATE approvals SET status = ?, resolved_at = ?, decisions_json = ? "
                "WHERE approval_id = ? AND status = 'pending'",
                (decision, ts, json.dumps({"by": by, "decision": decision}),
                 approval_id),
            )
            attention = conn.execute(
                "SELECT ticket_id FROM attentions WHERE source_type = 'approval'"
                " AND source_id = ? AND status = 'pending' LIMIT 1",
                (approval_id,),
            ).fetchone()
            conn.execute(
                "UPDATE attentions SET status = 'answered', resolved_at = ? "
                "WHERE source_type = 'approval' AND source_id = ? AND status = 'pending'",
                (ts, approval_id),
            )
            notifications.mark_dedupe_read(
                conn, tenant_id=tenant_id,
                dedupe_key=f"approval:{approval_id}", now=ts, commit=False,
            )
            if attention is not None and attention["ticket_id"]:
                # The task is no longer waiting for a human decision; resume runs
                # behind the scenes, so flip the task card immediately.
                conn.execute(
                    "UPDATE tickets SET bucket = 'running', summary = '执行中',"
                    " updated_at = ?"
                    " WHERE tenant_id = ? AND ticket_id = ? AND state = 'open'"
                    " AND bucket = 'attention'",
                    (ts, tenant_id, str(attention["ticket_id"])),
                )
            if decision == "approved_session":
                _remember_session_approval(
                    conn, tenant_id=tenant_id, thread_id=thread_id,
                    request_json=str(row["request_json"]), now=ts,
                )
    if expired_turn_id is not None:
        return _expire(conn, store, tenant_id=tenant_id, thread_id=thread_id,
                       approval_id=approval_id, turn_id=expired_turn_id)

    store.append(
        thread_id,
        "approval.resolved",
        {"approval_id": approval_id, "decision": decision, "by": by},
        tenant_id=tenant_id,
        turn_id=turn_id,
        run_id=run_id,
    )
    try:
        from polyopus.platform.observability import metrics

        created = int(row["created_at"] or ts)
        metrics.approval_wait(max(0, ts - created), result=str(decision))
    except Exception:  # noqa: BLE001 - telemetry must never block resolution
        pass
    return decision


def _expire(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    approval_id: str,
    turn_id: str,
) -> str:
    ts = int(time.time())
    created_row = conn.execute(
        "SELECT created_at FROM approvals WHERE approval_id = ?",
        (approval_id,),
    ).fetchone()
    with transaction(conn):
        conn.execute(
            "UPDATE approvals SET status = 'expired', resolved_at = ? "
            "WHERE approval_id = ? AND status = 'pending'",
            (ts, approval_id),
        )
        conn.execute(
            "UPDATE attentions SET status = 'expired', resolved_at = ? "
            "WHERE source_type = 'approval' AND source_id = ? AND status = 'pending'",
            (ts, approval_id),
        )
        notifications.mark_dedupe_read(
            conn, tenant_id=tenant_id,
            dedupe_key=f"approval:{approval_id}", now=ts, commit=False,
        )
    store.append(
        thread_id,
        "approval.resolved",
        {"approval_id": approval_id, "decision": "expired"},
        tenant_id=tenant_id,
        turn_id=turn_id,
    )
    try:
        from polyopus.platform.observability import metrics

        created = int(created_row["created_at"]) if created_row is not None else ts
        metrics.approval_wait(max(0, ts - created), result="expired")
    except Exception:  # noqa: BLE001 - telemetry must never block expiry
        pass
    return "denied"


def expire_due(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    now: int | None = None,
    tenant_id: str | None = None,
) -> list[dict[str, str]]:
    """V05-16 sweep: pending approvals past `expires_at` become `expired`.

    Returns the approvals that flipped so the caller can resume their turns
    with a denied decision (docs/09 §9: 拒绝并记 expired). The CAS on
    `status='pending'` makes concurrent sweeps harmless.
    """
    ts = now or int(time.time())
    where = ("a.status = 'pending' AND a.expires_at IS NOT NULL "
             "AND a.expires_at < ?")
    params: list[object] = [ts]
    if tenant_id is not None:
        where += " AND a.tenant_id = ?"
        params.append(tenant_id)
    rows = conn.execute(
        "SELECT a.approval_id, a.tenant_id, a.turn_id, a.created_at, t.thread_id,"
        " (SELECT at.ticket_id FROM attentions at"
        "  WHERE at.source_type = 'approval' AND at.source_id = a.approval_id"
        "  LIMIT 1) AS ticket_id "
        "FROM approvals a LEFT JOIN turns t ON t.turn_id = a.turn_id "
        f"WHERE {where}",
        params,
    ).fetchall()

    expired: list[dict[str, str]] = []
    for row in rows:
        with transaction(conn):
            changed = conn.execute(
                "UPDATE approvals SET status = 'expired', resolved_at = ? "
                "WHERE approval_id = ? AND status = 'pending'",
                (ts, row["approval_id"]),
            ).rowcount
            if not changed:
                continue
            conn.execute(
                "UPDATE attentions SET status = 'expired', resolved_at = ? "
                "WHERE source_type = 'approval' AND source_id = ? "
                "AND status = 'pending'",
                (ts, row["approval_id"]),
            )
            notifications.mark_dedupe_read(
                conn, tenant_id=str(row["tenant_id"]),
                dedupe_key=f"approval:{row['approval_id']}", now=ts,
                commit=False,
            )

        approval_id = str(row["approval_id"])
        turn_id = str(row["turn_id"])
        thread_id = str(row["thread_id"] or "")
        try:
            from polyopus.platform.observability import metrics

            metrics.approval_wait(
                max(0, ts - int(row["created_at"] or ts)), result="expired",
            )
        except Exception:  # noqa: BLE001 - telemetry must never block expiry
            pass
        if thread_id:
            store.append(
                thread_id,
                "approval.resolved",
                {"approval_id": approval_id, "decision": "expired"},
                tenant_id=str(row["tenant_id"]),
                turn_id=turn_id,
            )
        expired.append(
            {"approvalId": approval_id, "turnId": turn_id,
             "threadId": thread_id, "ticketId": str(row["ticket_id"] or "")}
        )
    return expired


def dismiss_for_ticket(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    ticket_id: str,
    kinds: tuple[str, ...] | None = None,
    by: str = "system",
) -> list[str]:
    """Close pending attentions a terminal ticket action made moot.

    Pending approvals are invalidated as `expired` first, so neither the TTL
    sweep nor a late card/text answer can resume a stopped ticket. The
    attention rows end as `dismissed` (docs/32 attention state machine).
    """
    clauses = ["tenant_id = ?", "ticket_id = ?", "status = 'pending'"]
    params: list[object] = [tenant_id, ticket_id]
    if kinds:
        clauses.append("kind IN (" + ",".join("?" for _ in kinds) + ")")
        params.extend(kinds)
    where = " AND ".join(clauses)
    rows = conn.execute(
        "SELECT attention_id, source_type, source_id, turn_id FROM attentions"
        f" WHERE {where}",
        params,
    ).fetchall()
    if not rows:
        return []

    ts = int(time.time())
    conn.execute(
        f"UPDATE attentions SET status = 'dismissed', resolved_at = ? WHERE {where}",
        [ts, *params],
    )
    for row in rows:
        if str(row["source_type"]) != "approval":
            notifications.mark_dedupe_read(
                conn, tenant_id=tenant_id,
                dedupe_key=f"question:{row['attention_id']}", now=ts,
                commit=False,
            )
            continue
        conn.execute(
            "UPDATE approvals SET status = 'expired', resolved_at = ?"
            " WHERE tenant_id = ? AND approval_id = ? AND status = 'pending'",
            (ts, tenant_id, str(row["source_id"])),
        )
        notifications.mark_dedupe_read(
            conn, tenant_id=tenant_id,
            dedupe_key=f"approval:{row['source_id']}", now=ts, commit=False,
        )
    conn.commit()

    dismissed: list[str] = []
    for row in rows:
        attention_id = str(row["attention_id"])
        dismissed.append(attention_id)
        turn_id = str(row["turn_id"] or "")
        store.append(
            thread_id,
            "attention.resolved",
            {"attention_id": attention_id, "status": "dismissed", "by": by},
            tenant_id=tenant_id,
            turn_id=turn_id or None,
        )
    return dismissed


def pending_for_run(conn: sqlite3.Connection, run_id: str) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            "SELECT * FROM approvals WHERE run_id = ? AND status = 'pending'", (run_id,)
        ).fetchall()
    )


# ---- inbox: question / read / snooze ----------------------------------------


def request_question(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    questions: list[dict[str, object]],
    now: int | None = None,
) -> str:
    """Create an inbox question attention from an Ask-mode response."""
    if not questions:
        return ""
    ts = now or int(time.time())
    attention_id = "at_" + secrets.token_hex(8)
    first = questions[0] if questions else {}
    summary = str(first.get("question") or "需要你确认")
    raw_options = first.get("options")
    options = [str(item) for item in raw_options] if isinstance(raw_options, list) else []
    payload = {
        "summary": summary,
        "questions": questions,
        "options": options,
    }
    conn.execute(
        """
        INSERT INTO attentions
          (tenant_id, attention_id, ticket_id, turn_id, kind, source_type,
           source_id, payload_json, status, expires_at, created_at)
        VALUES (?, ?, NULL, ?, 'question', 'run', ?, ?, 'pending', ?, ?)
        """,
        (tenant_id, attention_id, turn_id, turn_id,
         json.dumps(payload, ensure_ascii=False), ts + 7 * 24 * 3600, ts),
    )
    conn.commit()
    from polyopus.domains.notifications import service as notifications

    notifications.notify_thread(
        conn, tenant_id=tenant_id, thread_id=thread_id, kind="task",
        title=f"需要你回答：{summary}",
        body="提问已进入收件箱，回答后会继续对话。",
        link="/inbox", dedupe_key=f"question:{attention_id}",
    )
    return attention_id


def mark_read(
    conn: sqlite3.Connection, *, tenant_id: str, attention_id: str,
    now: int | None = None,
) -> bool:
    row = conn.execute(
        "SELECT attention_id FROM attentions WHERE tenant_id = ? AND attention_id = ?",
        (tenant_id, attention_id),
    ).fetchone()
    if row is None:
        raise AppError("ATTENTION_NOT_FOUND", details={"attentionId": attention_id})
    conn.execute(
        "UPDATE attentions SET read_at = COALESCE(read_at, ?) "
        "WHERE tenant_id = ? AND attention_id = ?",
        (now or int(time.time()), tenant_id, attention_id),
    )
    conn.commit()
    return True


def mark_all_read(
    conn: sqlite3.Connection, *, tenant_id: str, now: int | None = None,
    attention_ids: list[str] | None = None,
) -> int:
    sql = (
        "UPDATE attentions SET read_at = ? WHERE tenant_id = ? "
        "AND status = 'pending' AND read_at IS NULL"
    )
    params: list[object] = [now or int(time.time()), tenant_id]
    if attention_ids is not None:
        if not attention_ids:
            return 0
        placeholders = ",".join("?" for _ in attention_ids)
        sql += f" AND attention_id IN ({placeholders})"
        params.extend(attention_ids)
    cursor = conn.execute(sql, params)
    conn.commit()
    return int(cursor.rowcount or 0)


def snooze(
    conn: sqlite3.Connection, *, tenant_id: str, attention_id: str,
    until: int, now: int | None = None,
) -> bool:
    ts = now or int(time.time())
    if until <= ts:
        raise AppError("VALIDATION_FAILED", details={"field": "until"})
    row = conn.execute(
        "SELECT attention_id FROM attentions WHERE tenant_id = ? AND attention_id = ?",
        (tenant_id, attention_id),
    ).fetchone()
    if row is None:
        raise AppError("ATTENTION_NOT_FOUND", details={"attentionId": attention_id})
    conn.execute(
        "UPDATE attentions SET snoozed_until = ? WHERE tenant_id = ? AND attention_id = ?",
        (until, tenant_id, attention_id),
    )
    conn.commit()
    return True


def answer_question(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    attention_id: str,
    answer: str,
    by: str,
    now: int | None = None,
) -> dict[str, object]:
    ts = now or int(time.time())
    row = conn.execute(
        "SELECT * FROM attentions WHERE tenant_id = ? AND attention_id = ?",
        (tenant_id, attention_id),
    ).fetchone()
    if row is None:
        raise AppError("ATTENTION_NOT_FOUND", details={"attentionId": attention_id})
    if str(row["status"]) != "pending":
        raise AppError(
            "ATTENTION_ALREADY_RESOLVED",
            details={"attentionId": attention_id, "status": row["status"]},
        )
    thread_row = conn.execute(
        "SELECT thread_id FROM turns WHERE turn_id = ?", (row["turn_id"],),
    ).fetchone()
    if thread_row is None:
        raise AppError("TURN_NOT_FOUND", details={"turn_id": row["turn_id"]})
    thread_id = str(thread_row["thread_id"])
    try:
        payload = json.loads(str(row["payload_json"] or "{}"))
    except ValueError:
        payload = {}
    payload["answer"] = answer
    conn.execute(
        "UPDATE attentions SET status = 'answered', resolved_at = ?,"
        " payload_json = ?, read_at = COALESCE(read_at, ?)"
        " WHERE tenant_id = ? AND attention_id = ?",
        (ts, json.dumps(payload, ensure_ascii=False), ts, tenant_id, attention_id),
    )
    notifications.mark_dedupe_read(
        conn, tenant_id=tenant_id, dedupe_key=f"question:{attention_id}",
        now=ts, commit=False,
    )
    conn.commit()
    store.append(
        thread_id,
        "attention.resolved",
        {"attention_id": attention_id, "status": "answered",
         "answer": {"text": answer}, "by": by},
        tenant_id=tenant_id, turn_id=row["turn_id"],
    )
    return {"attentionId": attention_id, "status": "answered", "decision": "answer"}

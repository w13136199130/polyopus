"""Intake: webhook receive -> dedupe -> Gate -> Ticket+Mandate (slice ② cards 1-3).

docs/09: receive returns 202 after the trigger row is durable; platform
retries are absorbed by (source_id, dedupe_key). The Gate is deterministic
in v1 (actor whitelist + explicit patterns); the model-based Assessment is
deferred until its own card.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

TENANT = "default"
MAX_WEBHOOK_PAYLOAD_BYTES = 1_000_000

FILTER_REASONS = ("actor_not_allowed", "bot_not_allowed", "not_explicit",
                  "rate_limited", "rule_denied", "self_message")


def _clean_title(text: str) -> str:
    """Card title: drop a leading slash command (`/polyopus 修复构建`).

    The command is routing syntax, not part of the task; keeping it makes
    every card start with the same noise. Only a short first token is
    stripped, so ordinary text is untouched."""
    parts = text.strip().split(maxsplit=1)
    if len(parts) == 2 and parts[0].startswith("/") and len(parts[0]) <= 24:
        text = parts[1]
    return text.strip()[:80] or "webhook 工单"


@dataclass(frozen=True)
class SourceConfig:
    source_id: str
    kind: str
    name: str
    status: str
    secret: str
    allow_actors: tuple[str, ...]
    bot_actors: tuple[str, ...]
    explicit_patterns: tuple[str, ...]
    default_scope: tuple[str, ...]
    callback_url: str = ""  # outbound replies (V05-08)
    # V05-15: how the same Report is rendered for this source's channel
    # (structured = webhook payload, full = web). Unknown values fall back
    # to structured in outbound.shaper.
    reply_style: str = "structured"
    # V05-16: explicit source-scoped tool whitelist for auto-approve. Empty
    # (the default) means every `ask` still opens an attention card.
    auto_approve_tools: tuple[str, ...] = ()
    auto_approve_max_risk: str = "high"  # critical is never auto-approved
    # V05-18 budgets: per-ticket cost cap and per-source daily cost cap.
    max_cost_micros: int | None = None
    max_cost_micros_per_day: int | None = None
    # V05-13: model-based admission. off = rule Gate only (default,
    # explicit_only); dry_run = judge + write dispositions, never open;
    # auto = judge + open on accept
    assessment: str = "off"


def _opt_int(value: Any) -> int | None:
    return int(value) if value is not None else None


def config_of(row: sqlite3.Row) -> SourceConfig:
    cfg: dict[str, Any] = json.loads(row["config_json"] or "{}")
    return SourceConfig(
        source_id=str(row["source_id"]),
        kind=str(row["kind"]),
        name=str(row["name"]),
        status=str(row["status"]),
        secret=str(cfg.get("secret", "")),
        allow_actors=tuple(cfg.get("allow_actors", ())),
        bot_actors=tuple(cfg.get("bot_actors", ())),
        explicit_patterns=tuple(cfg.get("explicit_patterns", ())),
        default_scope=tuple(cfg.get("default_scope", ("workspace:default",))),
        callback_url=str(cfg.get("callback_url", "")),
        reply_style=str(cfg.get("reply_style", cfg.get("replyStyle", "structured"))),
        auto_approve_tools=tuple(
            str(t) for t in cfg.get(
                "auto_approve_tools", cfg.get("autoApproveTools", ())
            )
        ),
        auto_approve_max_risk=str(
            cfg.get("auto_approve_max_risk", cfg.get("autoApproveMaxRisk", "high"))
        ),
        max_cost_micros=_opt_int(
            cfg.get("max_cost_micros", cfg.get("maxCostMicros"))
        ),
        max_cost_micros_per_day=_opt_int(
            cfg.get(
                "max_cost_micros_per_day", cfg.get("maxCostMicrosPerDay")
            )
        ),
        assessment=str(cfg.get("assessment", "off")),
    )


def get_source(
    conn: sqlite3.Connection, source_id: str, tenant_id: str | None = None
) -> sqlite3.Row:
    if tenant_id is None:
        row = conn.execute(
            "SELECT * FROM sources WHERE source_id = ?", (source_id,)
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM sources WHERE tenant_id = ? AND source_id = ?",
            (tenant_id, source_id),
        ).fetchone()
    if row is None:
        raise AppError("SOURCE_NOT_FOUND")
    if str(row["status"]) != "active":
        raise AppError("SOURCE_PAUSED")
    return row  # type: ignore[no-any-return]


SIGNATURE_TOLERANCE_SECONDS = 300


def sign_v2(secret: str, timestamp: str, body: bytes) -> str:
    """P0-06 v2 signature: HMAC-SHA256(secret, "{timestamp}." + raw_body)."""
    payload = f"{timestamp}.".encode() + body
    return hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()


def verify_signature(secret: str, body: bytes, signature: str | None) -> None:
    if not secret:
        return  # legacy dev sources without a secret accept unsigned posts
    if not signature:
        raise AppError("UNAUTHORIZED")
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature.strip().lower()):
        raise AppError("UNAUTHORIZED")


def verify_signature_v2(
    secret: str,
    raw_body: bytes,
    signature: str | None,
    timestamp: str | None,
    *,
    now: int | None = None,
) -> None:
    if not signature or not timestamp:
        raise AppError("UNAUTHORIZED")
    try:
        ts = int(str(timestamp).strip())
    except ValueError as exc:
        raise AppError("UNAUTHORIZED") from exc
    current = int(time.time() if now is None else now)
    if abs(current - ts) > SIGNATURE_TOLERANCE_SECONDS:
        raise AppError("UNAUTHORIZED", details={"reason": "stale_timestamp"})
    expected = sign_v2(secret, str(ts), raw_body)
    if not hmac.compare_digest(expected, signature.strip().lower()):
        raise AppError("UNAUTHORIZED")


def verify_request_signature(
    secret: str,
    raw_body: bytes,
    payload: Any,
    *,
    signature: str | None,
    signature_v2: str | None,
    timestamp: str | None,
    now: int | None = None,
) -> None:
    """Accept X-Signature-V2 (preferred) or legacy canonical X-Signature."""
    if signature_v2:
        verify_signature_v2(
            secret, raw_body, signature_v2, timestamp, now=now
        )
        return
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    verify_signature(secret, canonical, signature)


# ---- receive: normalize + dedupe (docs/09 §2) -------------------------------


def _alias(body: dict[str, Any], snake: str, camel: str) -> Any:
    """The webhook contract is snake_case (docs/09), but callers keep
    sending camelCase (V05-04 `generateSecret` catch, V05-10 `threadKey`
    collapse-to-default) — accept both, snake_case wins."""
    value = body.get(snake)
    return value if value is not None else body.get(camel)


def normalize(body: dict[str, Any], headers_actor: str | None) -> dict[str, Any]:
    actor_raw = body.get("actor") or {}
    return {
        "kind": str(body.get("kind", "webhook.received")),
        "actor_id": str(actor_raw.get("id") or headers_actor or "anonymous"),
        "actor_kind": str(actor_raw.get("kind", "user")),
        "thread_key": str(_alias(body, "thread_key", "threadKey") or "default"),
        "text": str(body.get("text", "")),
        "external_id": _alias(body, "external_id", "externalId"),
        "routing": body.get("routing") if isinstance(body.get("routing"), dict) else {},
    }


def dedupe_key(event: dict[str, Any]) -> str:
    if event["external_id"]:
        return f"{event['kind']}:{event['external_id']}"
    digest = hashlib.sha256(
        f"{event['thread_key']}{event['actor_id']}{event['text']}".encode()
    ).hexdigest()[:16]
    minute = time.strftime("%Y%m%d%H%M", time.gmtime())
    return f"{event['kind']}:{digest}:{minute}"


def receive(
    conn: sqlite3.Connection,
    store: EventStore,
    source: sqlite3.Row,
    body: dict[str, Any],
    headers_actor: str | None,
    *,
    initial_disposition: str = "pending",
) -> tuple[str, str, bool]:
    """Insert the trigger idempotently. Returns (trigger_id, dedupe_key, duplicate)."""
    disposition = str(initial_disposition or "pending").strip().lower()
    if disposition not in ("pending", "processing"):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "initial_disposition", "reason": "invalid"},
        )
    cfg = config_of(source)
    tenant = str(source["tenant_id"] or TENANT)
    event = normalize(body, headers_actor)
    key = dedupe_key(event)
    trigger_id = "tr_" + secrets.token_hex(8)
    now = int(time.time())
    from polyopus.domains.identity import source_actors as actor_service

    source_kind = str(source["kind"] or "webhook").strip().lower()
    if source_kind.startswith("channel_"):
        source_kind = source_kind[len("channel_"):]
    actor = actor_service.ensure_actor(
        conn, tenant_id=tenant, source_kind=source_kind or "webhook",
        external_id=event["actor_id"], kind=event["actor_kind"], commit=False,
    )
    event["actor_id"] = str(actor["actorId"])

    stored_payload = json.dumps({**event, "raw": body}, ensure_ascii=False)
    if len(stored_payload.encode("utf-8")) > MAX_WEBHOOK_PAYLOAD_BYTES:
        raise AppError(
            "PAYLOAD_TOO_LARGE",
            details={"limit": MAX_WEBHOOK_PAYLOAD_BYTES},
        )
    cur = conn.execute(
        """
        INSERT INTO triggers
          (tenant_id, trigger_id, source_id, dedupe_key, thread_key, actor_id,
           actor_kind, payload_json, disposition, received_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_id, dedupe_key) DO NOTHING
        """,
        (tenant, trigger_id, cfg.source_id, key, event["thread_key"],
         event["actor_id"], event["actor_kind"], stored_payload,
         disposition, now),
    )
    if cur.rowcount == 0:
        existing = conn.execute(
            "SELECT trigger_id FROM triggers WHERE source_id = ? AND dedupe_key = ?",
            (cfg.source_id, key),
        ).fetchone()
        conn.commit()
        return str(existing[0]), key, True

    conn.commit()
    store.append(
        cfg.source_id,
        "trigger.received",
        {
            "trigger_id": trigger_id,
            "source_id": cfg.source_id,
            "kind": event["kind"],
            "actor": {"kind": event["actor_kind"], "id": event["actor_id"]},
            "thread_key": event["thread_key"],
            "dedupe_key": key,
        },
        tenant_id=tenant,
    )
    return trigger_id, key, False


# ---- Gate: deterministic admission (docs/09 §3) -----------------------------


@dataclass(frozen=True)
class GateResult:
    accept: bool
    reason: str | None = None
    rule_id: str | None = None


def evaluate_gate(cfg: SourceConfig, trigger: sqlite3.Row) -> GateResult:
    actor_id = str(trigger["actor_id"])
    payload = json.loads(trigger["payload_json"])
    text = str(payload.get("text", ""))

    if actor_id in cfg.bot_actors:
        return GateResult(False, "bot_not_allowed")
    if cfg.allow_actors and actor_id not in cfg.allow_actors:
        return GateResult(False, "actor_not_allowed")
    if cfg.explicit_patterns and not any(
        re.search(p, text) for p in cfg.explicit_patterns
    ):
        return GateResult(False, "not_explicit")
    return GateResult(True)


# ---- Ticket + Mandate (docs/09 §6/§7, ADR-012 execution basis) ---------------


def _channel_bound_agent(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    source_cfg: dict[str, Any],
) -> str:
    """Resolve the expert from `agent_channels` (single source of truth)."""
    channel_id = str(source_cfg.get("channel_id") or "").strip()
    if channel_id:
        row = conn.execute(
            "SELECT agent_id FROM agent_channels"
            " WHERE tenant_id = ? AND channel_id = ? AND enabled = 1",
            (tenant_id, channel_id),
        ).fetchone()
        agent_id = str(row[0]) if row is not None and row[0] else ""
    else:
        # Legacy webhook sources may still carry an explicit agent_id.
        agent_id = str(source_cfg.get("agent_id") or "").strip()
    if not agent_id:
        return ""
    from polyopus.domains.agents import service as agents_service

    try:
        agents_service.get_agent(
            conn, tenant_id=tenant_id, agent_id=agent_id,
        )
    except AppError:
        _warn_invalid_binding(
            conn, tenant_id=tenant_id, channel_id=channel_id,
            agent_id=agent_id,
            resource_id=channel_id or str(source_cfg.get("source_id") or ""),
        )
        return ""
    return agent_id


def _warn_invalid_binding(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    channel_id: str,
    agent_id: str,
    resource_id: str,
) -> None:
    """Surface a stale channel→expert binding instead of silently running."""
    from polyopus.domains.audit import service as audit
    from polyopus.domains.notifications import service as notifications

    audit.record(
        conn,
        action="channel.agent_missing",
        result="failed",
        tenant_id=tenant_id,
        resource_type="channel",
        resource_id=resource_id,
        detail={"channelId": channel_id, "agentId": agent_id},
    )
    owners = conn.execute(
        "SELECT user_id FROM users WHERE tenant_id = ? AND is_owner = 1"
        " AND status = 'active'",
        (tenant_id,),
    ).fetchall()
    for row in owners:
        notifications.notify(
            conn,
            tenant_id=tenant_id,
            user_id=str(row["user_id"]),
            kind="system",
            title="通道绑定失效",
            body=(
                f"通道 {channel_id or resource_id} 绑定的专家 {agent_id}"
                " 不存在或已删除，消息已按无专家会话处理。"
            ),
            link="/channels",
            dedupe_key=f"channel-agent-missing:{resource_id}",
            commit=False,
        )


def _open_ticket_impl(
    conn: sqlite3.Connection,
    store: EventStore,
    source: sqlite3.Row,
    trigger_id: str,
    *,
    strength: str = "explicit",
    matched_rules: list[str] | None = None,
    scope: list[str] | None = None,
) -> str:
    """strength/matched_rules/scope record HOW admission happened: the rule
    Gate ('explicit' + gate:explicit + default scope) or a V05-13 assessment
    (judged strength + assessment:<eval_id> + judged scope)."""
    cfg = config_of(source)
    tenant = str(source["tenant_id"] or TENANT)
    matched = matched_rules if matched_rules is not None else ["gate:explicit"]
    trigger = conn.execute(
        "SELECT * FROM triggers WHERE trigger_id = ?", (trigger_id,)
    ).fetchone()
    if trigger is None:
        raise AppError("NOT_FOUND")
    payload = json.loads(trigger["payload_json"])
    now = int(time.time())

    ticket_id = "tk_" + secrets.token_hex(8)
    mandate_id = "md_" + secrets.token_hex(8)
    title = _clean_title(str(payload.get("text", "")))
    scope = list(scope) if scope else list(cfg.default_scope)

    source_cfg = json.loads(source["config_json"] or "{}")
    routing = payload.get("routing") if isinstance(payload.get("routing"), dict) else {}
    routed_agent = str(routing.get("agentId") or "")
    channel_id = str(source_cfg.get("channel_id") or "")
    channel_agent = routed_agent or _channel_bound_agent(
        conn, tenant_id=tenant, source_cfg=source_cfg,
    )
    # ADR-012/CAP-06: all execution lands on thread+turn, and every entry
    # goes through the factory so the channel thread inherits the expert's
    # subagents and pins the same version a UI-created thread would.
    from polyopus.domains.conversations import service as conversations

    thread = conversations.create_thread(
        conn, tenant_id=tenant, owner_id="system",
        title=title, agent_id=channel_agent or None, commit=False,
    )
    thread_id = thread.thread_id
    if routed_agent and channel_id:
        from polyopus.domains.channels import routing as channel_routing

        channel_routing.set_state(
            conn, tenant_id=tenant, channel_id=channel_id,
            thread_key=str(trigger["thread_key"]), agent_id=routed_agent,
            route_id=str(routing.get("routeId") or ""), commit=False,
        )
    max_tokens = source_cfg.get("max_total_tokens")
    budget: dict[str, int] = {}
    if max_tokens:
        budget["max_total_tokens"] = int(max_tokens)
    if cfg.max_cost_micros is not None:
        budget["max_cost_micros"] = cfg.max_cost_micros
    budget_json = json.dumps(budget) if budget else None
    # V05-12: the mandate pins the ACTIVE bundle version (bootstrap publishes
    # the built-in defaults as v1 on the first ticket); later publishes never
    # touch this mandate — it keeps executing its snapshot.
    from polyopus.domains.policy import service as policy

    policy_version = policy.active_version_or_bootstrap(
        conn, tenant, commit=False,
    )
    actor_id = str(trigger["actor_id"])
    actor_kind = str(trigger["actor_kind"] or "")
    owner_id = None
    if actor_kind == "user":
        known = conn.execute(
            "SELECT 1 FROM users WHERE tenant_id = ? AND user_id = ? "
            "AND deleted_at IS NULL",
            (tenant, actor_id),
        ).fetchone()
        if known is not None:
            owner_id = actor_id
    if owner_id is None:
        # External/system actors have no user identity; the source owner is
        # the person who configured the integration and should see the ticket.
        source_owner = str(source["created_by"] or "")
        if source_owner:
            known = conn.execute(
                "SELECT 1 FROM users WHERE tenant_id = ? AND user_id = ? "
                "AND deleted_at IS NULL",
                (tenant, source_owner),
            ).fetchone()
            if known is not None:
                owner_id = source_owner
    conn.execute(
        """
        INSERT INTO tickets
          (tenant_id, ticket_id, title, state, bucket, source_id, trigger_id,
           actor_json, owner_id, strength, policy_version, scope_json,
           budget_json, created_at, updated_at)
        VALUES (?, ?, ?, 'open', 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (tenant, ticket_id, title, cfg.source_id, trigger_id,
         json.dumps({"id": actor_id, "kind": actor_kind}),
         owner_id,
         strength,
         policy_version,
         json.dumps(scope),
         budget_json, now, now),
    )
    conn.execute(
        """
        INSERT INTO mandates
          (tenant_id, mandate_id, ticket_id, policy_version, scope_json, strength,
           matched_rules_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (tenant, mandate_id, ticket_id, policy_version, json.dumps(scope),
         strength, json.dumps(matched), now),
    )
    conn.execute(
        "UPDATE triggers SET disposition = 'accepted' WHERE trigger_id = ?",
        (trigger_id,),
    )

    from polyopus.domains.tickets import service as tickets
    tickets.link_thread(conn, ticket_id, thread_id, commit=False)
    executor_hint = str(
        payload.get("executor") or routing.get("executor") or ""
    ).strip()
    if executor_hint:
        from polyopus.domains.tickets import external as external_exec

        try:
            external_exec.set_executor_hint(
                conn, ticket_id, executor_hint, by="intake", commit=False,
            )
        except AppError:
            pass
    subscribe_ticket(conn, store, tenant_id=tenant, thread_id=thread_id,
                     ticket_id=ticket_id,
                     event_thread_key=str(trigger["thread_key"]), commit=False)

    store.append(
        thread_id,
        "ticket.opened",
        {
            "ticket_id": ticket_id,
            "title": title,
            "source_id": cfg.source_id,
            "mandate": {
                "policy_version": policy_version,
                "scope": scope,
                "strength": strength,
                "matched_rules": matched,
                "actor": {"kind": str(trigger["actor_kind"]),
                          "id": str(trigger["actor_id"])},
                "granted_at": now,
            },
            "event_thread_id": thread_id,
        },
        tenant_id=tenant,
        commit=False,
    )
    return ticket_id


def open_ticket(
    conn: sqlite3.Connection,
    store: EventStore,
    source: sqlite3.Row,
    trigger_id: str,
    *,
    strength: str = "explicit",
    matched_rules: list[str] | None = None,
    scope: list[str] | None = None,
) -> str:
    """Open ticket + mandate + thread + events atomically (P0-08).

    Nested service calls run with commit=False so a crash/exception cannot
    leave a queued ticket without its execution thread or vice versa.
    """
    with transaction(conn):
        return _open_ticket_impl(
            conn, store, source, trigger_id,
            strength=strength, matched_rules=matched_rules, scope=scope,
        )


def filter_trigger(
    conn: sqlite3.Connection,
    store: EventStore,
    source: sqlite3.Row,
    trigger_id: str,
    result: GateResult,
) -> None:
    cfg = config_of(source)
    tenant = str(source["tenant_id"] or TENANT)
    conn.execute(
        "UPDATE triggers SET disposition = 'filtered' WHERE trigger_id = ?",
        (trigger_id,),
    )
    conn.commit()
    store.append(
        cfg.source_id,
        "trigger.filtered",
        {
            "trigger_id": trigger_id,
            "reason": result.reason,
            **({"rule_id": result.rule_id} if result.rule_id else {}),
        },
        tenant_id=tenant,
    )
    trigger = conn.execute(
        "SELECT actor_id FROM triggers WHERE trigger_id = ?", (trigger_id,)
    ).fetchone()
    from polyopus.domains.audit import service as audit

    audit.record(
        conn,
        tenant_id=tenant,
        action="gate.filtered",
        result="denied",
        actor_id=str(trigger["actor_id"]) if trigger is not None else None,
        resource_type="trigger",
        resource_id=trigger_id,
        detail={
            "sourceId": cfg.source_id,
            "reason": result.reason,
            "ruleId": result.rule_id,
            "disposition": "filtered",
        },
    )


# ---- subscription fan-out (V05-10, docs/09 §2.4 / docs/32 §13A) --------------

TERMINAL_TURN_STATES = ("completed", "failed", "cancelled")


def subscribe_ticket(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    thread_id: str,
    ticket_id: str,
    event_thread_key: str,
    tenant_id: str = TENANT,
    commit: bool = True,
) -> None:
    """An open ticket owns its event thread: later triggers on the thread
    fan out to it instead of opening new tickets."""
    subscription_id = "sub_" + secrets.token_hex(8)
    cur = conn.execute(
        """
        INSERT INTO subscriptions
          (tenant_id, subscription_id, ticket_id, event_thread_id, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(ticket_id, event_thread_id) DO NOTHING
        """,
        (tenant_id, subscription_id, ticket_id, event_thread_key, int(time.time())),
    )
    if commit:
        conn.commit()
    if cur.rowcount:
        store.append(
            thread_id,
            "subscription.created",
            {
                "subscription_id": subscription_id,
                "ticket_id": ticket_id,
                "event_thread_id": event_thread_key,
            },
            tenant_id=tenant_id,
            commit=commit,
        )


def release_ticket_subscriptions(conn: sqlite3.Connection, ticket_id: str) -> int:
    """Ticket ended -> its event thread may open new tickets again (the
    anti-leak invariant of V05-10). The fan-out lookup re-checks
    tickets.state anyway; this keeps the table honest. Called from stop()
    and the ready tail of run_assignment."""
    row = conn.execute(
        "SELECT tenant_id FROM tickets WHERE ticket_id = ?", (ticket_id,)
    ).fetchone()
    tenant = str(row[0]) if row is not None and row[0] else TENANT
    cur = conn.execute(
        "DELETE FROM subscriptions WHERE tenant_id = ? AND ticket_id = ?",
        (tenant, ticket_id),
    )
    conn.commit()
    return cur.rowcount


def fan_out(
    conn: sqlite3.Connection,
    store: EventStore,
    source: sqlite3.Row,
    trigger: sqlite3.Row,
) -> str | None:
    """Route a trigger to the open ticket subscribed to its event thread,
    straight past the Gate (docs/09 §2.4 `fanned_out`). Returns the existing
    ticket id, or None when no live subscription owns the thread."""
    tenant = str(source["tenant_id"] or TENANT)
    key = str(trigger["thread_key"])
    payload = json.loads(str(trigger["payload_json"]) or "{}")
    routing = payload.get("routing") if isinstance(payload.get("routing"), dict) else {}
    routed_agent = str(routing.get("agentId") or "")
    rows = conn.execute(
        """
        SELECT s.ticket_id FROM subscriptions s
        JOIN tickets t ON t.ticket_id = s.ticket_id
        WHERE s.tenant_id = ? AND s.event_thread_id = ? AND t.state = 'open'
        ORDER BY s.id
        """,
        (tenant, key),
    ).fetchall()
    if not rows:
        # hygiene: a ticket ended without hitting its release hook (crash
        # window) — drop stale rows so the thread can open new tickets again
        conn.execute(
            """
            DELETE FROM subscriptions WHERE tenant_id = ? AND event_thread_id = ?
              AND ticket_id IN (
                SELECT ticket_id FROM tickets WHERE state != 'open'
              )
            """,
            (tenant, key),
        )
        conn.commit()
        return None

    from polyopus.domains.tickets import service as ticket_service

    selected: str | None = None
    for candidate in rows:
        ticket_id = str(candidate["ticket_id"])
        if not routed_agent:
            selected = ticket_id
            break
        try:
            thread_id = ticket_service.thread_of_ticket(conn, ticket_id)
        except AppError:
            continue
        row = conn.execute(
            "SELECT agent_id FROM threads WHERE thread_id = ?", (thread_id,),
        ).fetchone()
        if row is not None and str(row["agent_id"] or "") == routed_agent:
            selected = ticket_id
            break
    if selected is None:
        # The routed expert has no open ticket on this external thread: open
        # a new one instead of hijacking another expert's conversation.
        return None
    ticket_id = selected
    if routed_agent:
        from polyopus.domains.channels import routing as channel_routing

        source_cfg = json.loads(str(source["config_json"] or "{}"))
        channel_id = str(source_cfg.get("channel_id") or "")
        if channel_id:
            channel_routing.set_state(
                conn, tenant_id=tenant, channel_id=channel_id,
                thread_key=key, agent_id=routed_agent,
                route_id=str(routing.get("routeId") or ""),
            )
    conn.execute(
        "UPDATE triggers SET disposition = 'fanned_out' WHERE trigger_id = ?",
        (str(trigger["trigger_id"]),),
    )
    conn.commit()

    from polyopus.domains.tickets import service as tickets

    thread_id = tickets.thread_of_ticket(conn, ticket_id)
    text = str(json.loads(str(trigger["payload_json"])).get("text", ""))
    conn.execute(
        """
        INSERT INTO timeline_events
          (tenant_id, ticket_id, kind, title, description, actor, payload_json,
           event_id, created_at)
        VALUES (?, ?, 'trigger_fanned_out', '后续触发已并入', ?, 'system', ?, ?, ?)
        """,
        (tenant, ticket_id, text[:80],
         json.dumps({"trigger_id": str(trigger["trigger_id"]), "thread_key": key},
                    ensure_ascii=False),
         "tl_" + secrets.token_hex(8), int(time.time())),
    )
    conn.commit()
    store.append(
        str(source["source_id"]),
        "trigger.fanned_out",
        {
            "trigger_id": str(trigger["trigger_id"]),
            "ticket_id": ticket_id,
            "event_thread_id": key,
        },
        tenant_id=tenant,
    )

    # Deliver as a new turn when the execution thread is idle; a running turn
    # receives it through the persistent steer queue (LV2-04). Approval-paused
    # or queued turns keep the old record-only behavior.
    latest = conn.execute(
        "SELECT turn_id, status FROM turns WHERE thread_id = ?"
        " ORDER BY id DESC LIMIT 1",
        (thread_id,),
    ).fetchone()
    if text.strip() and (
        latest is None or str(latest["status"]) in TERMINAL_TURN_STATES
    ):
        from polyopus.domains import conversations
        from polyopus.domains.usage import quota as quota_svc

        subject = quota_svc.subject_for_actor(
            conn, tenant_id=tenant, actor_id=str(trigger["actor_id"] or ""),
        )
        conversations.post_turn(
            conn, store, tenant_id=tenant, owner_id="system",
            thread_id=thread_id, content=text, quota_user_id=subject,
        )
    elif text.strip() and latest is not None and str(latest["status"]) == "running":
        from polyopus.domains.conversations import steer as steer_svc

        try:
            steer_svc.enqueue(
                conn, store,
                tenant_id=tenant,
                turn_id=str(latest["turn_id"]),
                kind="text",
                content=text,
                actor_id=str(trigger["actor_id"] or "") or None,
            )
        except AppError:
            pass  # queue full/rejected: trigger stays recorded for audit
    return ticket_id


def process(
    conn: sqlite3.Connection,
    store: EventStore,
    source: sqlite3.Row,
    trigger_id: str,
) -> str | None:
    """Fan out to a subscribed open ticket, else Gate + open. Returns the
    ticket id (existing on fan-out, new on open), or None when filtered."""
    cfg = config_of(source)
    tenant = str(source["tenant_id"] or TENANT)
    trigger = conn.execute(
        "SELECT * FROM triggers WHERE trigger_id = ?", (trigger_id,)
    ).fetchone()
    if trigger is None:
        raise AppError("NOT_FOUND")
    fanned = fan_out(conn, store, source, trigger)
    if fanned is not None:
        return fanned
    result = evaluate_gate(cfg, trigger)
    if not result.accept:
        filter_trigger(conn, store, source, trigger_id, result)
        return None

    from polyopus.domains.audit import service as audit

    audit.record(
        conn,
        tenant_id=tenant,
        action="gate.accepted",
        result="ok",
        actor_id=str(trigger["actor_id"]),
        resource_type="trigger",
        resource_id=trigger_id,
        detail={"sourceId": cfg.source_id, "disposition": "accepted"},
    )
    if cfg.assessment != "off":
        # V05-13: model judgement between the Gate and the ticket. The Gate
        # already accepted; assessment may still ignore/stop/duplicate or
        # (auto only) open with the judged strength. dry_run never opens.
        from polyopus.domains.intake import assessment

        outcome = assessment.run_for_trigger(
            conn, store, source, trigger,
            gate_explicit=bool(cfg.explicit_patterns),
            dry_run=cfg.assessment == "dry_run",
        )
        accepted = outcome.status == "decided" and outcome.decision == "accept"
        detail = {
            "sourceId": cfg.source_id,
            "evalId": outcome.eval_id,
            "status": outcome.status,
            "decision": outcome.decision,
            "strength": outcome.strength,
            "confidence": outcome.confidence,
            "scope": list(outcome.scope),
            "duplicateOf": outcome.duplicate_of,
            "reasons": list(outcome.reasons),
        }
        if not accepted or outcome.duplicate_of or cfg.assessment == "dry_run":
            audit.record(
                conn,
                tenant_id=tenant,
                action="assessment.decided",
                result="ok" if accepted else "denied",
                actor_id=str(trigger["actor_id"]),
                resource_type="trigger",
                resource_id=trigger_id,
                detail={**detail, "triggerId": trigger_id},
            )
            return None
        ticket_id = open_ticket(conn, store, source, trigger_id,
                                strength=outcome.strength,
                                matched_rules=[f"assessment:{outcome.eval_id}"],
                                scope=list(outcome.scope))
        audit.record(
            conn,
            tenant_id=tenant,
            action="assessment.decided",
            result="ok",
            actor_id=str(trigger["actor_id"]),
            resource_type="ticket",
            resource_id=ticket_id,
            ticket_id=ticket_id,
            detail={**detail, "triggerId": trigger_id},
        )
        return ticket_id
    return open_ticket(conn, store, source, trigger_id)

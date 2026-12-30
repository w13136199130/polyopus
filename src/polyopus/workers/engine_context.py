"""Turn context helpers: workspace scoping, capability snapshots, memory and usage.

Extracted from ``workers/engine.py`` (P1-09) without behavior changes.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
import time
from dataclasses import replace
from pathlib import Path

from polyopus.domains.capabilities.snapshot import (
    CapabilitySnapshot,
    load_snapshot,
)
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.engine.context")


def _now() -> int:
    return int(time.time())


def _scoped_workspace(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str, base: Path,
) -> Path:
    from polyopus.config import load_settings
    from polyopus.domains.storage import scope as storage_scope

    scope = storage_scope.scope_for_thread(
        conn, settings=load_settings(), tenant_id=tenant_id,
        thread_id=thread_id, base=base,
    )
    scope.ensure_ready(force=True)
    return scope.path


def _workspace_default() -> Path:
    from polyopus.config import load_settings

    path = load_settings().workspace_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


def _agent_of(conn: sqlite3.Connection, thread_id: str) -> str:
    row = conn.execute(
        "SELECT COALESCE(agent_id, 'agent:default') FROM threads WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()
    return str(row[0]) if row else "agent:default"


def _thread_version_id(
    conn: sqlite3.Connection, thread_id: str, *,
    turn_id: str | None = None,
) -> str | None:
    if turn_id:
        row = conn.execute(
            "SELECT agent_version_id FROM turns WHERE turn_id = ?", (turn_id,),
        ).fetchone()
        if row is not None and row[0]:
            return str(row[0])
    row = conn.execute(
        "SELECT agent_version_id FROM threads WHERE thread_id = ?", (thread_id,),
    ).fetchone()
    return str(row[0]) if row is not None and row[0] else None


def _thread_snapshot(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str,
    version_id: str | None = None,
) -> CapabilitySnapshot:
    from polyopus.config import load_settings

    snapshot = load_snapshot(
        conn, tenant_id=tenant_id, thread_id=thread_id,
        enabled=load_settings().capability_snapshot_read,
        version_id=version_id,
    )
    if snapshot.source == "missing":
        from polyopus.platform.observability import metrics

        metrics.counter("poly_capability_snapshot_missing_total")
        tlog.log(
            logger, 30, "capability.snapshot.missing",
            thread_id=thread_id, version_id=snapshot.version_id,
        )
    owner_row = conn.execute(
        "SELECT owner_id FROM threads WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    owner = str(owner_row["owner_id"] or "") if owner_row is not None else ""
    if owner and owner != "system":
        from polyopus.domains.connectors import service as connector_service
        from polyopus.domains.knowledge import service as knowledge_service

        if snapshot.knowledge is not None:
            allowed_kb: set[str] = set()
            for kb_id in snapshot.knowledge:
                try:
                    knowledge_service.ensure_access(
                        conn, kb_id, tenant_id=tenant_id, user_id=owner,
                    )
                except AppError:
                    continue
                allowed_kb.add(kb_id)
            snapshot = replace(snapshot, knowledge=frozenset(allowed_kb))
        if snapshot.connectors is not None:
            allowed_connectors: set[str] = set()
            for connector_id in snapshot.connectors:
                try:
                    connector_service.ensure_access(
                        conn, tenant_id=tenant_id, instance_id=connector_id,
                        user_id=owner,
                    )
                except AppError:
                    continue
                allowed_connectors.add(connector_id)
            snapshot = replace(
                snapshot, connectors=frozenset(allowed_connectors),
            )
    return snapshot


def _visible_kb_ids(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    kb_ids: list[str],
) -> list[str]:
    """Filter a KB list to what this thread's acting users may access."""
    if not kb_ids:
        return []
    from polyopus.domains.knowledge import service as knowledge_service
    from polyopus.domains.memory.scope import thread_memory_scopes

    scopes = thread_memory_scopes(
        conn, tenant_id=tenant_id, thread_id=thread_id,
    )
    users = [owner for label, owner in scopes if label.startswith("user:")]
    allowed: list[str] = []
    for kb_id in kb_ids:
        visible = False
        if users:
            for user_id in users:
                try:
                    knowledge_service.ensure_access(
                        conn, kb_id, tenant_id=tenant_id, user_id=user_id,
                    )
                except AppError:
                    continue
                visible = True
                break
        else:
            try:
                row = knowledge_service.get_kb(
                    conn, kb_id, tenant_id=tenant_id,
                )
            except AppError:
                row = None
            visible = row is not None and str(row.get("visibility") or "") in (
                "tenant", "public",
            )
        if visible:
            allowed.append(kb_id)
    return allowed


def _effective_kb_ids(
    session: dict[str, object],
    snapshot: CapabilitySnapshot,
    *,
    conn: sqlite3.Connection | None = None,
    tenant_id: str = "default",
    thread_id: str | None = None,
) -> object:
    """Session key wins but stays inside the expert's allowed KB set (CAP-17)."""
    if "kbIds" in session:
        requested = session.get("kbIds")
        if snapshot.knowledge is not None and isinstance(requested, list):
            ids: object = [
                item for item in requested
                if isinstance(item, str) and item in snapshot.knowledge
            ]
        else:
            ids = requested
        if conn is not None and thread_id and isinstance(ids, list):
            return _visible_kb_ids(
                conn, tenant_id=tenant_id, thread_id=thread_id,
                kb_ids=[str(item) for item in ids],
            )
        return ids
    if snapshot.knowledge is not None:
        ids = sorted(snapshot.knowledge)
        if conn is not None and thread_id:
            return _visible_kb_ids(
                conn, tenant_id=tenant_id, thread_id=thread_id, kb_ids=ids,
            )
        return ids
    return session.get("kbIds")


def _session_with_snapshot(
    session: dict[str, object], snapshot: CapabilitySnapshot,
) -> dict[str, object]:
    """Apply frozen expert defaults the thread did not override.

    New threads already inherit `subagentIds` at creation; this covers old
    channel/team threads and keeps delegation validation aligned with the
    tools the model can actually see.
    """
    merged = dict(session)
    if "subagentIds" not in merged and snapshot.subagents:
        merged["subagentIds"] = sorted(snapshot.subagents)
    return merged


def _shadow_capabilities(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    thread_id: str,
    agent_id: str | None,
    session: dict[str, object],
    runtime_tools: set[str],
    model: str | None,
    skills: tuple[str, ...],
    workspace_root: Path | None,
    version_id: str | None = None,
) -> None:
    """CAP-03: log resolver drift, never change the turn.

    The resolver is a second opinion. A failure here must not fail the turn,
    so every exception is swallowed after one structured log line.
    """
    from polyopus.config import load_settings

    if not load_settings().capability_shadow_enabled:
        return
    if not agent_id or agent_id == "agent:default":
        return

    from polyopus.domains.capabilities import shadow as capability_shadow
    from polyopus.platform.observability import metrics

    version_id = version_id or _thread_version_id(conn, thread_id)
    try:
        observed = capability_shadow.observed_capabilities(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            session=session,
            runtime_tool_keys=runtime_tools,
            model=model,
            skills=skills,
        )
        diffs = capability_shadow.collect(
            conn,
            tenant_id=tenant_id,
            agent_id=agent_id,
            session=session,
            observed=observed,
            version_id=version_id,
            workspace_root=workspace_root,
        )
    except Exception as exc:  # noqa: BLE001 - shadow must never break a turn
        tlog.log(
            logger, 30, "capability.shadow.error",
            thread_id=thread_id, agent_id=agent_id,
            error=type(exc).__name__,
        )
        return
    if not diffs:
        return
    for diff in diffs:
        metrics.counter(
            "poly_capability_shadow_diff_total",
            capability=diff.capability,
            kind=diff.kind,
        )
    tlog.log(
        logger, 20, "capability.shadow",
        thread_id=thread_id,
        agent_id=agent_id,
        version_id=version_id,
        diffs=[diff.to_dict() for diff in diffs][:20],
    )


_ASK_QUESTIONS = re.compile(r"```json\s*(\{.*?\})\s*```", re.S)


def _open_ask_attention(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    text: str,
) -> None:
    """Ask-mode responses with a questions JSON block also enter the inbox."""
    match = _ASK_QUESTIONS.search(text or "")
    if not match:
        return
    try:
        payload = json.loads(match.group(1))
    except ValueError:
        return
    questions = payload.get("questions") if isinstance(payload, dict) else None
    if not isinstance(questions, list) or not questions:
        return
    clean = [item for item in questions if isinstance(item, dict)]
    if not clean:
        return
    from polyopus.domains.attention import service as attention_svc

    attention_svc.request_question(
        conn, store, tenant_id=tenant_id, thread_id=thread_id,
        turn_id=turn_id, questions=clean,
    )


async def _harvest_memory(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str, turn_id: str
) -> None:
    """docs/13 §4.1 write path, rule-based tier: raw -> candidate -> atom.

    The account setting decides whether extraction happens now (turn_end) or is
    deferred to the idle/interval worker. Raw capture still happens at turn end
    so the worker has something to consume.
    """
    from polyopus.domains import memory as memory_svc
    from polyopus.domains.memory import api as memory_api

    if memory_api.writes_paused(conn, tenant_id, thread_id):
        return
    settings = memory_api.settings_for_thread(conn, tenant_id, thread_id)
    if not settings.get("enabled"):
        return
    memory_svc.capture_raw(conn, tenant_id, thread_id, turn_id)
    if settings.get("captureMode") != "turn_end":
        return
    from polyopus.domains.memory import extractor as memory_extractor

    pending = memory_svc.pending_raw(
        conn, tenant_id, thread_id=thread_id,
    )
    if not pending:
        return
    # LV2-06: consume a bounded batch; remaining raw events stay pending.
    pending = pending[:memory_extractor.MAX_BATCH_ITEMS]
    raw_items = [
        {**item, "_event_id": event_id}
        for event_id, item in pending
    ]
    candidates = None
    model_hint = str(settings.get("extractorModel") or "").strip()
    if model_hint:
        candidates = await memory_extractor.extract_with_model(
            conn, raw_items, model_hint=model_hint, tenant_id=tenant_id,
        )
    if candidates is None:
        candidates = memory_svc.extract_candidates(raw_items)
    if not candidates:
        memory_svc.mark_raw_processed(
            conn, tenant_id, [event_id for event_id, _ in pending],
        )
        return
    agent_id = settings.get("agentId") or _agent_of(conn, thread_id)
    owner_id = memory_svc.owner_of_thread(conn, thread_id)
    memory_svc.stage_candidates(
        conn, tenant_id, agent_id, candidates, owner_id=owner_id,
    )
    memory_svc.promote(conn, tenant_id, agent_id, owner_id=owner_id)
    memory_svc.mark_raw_processed(
        conn, tenant_id, [event_id for event_id, _ in pending],
    )


def _record_usage(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int,
    first_token_ms: int | None,
    agent_id: str | None = None,
    subagent_id: str | None = None,
    delegation_id: str | None = None,
    provider: str | None = None,
    cached_write_tokens: int = 0,
    run_id: str = "",
    round: int = 0,
    attempt: int = 1,
    requested_model: str = "",
    finish_reason: str = "",
    attempt_status: str = "completed",
    caps_json: str = "",
    duration_ms: int = 0,
) -> None:
    from polyopus.domains.usage import service as usage_svc

    cost = usage_svc.price_usage(
        conn, model=model, input_tokens=input_tokens,
        output_tokens=output_tokens, cached_tokens=cached_tokens,
        cached_write_tokens=cached_write_tokens,
    )
    entry_id = "us_" + secrets.token_hex(8)
    ticket_row = conn.execute(
        "SELECT ticket_id FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    ticket_id = str(ticket_row[0]) if ticket_row is not None and ticket_row[0] else None
    thread_row = conn.execute(
        "SELECT owner_id, agent_id FROM threads WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()
    owner_id = (
        str(thread_row["owner_id"]) if thread_row is not None else "system"
    )
    if agent_id is None:
        agent_id = (
            str(thread_row["agent_id"])
            if thread_row is not None and thread_row["agent_id"] else None
        )
    user_id: str | None = owner_id if owner_id != "system" else None
    if user_id is None and ticket_id:
        from polyopus.domains.usage import quota as quota_svc

        actor_row = conn.execute(
            "SELECT actor_json FROM tickets WHERE ticket_id = ?", (ticket_id,),
        ).fetchone()
        actor = None
        if actor_row is not None and actor_row[0]:
            try:
                actor = json.loads(str(actor_row[0])).get("id")
            except ValueError:
                actor = None
        user_id = quota_svc.subject_for_actor(
            conn, tenant_id=tenant_id, actor_id=str(actor) if actor else None,
        )
    conn.execute(
        """
        INSERT INTO usage_ledger
          (tenant_id, entry_id, user_id, ticket_id, turn_id, agent_id,
           subagent_id, delegation_id, model, provider, source,
           input_tokens, output_tokens, cache_read, cache_write, latency_ms,
           cost_micros, currency, price_version, created_at, run_id, round,
           attempt, requested_model, finish_reason, attempt_status, caps_json,
           duration_ms)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'chat',
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (tenant_id, entry_id, user_id, ticket_id, turn_id, agent_id,
         subagent_id, delegation_id, model, provider, input_tokens,
         output_tokens, cached_tokens, cached_write_tokens, first_token_ms,
         cost.cost_micros, cost.currency, cost.price_version, _now(), run_id,
         round, attempt, requested_model or model, finish_reason,
         attempt_status, caps_json, duration_ms),
    )
    conn.commit()
    if ticket_id:
        usage_svc.refresh_ticket_cost(conn, ticket_id, tenant_id=tenant_id)
    payload: dict[str, object] = {
        "scope": "turn",
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cached_tokens": cached_tokens,
        "cache_write_tokens": cached_write_tokens,
        "provider": provider,
        "source": "chat",
        "cost_micros": cost.cost_micros,
        "currency": cost.currency,
        "price_version": cost.price_version,
        "run_id": run_id,
        "round": round,
        "attempt": attempt,
        "requested_model": requested_model or model,
        "finish_reason": finish_reason,
        "attempt_status": attempt_status,
        "duration_ms": duration_ms,
    }
    if subagent_id:
        payload["subagent_id"] = subagent_id
    if delegation_id:
        payload["delegation_id"] = delegation_id
    store.append(
        thread_id,
        "usage.recorded",
        payload,
        tenant_id=tenant_id,
        turn_id=turn_id,
    )


def _kb_evidence(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    query: str,
    kb_ids: object,
) -> tuple[str | None, list[dict[str, object]]]:
    """Prototype 知识库 chip: inject the top KB hits as grounded context.

    Returns the system block plus citation metadata for the chat message
    renderer (the same hits the model was shown). Only ready KBs contribute;
    one that is still ingesting or abstains is skipped rather than failing
    the turn."""
    if not isinstance(kb_ids, list) or not kb_ids or not query.strip():
        return None, []
    from polyopus.domains.knowledge import service as kb_service

    lines: list[str] = []
    citations: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for kb_id in [str(x) for x in kb_ids][:8]:
        try:
            result = kb_service.search(
                conn, kb_id, query, tenant_id=tenant_id, top_k=4
            )
        except AppError:
            continue
        if result.get("status") != "ok":
            continue
        kb_name = str((result.get("kb") or {}).get("name") or kb_id)
        for hit in result.get("hits", []):
            content = str(hit.get("content", "")).strip()
            if not content:
                continue
            doc = str(hit.get("doc", ""))
            heading = str(hit.get("heading") or "").strip()
            where = " › ".join(x for x in (doc, heading) if x)
            lines.append(f"- [{kb_name} · {where}] {content[:400]}")
            # One citation per chunk: two passages under the same heading are
            # two places to jump to, not a duplicate.
            key = (kb_id, str(hit.get("chunkId") or where))
            if key not in seen and len(citations) < 8:
                seen.add(key)
                citations.append({
                    "kb": kb_name,
                    "doc": doc,
                    "heading": heading,
                    "score": hit.get("score"),
                    # Locating fields for citation jump: the UI opens the
                    # document at this exact chunk.
                    "kbId": kb_id,
                    "docId": hit.get("docId"),
                    "chunkId": hit.get("chunkId"),
                    "span": hit.get("span"),
                })
    if not lines:
        return None, []
    block = (
        "会话已启用知识库，以下是与当前问题最相关的检索依据（回答时优先引用；"
        "依据不足要明确说明）：\n" + "\n".join(lines)
    )
    return block, citations


def _kb_context(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    query: str,
    kb_ids: object,
) -> str | None:
    """Back-compat wrapper used by tests; engine uses `_kb_evidence`."""
    return _kb_evidence(
        conn, tenant_id=tenant_id, query=query, kb_ids=kb_ids
    )[0]

"""Optional model-based memory extraction.

The rule extractor stays the default and the fallback. When a user selects a
configured extractor model, raw turn text is sent once with a strict JSON
schema; invalid output or provider errors fall back to the rule extractor.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

from polyopus.domains.memory import extraction_jobs
from polyopus.domains.memory.service import (
    Candidate,
    screen_ephemeral,
    screen_sensitive,
)
from polyopus.domains.models.router import ModelRouter
from polyopus.kernel.models.gateway import (
    ChatMessage,
    FinishDelta,
    ModelRequest,
    TextDelta,
    UsageDelta,
)
from polyopus.platform.errors import AppError
from polyopus.platform.telemetry import log as tlog

# Existing tests monkeypatch this module attribute; it points at the same
# governed ModelRouter implementation used by production callers.
Registry = ModelRouter

logger = tlog.get_logger("polyopus.memory.extractor")

KINDS = {"fact", "preference", "episode", "profile", "skill"}
MAX_ITEMS = 20
MAX_TEXT = 2_000
# ME-1: Octop-aligned batch bounds (raw chars / items / completion / review).
MAX_RAW_CHARS = 10_000
MAX_INPUT = 10_000
# LV2-06: bound one extraction batch (raw events, prompt chars, output tokens)
# so a long pending queue cannot create an unbounded model call.
MAX_BATCH_ITEMS = 20
MAX_OUTPUT_TOKENS = 2048

SYSTEM_PROMPT = """你是记忆提取器。只输出一个 JSON 对象，不要 Markdown 代码块或解释。
格式：{"items":[{"kind":"fact|preference|episode|profile|skill","text":"独立、可复用的中文陈述","confidence":0.0}]}
规则：
- 只提取用户明确表达、值得长期记住的内容：稳定偏好、事实、重要经历、画像、技能。
- 忽略寒暄、一次性任务、临时天气、密码/密钥/邮箱/身份证等敏感信息。
- text 必须脱离当前对话也能读懂；不要加入助手推测。
- 没有可提取内容时输出 {"items":[]}；最多 20 条。"""


def batch_items(raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the bounded raw-event batch used for one extraction call."""
    out: list[dict[str, Any]] = []
    chars = 0
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        if len(out) >= MAX_BATCH_ITEMS:
            break
        size = len(str(item.get("text") or ""))
        if out and chars + size > MAX_RAW_CHARS:
            break
        out.append(item)
        chars += size
        if chars >= MAX_RAW_CHARS:
            break
    return out


def _prompt(raw_items: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    used = 0
    for item in batch_items(raw_items):
        if item.get("role") != "user":
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        separator = 2 if lines else 0
        remaining = MAX_INPUT - used - separator
        if remaining <= 0:
            break
        snippet = text[:remaining]
        lines.append(snippet)
        used += separator + len(snippet)
        if used >= MAX_INPUT:
            break
    return chr(10).join(lines)[:MAX_INPUT]


def _parse(text: str) -> list[dict[str, Any]] | None:
    value = text.strip()
    if value.startswith("```"):
        value = re.sub(r"^```[a-zA-Z]*\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    start = value.find("{")
    end = value.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(value[start:end + 1])
    except ValueError:
        return None
    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return None
    return [item for item in items if isinstance(item, dict)]


def _record_fallback(
    conn: sqlite3.Connection | None,
    raw_items: list[dict[str, Any]],
    *,
    tenant_id: str,
    model_hint: str,
    reason: str,
    detail: str = "",
) -> None:
    """Make a model-extraction fallback observable (log + audit row)."""
    thread_id = ""
    for item in raw_items:
        if isinstance(item, dict) and item.get("thread_id"):
            thread_id = str(item["thread_id"])
            break
    tlog.log(
        logger, 30, "memory.extract_fallback",
        tenant_id=tenant_id, thread_id=thread_id,
        model=model_hint, reason=reason, detail=detail[:200],
    )
    if conn is None:
        return
    try:
        extraction_jobs.record_failure(
            conn, tenant_id, raw_items, model=model_hint,
            error_code=reason,
            error_detail=detail or reason,
        )
    except Exception:  # noqa: BLE001 - failure persistence must not block turn
        pass
    try:
        from polyopus.domains.audit import service as audit

        audit.record(
            conn,
            tenant_id=tenant_id,
            action="memory.extract_fallback",
            result="failed",
            actor_id="system",
            resource_type="memory",
            resource_id=thread_id or model_hint,
            detail={
                "model": model_hint,
                "reason": reason,
                "threadId": thread_id,
                "detail": detail[:200],
            },
        )
    except Exception:  # noqa: BLE001 - observability must never block extraction
        pass


async def extract_with_model(
    conn: sqlite3.Connection,
    raw_items: list[dict[str, Any]],
    *,
    model_hint: str,
    tenant_id: str = "default",
    record_job: bool = True,
) -> list[Candidate] | None:
    """Return candidates, or None when the model is unavailable/invalid.

    Every fallback to the rule extractor is logged and recorded in the audit
    log (action `memory.extract_fallback`) with a stable reason.
    """
    hint = model_hint.strip()
    if not hint:
        return None
    prompt = _prompt(raw_items)
    if not prompt:
        return []
    try:
        resolved = Registry(conn, tenant_id=tenant_id).resolve(hint)
    except AppError as exc:
        reason = (
            "model_not_configured"
            if getattr(exc, "code", "") == "MODEL_NOT_CONFIGURED"
            else "model_unavailable"
        )
        _record_fallback(
            conn, raw_items, tenant_id=tenant_id, model_hint=hint,
            reason=reason, detail=str(exc),
        )
        return None
    except Exception as exc:  # noqa: BLE001 - extraction is best-effort
        _record_fallback(
            conn, raw_items, tenant_id=tenant_id, model_hint=hint,
            reason="model_unavailable", detail=str(exc),
        )
        return None
    if resolved.fake:
        _record_fallback(
            conn, raw_items, tenant_id=tenant_id, model_hint=hint,
            reason="fake_model_unsupported",
        )
        return None
    messages = (
        ChatMessage(role="system", content=SYSTEM_PROMPT),
        ChatMessage(role="user", content=prompt),
    )
    text = ""
    request = ModelRequest(
        model=resolved.model,
        messages=messages,
        temperature=0.1,
        max_output_tokens=MAX_OUTPUT_TOKENS,
        response_format="json_object",
        tenant_id=tenant_id,
        metadata={"purpose": "memory_extract"},
    )
    input_tokens = output_tokens = 0
    cached_tokens = cached_write_tokens = 0
    finish_reason = "error"
    stream_completed = False
    started = time.monotonic()
    try:
        async for delta in resolved.gateway.stream(request):
            if isinstance(delta, TextDelta):
                text += delta.text
            elif isinstance(delta, UsageDelta):
                input_tokens += int(delta.input_tokens or 0)
                output_tokens += int(delta.output_tokens or 0)
                cached_tokens += int(delta.cached_tokens or 0)
                cached_write_tokens += int(delta.cached_write_tokens or 0)
            elif isinstance(delta, FinishDelta):
                finish_reason = str(delta.reason or "stop")
                if delta.reason == "error":
                    _record_fallback(
                        conn, raw_items, tenant_id=tenant_id, model_hint=hint,
                        reason="provider_error", detail="finish_reason=error",
                    )
                    return None
        stream_completed = True
    except Exception as exc:  # noqa: BLE001 - extraction must never break a turn
        _record_fallback(
            conn, raw_items, tenant_id=tenant_id, model_hint=hint,
            reason="provider_error", detail=f"{type(exc).__name__}: {exc}",
        )
        return None
    finally:
        if conn is not None:
            from polyopus.domains.usage import service as usage_svc

            if stream_completed and finish_reason == "error":
                finish_reason = "stop"
            usage_svc.record_model_attempt(
                conn,
                gateway=resolved.gateway,
                request=request,
                source="memory_extraction",
                tenant_id=tenant_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                cached_write_tokens=cached_write_tokens,
                finish_reason=finish_reason,
                attempt_status=(
                    "completed" if stream_completed else "failed"
                ),
                duration_ms=int((time.monotonic() - started) * 1000),
                requested_model=hint,
                provider=str(getattr(resolved, "provider_id", "") or ""),
            )
    rows = _parse(text)
    if rows is None:
        _record_fallback(
            conn, raw_items, tenant_id=tenant_id, model_hint=hint,
            reason="invalid_json", detail=f"response_len={len(text)}",
        )
        return None

    out: list[Candidate] = []
    seen: set[str] = set()
    for row in rows[:MAX_ITEMS]:
        kind = str(row.get("kind") or "").strip().lower()
        text_value = str(row.get("text") or "").strip()
        if kind not in KINDS or not text_value or len(text_value) > MAX_TEXT:
            continue
        if screen_sensitive(text_value) or screen_ephemeral(text_value):
            continue
        key = re.sub(r"[\s，。,.!！？?：:；;、]+", "", text_value).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            confidence = float(row.get("confidence", 0.8))
        except (TypeError, ValueError):
            confidence = 0.8
        out.append(Candidate(
            kind=kind,
            text=text_value,
            confidence=max(0.0, min(confidence, 0.99)),
            source="model_inferred",
            evidence={"rule": "model_extractor", "model": resolved.model},
        ))
    if record_job:
        extraction_jobs.record_success(
            conn, tenant_id, raw_items, model=hint,
        )
    return out

async def retry_extraction_job(
    conn: sqlite3.Connection,
    tenant_id: str,
    job_id: str,
    *,
    owner_id: str | None = None,
) -> dict[str, Any]:
    """Retry one failed extraction job idempotently (D-05)."""
    from polyopus.domains.memory import service as memory_service

    try:
        job, raw_items = extraction_jobs.job_payload(conn, tenant_id, job_id)
    except KeyError as exc:
        raise AppError("MEMORY_NOT_FOUND", details={"jobId": job_id}) from exc
    if owner_id and job["ownerId"] and job["ownerId"] != owner_id:
        raise AppError("MEMORY_NOT_FOUND", details={"jobId": job_id})
    if job["status"] == "done":
        return job
    if extraction_jobs.lease_active(job):
        return job
    model_hint = str(job["model"] or "").strip()
    if not model_hint:
        failed = extraction_jobs.mark_failed(
            conn, tenant_id, job_id, error_code="model_not_configured",
            error_detail="job has no extractor model",
        )
        return failed or job
    lease_owner = f"retry:{owner_id or 'system'}"
    running = extraction_jobs.mark_running(
        conn, tenant_id, job_id, owner=lease_owner,
    )
    if running is None:
        return job
    if running["status"] != "running" or running.get("leaseOwner") != lease_owner:
        return running
    ids = list(job.get("rawEventIds") or [])
    # Restore event ids onto raw items (stored payloads may omit them).
    for index, item in enumerate(raw_items):
        if index < len(ids) and not item.get("_event_id"):
            item["_event_id"] = ids[index]
    candidates = await extract_with_model(
        conn, raw_items, model_hint=model_hint, tenant_id=tenant_id,
        record_job=False,
    )
    if candidates is None:
        return extraction_jobs.get_job(conn, tenant_id, job_id) or running
    if extraction_jobs.renew_lease(
        conn, tenant_id, job_id, owner=lease_owner,
    ) is None:
        return extraction_jobs.get_job(conn, tenant_id, job_id) or running

    thread_id = str(job["threadId"] or "")
    thread = None
    if thread_id:
        thread = conn.execute(
            "SELECT owner_id, COALESCE(agent_id, '') AS agent_id"
            " FROM threads WHERE tenant_id = ? AND thread_id = ?",
            (tenant_id, thread_id),
        ).fetchone()
    owner = str(job["ownerId"] or "")
    if not owner and thread is not None:
        candidate_owner = str(thread["owner_id"] or "")
        owner = candidate_owner if candidate_owner != "system" else ""
    agent_id = (
        str(thread["agent_id"]) if thread is not None and thread["agent_id"]
        else "agent:default"
    )
    if candidates:
        memory_service.stage_candidates(
            conn, tenant_id, agent_id, candidates, owner_id=owner or None,
        )
        memory_service.promote(
            conn, tenant_id, agent_id, owner_id=owner or None,
        )
    if ids:
        memory_service.mark_raw_processed(conn, tenant_id, ids)
    extraction_jobs.set_checkpoint(
        conn, tenant_id, job_id,
        {"stage": "candidates_staged", "candidateCount": len(candidates)},
        owner=lease_owner,
    )
    return extraction_jobs.mark_done(conn, tenant_id, job_id) or running

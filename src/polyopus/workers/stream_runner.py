"""Turn streaming and mode context helpers (P1-09 split from engine.py).

Owns turn row/user content loading, ask/plan/system prompt composition and a
single streamed model round with delta batching, cancellation and lease
heartbeats. Re-exported by ``workers/engine.py`` for compatibility.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from dataclasses import asdict
from typing import cast

from polyopus.domains.security import ai_guard
from polyopus.kernel.models import gateway as gateway_types
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventDraft, EventStore
from polyopus.platform.queue import lease
from polyopus.platform.telemetry import log as tlog
from polyopus.workers.engine_common import (
    _cancel_requested,
    _Cancelled,
    _traced_stream,
)
from polyopus.workers.turn_checkpoint import (
    HEARTBEAT_INTERVAL_SECONDS,
    LEASE_TTL_SECONDS,
    _StreamState,
)

logger = tlog.get_logger("polyopus.engine.stream")


def _turn(conn: sqlite3.Connection, turn_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM turns WHERE turn_id = ?", (turn_id,)).fetchone()
    if row is None:
        raise AppError("TURN_NOT_FOUND", details={"turn_id": turn_id})
    return cast(sqlite3.Row, row)


def _user_content(conn: sqlite3.Connection, turn_id: str) -> str:
    row = conn.execute(
        "SELECT content, content_json FROM messages"
        " WHERE turn_id = ? AND role = 'user' ORDER BY seq LIMIT 1",
        (turn_id,),
    ).fetchone()
    if not row:
        return ""
    from polyopus.domains.conversations import attachments as attachments_svc

    return attachments_svc.render_content(str(row[0]), row[1])


MODE_PROMPTS = {
    "ask": (
        "当前是 Ask 模式。不要执行任何工具，也不要修改工作区。"
        "先用 1-3 个关键问题澄清需求；如果信息足够，直接给出简短确认清单。"
        "需要提问时，在回答最后附一个 ```json 代码块，格式为 "
        '{"questions":[{"id":"q1","question":"问题","options":["选项A","选项B"]}]}；'
        "不要在该代码块外重复问题列表。等待用户回答后再进入执行。"
    ),
    "plan": (
        "当前是 Plan 模式。可以使用只读工具（读文件、检索知识/记忆、读取产物等）"
        "收集证据，但禁止写入、删除、外发、付费或任何产生副作用的工具；"
        "不要修改工作区。完成调查后必须调用 plan.submit 提交结构化计划："
        "标题、目标摘要、预算，以及带依赖、负责人、验收标准和预期产物的任务列表。"
        "提交后明确说明等待用户确认 plan_id 与 revision 后再执行，"
        "不要在确认前直接动手。"
    ),
}


def _mode_prompt(system_prompt: str, mode: str) -> str:
    instruction = MODE_PROMPTS.get(mode)
    parts = [system_prompt]
    if instruction:
        parts.append(instruction)
    parts.append(ai_guard.UNTRUSTED_POLICY)
    return "\n\n".join(part for part in parts if part)


def delta_window() -> tuple[int, float]:
    """O-16: configurable delta merge threshold (delta count, seconds)."""
    from polyopus.config import load_settings

    settings = load_settings()
    batch = max(1, int(settings.stream_delta_batch_deltas))
    flush_seconds = max(0, int(settings.stream_delta_flush_ms)) / 1000.0
    return batch, flush_seconds


async def _stream_round(
    store: EventStore,
    gateway: gateway_types.ModelGateway,
    request: gateway_types.ModelRequest,
    state: _StreamState,
    *,
    thread_id: str,
    turn_id: str,
    run_id: str,
    tenant_id: str,
    message_id: str,
    conn: sqlite3.Connection | None = None,
    owner: str | None = None,
    lease_token: str | None = None,
    provider_id: str | None = None,
    caps: gateway_types.ModelCaps | None = None,
) -> list[gateway_types.ToolCallDelta]:
    """Stream one model round into events; returns accumulated tool calls.

    `conn` enables cooperative cancellation: a human stop flips the turn to
    `cancel_requested` and the next delta check aborts the stream.
    `owner`/`lease_token` enable fenced lease heartbeats during long model
    streams."""
    if conn is not None and owner is not None and lease_token is not None:
        lease.assert_owned(conn, run_id, owner=owner, token=lease_token)
    calls: list[gateway_types.ToolCallDelta] = []
    state.reasoning = ""  # reasoning belongs to this round's assistant message
    round_no = state.model_rounds + 1
    attempt_started = time.monotonic()
    round_input = 0
    round_output = 0
    round_cached = 0
    round_cache_write = 0
    finish_reason = ""
    attempt_status = "failed"
    seen = 0
    last_heartbeat = time.monotonic()
    last_flush = time.monotonic()
    last_reasoning_flush = last_flush
    delta_batch, delta_flush_seconds = delta_window()
    pending_text: list[str] = []
    pending_reasoning: list[str] = []

    def flush_text() -> None:
        if not pending_text:
            return
        text = "".join(pending_text)
        pending_text.clear()
        index = state.index
        store.append(
            thread_id,
            "message.delta",
            {"message_id": message_id, "index": index, "text": text},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        state.index += 1
        if conn is not None:
            try:
                from polyopus.domains.orchestration.bridge import (
                    relay_delegation_delta,
                )

                relay_delegation_delta(
                    conn, store, tenant_id=tenant_id, thread_id=thread_id,
                    text=text, index=index, coalesced=len(text) > 80,
                )
            except Exception:  # noqa: BLE001 - progress relay is best effort
                pass

    def flush_reasoning() -> None:
        # Thinking models can emit one tiny ReasoningDelta per token; appending
        # every fragment as its own committed event saturated SQLite/SSE and
        # made the UI paint in bursts. Coalesce like text deltas.
        if not pending_reasoning:
            return
        text = "".join(pending_reasoning)
        pending_reasoning.clear()
        store.append(
            thread_id,
            "message.reasoning",
            {"message_id": message_id, "text": text},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )

    queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue(maxsize=64)

    async def pump() -> None:
        try:
            async for delta in _traced_stream(
                gateway, request, turn_id=turn_id, model=request.model,
            ):
                await queue.put(("delta", delta))
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 - relayed below
            await queue.put(("error", exc))
        else:
            await queue.put(("done", None))

    def heartbeat() -> None:
        nonlocal last_heartbeat
        if (
            conn is not None and owner
            and time.monotonic() - last_heartbeat >= HEARTBEAT_INTERVAL_SECONDS
        ):
            try:
                renewed = lease.heartbeat(
                    conn, run_id, owner, LEASE_TTL_SECONDS,
                    token=lease_token,
                )
            except sqlite3.Error:
                renewed = True
            last_heartbeat = time.monotonic()
            if not renewed:
                raise lease.LeaseLost(f"run {run_id} lease lost during stream")

    def record_attempt() -> None:
        state.finish_reason = finish_reason or "error"
        state.model_rounds = round_no
        if conn is None:
            return
        try:
            from polyopus.workers.engine_context import _record_usage

            effective_model = str(
                getattr(gateway, "last_model", "") or request.model,
            )
            effective_provider = str(
                getattr(gateway, "last_provider_id", "") or provider_id or "",
            )
            caps_used = None
            try:
                caps_used = gateway.capabilities(effective_model)
            except Exception:  # noqa: BLE001 - custom test gateways may omit it
                caps_used = caps
            caps_json = (
                json.dumps(asdict(caps_used), ensure_ascii=False, default=str)
                if caps_used is not None else ""
            )
            _record_usage(
                conn, store,
                tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
                run_id=run_id, model=effective_model, provider=effective_provider,
                requested_model=request.model, input_tokens=round_input,
                output_tokens=round_output, cached_tokens=round_cached,
                cached_write_tokens=round_cache_write,
                first_token_ms=state.first_token_ms,
                round=round_no, attempt=1, finish_reason=finish_reason or "error",
                attempt_status=attempt_status, caps_json=caps_json,
                duration_ms=int((time.monotonic() - attempt_started) * 1000),
            )
        except Exception as exc:  # noqa: BLE001 - accounting must not hide the stream error
            logger.warning(
                "model attempt usage record failed",
                extra={"turn_id": turn_id, "round": round_no, "error": str(exc)},
            )

    pump_task = asyncio.create_task(pump())
    try:
        while True:
            if conn is not None and _cancel_requested(conn, turn_id):
                raise _Cancelled
            try:
                kind, payload = await asyncio.wait_for(
                    queue.get(), timeout=0.25,
                )
            except TimeoutError:
                heartbeat()
                continue
            if kind == "done":
                attempt_status = "completed"
                if not finish_reason:
                    finish_reason = "tool_calls" if calls else "stop"
                break
            if kind == "error":
                if isinstance(payload, BaseException):
                    raise payload
                raise RuntimeError("model stream failed")
            delta = cast(gateway_types.ModelDelta, payload)
            seen += 1
            if seen % 16 == 0:
                heartbeat()
            if isinstance(delta, gateway_types.TextDelta):
                if pending_reasoning:
                    flush_reasoning()
                if state.first_token_ms is None:
                    state.first_token_ms = int(
                        (time.monotonic() - state.started) * 1000,
                    )
                state.text += delta.text
                pending_text.append(delta.text)
                if (
                    len(pending_text) >= delta_batch
                    or time.monotonic() - last_flush >= delta_flush_seconds
                ):
                    flush_text()
                    last_flush = time.monotonic()
            elif isinstance(delta, gateway_types.ReasoningDelta):
                # thinking models: stream it to the UI as a separate block, and
                # keep it for the next model round (DeepSeek requires it back).
                if pending_text:
                    flush_text()
                state.reasoning += delta.text
                pending_reasoning.append(delta.text)
                if (
                    len(pending_reasoning) >= delta_batch
                    or time.monotonic() - last_reasoning_flush >= delta_flush_seconds
                ):
                    flush_reasoning()
                    last_reasoning_flush = time.monotonic()
            elif isinstance(delta, gateway_types.ToolCallDelta):
                calls.append(delta)
            elif isinstance(delta, gateway_types.UsageDelta):
                round_input += delta.input_tokens
                round_output += delta.output_tokens
                round_cached += delta.cached_tokens
                round_cache_write += delta.cached_write_tokens
                state.input_tokens += delta.input_tokens
                state.output_tokens += delta.output_tokens
                state.cached_tokens += delta.cached_tokens
                state.cached_write_tokens += delta.cached_write_tokens
            elif isinstance(delta, gateway_types.FinishDelta):
                finish_reason = str(delta.reason)
    except _Cancelled:
        attempt_status = "cancelled"
        finish_reason = finish_reason or "cancelled"
        raise
    except BaseException:
        attempt_status = "failed"
        finish_reason = finish_reason or "error"
        # Keep what the user already saw before the stream died. Without
        # this flush the buffered partial answer is lost and a retry would
        # look like the first output only.
        try:
            flush_reasoning()
            flush_text()
        except Exception:  # noqa: BLE001 - never mask the model failure
            pass
        raise
    finally:
        if not pump_task.done():
            pump_task.cancel()
        try:
            await pump_task
        except (asyncio.CancelledError, Exception):
            pass
        record_attempt()
    flush_reasoning()
    if pending_text:
        # Short streams preserve at least two frames for incremental UI;
        # long streams coalesce per the configured delta window.
        if state.index == 0 and len(pending_text) > 1:
            pieces = list(pending_text)
            pending_text.clear()
            start_index = state.index
            drafts = [
                EventDraft(
                    thread_id=thread_id,
                    type="message.delta",
                    payload={
                        "message_id": message_id,
                        "index": start_index + offset,
                        "text": piece,
                    },
                    tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                )
                for offset, piece in enumerate(pieces)
            ]
            # One transaction for the whole short stream (O-16).
            store.append_many(drafts)
            state.index += len(pieces)
            if conn is not None:
                try:
                    from polyopus.domains.orchestration.bridge import (
                        relay_delegation_delta,
                    )

                    for offset, piece in enumerate(pieces):
                        relay_delegation_delta(
                            conn, store, tenant_id=tenant_id,
                            thread_id=thread_id, text=piece,
                            index=start_index + offset,
                        )
                except Exception:  # noqa: BLE001
                    pass
        else:
            flush_text()
    return calls


def _tool_messages_parts(
    calls: list[gateway_types.ToolCallDelta], tool_round: int, reasoning: str = ""
) -> gateway_types.ChatMessage:
    return gateway_types.ChatMessage(
        role="assistant",
        content="",
        reasoning_content=reasoning or None,
        tool_calls=tuple(
            gateway_types.ToolCallMessagePart(
                id=c.id or f"tc_{tool_round}",
                # Echo exactly the wire name the provider produced; MCP names
                # are already sanitized and builtin names may use dots.
                name=c.name,
                arguments_json=c.arguments_json,
            )
            for c in calls
        ),
    )

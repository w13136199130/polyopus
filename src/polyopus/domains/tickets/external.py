"""External ACP executor adapter + ticket runner integration (D-14).

The platform kernel stays the default executor. A ticket may opt into an
external agent (``codex`` / ``claude_code`` / ``dsh``) via the ticket
``executor`` hint; ``assign()`` records that kind and the turn worker drives
the external process instead of the built-in model loop.

Protocol: ACP (Agent Client Protocol) JSON-RPC 2.0 over stdio, covering the
subset needed to run a ticket:

1. ``initialize`` -> capability handshake
2. ``session/new`` -> create a session rooted at the ticket workspace
3. ``session/prompt`` -> submit the ticket instruction and stream
   ``session/update`` notifications (message chunks, thoughts, tool calls)
4. ``session/request_permission`` server requests are answered with
   ``cancelled`` because the external executor may only influence a Ticket
   through its final ``Report`` (docs/32 §6).

The adapter never mutates ticket state directly: it yields kernel
``ExecutorEvent`` values, and the turn worker writes the Report + events.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shlex
import signal
import sqlite3
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polyopus.kernel.executor import (
    Delta,
    ErrorEvent,
    ExecutionContext,
    ExecutorCaps,
    ExecutorEvent,
    Heartbeat,
    MandateRef,
    Progress,
    Reasoning,
    Report,
    ReportEvent,
    ToolCall,
    ToolResult,
)

EXECUTOR_KINDS = ("builtin", "codex", "claude_code", "dsh")
EXTERNAL_KINDS = ("codex", "claude_code", "dsh")
EXECUTOR_SETTING_FIELDS = {
    "codex": "codex_executor_command",
    "claude_code": "claude_code_executor_command",
    "dsh": "dsh_executor_command",
}
ACP_PROTOCOL_VERSION = 1
READ_HEARTBEAT_SECONDS = 15.0
DEFAULT_TIMEOUT_SECONDS = 900.0
EXECUTOR_EVENT_KIND = "executor_selected"


def normalize_executor(value: str | None, *, default: str = "builtin") -> str:
    clean = str(value or "").strip().lower()
    if not clean:
        return default
    if clean not in EXECUTOR_KINDS:
        from polyopus.platform.errors import AppError

        raise AppError(
            "VALIDATION_FAILED",
            details={
                "field": "executor", "reason": "unsupported_executor",
                "executor": clean, "allowed": list(EXECUTOR_KINDS),
            },
        )
    return clean


def set_executor_hint(
    conn: sqlite3.Connection,
    ticket_id: str,
    executor: str,
    *,
    by: str = "system",
    commit: bool = True,
) -> str:
    """Store the latest executor choice on the ticket timeline."""
    kind = normalize_executor(executor)
    tenant_row = conn.execute(
        "SELECT tenant_id FROM tickets WHERE ticket_id = ?", (ticket_id,)
    ).fetchone()
    if tenant_row is None:
        from polyopus.platform.errors import AppError

        raise AppError("TICKET_NOT_FOUND")
    tenant = str(tenant_row[0] or "default")
    conn.execute(
        """
        INSERT INTO timeline_events
          (event_id, tenant_id, ticket_id, kind, title, actor, payload_json,
           created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "tl_" + secrets.token_hex(8), tenant, ticket_id,
            EXECUTOR_EVENT_KIND, f"选择执行器：{kind}", by,
            json.dumps({"executor": kind, "by": by}, ensure_ascii=False),
            int(time.time()),
        ),
    )
    if commit:
        conn.commit()
    return kind


def executor_hint_of(conn: sqlite3.Connection, ticket_id: str) -> str:
    row = conn.execute(
        "SELECT payload_json FROM timeline_events WHERE ticket_id = ?"
        " AND kind = ? ORDER BY id DESC LIMIT 1",
        (ticket_id, EXECUTOR_EVENT_KIND),
    ).fetchone()
    if row is None or not row[0]:
        return "builtin"
    try:
        payload = json.loads(str(row[0]))
    except (TypeError, ValueError):
        return "builtin"
    raw = payload.get("executor") if isinstance(payload, dict) else None
    try:
        return normalize_executor(str(raw or "builtin"))
    except Exception:  # noqa: BLE001 - corrupt hint falls back safely
        return "builtin"


def parse_command(raw: str | Sequence[str]) -> list[str] | None:
    if isinstance(raw, (list, tuple)):
        parts = [str(item) for item in raw if str(item).strip()]
        return parts or None
    text = str(raw or "").strip()
    if not text:
        return None
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, list):
            parts = [str(item) for item in parsed if str(item).strip()]
            return parts or None
    try:
        tokens = shlex.split(text, posix=(os.name != "nt"))
    except ValueError:
        tokens = text.split()
    if os.name == "nt":
        cleaned: list[str] = []
        for token in tokens:
            if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
                token = token[1:-1]
            cleaned.append(token)
        tokens = cleaned
    return tokens or None


def configured_command(kind: str, settings: Any = None) -> list[str] | None:
    field_name = EXECUTOR_SETTING_FIELDS.get(kind)
    if field_name is None:
        return None
    if settings is None:
        from polyopus.config import load_settings

        settings = load_settings()
    raw = getattr(settings, field_name, "") or ""
    return parse_command(raw)


def _safe_env(extra: Mapping[str, str] | None, kind: str) -> dict[str, str]:
    keep = (
        "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "TEMP", "TMP",
        "LANG", "LC_ALL", "COMSPEC", "PYTHONIOENCODING", "PYTHONUTF8",
        "NODE_PATH", "PATHEXT", "APPDATA", "LOCALAPPDATA", "SHELL",
    )
    env: dict[str, str] = {
        key: value for key, value in os.environ.items() if key in keep
    }
    for key, value in (extra or {}).items():
        name = str(key).strip()
        if name and isinstance(value, (str, int, float, bool)):
            env[name] = str(value)
    env["POLY_EXECUTOR_KIND"] = kind
    env.setdefault("NO_COLOR", "1")
    return env


class AcpProtocolError(RuntimeError):
    """Raised when the external process breaks the ACP JSON-RPC contract."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message or code


class AcpExecutor:
    """ACP JSON-RPC stdio client implementing the kernel Executor port."""

    kind: Any = "codex"

    def __init__(
        self,
        kind: str,
        command: Sequence[str],
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        env: Mapping[str, str] | None = None,
        heartbeat_seconds: float = READ_HEARTBEAT_SECONDS,
    ) -> None:
        self.kind = normalize_executor(kind)
        self.command = [str(item) for item in command]
        self.timeout_seconds = max(1.0, float(timeout_seconds))
        self.env = dict(env or {})
        self.heartbeat_seconds = max(0.05, float(heartbeat_seconds))
        self._active: dict[str, asyncio.subprocess.Process] = {}

    def capabilities(self) -> ExecutorCaps:
        return ExecutorCaps(
            streaming=True, tools=True, approvals=False,
            event_granularity="token",
        )

    async def execute(self, ctx: ExecutionContext) -> AsyncIterator[ExecutorEvent]:
        key = ctx.turn_id
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.command,
                cwd=str(ctx.workspace),
                env=_safe_env(self.env, self.kind),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=(os.name != "nt"),
                limit=1024 * 1024,
            )
        except OSError as exc:
            yield ErrorEvent(
                code="EXTERNAL_EXECUTOR_SPAWN_FAILED",
                retryable=False,
                message=f"无法启动外部执行器 {self.kind}: {exc}",
            )
            return
        self._active[key] = proc
        inbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        stderr_tail: list[bytes] = []
        reader = asyncio.create_task(_read_stdout(proc, inbox))
        drain = asyncio.create_task(_drain_stderr(proc, stderr_tail))
        deadline = time.monotonic() + self.timeout_seconds
        next_id = 1
        try:
            init_box: dict[str, Any] = {}
            await self._send(proc, {
                "jsonrpc": "2.0", "id": next_id, "method": "initialize",
                "params": {
                    "protocolVersion": ACP_PROTOCOL_VERSION,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                },
            })
            init_events = self._wait_response(
                proc, inbox, next_id, deadline, stderr_tail, init_box,
            )
            async for event in init_events:
                yield event
            if "error" in init_box.get("response", {}):
                err = init_box["response"]["error"]
                yield ErrorEvent(
                    code="EXTERNAL_EXECUTOR_PROTOCOL_ERROR",
                    retryable=False,
                    message=f"ACP initialize 失败：{_error_text(err)}",
                )
                return
            next_id += 1

            session_box: dict[str, Any] = {}
            await self._send(proc, {
                "jsonrpc": "2.0", "id": next_id, "method": "session/new",
                "params": {
                    "cwd": str(ctx.workspace),
                    "mcpServers": [],
                },
            })
            session_events = self._wait_response(
                proc, inbox, next_id, deadline, stderr_tail, session_box,
            )
            async for event in session_events:
                yield event
            session_response = session_box.get("response", {})
            if "error" in session_response:
                yield ErrorEvent(
                    code="EXTERNAL_EXECUTOR_PROTOCOL_ERROR",
                    retryable=False,
                    message=(
                        "ACP session/new 失败："
                        f"{_error_text(session_response['error'])}"
                    ),
                )
                return
            result = session_response.get("result")
            session_id = str(
                (result.get("sessionId") or result.get("session_id") or "")
                if isinstance(result, dict) else ""
            )
            if not session_id:
                yield ErrorEvent(
                    code="EXTERNAL_EXECUTOR_PROTOCOL_ERROR",
                    retryable=False,
                    message="ACP session/new 未返回 sessionId",
                )
                return
            next_id += 1

            instruction = ctx.prompt or ctx_ticket_prompt(ctx)
            prompt_box: dict[str, Any] = {}
            await self._send(proc, {
                "jsonrpc": "2.0", "id": next_id, "method": "session/prompt",
                "params": {
                    "sessionId": session_id,
                    "prompt": [{"type": "text", "text": instruction}],
                },
            })
            prompt_events = self._wait_response(
                proc, inbox, next_id, deadline, stderr_tail, prompt_box,
                allow_updates=True,
            )
            last_text = [""]
            async for event in prompt_events:
                if isinstance(event, Delta):
                    last_text.append(event.content)
                yield event
            response = prompt_box.get("response", {})
            if "error" in response:
                yield ErrorEvent(
                    code="EXTERNAL_EXECUTOR_PROTOCOL_ERROR",
                    retryable=False,
                    message=(
                        "ACP session/prompt 失败："
                        f"{_error_text(response['error'])}"
                    ),
                )
                return
            prompt_result = response.get("result")
            stop_reason = str(
                (
                    prompt_result.get("stopReason")
                    or prompt_result.get("stop_reason")
                    if isinstance(prompt_result, dict) else ""
                ) or "end_turn"
            )
            final_text = "".join(last_text).strip()
            state, summary = _report_for_stop_reason(
                stop_reason, final_text, self.kind,
            )
            yield ReportEvent(Report(
                state=state,
                summary=summary,
                progress=1.0 if state == "ready" else 0.0,
                facts={
                    "executor": self.kind,
                    "sessionId": session_id,
                    "stopReason": stop_reason,
                    "workspace": str(ctx.workspace),
                },
                usage=_usage_from_result(prompt_result),
            ))
        except (TimeoutError, AcpProtocolError, OSError) as exc:
            code = (
                "EXTERNAL_EXECUTOR_TIMEOUT"
                if isinstance(exc, asyncio.TimeoutError)
                else getattr(exc, "code", "EXTERNAL_EXECUTOR_FAILED")
            )
            message = str(exc) or "外部执行器执行失败"
            tail = b"".join(stderr_tail).decode("utf-8", errors="replace").strip()
            if tail:
                message = f"{message} ({tail[-300:]})"
            yield ErrorEvent(code=code, retryable=False, message=message)
        finally:
            self._active.pop(key, None)
            reader.cancel()
            drain.cancel()
            await _terminate(proc)
            for task in (reader, drain):
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    async def resume(self, run_id: str) -> AsyncIterator[ExecutorEvent]:
        yield ErrorEvent(
            code="EXTERNAL_EXECUTOR_RESUME_UNSUPPORTED",
            retryable=False,
            message=(
                f"外部执行器会话 {run_id} 不支持跨进程恢复；"
                "请重新派工以启动新的 ACP session"
            ),
        )

    async def cancel(self, run_id: str) -> None:
        proc = self._active.get(run_id)
        if proc is None:
            return
        try:
            await self._send(proc, {
                "jsonrpc": "2.0", "method": "session/cancel",
                "params": {"sessionId": run_id},
            })
        except Exception:  # noqa: BLE001 - best effort before termination
            pass
        await _terminate(proc)

    async def _send(
        self, proc: asyncio.subprocess.Process, payload: dict[str, Any],
    ) -> None:
        if proc.stdin is None:
            raise AcpProtocolError("EXTERNAL_EXECUTOR_STDIN_MISSING")
        proc.stdin.write(
            (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"),
        )
        await proc.stdin.drain()

    async def _wait_response(
        self,
        proc: asyncio.subprocess.Process,
        inbox: asyncio.Queue[dict[str, Any] | None],
        request_id: int,
        deadline: float,
        stderr_tail: list[bytes],
        box: dict[str, Any],
        *,
        allow_updates: bool = False,
    ) -> AsyncIterator[ExecutorEvent]:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                await self.cancel("")
                raise TimeoutError("external executor timed out")
            timeout = min(remaining, self.heartbeat_seconds)
            try:
                message = await asyncio.wait_for(inbox.get(), timeout=timeout)
            except TimeoutError:
                if time.monotonic() >= deadline:
                    raise
                yield Heartbeat(at=int(time.time()))
                continue
            if message is None:
                tail = b"".join(stderr_tail).decode(
                    "utf-8", errors="replace",
                ).strip()
                raise AcpProtocolError(
                    "EXTERNAL_EXECUTOR_EXITED",
                    "外部执行器在返回结果前退出"
                    + (f"：{tail[-300:]}" if tail else ""),
                )
            if "id" in message and "method" in message:
                await self._handle_server_request(proc, message)
                continue
            if "id" in message and "method" not in message:
                if message.get("id") == request_id:
                    box["response"] = message
                    return
                continue
            method = str(message.get("method") or "")
            if method == "session/update":
                if allow_updates:
                    for event in _events_from_update(message.get("params")):
                        yield event
                continue

    async def _handle_server_request(
        self, proc: asyncio.subprocess.Process, message: dict[str, Any],
    ) -> None:
        method = str(message.get("method") or "")
        request_id = message.get("id")
        if method == "session/request_permission":
            await self._send(proc, {
                "jsonrpc": "2.0", "id": request_id,
                "result": {"outcome": {"outcome": "cancelled"}},
            })
            return
        await self._send(proc, {
            "jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32601, "message": f"method not supported: {method}"},
        })


def ctx_ticket_prompt(ctx: ExecutionContext) -> str:
    """Fallback prompt; callers attach the real instruction via ``_set_prompt``."""
    ticket = ctx.ticket_id or ctx.turn_id
    return f"请完成工单 {ticket}。"


def make_execution_context(
    *,
    tenant_id: str,
    turn_id: str,
    ticket_id: str | None,
    workspace: Path,
    trace_id: str,
    mandate: MandateRef | None = None,
    budget_micros: int | None = None,
    prompt: str = "",
) -> ExecutionContext:
    """Build an ExecutionContext carrying the prompt for the ACP client."""
    return ExecutionContext(
        tenant_id=tenant_id,
        turn_id=turn_id,
        ticket_id=ticket_id,
        workspace=workspace,
        trace_id=trace_id,
        mandate=mandate,
        budget_micros=budget_micros,
        prompt=prompt,
    )


def _events_from_update(params: Any) -> list[ExecutorEvent]:
    if not isinstance(params, dict):
        return []
    update = params.get("update")
    if not isinstance(update, dict):
        return []
    kind = str(update.get("sessionUpdate") or update.get("session_update") or "")
    if kind in ("agent_message_chunk", "agent_thought_chunk"):
        content = update.get("content")
        text = ""
        if isinstance(content, dict):
            text = str(content.get("text") or "")
        elif isinstance(content, str):
            text = content
        if not text:
            return []
        return [
            Delta(content=text)
            if kind == "agent_message_chunk" else Reasoning(content=text)
        ]
    if kind == "tool_call":
        raw_input = update.get("rawInput", update.get("raw_input"))
        args = raw_input if isinstance(raw_input, dict) else {}
        title = str(
            update.get("title") or update.get("kind") or update.get("toolCallId")
            or "acp.tool"
        )
        return [ToolCall(tool_key=title, args=args)]
    if kind == "tool_call_update":
        call_id = str(update.get("toolCallId") or update.get("tool_call_id") or "")
        if not call_id:
            return []
        ref = f"acp:{call_id}"
        status = str(update.get("status") or "")
        if status in ("completed", "failed"):
            return [ToolResult(ref=ref)]
        return []
    if kind == "plan":
        entries = update.get("entries")
        count = len(entries) if isinstance(entries, list) else 0
        return [Progress(pct=0.5, summary=f"plan entries={count}")]
    return []


def _report_for_stop_reason(
    stop_reason: str, final_text: str, kind: str,
) -> tuple[Any, str]:
    from polyopus.kernel.executor import ExecutorState

    if stop_reason in ("cancelled", "canceled"):
        return "dropped", final_text or "外部执行器已取消"
    if stop_reason in ("end_turn", "stop", "completed"):
        state: ExecutorState = "ready"
        return state, final_text or f"{kind} 执行器已完成"
    if stop_reason in ("max_tokens", "max_turn_requests", "refusal"):
        state = "failed"
        return state, final_text or f"外部执行器停止：{stop_reason}"
    return "ready", final_text or f"{kind} 执行器已完成"


def _usage_from_result(prompt_result: Any) -> Any:
    from polyopus.kernel.executor import Usage

    if not isinstance(prompt_result, dict):
        return Usage()
    raw = prompt_result.get("usage")
    if not isinstance(raw, dict):
        return Usage()
    tokens = raw.get("totalTokens") or raw.get("total_tokens") or 0
    cost = raw.get("costMicros") or raw.get("cost_micros") or 0
    try:
        return Usage(tokens=int(tokens), cost_micros=int(cost))
    except (TypeError, ValueError):
        return Usage()


def _error_text(error: Any) -> str:
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "unknown error")
    return str(error)


async def _read_stdout(
    proc: asyncio.subprocess.Process, inbox: asyncio.Queue[dict[str, Any] | None],
) -> None:
    assert proc.stdout is not None
    try:
        while True:
            line = await proc.stdout.readline()
            if not line:
                await inbox.put(None)
                return
            text = line.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            try:
                parsed = json.loads(text)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                await inbox.put(parsed)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - reader ends; waiter sees EOF/exit
        await inbox.put(None)


async def _drain_stderr(
    proc: asyncio.subprocess.Process, sink: list[bytes],
) -> None:
    if proc.stderr is None:
        return
    try:
        while True:
            chunk = await proc.stderr.read(4096)
            if not chunk:
                return
            sink.append(chunk)
            if sum(len(item) for item in sink) > 8192:
                del sink[:-2]
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - diagnostics only
        return


def _signal_process_group(proc: asyncio.subprocess.Process, sig: int) -> bool:
    killpg = getattr(os, "killpg", None)
    getpgid = getattr(os, "getpgid", None)
    if os.name == "nt" or killpg is None or getpgid is None or not proc.pid:
        return False
    try:
        killpg(getpgid(proc.pid), sig)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        if not _signal_process_group(proc, signal.SIGTERM):
            proc.terminate()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=3.0)
    except TimeoutError:
        try:
            sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
            if not _signal_process_group(proc, sigkill):
                proc.kill()
        except (ProcessLookupError, OSError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except TimeoutError:
            pass


@dataclass(frozen=True)
class ExternalTurnResult:
    state: str
    summary: str
    report: Report


def is_external_turn(conn: sqlite3.Connection, turn_id: str) -> bool:
    row = conn.execute(
        "SELECT executor FROM assignments a JOIN turns t"
        " ON t.tenant_id = a.tenant_id AND t.ticket_id = a.ticket_id"
        " WHERE t.turn_id = ? ORDER BY a.id DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    return row is not None and str(row["executor"] or "") in EXTERNAL_KINDS


def _build_executor(
    kind: str, settings: Any | None = None,
) -> AcpExecutor:
    from polyopus.config import load_settings
    from polyopus.platform.errors import AppError

    cfg = settings or load_settings()
    command = configured_command(kind, cfg)
    if not command:
        raise AppError(
            "SERVICE_UNAVAILABLE",
            message=f"外部执行器未配置：{kind}",
            details={
                "reason": "executor_not_configured",
                "executor": kind,
                "setting": EXECUTOR_SETTING_FIELDS.get(kind),
            },
        )
    timeout_raw = getattr(cfg, "acp_executor_timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    try:
        timeout = float(timeout_raw)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT_SECONDS
    extra_env = getattr(cfg, "acp_executor_env", None)
    env = dict(extra_env) if isinstance(extra_env, dict) else {}
    return AcpExecutor(
        kind, command, timeout_seconds=timeout, env=env,
    )


async def run_external_turn(
    conn: sqlite3.Connection,
    store: Any,
    turn_id: str,
    *,
    owner: str = "engine",
    workspace: Path | None = None,
) -> str:
    """Execute one queued ticket turn through its external ACP executor."""
    from polyopus.config import load_settings
    from polyopus.kernel.executor import Report as ReportModel
    from polyopus.platform.db.tx import transaction
    from polyopus.platform.errors import AppError
    from polyopus.platform.events import projection
    from polyopus.platform.queue import lease
    from polyopus.workers import turn_checkpoint
    from polyopus.workers.engine_common import _now, _set_turn_status
    from polyopus.workers.engine_context import _scoped_workspace
    from polyopus.workers.stream_runner import _user_content
    from polyopus.workers.turn_finalize import _finish

    turn = conn.execute(
        "SELECT * FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    if turn is None:
        raise AppError("TURN_NOT_FOUND", details={"turnId": turn_id})
    tenant_id = str(turn["tenant_id"])
    thread_id = str(turn["thread_id"])
    ticket_id = str(turn["ticket_id"]) if turn["ticket_id"] else None
    if not ticket_id:
        raise AppError(
            "SERVICE_UNAVAILABLE",
            details={"reason": "external_executor_requires_ticket"},
        )
    assignment = conn.execute(
        "SELECT * FROM assignments WHERE ticket_id = ?"
        " ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    if assignment is None or str(assignment["executor"] or "") not in EXTERNAL_KINDS:
        raise AppError(
            "SERVICE_UNAVAILABLE",
            details={"reason": "external_assignment_missing"},
        )
    assignment_id = str(assignment["assignment_id"])
    kind = str(assignment["executor"])
    executor = _build_executor(kind)

    existing = conn.execute(
        "SELECT status, attempt FROM runs WHERE turn_id = ?"
        " ORDER BY attempt DESC LIMIT 1",
        (turn_id,),
    ).fetchone()
    if existing is not None and str(existing["status"]) in (
        "leased", "running", "waiting",
    ):
        raise AppError(
            "THREAD_TURN_ACTIVE",
            details={"turn_id": turn_id, "status": str(existing["status"])},
        )
    attempt = 1 if existing is None else int(existing["attempt"]) + 1
    run_id = "run_" + secrets.token_hex(8)
    now = _now()
    try:
        with transaction(conn):
            conn.execute(
                """
                INSERT INTO runs
                  (tenant_id, run_id, turn_id, attempt, status, lease_owner,
                   lease_until, heartbeat_at, last_step_idx, started_at,
                   capabilities_hash)
                VALUES (?, ?, ?, ?, 'leased', ?, ?, ?, -1, ?, ?)
                """,
                (
                    tenant_id, run_id, turn_id, attempt, owner,
                    now + turn_checkpoint.LEASE_TTL_SECONDS, now, now,
                    f"external:{kind}",
                ),
            )
    except sqlite3.IntegrityError as exc:
        raise AppError(
            "THREAD_TURN_ACTIVE", details={"turn_id": turn_id, "status": "race"},
        ) from exc
    conn.commit()
    lease_token = lease.claim(
        conn, run_id, owner, turn_checkpoint.LEASE_TTL_SECONDS,
    )
    if not lease_token:
        raise lease.LeaseLost(f"run {run_id} is owned by another worker")
    lease.start_heartbeat(
        conn, run_id, owner, lease_token,
        ttl=turn_checkpoint.LEASE_TTL_SECONDS,
        interval=turn_checkpoint.HEARTBEAT_INTERVAL_SECONDS,
    )
    _set_turn_status(conn, turn_id, "running", now)
    store.append(
        thread_id,
        "turn.started",
        {
            "turn_id": turn_id, "run_id": run_id, "attempt": attempt,
            "model": kind, "mode": str(turn["mode"] or "act"),
            "executor": kind,
        },
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )

    message_id = "msg_" + secrets.token_hex(8)
    projection.apply(conn, store.append(
        thread_id,
        "message.started",
        {"message_id": message_id, "role": "assistant", "index": 0},
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    ))
    conn.commit()

    settings = load_settings()
    base_ws = workspace or Path(settings.workspace_dir)
    scoped_workspace = _scoped_workspace(
        conn, tenant_id=tenant_id, thread_id=thread_id, base=base_ws,
    )
    scoped_workspace.mkdir(parents=True, exist_ok=True)

    mandate_row = conn.execute(
        "SELECT policy_version, scope_json FROM mandates WHERE ticket_id = ?"
        " ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    mandate: MandateRef | None = None
    if mandate_row is not None:
        try:
            scope_raw = json.loads(str(mandate_row["scope_json"] or "[]"))
        except (TypeError, ValueError):
            scope_raw = []
        scope = tuple(str(item) for item in scope_raw) if isinstance(scope_raw, list) else ()
        mandate = MandateRef(
            ticket_id=ticket_id,
            policy_version=int(mandate_row["policy_version"] or 1),
            scope=scope,
        )
    ticket_row = conn.execute(
        "SELECT budget_json FROM tickets WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()
    budget_micros: int | None = None
    if ticket_row is not None and ticket_row["budget_json"]:
        try:
            budget_doc = json.loads(str(ticket_row["budget_json"]))
        except (TypeError, ValueError):
            budget_doc = {}
        if isinstance(budget_doc, dict):
            raw_budget = budget_doc.get("max_cost_micros")
            if raw_budget is not None:
                try:
                    budget_micros = int(raw_budget)
                except (TypeError, ValueError):
                    budget_micros = None
    prompt = _user_content(conn, turn_id) or str(ticket_id)
    ctx = make_execution_context(
        tenant_id=tenant_id,
        turn_id=turn_id,
        ticket_id=ticket_id,
        workspace=scoped_workspace,
        trace_id=run_id,
        mandate=mandate,
        budget_micros=budget_micros,
        prompt=prompt,
    )

    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    report: ReportModel | None = None
    delta_index = 0
    cancelled = False
    tool_names: dict[str, str] = {}
    try:
        async for event in executor.execute(ctx):
            turn_status = conn.execute(
                "SELECT status FROM turns WHERE turn_id = ?", (turn_id,),
            ).fetchone()
            if turn_status is not None and str(turn_status[0]) == "cancel_requested":
                cancelled = True
                await executor.cancel(turn_id)
                break
            if isinstance(event, Delta):
                text_parts.append(event.content)
                store.append(
                    thread_id,
                    "message.delta",
                    {
                        "message_id": message_id,
                        "index": delta_index,
                        "text": event.content,
                    },
                    tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                )
                delta_index += 1
            elif isinstance(event, Reasoning):
                reasoning_parts.append(event.content)
                store.append(
                    thread_id,
                    "message.reasoning",
                    {"message_id": message_id, "text": event.content},
                    tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                )
            elif isinstance(event, ToolCall):
                call_id = "acp_" + secrets.token_hex(5)
                tool_names[call_id] = event.tool_key
                try:
                    args_preview = json.dumps(
                        dict(event.args), ensure_ascii=False,
                    )[:500]
                except (TypeError, ValueError):
                    args_preview = "{}"
                store.append(
                    thread_id,
                    "tool.started",
                    {
                        "tool_call_id": call_id,
                        "name": event.tool_key,
                        "tool_key": f"external.{kind}.{event.tool_key}",
                        "source": "external",
                        "risk": "high",
                        "args_digest": str(len(args_preview)),
                        "args_preview": args_preview,
                    },
                    tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                )
            elif isinstance(event, ToolResult):
                call_id = event.ref.removeprefix("acp:")
                store.append(
                    thread_id,
                    "tool.completed",
                    {
                        "tool_call_id": call_id,
                        "name": tool_names.get(call_id, "acp.tool"),
                        "ok": True,
                        "summary": f"ACP tool result {call_id}",
                    },
                    tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                )
            elif isinstance(event, Progress):
                try:
                    conn.execute(
                        "UPDATE assignments SET progress = ?"
                        " WHERE assignment_id = ?",
                        (max(0.0, min(1.0, float(event.pct))), assignment_id),
                    )
                    conn.commit()
                except sqlite3.Error:
                    pass
            elif isinstance(event, Heartbeat):
                conn.execute(
                    "UPDATE assignments SET heartbeat_at = ?"
                    " WHERE assignment_id = ?",
                    (_now(), assignment_id),
                )
                conn.commit()
            elif isinstance(event, ReportEvent):
                report = event.report
            elif isinstance(event, ErrorEvent):
                code = str(event.code or "")
                if code == "EXTERNAL_EXECUTOR_TIMEOUT":
                    raise AppError(
                        "SERVICE_UNAVAILABLE",
                        message=event.message or "外部执行器超时",
                        details={
                            "reason": "external_executor_timeout",
                            "executor": kind,
                            "retryable": event.retryable,
                        },
                    )
                raise AppError(
                    "SERVICE_UNAVAILABLE",
                    message=event.message or "外部执行器失败",
                    details={
                        "reason": "external_executor_failed",
                        "executor": kind,
                        "executorCode": code,
                        "retryable": event.retryable,
                    },
                )
    except (AppError, lease.LeaseLost):
        raise
    except Exception as exc:  # noqa: BLE001 - terminalize unexpected failures
        raise AppError(
            "SERVICE_UNAVAILABLE",
            message=f"外部执行器异常：{exc}",
            details={"reason": "external_executor_error", "executor": kind},
        ) from exc

    state = turn_checkpoint._StreamState(
        text="".join(text_parts),
        reasoning="".join(reasoning_parts),
    )
    if cancelled:
        projection.apply(conn, store.append(
            thread_id,
            "message.failed",
            {
                "message_id": message_id,
                "blocks": turn_checkpoint._message_blocks(state),
                "reason": "cancelled",
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        ))
        _finish(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, status="cancelled",
            note=f"external:{kind}", owner=owner, lease_token=lease_token,
        )
        return "cancelled"
    if report is None:
        raise AppError(
            "SERVICE_UNAVAILABLE",
            message="外部执行器未返回 Report",
            details={"reason": "external_executor_no_report", "executor": kind},
        )
    final_text = state.text.strip() or report.summary
    state.text = final_text
    if report.state == "ready":
        turn_status = "completed"
    elif report.state == "dropped":
        turn_status = "cancelled"
    else:
        turn_status = "failed"
    if turn_status == "completed":
        projection.apply(conn, store.append(
            thread_id,
            "message.completed",
            {
                "message_id": message_id,
                "blocks": turn_checkpoint._message_blocks(state),
                "finish_reason": "stop",
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        ))
    else:
        projection.apply(conn, store.append(
            thread_id,
            "message.failed",
            {
                "message_id": message_id,
                "blocks": turn_checkpoint._message_blocks(state),
                "reason": (
                    "cancelled" if turn_status == "cancelled"
                    else str(report.state)
                ),
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        ))
    conn.commit()
    facts = {
        **dict(report.facts),
        "executor": kind,
        "reportState": report.state,
        "usage": {
            "tokens": report.usage.tokens,
            "costMicros": report.usage.cost_micros,
        },
        "artifacts": [
            {"kind": item.kind, "url": item.url, "ref": item.ref}
            for item in report.artifacts
        ],
        "assignmentId": assignment_id,
    }
    if facts["usage"]["tokens"] or facts["usage"]["costMicros"]:
        conn.execute(
            "INSERT INTO usage_ledger"
            " (tenant_id, entry_id, ticket_id, turn_id, model, provider, source,"
            "  input_tokens, output_tokens, cost_micros, currency,"
            "  price_version, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, 'executor', 0, ?, ?, 'CNY', 'acp', ?)",
            (
                tenant_id, "us_" + secrets.token_hex(8), ticket_id, turn_id,
                kind, kind, int(report.usage.tokens),
                int(report.usage.cost_micros), _now(),
            ),
        )
        from polyopus.domains.usage import service as usage_svc

        usage_svc.refresh_ticket_cost(conn, ticket_id, tenant_id=tenant_id)
        conn.commit()
    store.append(
        thread_id,
        "executor.reported",
        {
            "executor": kind,
            "assignment_id": assignment_id,
            "state": report.state,
            "summary": report.summary,
            "facts": facts,
        },
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    if turn_status == "failed":
        fail_message = report.summary or "外部执行器报告失败"
        turn_checkpoint.fail_turn(
            conn, store, turn_id,
            code="SERVICE_UNAVAILABLE", message=fail_message,
        )
        return "failed"
    if turn_status == "cancelled":
        _finish(
            conn, store, tenant_id=tenant_id, thread_id=thread_id,
            turn_id=turn_id, run_id=run_id, status="cancelled",
            note=f"external:{kind}", owner=owner, lease_token=lease_token,
        )
        return "cancelled"
    _finish(
        conn, store, tenant_id=tenant_id, thread_id=thread_id,
        turn_id=turn_id, run_id=run_id, status="completed",
        note=f"external:{kind}", owner=owner, lease_token=lease_token,
    )
    return "completed"


__all__ = [
    "ACP_PROTOCOL_VERSION",
    "EXECUTOR_EVENT_KIND",
    "EXECUTOR_KINDS",
    "EXTERNAL_KINDS",
    "AcpExecutor",
    "ExternalTurnResult",
    "configured_command",
    "ctx_ticket_prompt",
    "executor_hint_of",
    "is_external_turn",
    "make_execution_context",
    "normalize_executor",
    "parse_command",
    "run_external_turn",
    "set_executor_hint",
]

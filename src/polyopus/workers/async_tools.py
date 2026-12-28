"""Bounded async tool execution (V05-17 / LV1-05).

An ``execution="async"`` tool is not run inside the turn's worker slot. The
engine persists a ``tool_calls`` row (status=running) and hands the model an
immediate handle. Actual tool work runs in an isolated child process launched
by a bounded supervisor executor:

- per-process / per-tenant / per-turn concurrency quotas reject excess starts
  with a clear ``async_tool_concurrency_limit`` error;
- timeout or user cancel kills the child process group, so no blocked work
  thread/process remains;
- the supervisor heartbeats the row; on restart ``recover_orphaned_async_calls``
  marks interrupted jobs failed and emits ``tool.failed``.

When the job settles it writes the contract event **with the original turn_id**:
``tool.async_completed`` / ``tool.async_cancelled`` / ``tool.failed``.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polyopus.domains.tools.async_control import (
    cancel_async,
    cancel_for_thread,
    cancel_for_turn,
    drop_cancel_event,
    make_cancel_event,
)
from polyopus.platform.db import migrator
from polyopus.platform.db.tx import transaction
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.async_tools")

ARTIFACT_INLINE_LIMIT = 8000
DEFAULT_TIMEOUT_SECONDS = 300.0
_POLL_SECONDS = 0.05
_HEARTBEAT_SECONDS = 5.0
_DB_POLL_SECONDS = 0.25
# Running rows whose supervisor heartbeat is older than this no longer count
# against concurrency quotas (orphan sweep marks them interrupted).
STALE_HEARTBEAT_SECONDS = 300
_EXECUTOR_ID = f"{socket.gethostname()}:{os.getpid()}:{secrets.token_hex(4)}"


@dataclass(frozen=True)
class AsyncToolLimits:
    max_workers: int = 8
    max_per_tenant: int = 4
    max_per_turn: int = 2


_LIMITS: AsyncToolLimits | None = None
_EXECUTOR_LOCK = threading.Lock()
_EXECUTOR: ThreadPoolExecutor | None = None


def configure_limits(settings: Any | None = None) -> AsyncToolLimits:
    """Install process-wide async-tool quotas from Settings/env (test hook)."""
    global _LIMITS
    if isinstance(settings, AsyncToolLimits):
        _LIMITS = settings
        return settings
    effective = settings
    if effective is None:
        try:
            from polyopus.config import load_settings

            effective = load_settings()
        except Exception:  # noqa: BLE001 - fall back to defaults
            effective = None

    def _positive(name: str, default: int) -> int:
        raw = getattr(effective, name, default) if effective is not None else default
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = default
        return max(1, value)

    _LIMITS = AsyncToolLimits(
        max_workers=_positive("async_tool_max_workers", 8),
        max_per_tenant=_positive("async_tool_max_per_tenant", 4),
        max_per_turn=_positive("async_tool_max_per_turn", 2),
    )
    return _LIMITS


def _limits() -> AsyncToolLimits:
    return _LIMITS if _LIMITS is not None else configure_limits(None)


def _executor(max_workers: int) -> ThreadPoolExecutor:
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        if _EXECUTOR is None:
            _EXECUTOR = ThreadPoolExecutor(
                max_workers=max(1, max_workers),
                thread_name_prefix="async-tool-supervisor",
            )
        return _EXECUTOR


def shutdown_async_tools(
    *,
    conn: sqlite3.Connection | None = None,
    db_path: Path | None = None,
    wait: bool = False,
) -> dict[str, Any]:
    """O-18: close the supervisor executor and kill our child processes."""
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        executor = _EXECUTOR
        _EXECUTOR = None
    executor_closed = executor is not None
    if executor is not None:
        executor.shutdown(wait=wait, cancel_futures=True)
    killed = 0
    own_conn = False
    if conn is None and db_path is not None:
        try:
            if Path(db_path).exists():
                conn = migrator.connect(Path(db_path))
                own_conn = True
        except Exception:  # noqa: BLE001 - best effort during shutdown
            conn = None
    if conn is not None:
        try:
            rows = conn.execute(
                "SELECT child_pid FROM tool_calls"
                " WHERE status = 'running' AND executor_id = ?"
                " AND child_pid IS NOT NULL",
                (_EXECUTOR_ID,),
            ).fetchall()
            from polyopus.domains.tools import async_control

            for row in rows:
                pid = int(row[0] or 0)
                if pid > 0:
                    async_control.kill_child_pid(pid)
                    killed += 1
        except Exception:  # noqa: BLE001 - shutdown must not raise
            pass
        finally:
            if own_conn:
                conn.close()
    return {"killed_children": killed, "executor_closed": executor_closed}


def active_job_count() -> int:
    """Test/introspection hook: supervisor jobs still registered locally."""
    from polyopus.domains.tools import async_control

    return async_control.active_async_count()


def _db_path(conn: sqlite3.Connection) -> Path | str:
    """Return the runtime target (SQLite path or PostgreSQL DSN)."""
    from polyopus.platform.db.dialect import (
        POSTGRESQL,
        dialect_of_connection,
    )

    dialect = dialect_of_connection(conn)
    if dialect == POSTGRESQL:
        dsn = str(getattr(conn, "dsn", "") or "")
        if not dsn:
            raise AppError(
                "SERVICE_UNAVAILABLE",
                message="异步工具需要 PostgreSQL 连接 DSN",
                details={
                    "reason": "ASYNC_TOOL_UNSUPPORTED",
                    "backend": "postgresql",
                    "detail": "missing_dsn",
                },
            )
        return dsn
    row = conn.execute("PRAGMA database_list").fetchone()
    raw = str(row[2]) if row is not None else ""
    if not raw or raw == ":memory:":
        raise AppError(
            "SERVICE_UNAVAILABLE",
            message="异步工具需要文件型 SQLite 数据库",
            details={"reason": "ASYNC_TOOL_UNSUPPORTED", "backend": "memory"},
        )
    return Path(raw)


def _thread_of(conn: sqlite3.Connection, turn_id: str) -> str:
    row = conn.execute(
        "SELECT thread_id FROM turns WHERE turn_id = ?", (turn_id,)
    ).fetchone()
    return str(row[0]) if row is not None else ""


def _artifact_for(
    conn: sqlite3.Connection,
    *,
    workspace: Path | None,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    tool_call_id: str,
    output_json: str,
) -> str | None:
    """Large async results are written to workspace artifacts (readable via read)."""
    if len(output_json) <= ARTIFACT_INLINE_LIMIT:
        return None
    artifact_id = "ar_" + secrets.token_hex(8)
    data = output_json.encode("utf-8")
    ref = f"tool_call:{tool_call_id}"
    if workspace is not None:
        safe_thread = "".join(
            ch if ch.isalnum() or ch in "._-" else "_"
            for ch in (thread_id or "thread")
        )[:80] or "thread"
        rel = Path("tool_outputs") / safe_thread / f"{artifact_id}.txt"
        root = workspace.resolve()
        target = (root / rel).resolve()
        try:
            if target.is_relative_to(root):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                ref = rel.as_posix()
        except OSError:
            ref = f"tool_call:{tool_call_id}"
    conn.execute(
        "INSERT INTO artifacts "
        "(artifact_id, tenant_id, thread_id, turn_id, run_id, kind, ref, mime,"
        " size, sha256, created_at) VALUES (?, ?, ?, ?, ?, 'report', ?, ?, ?, ?, ?)",
        (artifact_id, tenant_id, thread_id, turn_id, run_id,
         ref, "application/json", len(data),
         hashlib.sha256(data).hexdigest(), int(time.time())),
    )
    return artifact_id




def _finalize(
    conn: sqlite3.Connection,
    *,
    workspace: Path | None = None,
    tool_call_id: str,
    handle_id: str,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    status: str,  # completed | failed | timeout | cancelled
    output: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str = "",
    obligations: tuple[str, ...] = (),
) -> bool:
    """CAS running -> terminal + artifact + event in one transaction.

    Returns False when a cancel already won the race; in that case no artifact
    or event is written.
    """
    output_json = json.dumps(output, ensure_ascii=False) if output is not None else None
    db_status = "completed" if status == "completed" else "failed"
    artifact_ids: list[str] = []
    with transaction(conn):
        changed = conn.execute(
            "UPDATE tool_calls SET status = ?, result_json = ?, ended_at = ?, "
            "error_code = ? WHERE tool_call_id = ? AND status = 'running'",
            (db_status, output_json, int(time.time()), error_code, tool_call_id),
        ).rowcount
        if not changed:
            return False
        if output_json is not None:
            artifact_id = _artifact_for(
                conn, workspace=workspace, tenant_id=tenant_id,
                thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                tool_call_id=tool_call_id, output_json=output_json,
            )
            if artifact_id:
                artifact_ids.append(artifact_id)
        store = EventStore(conn)
        if status == "completed":
            body: dict[str, Any] = dict(output or {})
            if artifact_ids:
                body["artifact_ids"] = artifact_ids
            store.append(
                thread_id,
                "tool.async_completed",
                {"tool_call_id": tool_call_id, "handle_id": handle_id,
                 "output": body},
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                commit=False,
            )
        elif status == "cancelled":
            store.append(
                thread_id,
                "tool.async_cancelled",
                {"tool_call_id": tool_call_id, "handle_id": handle_id,
                 "reason": error_message or "cancelled"},
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                commit=False,
            )
        else:
            store.append(
                thread_id,
                "tool.failed",
                {"tool_call_id": tool_call_id,
                 "code": error_code or "TOOL_FAILED",
                 "message": error_message, "retryable": False},
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
                commit=False,
            )
    if status == "completed" and output is not None:
        try:
            _record_async_governance(
                conn, workspace=workspace, tool_call_id=tool_call_id,
                tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
                output=output, obligations=obligations,
            )
        except Exception as exc:  # noqa: BLE001 - accounting is best effort
            tlog.log(
                logger, 40, "async_tool_governance_error",
                tool_call_id=tool_call_id, error=str(exc),
            )
    try:
        from polyopus.platform.events.bus import bus

        bus.notify(thread_id)
    except Exception:  # noqa: BLE001 - notification is best effort
        pass
    return True


def _record_async_governance(
    conn: sqlite3.Connection,
    *,
    workspace: Path | None,
    tool_call_id: str,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    output: dict[str, Any],
    obligations: tuple[str, ...],
) -> None:
    """G-CAP-02: cache completed async results and charge tool cost."""
    row = conn.execute(
        "SELECT tool_key, args_json FROM tool_calls WHERE tool_call_id = ?",
        (tool_call_id,),
    ).fetchone()
    if row is None:
        return
    internal = str(row["tool_key"])
    from polyopus.domains.tools import limits as tool_limits
    from polyopus.kernel.tools import GATEWAY_SPECS, POLICY_SPECS
    from polyopus.platform.observability import metrics

    gateway_spec = GATEWAY_SPECS.get(internal)
    policy_spec = POLICY_SPECS.get(internal)
    resolved = tool_limits.resolve_limits(
        gateway_spec,
        side_effects=bool(policy_spec.side_effects) if policy_spec else True,
        obligations=obligations,
    )
    prepared: dict[str, Any] = {
        "tenant_id": tenant_id,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "internal": internal,
        "display_name": internal,
        "limits": resolved,
        "cacheable": resolved.cacheable,
        "cache_ttl_seconds": resolved.cache_ttl_seconds,
        "cache_hit": False,
    }
    if resolved.cacheable:
        prepared["cache_key"] = tool_limits.cache_key(
            tenant_id=tenant_id,
            thread_id=thread_id,
            tool_key=internal,
            arguments_json=str(row["args_json"] or "{}"),
            workspace=workspace,
        )
        evicted = tool_limits.store_cached(prepared, output, conn)
        for _ in range(evicted):
            metrics.tool_cache_event(internal, "eviction")
    charged = tool_limits.charge_tool_cost(conn, prepared)
    if charged:
        metrics.tool_cost(internal, charged)


def _kill_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            killpg = getattr(os, "killpg", None)
            getpgid = getattr(os, "getpgid", None)
            sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
            if killpg is not None and getpgid is not None:
                killpg(getpgid(proc.pid), sigkill)
    except OSError:
        pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    # Make `python -m polyopus.workers.async_tool_child` importable both from
    # a source tree (src/polyopus/workers/...) and an installed package.
    src_root = str(Path(__file__).resolve().parents[2])
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        src_root + (os.pathsep + existing if existing else "")
    )
    return env


def _spawn_child(
    *,
    tmp_root: Path,
    internal: str,
    workspace: Path,
    arguments_json: str,
    err_path: Path,
) -> subprocess.Popen[bytes]:
    request_path = tmp_root / "request.json"
    request_path.write_text(
        json.dumps({
            "internal": internal,
            "workspace": str(Path(workspace).resolve()),
            "arguments_json": arguments_json,
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    response_path = tmp_root / "response.json"
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True
    with err_path.open("wb") as err_handle:
        return subprocess.Popen(
            [
                sys.executable, "-m", "polyopus.workers.async_tool_child",
                str(request_path), str(response_path),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=err_handle,
            env=_child_env(),
            **popen_kwargs,
        )


def _run_tool_job(ctx: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """JobRuntime handler: run one async tool call in an isolated child.

    The ``jobs`` row (queue ``tool.call``, idempotency key = tool_call_id) is
    the execution authority: JobRuntime owns claim, lease heartbeat, retry,
    dead-letter and replay. The ``tool_calls`` row remains the user-facing
    audit mirror updated atomically by ``_finalize``.
    """
    from polyopus.platform.jobs import JobCancelled, JobLeaseLost

    conn: sqlite3.Connection = ctx.conn
    tool_call_id = str(payload["tool_call_id"])
    handle_id = str(payload.get("handle_id") or tool_call_id)
    internal = str(payload["internal"])
    arguments_json = str(payload.get("arguments_json") or "{}")
    workspace = Path(str(payload["workspace"]))
    timeout_seconds = float(payload.get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS)
    tenant_id = str(payload.get("tenant_id") or "default")
    thread_id = str(payload.get("thread_id") or "")
    turn_id = str(payload.get("turn_id") or "")
    run_id = str(payload.get("run_id") or "")
    obligations = tuple(
        str(item) for item in (payload.get("obligations") or []) if str(item)
    )
    proc: subprocess.Popen[bytes] | None = None
    started = False
    try:
        row = conn.execute(
            "SELECT status, error_code FROM tool_calls WHERE tool_call_id = ?",
            (tool_call_id,),
        ).fetchone()
        if row is None:
            return {"status": "missing", "tool_call_id": tool_call_id}
        status = str(row["status"])
        if status != "running":
            # Explicit replay reopens a dead job as attempt 1; restart the
            # tool mirror unless the terminal reason was a user cancellation
            # or a quota rejection (those must remain terminal).
            replayable = (
                ctx.job.attempts == 1
                and status == "failed"
                and str(row["error_code"] or "") not in ("cancelled", "concurrency_limit")
            )
            if not replayable:
                return {
                    "status": status, "tool_call_id": tool_call_id,
                    "errorCode": str(row["error_code"] or ""),
                }
            now = int(time.time())
            conn.execute(
                "UPDATE tool_calls SET status = 'running', result_json = NULL,"
                " ended_at = NULL, error_code = NULL, child_pid = NULL,"
                " executor_id = ?, heartbeat_at = ? WHERE tool_call_id = ?",
                (_EXECUTOR_ID, now, tool_call_id),
            )
            conn.commit()
        if ctx.is_cancelled():
            raise JobCancelled(ctx.job.job_id)
        if internal in ("fs.write", "fs.edit"):
            from polyopus.domains.storage import barrier as storage_barrier

            storage_barrier.assert_writes_allowed(conn, tenant_id=tenant_id)

        with tempfile.TemporaryDirectory(prefix="polyopus-async-tool-") as tmp:
            tmp_root = Path(tmp)
            err_path = tmp_root / "stderr.log"
            response_path = tmp_root / "response.json"
            try:
                proc = _spawn_child(
                    tmp_root=tmp_root, internal=internal,
                    workspace=workspace, arguments_json=arguments_json,
                    err_path=err_path,
                )
            except OSError as exc:
                _finalize(
                    conn, workspace=workspace, tool_call_id=tool_call_id,
                    handle_id=handle_id, tenant_id=tenant_id,
                    thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                    status="failed", error_code="TOOL_SPAWN_FAILED",
                    error_message=str(exc)[:300],
                )
                return {
                    "status": "failed", "tool_call_id": tool_call_id,
                    "code": "TOOL_SPAWN_FAILED",
                }
            started = True
            now = int(time.time())
            conn.execute(
                "UPDATE tool_calls SET child_pid = ?, executor_id = ?,"
                " heartbeat_at = ? WHERE tool_call_id = ? AND status = 'running'",
                (proc.pid, _EXECUTOR_ID, now, tool_call_id),
            )
            conn.commit()
            deadline = time.monotonic() + max(0.05, timeout_seconds)
            last_heartbeat = time.monotonic()
            next_db_poll = time.monotonic() + _DB_POLL_SECONDS
            while proc.poll() is None:
                if ctx.is_cancelled():
                    _kill_process(proc)
                    _finalize(
                        conn, workspace=workspace, tool_call_id=tool_call_id,
                        handle_id=handle_id, tenant_id=tenant_id,
                        thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                        status="cancelled", error_code="cancelled",
                        error_message="cancelled by user",
                    )
                    raise JobCancelled(ctx.job.job_id)
                mono = time.monotonic()
                if mono >= next_db_poll:
                    next_db_poll = mono + _DB_POLL_SECONDS
                    try:
                        live = conn.execute(
                            "SELECT status FROM tool_calls WHERE tool_call_id = ?",
                            (tool_call_id,),
                        ).fetchone()
                    except sqlite3.Error:
                        live = None
                    if live is None or str(live["status"]) != "running":
                        _kill_process(proc)
                        if ctx.is_cancelled():
                            raise JobCancelled(ctx.job.job_id)
                        return {
                            "status": "already_terminal",
                            "tool_call_id": tool_call_id,
                        }
                if mono >= deadline:
                    _kill_process(proc)
                    _finalize(
                        conn, workspace=workspace, tool_call_id=tool_call_id,
                        handle_id=handle_id, tenant_id=tenant_id,
                        thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                        status="timeout", error_code="timeout",
                        error_message=f"tool exceeded {timeout_seconds}s",
                    )
                    return {"status": "timeout", "tool_call_id": tool_call_id}
                if mono - last_heartbeat >= _HEARTBEAT_SECONDS:
                    try:
                        conn.execute(
                            "UPDATE tool_calls SET heartbeat_at = ?,"
                            " executor_id = ? WHERE tool_call_id = ?"
                            " AND status = 'running'",
                            (int(time.time()), _EXECUTOR_ID, tool_call_id),
                        )
                        conn.commit()
                    except sqlite3.Error:
                        pass
                    if not ctx.heartbeat():
                        _kill_process(proc)
                        raise JobLeaseLost(ctx.job.job_id)
                    last_heartbeat = mono
                time.sleep(_POLL_SECONDS)
            if ctx.is_cancelled():
                _finalize(
                    conn, workspace=workspace, tool_call_id=tool_call_id,
                    handle_id=handle_id, tenant_id=tenant_id,
                    thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                    status="cancelled", error_code="cancelled",
                    error_message="cancelled by user",
                )
                raise JobCancelled(ctx.job.job_id)
            parsed: dict[str, Any]
            if response_path.is_file():
                try:
                    raw_parsed = json.loads(response_path.read_text(encoding="utf-8"))
                    parsed = raw_parsed if isinstance(raw_parsed, dict) else {}
                except (OSError, ValueError):
                    parsed = {}
            else:
                parsed = {}
            if not parsed:
                stderr = ""
                try:
                    stderr = err_path.read_text(
                        encoding="utf-8", errors="replace",
                    )[-300:]
                except OSError:
                    pass
                parsed = {
                    "ok": False,
                    "code": "TOOL_FAILED",
                    "message": (
                        f"async tool process exited {proc.returncode}: {stderr}"
                    ),
                }
            if not parsed.get("ok"):
                code = str(parsed.get("code") or "TOOL_FAILED")
                message = str(parsed.get("message") or "")
                _finalize(
                    conn, workspace=workspace, tool_call_id=tool_call_id,
                    handle_id=handle_id, tenant_id=tenant_id,
                    thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                    status="failed", error_code=code, error_message=message,
                )
                return {
                    "status": "failed", "tool_call_id": tool_call_id,
                    "code": code,
                }
            raw_output = parsed.get("output")
            output: dict[str, Any] = (
                raw_output if isinstance(raw_output, dict)
                else {"value": raw_output}
            )
            if internal in ("fs.write", "fs.edit"):
                rel_path = str(output.get("path") or "")
                if rel_path:
                    from polyopus.config import load_settings
                    from polyopus.domains.storage import scope as storage_scope

                    try:
                        storage_scope.sync_path_for_thread(
                            conn, settings=load_settings(), tenant_id=tenant_id,
                            thread_id=thread_id, rel=rel_path,
                        )
                    except Exception as exc:  # noqa: BLE001 - report remote failure
                        _finalize(
                            conn, workspace=workspace,
                            tool_call_id=tool_call_id, handle_id=handle_id,
                            tenant_id=tenant_id, thread_id=thread_id,
                            turn_id=turn_id, run_id=run_id, status="failed",
                            error_code="STORAGE_IO_FAILED", error_message=str(exc),
                        )
                        return {
                            "status": "failed", "tool_call_id": tool_call_id,
                            "code": "STORAGE_IO_FAILED",
                        }
            _finalize(
                conn, workspace=workspace, tool_call_id=tool_call_id,
                handle_id=handle_id, tenant_id=tenant_id,
                thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                status="completed", output=output, obligations=obligations,
            )
            return {"status": "completed", "tool_call_id": tool_call_id}
    except (JobCancelled, JobLeaseLost):
        if proc is not None and proc.poll() is None:
            _kill_process(proc)
        raise
    except Exception as exc:  # noqa: BLE001 - let JobRuntime retry/dead-letter
        if proc is not None and proc.poll() is None:
            _kill_process(proc)
        # Only finalize the user-facing row on the final attempt; earlier
        # attempts stay running so JobRuntime can retry the same tool call.
        if ctx.attempts >= ctx.job.max_attempts:
            try:
                _finalize(
                    conn, workspace=workspace, tool_call_id=tool_call_id,
                    handle_id=handle_id, tenant_id=tenant_id,
                    thread_id=thread_id, turn_id=turn_id, run_id=run_id,
                    status="failed", error_code="TOOL_FAILED",
                    error_message=str(exc)[:300],
                )
            except Exception:  # noqa: BLE001
                pass
        tlog.log(
            logger, 40, "async_tool_job_error",
            tool_call_id=tool_call_id, attempt=ctx.attempts,
            started=started, error=str(exc),
        )
        raise
    finally:
        if proc is not None and proc.poll() is None:
            _kill_process(proc)
        drop_cancel_event(tool_call_id)


def register_tool_handler(runtime: Any) -> None:
    """Register the unified ``tool.call`` queue handler on a JobRuntime."""
    from polyopus.platform.jobs import JobHandler

    runtime.register(JobHandler(
        "tool.call",
        _run_tool_job,
        max_attempts=3,
        lease_seconds=60,
        backoff_base=2,
        backoff_max=60,
        max_concurrency=8,
    ))


def _drain_tool_jobs(db_path: Path | str, *, max_jobs: int = 100) -> None:
    """Local dispatcher kick: claim tool.call jobs through JobRuntime.

    Production workers (embedded/standalone) poll the same queue; this kick
    only ensures tests and single-process callers progress without waiting
    for a worker tick. Leases make the duplicate consumer harmless.
    """
    from polyopus.platform.db.connection import open_connection
    from polyopus.platform.jobs import JobRuntime

    conn = open_connection(db_path)
    try:
        runtime = JobRuntime(
            conn, owner=f"{_EXECUTOR_ID}:{threading.get_ident()}",
        )
        register_tool_handler(runtime)
        runtime.run_pending(queue="tool.call", max_jobs=max_jobs)
    except Exception as exc:  # noqa: BLE001 - dispatcher failure stays visible
        tlog.log(logger, 40, "async_tool_dispatcher_error", error=str(exc))
    finally:
        conn.close()


def _limit_error(scope: str, limit: int, active: int) -> AppError:
    return AppError(
        "RATE_LIMITED",
        message="异步工具并发已达上限",
        details={
            "reason": "async_tool_concurrency_limit",
            "scope": scope,
            "limit": limit,
            "active": active,
            "retryAfterSeconds": 1,
        },
        retry_after=1,
    )


def start_async_call(
    conn: sqlite3.Connection,
    store: EventStore,
    *,
    internal: str,
    arguments_json: str,
    risk: str,
    workspace: Path,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    tenant_id: str,
    thread_id: str,
    turn_id: str,
    run_id: str,
    obligations: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Persist + enqueue one bounded async tool call; returns the handle."""
    if internal == "demo.sleep":
        from polyopus.domains.tools.service import demo_tools_enabled

        if not demo_tools_enabled():
            raise AppError(
                "TOOL_NOT_FOUND",
                message="demo.sleep is only available in dev/test/demo mode",
                details={"reason": "demo_tool_disabled"},
            )
    db_path = _db_path(conn)
    tool_call_id = "tc_" + secrets.token_hex(8)
    handle_id = tool_call_id
    now = int(time.time())
    stale_cutoff = now - STALE_HEARTBEAT_SECONDS
    limits = _limits()
    from polyopus.domains.tools import limits as tool_limits
    from polyopus.kernel.tools import GATEWAY_SPECS, POLICY_SPECS
    from polyopus.platform.observability import metrics

    gateway_spec = GATEWAY_SPECS.get(internal)
    policy_spec = POLICY_SPECS.get(internal)
    resolved = tool_limits.resolve_limits(
        gateway_spec,
        side_effects=bool(policy_spec.side_effects) if policy_spec else True,
        obligations=obligations,
    )
    governance_prepared: dict[str, Any] = {
        "tenant_id": tenant_id,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "internal": internal,
        "display_name": internal,
        "limits": resolved,
        "cacheable": resolved.cacheable,
        "cache_ttl_seconds": resolved.cache_ttl_seconds,
        "cache_hit": False,
    }
    if resolved.cacheable:
        governance_prepared["cache_key"] = tool_limits.cache_key(
            tenant_id=tenant_id,
            thread_id=thread_id,
            tool_key=internal,
            arguments_json=arguments_json,
            workspace=workspace,
        )
        cached = tool_limits.lookup_cached(governance_prepared, conn)
        if cached is not None:
            metrics.tool_cache_event(internal, "hit")
            metrics.tool_call(internal, "ok")
            conn.execute(
                "INSERT INTO tool_calls"
                " (tool_call_id, tenant_id, turn_id, run_id, tool_key,"
                "  args_json, result_json, status, risk, started_at,"
                "  ended_at, error_code, executor_id, heartbeat_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?,"
                "  NULL, 'cache', ?)",
                (
                    tool_call_id, tenant_id, turn_id, run_id, internal,
                    arguments_json, json.dumps(cached, ensure_ascii=False),
                    risk, now, now, now,
                ),
            )
            conn.commit()
            store.append(
                thread_id,
                "tool.started",
                {
                    "tool_call_id": tool_call_id, "name": internal,
                    "source": "builtin", "risk": risk,
                    "args_digest": str(len(arguments_json)),
                    "args_preview": arguments_json[:200],
                },
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            )
            store.append(
                thread_id,
                "tool.completed",
                {
                    "tool_call_id": tool_call_id, "output": cached,
                    "source": "builtin",
                },
                tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
            )
            return cached
        metrics.tool_cache_event(internal, "miss")

    def _reject_async_governance(code: str, message: str, reason: str) -> None:
        conn.execute(
            "INSERT INTO tool_calls"
            " (tool_call_id, tenant_id, turn_id, run_id, tool_key, args_json,"
            "  status, risk, started_at, ended_at, error_code, executor_id,"
            "  heartbeat_at) VALUES (?, ?, ?, ?, ?, ?, 'failed', ?, ?, ?, ?,"
            "  '', NULL)",
            (
                tool_call_id, tenant_id, turn_id, run_id, internal,
                arguments_json, risk, now, now, code,
            ),
        )
        conn.commit()
        store.append(
            thread_id,
            "tool.started",
            {
                "tool_call_id": tool_call_id, "name": internal,
                "source": "builtin", "risk": risk,
                "args_digest": str(len(arguments_json)),
                "args_preview": arguments_json[:200],
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        store.append(
            thread_id,
            "tool.failed",
            {
                "tool_call_id": tool_call_id, "code": code,
                "message": message, "retryable": code == "TOOL_RATE_LIMITED",
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        raise AppError(
            code, message=message, details={"reason": reason},
        )

    ok, cap_message = tool_limits.check_cost_limit(
        conn, governance_prepared, now=now,
    )
    if not ok:
        metrics.tool_cost_capped(internal)
        _reject_async_governance(
            "TOOL_COST_CAP", cap_message, "tool_cost_cap",
        )
    allowed, retry_after = tool_limits.consume_rate_limit(
        conn, governance_prepared, now=float(time.time()),
    )
    if not allowed:
        metrics.tool_rate_limited(internal)
        _reject_async_governance(
            "TOOL_RATE_LIMITED",
            f"工具 {internal} 触发每分钟限速，请在 {retry_after} 秒后重试",
            "tool_rate_limited",
        )
    scope = ""
    limit = 0
    active = 0
    with transaction(conn):
        active_turn = int(conn.execute(
            "SELECT count(*) FROM tool_calls WHERE tenant_id = ?"
            " AND turn_id = ? AND status = 'running'"
            " AND (heartbeat_at IS NULL OR heartbeat_at >= ?)",
            (tenant_id, turn_id, stale_cutoff),
        ).fetchone()[0])
        active_tenant = int(conn.execute(
            "SELECT count(*) FROM tool_calls WHERE tenant_id = ?"
            " AND status = 'running'"
            " AND (heartbeat_at IS NULL OR heartbeat_at >= ?)",
            (tenant_id, stale_cutoff),
        ).fetchone()[0])
        active_global = int(conn.execute(
            "SELECT count(*) FROM tool_calls WHERE status = 'running'"
            " AND (heartbeat_at IS NULL OR heartbeat_at >= ?)",
            (stale_cutoff,),
        ).fetchone()[0])
        if active_turn >= limits.max_per_turn:
            scope, limit, active = "turn", limits.max_per_turn, active_turn
        elif active_tenant >= limits.max_per_tenant:
            scope, limit, active = "tenant", limits.max_per_tenant, active_tenant
        elif active_global >= limits.max_workers:
            scope, limit, active = "global", limits.max_workers, active_global
        if scope:
            conn.execute(
                """
                INSERT INTO tool_calls
                  (tool_call_id, tenant_id, turn_id, run_id, tool_key, args_json,
                   status, risk, started_at, ended_at, error_code,
                   executor_id, heartbeat_at)
                VALUES (?, ?, ?, ?, ?, ?, 'failed', ?, ?, ?, 'concurrency_limit',
                        '', NULL)
                """,
                (tool_call_id, tenant_id, turn_id, run_id, internal,
                 arguments_json, risk, now, now),
            )
        else:
            conn.execute(
                """
                INSERT INTO tool_calls
                  (tool_call_id, tenant_id, turn_id, run_id, tool_key, args_json,
                   status, risk, started_at, executor_id, heartbeat_at)
                VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?, ?, ?)
                """,
                (tool_call_id, tenant_id, turn_id, run_id, internal,
                 arguments_json, risk, now, _EXECUTOR_ID, now),
            )
    if scope:
        message = (
            f"异步工具并发已达上限（{scope}: {limit}），请稍后重试"
        )
        store.append(
            thread_id,
            "tool.started",
            {
                "tool_call_id": tool_call_id, "name": internal,
                "source": "builtin", "risk": risk,
                "args_digest": str(len(arguments_json)),
                "args_preview": arguments_json[:200],
            },
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        store.append(
            thread_id,
            "tool.failed",
            {"tool_call_id": tool_call_id, "code": "concurrency_limit",
             "message": message, "retryable": True},
            tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
        )
        raise _limit_error(scope, limit, active)

    make_cancel_event(tool_call_id)
    store.append(
        thread_id,
        "tool.started",
        {
            "tool_call_id": tool_call_id, "name": internal,
            "source": "builtin", "risk": risk,
            "args_digest": str(len(arguments_json)),
            "args_preview": arguments_json[:200],
        },
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    store.append(
        thread_id,
        "tool.async_started",
        {"tool_call_id": tool_call_id, "handle_id": handle_id},
        tenant_id=tenant_id, turn_id=turn_id, run_id=run_id,
    )
    from polyopus.platform.jobs import JobRuntime

    payload = {
        "tool_call_id": tool_call_id,
        "handle_id": handle_id,
        "internal": internal,
        "arguments_json": arguments_json,
        "workspace": str(Path(workspace).resolve()),
        "timeout_seconds": float(timeout_seconds),
        "tenant_id": tenant_id,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "run_id": run_id,
        "obligations": list(obligations),
    }
    job_id = ""
    try:
        runtime = JobRuntime(
            conn, owner=f"{_EXECUTOR_ID}:starter:{threading.get_ident()}",
        )
        job = runtime.enqueue(
            "tool.call", payload, tenant_id=tenant_id, kind=internal,
            idempotency_key=tool_call_id,
        )
        job_id = job.job_id
        executor = _executor(limits.max_workers)
        executor.submit(_drain_tool_jobs, db_path)
    except Exception as exc:  # noqa: BLE001 - queue/dispatcher failure visible
        drop_cancel_event(tool_call_id)
        if job_id:
            try:
                JobRuntime(conn).mark_dead(
                    job_id, owner=None,
                    error=str(exc)[:300], error_code="TOOL_QUEUE_FAILED",
                )
            except Exception:  # noqa: BLE001
                pass
        _finalize(
            conn, workspace=workspace, tool_call_id=tool_call_id,
            handle_id=handle_id,
            tenant_id=tenant_id, thread_id=thread_id, turn_id=turn_id,
            run_id=run_id, status="failed", error_code="TOOL_SPAWN_FAILED",
            error_message=str(exc)[:300],
        )
        raise AppError(
            "INTERNAL_ERROR", message="async tool executor unavailable",
            details={"reason": "executor_unavailable"},
        ) from exc
    return {
        "handle_id": handle_id,
        "job_id": job_id,
        "tool_call_id": tool_call_id,
        "status": "running",
        "poll_after_s": 5,
    }


__all__ = [
    "ARTIFACT_INLINE_LIMIT",
    "AsyncToolLimits",
    "active_job_count",
    "cancel_async",
    "cancel_for_thread",
    "cancel_for_turn",
    "configure_limits",
    "register_tool_handler",
    "start_async_call",
]

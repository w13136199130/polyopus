"""P1-03 durable inline subagent worker.

Claims queued ``subagent_runs`` with a lease and drives them through the same
child loop used by synchronous callers.  Claimed children run in a bounded
thread pool with one DB connection per child, so two children make progress
in parallel; a failure or approval pause in one never stops its siblings.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

from polyopus.domains.models.router import ModelRouter
from polyopus.platform.db.connection import connect_runtime, runtime_target_of
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.platform.telemetry import log as tlog
from polyopus.workers import engine_common
from polyopus.workers.delegation import _resume_child_delegation
from polyopus.workers.subagent_runtime import (
    maybe_resume_parent,
    resume_waiting_parents,
)

logger = tlog.get_logger("polyopus.subagents")
LEASE_SECONDS = 120
POLL_SECONDS = 0.2
MAX_CHILDREN_PER_TICK = 8


def _now() -> int:
    return int(time.time())


def _text_payload(exc: BaseException, default: str) -> tuple[str, str]:
    code = getattr(exc, "code", None) or getattr(
        exc, "normalized_code", lambda: default,
    )()
    return str(code or default), str(getattr(exc, "message", "") or exc)


def _with_child_budget(cfg: Any, row: sqlite3.Row) -> Any:
    raw = row["budget_json"] if "budget_json" in row.keys() else "{}"
    try:
        data = json.loads(str(raw or "{}"))
    except (TypeError, ValueError):
        data = {}
    if not isinstance(data, dict):
        return cfg
    updates: dict[str, Any] = {}
    for key in ("maxTokens", "max_tokens"):
        if key in data:
            try:
                updates["subagent_max_tokens"] = max(1, int(data[key]))
            except (TypeError, ValueError):
                pass
    for key in ("maxRounds", "max_rounds"):
        if key in data:
            try:
                updates["subagent_max_rounds"] = max(0, int(data[key]))
            except (TypeError, ValueError):
                pass
    for key in (
        "maxSeconds", "max_seconds", "maxTotalSeconds",
        "timeoutSeconds", "timeout_seconds",
    ):
        if key in data:
            try:
                updates["subagent_timeout_seconds"] = max(0.05, float(data[key]))
            except (TypeError, ValueError):
                pass
    return replace(cfg, **updates) if updates else cfg


def _finish_child(
    conn: sqlite3.Connection,
    store: EventStore,
    row: sqlite3.Row,
    *,
    status: str,
    result: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
) -> None:
    now = _now()
    conn.execute(
        "UPDATE subagent_runs SET status = ?, result_json = ?, error_json = ?,"
        " lease_owner = NULL, lease_until = NULL, updated_at = ?"
        " WHERE tenant_id = ? AND delegation_id = ?",
        (
            status,
            json.dumps(result, ensure_ascii=False)
            if result is not None else None,
            json.dumps(error, ensure_ascii=False)
            if error is not None else None,
            now, str(row["tenant_id"]), str(row["delegation_id"]),
        ),
    )
    conn.commit()


def _drive_claimed(
    delegation_id: str,
    *,
    target: Any,
    worker_id: str,
    workspace: Path | None,
    child_model: Any,
) -> tuple[str, str, str]:
    """Run one claimed child. Returns (tenant_id, parent_turn_id, status)."""
    from polyopus.config import load_settings

    conn = connect_runtime(target)
    try:
        tenant_id = "default"
        row = conn.execute(
            "SELECT * FROM subagent_runs WHERE delegation_id = ?",
            (delegation_id,),
        ).fetchone()
        if row is None:
            return tenant_id, "", "missing"
        tenant_id = str(row["tenant_id"])
        parent_turn_id = str(row["parent_turn_id"])
        store = EventStore(conn)
        if str(row["status"]) != "running":
            return tenant_id, parent_turn_id, str(row["status"])
        registry = ModelRouter(conn, tenant_id=tenant_id)
        cfg = engine_common.EngineConfig(
            workspace=workspace or load_settings().workspace_dir,
            workspace_scoped=True,
            durable_subagents=True,
            subagent_model=child_model,
        )
        cfg = _with_child_budget(cfg, row)
        try:
            result = _resume_child_delegation(
                conn, store, row, decision="", owner=worker_id,
                registry=registry, cfg=cfg, lease_token=None,
            )
        except engine_common._Cancelled as exc:
            code, message = _text_payload(exc, "cancelled")
            _finish_child(
                conn, store, row, status="cancelled",
                error={"code": code, "message": message},
            )
            store.append(
                str(row["thread_id"]), "subagent.cancelled",
                {
                    "tool_call_id": str(row["parent_call_id"]),
                    "task_id": str(row["parent_call_id"]),
                    "delegation_id": delegation_id,
                    "agent_id": str(row["agent_id"]),
                    "agent_name": str(row["agent_name"]),
                    "code": code,
                },
                tenant_id=tenant_id, turn_id=parent_turn_id,
                run_id=str(row["parent_run_id"]),
            )
            return tenant_id, parent_turn_id, "cancelled"
        except Exception as exc:  # noqa: BLE001 - isolate one child failure
            code, message = _text_payload(exc, "SUBAGENT_FAILED")
            _finish_child(
                conn, store, row, status="failed",
                error={"code": code, "message": message},
            )
            store.append(
                str(row["thread_id"]), "subagent.failed",
                {
                    "tool_call_id": str(row["parent_call_id"]),
                    "task_id": str(row["parent_call_id"]),
                    "delegation_id": delegation_id,
                    "agent_id": str(row["agent_id"]),
                    "agent_name": str(row["agent_name"]),
                    "code": code,
                    "message": message,
                },
                tenant_id=tenant_id, turn_id=parent_turn_id,
                run_id=str(row["parent_run_id"]),
            )
            return tenant_id, parent_turn_id, "failed"
        if result is None:
            return tenant_id, parent_turn_id, "waiting_approval"
        _finish_child(
            conn, store, row, status="completed", result=result,
        )
        return tenant_id, parent_turn_id, "completed"
    finally:
        conn.close()


def _claim(
    conn: sqlite3.Connection, *, worker_id: str, limit: int,
) -> list[sqlite3.Row]:
    now = _now()
    rows = conn.execute(
        "SELECT * FROM subagent_runs WHERE status = 'queued'"
        " AND durable = 1 ORDER BY created_at, id LIMIT ?",
        (max(1, int(limit)),),
    ).fetchall()
    claimed: list[sqlite3.Row] = []
    for row in rows:
        cur = conn.execute(
            "UPDATE subagent_runs SET status = 'running', lease_owner = ?,"
            " lease_until = ?, heartbeat_at = ?, attempts = attempts + 1,"
            " updated_at = ? WHERE tenant_id = ? AND delegation_id = ?"
            " AND status = 'queued'",
            (
                worker_id, now + LEASE_SECONDS, now, now,
                str(row["tenant_id"]), str(row["delegation_id"]),
            ),
        )
        if cur.rowcount == 1:
            claimed.append(row)
    conn.commit()
    return claimed


def _reclaim_expired(conn: sqlite3.Connection, store: EventStore) -> int:
    now = _now()
    rows = conn.execute(
        "SELECT * FROM subagent_runs WHERE status = 'running' AND durable = 1"
        " AND lease_until IS NOT NULL AND lease_until < ?",
        (now,),
    ).fetchall()
    for row in rows:
        _finish_child(
            conn, store, row, status="failed",
            error={
                "code": "SUBAGENT_LEASE_EXPIRED",
                "message": "子任务租约过期，已明确标记失败，未自动重放",
            },
        )
        store.append(
            str(row["thread_id"]), "subagent.failed",
            {
                "tool_call_id": str(row["parent_call_id"]),
                "task_id": str(row["parent_call_id"]),
                "delegation_id": str(row["delegation_id"]),
                "agent_id": str(row["agent_id"]),
                "agent_name": str(row["agent_name"]),
                "code": "SUBAGENT_LEASE_EXPIRED",
            },
            tenant_id=str(row["tenant_id"]),
            turn_id=str(row["parent_turn_id"]),
            run_id=str(row["parent_run_id"]),
        )
    return len(rows)


def _cancel_orphans(conn: sqlite3.Connection, store: EventStore) -> int:
    rows = conn.execute(
        "SELECT s.* FROM subagent_runs s JOIN turns t"
        " ON t.turn_id = s.parent_turn_id"
        " WHERE s.durable = 1 AND s.status IN ('queued', 'running')"
        " AND t.status IN ('cancelled', 'failed')",
    ).fetchall()
    for row in rows:
        _finish_child(
            conn, store, row, status="cancelled",
            error={
                "code": "parent_cancelled",
                "message": "父任务已结束，子任务取消",
            },
        )
    return len(rows)


def process_once(
    conn: sqlite3.Connection,
    *,
    child_model: Any = None,
    workspace: Path | None = None,
    limit: int = MAX_CHILDREN_PER_TICK,
    worker_id: str | None = None,
) -> dict[str, int]:
    store = EventStore(conn)
    reclaimed = _reclaim_expired(conn, store)
    orphans = _cancel_orphans(conn, store)
    resumed_before = resume_waiting_parents(conn, store)
    claimed = _claim(
        conn, worker_id=worker_id or lease.new_executor_id("subagent-worker"),
        limit=limit,
    )
    target = runtime_target_of(conn)
    results: list[tuple[str, str, str]] = []
    if claimed:
        def work(row: sqlite3.Row) -> tuple[str, str, str]:
            return _drive_claimed(
                str(row["delegation_id"]), target=target,
                worker_id=worker_id or lease.new_executor_id("subagent-worker"),
                workspace=workspace, child_model=child_model,
            )

        with ThreadPoolExecutor(max_workers=min(len(claimed), 8)) as pool:
            results = list(pool.map(work, claimed))
    resumed = resumed_before
    tenant_by_turn: dict[str, str] = {}
    for tenant_id, parent_turn_id, _status in results:
        if parent_turn_id:
            tenant_by_turn[parent_turn_id] = tenant_id
    for parent_turn_id, tenant_id in tenant_by_turn.items():
        try:
            if maybe_resume_parent(
                conn, store, tenant_id=tenant_id,
                parent_turn_id=parent_turn_id,
            ):
                resumed += 1
        except Exception:  # noqa: BLE001
            continue
    trailing = resume_waiting_parents(conn, store)
    resumed += trailing
    counts = {"completed": 0, "failed": 0, "waiting_approval": 0, "cancelled": 0}
    for _tenant, _parent, status in results:
        if status in counts:
            counts[status] += 1
    try:
        from polyopus.domains.plans import service as plan_service

        plan_service.advance_active_executions(conn, store)
    except Exception:  # noqa: BLE001 - plan sync must not kill the worker
        pass
    return {
        "claimed": len(claimed), "reclaimed": reclaimed, "orphans": orphans,
        "resumed": resumed, **counts,
    }


def run_subagents_loop(
    db_path_factory: Callable[[], Path],
    *,
    stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
    max_batches: int | None = None,
) -> int:
    """Durable subagent tick loop; each tick can run several children."""
    processed = 0
    conn: sqlite3.Connection | None = None
    while not stop.is_set() and (max_batches is None or processed < max_batches):
        try:
            if conn is None:
                conn = connect_runtime(db_path_factory())
            stats = process_once(conn)
            processed += 1
            if not stats["claimed"] and not stats["resumed"]:
                stop.wait(poll_seconds)
        except Exception as exc:  # noqa: BLE001 - loop must survive
            tlog.log(logger, 40, "subagent_worker_error", error=str(exc))
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
                conn = None
            stop.wait(poll_seconds)
    if conn is not None:
        conn.close()
    return processed


def resume_child_on_approval(
    conn: sqlite3.Connection,
    store: EventStore,
    row: sqlite3.Row,
    *,
    decision: str,
    workspace: Path | None = None,
    child_model: Any = None,
) -> str:
    """Resume a durable child approval without touching the parked parent."""
    from polyopus.config import load_settings

    tenant_id = str(row["tenant_id"])
    registry = ModelRouter(conn, tenant_id=tenant_id)
    cfg = engine_common.EngineConfig(
        workspace=workspace or load_settings().workspace_dir,
        workspace_scoped=True,
        durable_subagents=True,
        subagent_model=child_model,
    )
    cfg = _with_child_budget(cfg, row)
    try:
        result = _resume_child_delegation(
            conn, store, row, decision=decision,
            owner="approval-resume", registry=registry, cfg=cfg,
            lease_token=None,
        )
    except engine_common._Cancelled as exc:
        code, message = _text_payload(exc, "cancelled")
        _finish_child(
            conn, store, row, status="cancelled",
            error={"code": code, "message": message},
        )
        status = "cancelled"
    except Exception as exc:  # noqa: BLE001
        code, message = _text_payload(exc, "SUBAGENT_FAILED")
        _finish_child(
            conn, store, row, status="failed",
            error={"code": code, "message": message},
        )
        status = "failed"
    else:
        if result is None:
            status = "waiting_approval"
        else:
            _finish_child(
                conn, store, row, status="completed", result=result,
            )
            status = "completed"
    try:
        maybe_resume_parent(
            conn, store, tenant_id=tenant_id,
            parent_turn_id=str(row["parent_turn_id"]),
        )
    except Exception:  # noqa: BLE001
        pass
    return status

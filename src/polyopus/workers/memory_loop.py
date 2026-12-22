"""Deferred memory extraction worker (idle / interval modes).

Turn-end extraction still runs inside the engine. When a user chooses idle or
interval extraction, raw events stay pending and this loop consumes them once
the conversation has been idle long enough (or the interval elapsed).
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from polyopus.domains import memory as memory_svc
from polyopus.domains.memory import extractor as memory_extractor
from polyopus.domains.memory.service import Candidate
from polyopus.platform.telemetry import log as tlog

logger = tlog.get_logger("polyopus.memory")

POLL_SECONDS = 5.0


def _candidates(
    conn: sqlite3.Connection,
    events: list[tuple[str, dict[str, Any]]],
    setting: sqlite3.Row,
    tenant_id: str,
) -> list[Candidate]:
    raw_items = [
        {**payload, "_event_id": event_id}
        for event_id, payload in events
    ]
    hint = str(setting["extractor_model"] or "").strip()
    if hint:
        result = asyncio.run(memory_extractor.extract_with_model(
            conn, raw_items, model_hint=hint, tenant_id=tenant_id,
        ))
        if result is not None:
            return result
    return memory_svc.extract_candidates(raw_items)


def memory_once(
    conn: sqlite3.Connection, *, now: int | None = None,
) -> int:
    """Process due idle/interval settings; returns the number of threads handled."""
    ts = now or int(time.time())
    settings = conn.execute(
        "SELECT * FROM memory_settings"
        " WHERE enabled = 1 AND capture_mode IN ('idle', 'interval')"
    ).fetchall()
    if not settings:
        return 0

    handled = 0
    for setting in settings:
        tenant_id = str(setting["tenant_id"])
        owner_id = str(setting["user_id"])
        agent_id = str(setting["agent_id"] or "")
        pending = memory_svc.pending_raw(conn, tenant_id)
        if not pending:
            continue
        setting_handled = 0
        by_thread: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for event_id, payload in pending:
            thread_id = str(payload.get("thread_id") or "")
            if thread_id:
                by_thread.setdefault(thread_id, []).append((event_id, payload))
        if not by_thread:
            continue

        for thread_id, events in by_thread.items():
            # LV2-06: one bounded extraction batch per worker tick.
            events = events[:memory_extractor.MAX_BATCH_ITEMS]
            thread = conn.execute(
                "SELECT owner_id, COALESCE(agent_id, '') AS agent_id, updated_at"
                " FROM threads WHERE tenant_id = ? AND thread_id = ?",
                (tenant_id, thread_id),
            ).fetchone()
            if thread is None or str(thread["owner_id"]) != owner_id:
                continue
            if agent_id and str(thread["agent_id"]) != agent_id:
                continue
            mode = str(setting["capture_mode"])
            if mode == "idle":
                idle_seconds = int(setting["idle_minutes"]) * 60
                if int(thread["updated_at"]) + idle_seconds > ts:
                    continue
            else:
                last_run = setting["last_run_at"]
                if last_run is not None:
                    interval = int(setting["interval_minutes"]) * 60
                    if int(last_run) + interval > ts:
                        continue

            candidates = _candidates(conn, events, setting, tenant_id)
            if candidates:
                target_agent = agent_id or str(thread["agent_id"])
                memory_svc.stage_candidates(
                    conn, tenant_id, target_agent, candidates,
                )
                memory_svc.promote(conn, tenant_id, target_agent)
            memory_svc.mark_raw_processed(
                conn, tenant_id, [event_id for event_id, _ in events],
                now=ts,
            )
            setting_handled += 1

        if setting_handled:
            conn.execute(
                "UPDATE memory_settings SET last_run_at = ?, updated_at = ?"
                " WHERE tenant_id = ? AND user_id = ? AND agent_id = ?",
                (ts, ts, tenant_id, owner_id, agent_id),
            )
            conn.commit()
            handled += setting_handled
    return handled


def run_memory_loop(
    db_path_factory: Callable[[], Path], *, stop: threading.Event,
    poll_seconds: float = POLL_SECONDS,
) -> int:
    from polyopus.platform.db.migrator import connect

    runs = 0
    conn: sqlite3.Connection | None = None
    while not stop.is_set():
        try:
            if conn is None:
                conn = connect(db_path_factory())
            from polyopus.platform.db.worker_lease import hold

            with hold(conn, "memory_extract", ttl=300) as leader:
                changed = memory_once(conn) if leader else 0
            if changed:
                runs += 1
                continue
            stop.wait(poll_seconds)
        except Exception as exc:  # noqa: BLE001 - the loop must survive
            tlog.log(logger, 40, "memory_worker_error", error=str(exc))
            conn = None
            stop.wait(poll_seconds)
    if conn is not None:
        conn.close()
    return runs


def start_embedded(db_path_factory: Callable[[], Path]) -> threading.Event:
    stop = threading.Event()
    thread = threading.Thread(
        target=run_memory_loop,
        args=(db_path_factory,),
        kwargs={"stop": stop},
        name="memory-worker",
        daemon=True,
    )
    thread.start()
    return stop

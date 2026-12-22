"""SQLite/PG readiness load drill: 50 concurrent turns + 200 SSE followers.

Runs against SQLite by default (no external services required) and reports
JSON that can be attached to the LV2-02 drill report. With a PostgreSQL DSN
the same counters can be produced by pointing the service at the PG target
once runtime cutover is enabled (see docs/reports/LV2-02-pg-drill.md).

Usage:
    python tools/load_drill.py --turns 50 --sse 200 \\
        --json-out docs/reports/lv2-02-load-drill.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from polyopus.domains.conversations import service as conversations  # noqa: E402
from polyopus.kernel.models import FakeModel  # noqa: E402
from polyopus.platform.db import migrator  # noqa: E402
from polyopus.platform.events.bus import EventBus  # noqa: E402
from polyopus.platform.events.store import EventStore  # noqa: E402
from polyopus.workers import engine  # noqa: E402

MIGRATIONS = ROOT / "migrations"


def _run_one_turn(db: Path, turn_id: str) -> str:
    conn = migrator.connect(db)
    try:
        return asyncio.run(engine.run_turn(
            conn, EventStore(conn), turn_id, owner="load-drill",
            model=FakeModel(chunk_words=4),
            config=engine.EngineConfig(workspace=db.parent / "ws"),
        ))
    finally:
        conn.close()


def run_turns(db: Path, total: int, workers: int) -> dict[str, Any]:
    conn = migrator.connect(db)
    try:
        thread_ids: list[str] = []
        turn_ids: list[str] = []
        for index in range(total):
            thread = conversations.create_thread(
                conn, tenant_id="default", owner_id="us_load",
                title=f"load-{index}",
            )
            thread_ids.append(thread.thread_id)
            turn_id, _message = conversations.post_turn(
                conn, EventStore(conn), tenant_id="default",
                owner_id="us_load", thread_id=thread.thread_id,
                content=f"load drill turn {index}",
            )
            turn_ids.append(turn_id)
    finally:
        conn.close()
    started = time.perf_counter()
    results: list[str] = []
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(_run_one_turn, db, turn_id) for turn_id in turn_ids]
        for future in futures:
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001 - collect drill errors
                errors.append(str(exc))
    elapsed = time.perf_counter() - started
    return {
        "requested": total,
        "completed": results.count("completed"),
        "failed": len(errors),
        "other": len(results) - results.count("completed"),
        "workers": workers,
        "elapsedSeconds": round(elapsed, 3),
        "turnsPerSecond": round(total / elapsed, 2) if elapsed else None,
        "errors": errors[:5],
    }


async def _sse_followers(total: int) -> dict[str, Any]:
    bus = EventBus()
    thread_id = "th_load_sse"
    asyncio.get_running_loop()
    subscriptions = [bus.subscribe(thread_id) for _ in range(total)]
    events = [event for _loop, event in subscriptions]
    started = time.perf_counter()
    t0 = time.perf_counter()
    bus.notify(thread_id)
    await asyncio.gather(*(event.wait() for event in events))
    wake = time.perf_counter() - t0
    for sub_loop, event in subscriptions:
        bus.unsubscribe(thread_id, sub_loop, event)
    return {
        "followers": total,
        "allWoke": all(event.is_set() for event in events),
        "elapsedSeconds": round(time.perf_counter() - started, 4),
        "wakeSeconds": round(wake, 4),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="load_drill")
    parser.add_argument("--turns", type=int, default=50)
    parser.add_argument("--sse", type=int, default=200)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="poly-load-") as tmp:
        root = Path(tmp)
        db = root / "load.db"
        (root / "ws").mkdir()
        conn = migrator.connect(db)
        try:
            migrator.apply(conn, migrator.discover(MIGRATIONS))
        finally:
            conn.close()
        turns = run_turns(db, args.turns, args.workers)
        try:
            conn = sqlite3.connect(str(db))
            events_count = conn.execute("SELECT count(*) FROM events").fetchone()[0]
            conn.close()
        except sqlite3.Error:
            events_count = 0
    sse = asyncio.run(_sse_followers(args.sse))
    report = {
        "dialect": "sqlite",
        "generatedAt": int(time.time()),
        "turns": turns,
        "sse": sse,
        "eventsWritten": int(events_count),
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.json_out:
        path = Path(args.json_out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
    ok = turns["failed"] == 0 and turns["completed"] == args.turns and sse["allWoke"]
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

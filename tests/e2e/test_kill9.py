"""P0-01: real crash mid-stream, startup recovery resumes from checkpoint."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.workers import worker_loop
from polyopus.workers.recovery import recover_expired

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"

SLOW_WORKER = r"""
import asyncio, sys
from pathlib import Path
from polyopus.platform.db.migrator import connect
from polyopus.platform.events.store import EventStore
from polyopus.workers import engine
from polyopus.kernel.models import gateway as gt

class Slow:
    def capabilities(self, model):
        return gt.ModelCaps()
    async def stream(self, req):
        for i in range(300):
            yield gt.TextDelta(text=f"片段{i} ")
            await asyncio.sleep(0.05)
        yield gt.FinishDelta(reason="stop")

conn = connect(Path(sys.argv[1]))
asyncio.run(engine.run_turn(
    conn, EventStore(conn), sys.argv[2], owner="kill9", model=Slow()
))
"""


def _wait_for_delta(db: Path, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        conn = sqlite3.connect(str(db), timeout=5)
        try:
            row = conn.execute(
                "SELECT count(*) FROM events WHERE type = 'message.delta'"
            ).fetchone()
            if row is not None and row[0] >= 1:
                return
        except sqlite3.OperationalError:
            pass
        finally:
            conn.close()
        time.sleep(0.05)
    raise AssertionError("slow worker never emitted a delta")


def test_kill9_mid_stream_then_recover_real_engine(tmp_path: Path) -> None:
    db = tmp_path / "kill9.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="kill9"
    )
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread.thread_id, content="介绍一下这个系统",
    )
    conn.close()

    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    proc = subprocess.Popen(
        [sys.executable, "-c", SLOW_WORKER, str(db), turn_id],
        cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_delta(db)
    finally:
        proc.kill()
        proc.wait(timeout=10)

    conn = m.connect(db)
    try:
        recovered = recover_expired(
            conn, EventStore(conn), owner="recovery", now=int(time.time()) + 120
        )
        assert [item.turn_id for item in recovered] == [turn_id]
        assert worker_loop.process_one(conn, turn_id) == "completed"
        assert conn.execute(
            "SELECT status FROM turns WHERE turn_id = ?", (turn_id,)
        ).fetchone()[0] == "completed"
        attempts = [
            int(r[0]) for r in conn.execute(
                "SELECT attempt FROM runs WHERE turn_id = ? ORDER BY attempt",
                (turn_id,),
            ).fetchall()
        ]
        assert attempts == [1, 2]
        types = [e.type for e in EventStore(conn).read(thread.thread_id)]
        assert types.count("turn.resumed") == 1
        assert types.count("turn.finished") == 1
        assert types[-1] == "turn.finished"
        completed = conn.execute(
            "SELECT count(*) FROM messages WHERE thread_id = ?"
            " AND role = 'assistant' AND status = 'completed'",
            (thread.thread_id,),
        ).fetchone()[0]
        assert completed == 1
    finally:
        conn.close()

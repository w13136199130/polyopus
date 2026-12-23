"""O-22: real multi-process SQLite, dual outbox workers and long lease work."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import service as conversations
from polyopus.domains.subagents import service as subagents
from polyopus.domains.tickets import runner as ticket_runner
from polyopus.domains.tickets import service as tickets
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.tools import ToolResult
from polyopus.platform.db import migrator as m
from polyopus.platform.events.store import EventStore
from polyopus.platform.queue import lease
from polyopus.platform.queue import outbox as outbox_queue
from polyopus.workers import engine, tool_loop, turn_checkpoint

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([
        str(ROOT / "src"), str(ROOT / "generated" / "py"), str(ROOT),
    ])
    return env


def _db(tmp_path: Path, name: str = "o22.db") -> Path:
    db = tmp_path / name
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    conn.close()
    return db


CLAIM_WORKER = r"""
import json, sys, time
from pathlib import Path
from polyopus.platform.db.migrator import connect
from polyopus.workers import worker_loop

db = Path(sys.argv[1])
start = float(sys.argv[2])
conn = connect(db)
time.sleep(max(0.0, start - time.time()))
claimed = []
while True:
    turn_id = worker_loop.claim_next(conn)
    if turn_id is None:
        break
    claimed.append(turn_id)
conn.close()
print(json.dumps(claimed))
"""

FENCE_A = r"""
import json, sys, time
from pathlib import Path
from polyopus.platform.db.migrator import connect
from polyopus.platform.queue import lease

db, run_id, a_file, b_file, result_file = sys.argv[1:6]
conn = connect(Path(db))
token = lease.claim(conn, run_id, "proc-a", ttl=1)
Path(a_file).write_text(token or "")
deadline = time.time() + 15
while not Path(b_file).exists() and time.time() < deadline:
    time.sleep(0.05)
time.sleep(0.15)
renewed = lease.heartbeat(conn, run_id, "proc-a", ttl=1, token=token)
lost = False
try:
    lease.assert_owned(conn, run_id, owner="proc-a", token=token)
except lease.LeaseLost:
    lost = True
Path(result_file).write_text(json.dumps({"renewed": renewed, "lost": lost}))
conn.close()
"""

FENCE_B = r"""
import json, sys, time
from pathlib import Path
from polyopus.platform.db.migrator import connect
from polyopus.platform.queue import lease

db, run_id, a_file, b_file, a_result, b_result = sys.argv[1:7]
conn = connect(Path(db))
deadline = time.time() + 15
while not Path(a_file).exists() and time.time() < deadline:
    time.sleep(0.05)
token = None
while token is None and time.time() < deadline:
    token = lease.claim(conn, run_id, "proc-b", ttl=30)
    if token is None:
        time.sleep(0.05)
Path(b_file).write_text(token or "")
while not Path(a_result).exists() and time.time() < deadline:
    time.sleep(0.05)
owned = True
try:
    lease.assert_owned(conn, run_id, owner="proc-b", token=token)
except lease.LeaseLost:
    owned = False
Path(b_result).write_text(json.dumps({"token": token, "owned": owned}))
conn.close()
"""

OUTBOX_WORKER = r"""
import json, sys, time
from pathlib import Path
from polyopus.platform.db.migrator import connect
from polyopus.domains.outbound import port
from polyopus.workers import outbox_loop

db = Path(sys.argv[1])
start = float(sys.argv[2])

class Ok:
    def post(self, url, body, headers, *, timeout):
        time.sleep(0.02)
        return port.DeliveryResult(200, True, None, None)

conn = connect(db)
time.sleep(max(0.0, start - time.time()))
total = {"sent": 0, "retried": 0, "dead": 0}
for _ in range(20):
    stats = outbox_loop.dispatch_once(conn, Ok(), reconcile_interval=0)
    for key in total:
        total[key] += int(stats.get(key, 0))
    if not any(stats.values()):
        break
conn.close()
print(json.dumps(total))
"""


def _run_proc(script: str, *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", script, *args],
        cwd=ROOT, env=_env(), text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


def _finish(proc: subprocess.Popen[str], timeout: float = 25.0) -> str:
    out, err = proc.communicate(timeout=timeout)
    assert proc.returncode == 0, f"rc={proc.returncode}\nstdout={out}\nstderr={err}"
    lines = [line for line in out.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def test_multiprocess_claims_are_serialized_per_thread(tmp_path: Path) -> None:
    db = _db(tmp_path, "mp-claims.db")
    conn = m.connect(db)
    expected_turns: dict[str, set[str]] = {}
    for index in range(6):
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id="u", title=f"th-{index}",
        )
        ids = set()
        for seq in range(2):
            turn_id, _ = conversations.post_turn(
                conn, EventStore(conn), tenant_id="default", owner_id="u",
                thread_id=thread.thread_id, content=f"task {index}-{seq}",
            )
            ids.add(turn_id)
        expected_turns[thread.thread_id] = ids
    conn.close()

    start = time.time() + 0.6
    procs = [
        _run_proc(CLAIM_WORKER, str(db), str(start)) for _ in range(3)
    ]
    claimed: list[str] = []
    for proc in procs:
        claimed.extend(json.loads(_finish(proc)))

    # Exactly one turn per thread is claimed across real OS processes; the
    # second queued turn on each thread stays queued behind the active one.
    assert len(claimed) == 6
    assert len(set(claimed)) == 6
    all_turn_ids = set().union(*expected_turns.values())
    assert set(claimed) <= all_turn_ids
    assert len({next(th for th, ids in expected_turns.items() if tid in ids) for tid in claimed}) == 6
    check = m.connect(db)
    try:
        rows = check.execute(
            "SELECT thread_id, status, COUNT(*) AS n FROM turns"
            " GROUP BY thread_id, status",
        ).fetchall()
        by_status = {(str(r["thread_id"]), str(r["status"])): int(r["n"]) for r in rows}
        for thread_id in expected_turns:
            assert by_status[(thread_id, "running")] == 1
            assert by_status[(thread_id, "queued")] == 1
    finally:
        check.close()


def test_multiprocess_lease_fencing_expiry_and_reclaim(tmp_path: Path) -> None:
    db = _db(tmp_path, "mp-fence.db")
    conn = m.connect(db)
    now = int(time.time())
    conn.execute(
        "INSERT INTO runs (tenant_id, run_id, turn_id, attempt, status,"
        " lease_owner, lease_until, heartbeat_at, last_step_idx, started_at)"
        " VALUES ('default', 'rn_fence', 'tu_fence', 1, 'waiting', NULL, NULL,"
        " NULL, -1, ?)",
        (now,),
    )
    conn.commit()
    conn.close()
    work = tmp_path / "fence"
    work.mkdir()
    a_token = work / "a.token"
    b_token = work / "b.token"
    a_result = work / "a.result"
    b_result = work / "b.result"

    proc_a = _run_proc(
        FENCE_A, str(db), "rn_fence", str(a_token), str(b_token), str(a_result),
    )
    proc_b = _run_proc(
        FENCE_B, str(db), "rn_fence", str(a_token), str(b_token),
        str(a_result), str(b_result),
    )
    _finish(proc_a)
    _finish(proc_b)
    result_a = json.loads(a_result.read_text())
    result_b = json.loads(b_result.read_text())
    assert result_a == {"renewed": False, "lost": True}
    assert result_b["owned"] is True
    assert a_token.read_text() and b_token.read_text()
    assert a_token.read_text() != b_token.read_text()
    check = m.connect(db)
    try:
        row = check.execute(
            "SELECT lease_owner, lease_token, status FROM runs"
            " WHERE run_id = 'rn_fence'",
        ).fetchone()
        assert row["lease_owner"] == "proc-b"
        assert str(row["lease_token"]) == result_b["token"]
    finally:
        check.close()


def test_dual_outbox_workers_do_not_deliver_duplicates(tmp_path: Path) -> None:
    db = _db(tmp_path, "mp-outbox.db")
    conn = m.connect(db)
    now = int(time.time())
    conn.execute(
        "INSERT INTO sources (tenant_id, source_id, kind, name, config_json,"
        " status, created_at, updated_at) VALUES"
        " ('default', 'src_o22', 'webhook', 'hook', ?, 'active', ?, ?)",
        (json.dumps({
            "secret": "s", "callback_url": "https://example.com/hook",
        }), now, now),
    )
    conn.commit()
    box = outbox_queue.Outbox(conn)
    for index in range(12):
        box.enqueue(
            "default", "reply",
            {"kind": "reply", "sourceId": "src_o22", "idemKey": f"k-{index}"},
            event_id=f"reply:o22:{index}",
        )
    conn.close()

    start = time.time() + 0.5
    procs = [
        _run_proc(OUTBOX_WORKER, str(db), str(start)) for _ in range(2)
    ]
    totals = [json.loads(_finish(proc)) for proc in procs]
    assert sum(item["sent"] for item in totals) == 12
    assert sum(item["dead"] for item in totals) == 0
    check = m.connect(db)
    try:
        sent = check.execute(
            "SELECT COUNT(*) FROM outbox WHERE status = 'sent'",
        ).fetchone()[0]
        attempts = check.execute(
            "SELECT MAX(attempts), MIN(attempts) FROM outbox",
        ).fetchone()
        assert sent == 12
        # Each row was leased/sent exactly once (no duplicate delivery).
        assert int(attempts[0]) == 1 and int(attempts[1]) == 1
    finally:
        check.close()


def _post(conn, thread_id: str) -> str:
    turn_id, _ = conversations.post_turn(
        conn, EventStore(conn), tenant_id="default", owner_id="u",
        thread_id=thread_id, content="需要工具",
    )
    return turn_id


class _ToolGateway:
    def __init__(self) -> None:
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if req.tools:
            yield gt.ToolCallDelta(
                id="tc_slow", name="fs_read",
                arguments_json=json.dumps({"path": "a.txt"}),
            )
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="工具完成")
        yield gt.FinishDelta(reason="stop")


def test_long_tool_outlives_lease_ttl_via_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _db(tmp_path, "long-tool.db")
    conn = m.connect(db)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("hello", encoding="utf-8")
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="tool-lease",
    )
    turn_id = _post(conn, thread.thread_id)

    monkeypatch.setattr(turn_checkpoint, "LEASE_TTL_SECONDS", 1)
    monkeypatch.setattr(engine, "LEASE_TTL_SECONDS", 1)
    monkeypatch.setattr(engine, "HEARTBEAT_INTERVAL_SECONDS", 0.1)
    heartbeats: list[bool] = []
    original_heartbeat = lease.heartbeat

    def counting_heartbeat(*args: object, **kwargs: object) -> bool:
        result = original_heartbeat(*args, **kwargs)
        heartbeats.append(result)
        return result

    monkeypatch.setattr(lease, "heartbeat", counting_heartbeat)

    def slow_dispatch(internal: str, root: Path, arguments_json: str, **_kw: object):
        time.sleep(1.4)
        return ToolResult(ok=True, output={"path": "a.txt", "content": "hello"})

    monkeypatch.setattr(tool_loop, "dispatch", slow_dispatch)
    status = asyncio.run(engine.run_turn(
        conn, EventStore(conn), turn_id, owner="tool-worker",
        model=_ToolGateway(),
        config=engine.EngineConfig(workspace=workspace),
    ))
    assert status == "completed"
    assert len(heartbeats) >= 1 and all(heartbeats)
    row = conn.execute(
        "SELECT status, lease_owner FROM runs WHERE turn_id = ?", (turn_id,),
    ).fetchone()
    assert (row["status"], row["lease_owner"]) == ("completed", None)
    conn.close()


def test_long_subagent_outlives_lease_ttl_via_heartbeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _db(tmp_path, "long-subagent.db")
    conn = m.connect(db)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    parent = agents.create_agent(
        conn, tenant_id="default", created_by="u", name="parent-long",
        system_prompt="p", model="parent-model",
    )
    parent_id = str(parent["agentId"])
    agents.publish_agent(conn, tenant_id="default", agent_id=parent_id, by="u")
    child = subagents.create_subagent(
        conn, tenant_id="default", agent_id=parent_id, slug="sub-long",
        name="child-long", description="d", instructions="i",
        model="child-model", by="u",
    )
    child_id = str(child["subagentId"])
    agents.publish_agent(conn, tenant_id="default", agent_id=parent_id, by="u")
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="subagent-lease",
        agent_id=parent_id,
    )
    conversations.update_thread(
        conn, tenant_id="default", owner_id="u", thread_id=thread.thread_id,
        settings={"subagentIds": [child_id]},
    )
    turn_id = _post(conn, thread.thread_id)

    class Parent:
        def __init__(self) -> None:
            self.requests: list[gt.ModelRequest] = []

        def capabilities(self, model: str) -> gt.ModelCaps:
            return gt.ModelCaps()

        async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
            self.requests.append(req)
            if len(self.requests) == 1:
                yield gt.ToolCallDelta(
                    id="tc_sub", name="subagent_delegate",
                    arguments_json=json.dumps(
                        {"agent_id": child_id, "task": "慢速调查"},
                        ensure_ascii=False,
                    ),
                )
                yield gt.FinishDelta(reason="tool_calls")
                return
            yield gt.TextDelta(text="父回答")
            yield gt.FinishDelta(reason="stop")

    class SlowChild:
        def capabilities(self, model: str) -> gt.ModelCaps:
            return gt.ModelCaps()

        async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
            await asyncio.sleep(1.4)
            yield gt.TextDelta(text="子结论")
            yield gt.FinishDelta(reason="stop")

    monkeypatch.setattr(turn_checkpoint, "LEASE_TTL_SECONDS", 1)
    monkeypatch.setattr(engine, "LEASE_TTL_SECONDS", 1)
    monkeypatch.setattr(engine, "HEARTBEAT_INTERVAL_SECONDS", 0.1)
    heartbeats: list[bool] = []
    original_heartbeat = lease.heartbeat

    def counting_heartbeat(*args: object, **kwargs: object) -> bool:
        result = original_heartbeat(*args, **kwargs)
        heartbeats.append(result)
        return result

    monkeypatch.setattr(lease, "heartbeat", counting_heartbeat)
    status = asyncio.run(engine.run_turn(
        conn, EventStore(conn), turn_id, owner="subagent-worker",
        model=Parent(),
        config=engine.EngineConfig(
            workspace=workspace, subagent_model=SlowChild(),
        ),
    ))
    assert status == "completed"
    assert len(heartbeats) >= 1 and all(heartbeats)
    run_row = conn.execute(
        "SELECT status, lease_owner FROM runs WHERE turn_id = ?", (turn_id,),
    ).fetchone()
    assert (run_row["status"], run_row["lease_owner"]) == ("completed", None)
    sub_row = conn.execute(
        "SELECT status FROM subagent_runs WHERE parent_turn_id = ?",
        (turn_id,),
    ).fetchone()
    if sub_row is None:
        rows = conn.execute(
            "SELECT type, payload_json FROM events WHERE thread_id = ? ORDER BY id",
            (thread.thread_id,),
        ).fetchall()
        raise AssertionError([(str(r[0]), str(r[1])[:200]) for r in rows])
    assert sub_row["status"] == "completed"
    conn.close()


def test_slow_ticket_assignment_heartbeat_avoids_watchdog_requeue(
    tmp_path: Path,
) -> None:
    db = _db(tmp_path, "slow-ticket.db")
    conn = m.connect(db)
    now = int(time.time())
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES ('default', 'th_slow', 'system',"
        " 'slow', 'active', ?, ?)", (now, now),
    )
    conn.execute(
        "INSERT INTO tickets (tenant_id, ticket_id, title, state, bucket,"
        " actor_json, strength, policy_version, scope_json, created_at,"
        " updated_at) VALUES ('default', 'tk_slow', 'slow', 'open', 'queued',"
        " '{\"id\": \"us_slow\"}', 'explicit', 1, '[]', ?, ?)", (now, now),
    )
    conn.execute(
        "INSERT INTO timeline_events (event_id, tenant_id, ticket_id, kind,"
        " title, actor, payload_json, created_at) VALUES ('tl_slow', 'default',"
        " 'tk_slow', 'execution_thread', 'thread', 'system', ?, ?)",
        (json.dumps({"thread_id": "th_slow"}), now),
    )
    conn.commit()
    assignment_id = tickets.assign(conn, EventStore(conn), "tk_slow")
    conn.execute(
        "UPDATE assignments SET state = 'running', heartbeat_at = ?"
        " WHERE assignment_id = ?", (now - 400, assignment_id),
    )
    conn.commit()
    stop = ticket_runner._start_assignment_heartbeat(
        conn, assignment_id, interval=0.05,
    )
    try:
        deadline = time.time() + 3
        fresh = False
        while time.time() < deadline:
            row = conn.execute(
                "SELECT heartbeat_at FROM assignments WHERE assignment_id = ?",
                (assignment_id,),
            ).fetchone()
            if row is not None and int(row[0]) > now - 400:
                fresh = True
                break
            time.sleep(0.05)
        assert fresh
        alerts = tickets.watchdog_scan(
            conn, EventStore(conn), stale_seconds=120,
        )
        assert alerts == []
        state = conn.execute(
            "SELECT state FROM assignments WHERE assignment_id = ?",
            (assignment_id,),
        ).fetchone()[0]
        assert state == "running"
    finally:
        stop.set()
        conn.close()

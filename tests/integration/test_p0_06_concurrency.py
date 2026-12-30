"""P0-06: concurrency, fencing leases and side-effect idempotency."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import runs as runs_svc
from polyopus.domains.conversations import service as conversations
from polyopus.domains.reports import service as report_service
from polyopus.domains.subagents import service as subagents
from polyopus.kernel.models import gateway as gt
from polyopus.kernel.tools import ToolError, ToolResult
from polyopus.platform.db import migrator as m
from polyopus.platform.db.connection import open_connection
from polyopus.platform.events.store import EventStore
from polyopus.platform.jobs import JobRuntime
from polyopus.platform.queue.outbox import Outbox
from polyopus.workers import engine, tool_loop, worker_loop
from polyopus.workers.delegation import _reserve_child_run
from polyopus.workers.delegation_child import _ChildState

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"
PG_DSN = os.environ.get("POLY_TEST_PG_DSN", "").strip()
PG_REQUIRED = pytest.mark.skipif(
    not PG_DSN, reason="POLY_TEST_PG_DSN not configured",
)


def _sqlite(tmp_path: Path, name: str = "p006.db"):
    conn = m.connect(tmp_path / name)
    m.apply(conn, m.discover(MIGRATIONS))
    return conn


def _exercise_turn_claims(
    connect: Callable[[], Any], setup: Any,
) -> None:
    tenant = "p006t_" + secrets.token_hex(4)
    thread_id = "th_" + secrets.token_hex(6)
    now = int(time.time())
    setup.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES (?, ?, 'u', 'p006', 'active', ?, ?)",
        (tenant, thread_id, now, now),
    )
    for index in range(50):
        setup.execute(
            "INSERT INTO turns (tenant_id, turn_id, thread_id, status, mode,"
            " seq, created_at, updated_at)"
            " VALUES (?, ?, ?, 'queued', 'act', ?, ?, ?)",
            (
                tenant, f"tu_{tenant}_{index}", thread_id, index + 1,
                now, now,
            ),
        )
    setup.commit()

    claimed: list[str] = []
    observed: list[int] = []
    errors: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def worker() -> None:
        conn = connect()
        try:
            barrier.wait(timeout=20)
            while True:
                turn_id = worker_loop.claim_next(conn)
                if turn_id is None:
                    break
                with lock:
                    claimed.append(turn_id)
                row = conn.execute(
                    "SELECT COUNT(*) FROM turns WHERE tenant_id = ?"
                    " AND thread_id = ?"
                    " AND status IN ('running', 'cancel_requested')",
                    (tenant, thread_id),
                ).fetchone()
                with lock:
                    observed.append(int(row[0]))
                time.sleep(0.002)
                conn.execute(
                    "UPDATE turns SET status = 'completed', updated_at = ?"
                    " WHERE turn_id = ? AND status = 'running'",
                    (int(time.time()), turn_id),
                )
                conn.commit()
        except Exception as exc:  # noqa: BLE001 - surface in main thread
            with lock:
                errors.append(repr(exc))
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    assert len(claimed) == 50
    assert len(set(claimed)) == 50
    assert observed and max(observed) <= 1
    remaining = setup.execute(
        "SELECT COUNT(*) FROM turns WHERE tenant_id = ? AND thread_id = ?"
        " AND status = 'queued'",
        (tenant, thread_id),
    ).fetchone()
    assert remaining is not None and int(remaining[0]) == 0


def test_sqlite_turn_claim_keeps_one_active_per_thread(tmp_path: Path) -> None:
    db = tmp_path / "turnclaim.db"
    setup = m.connect(db)
    m.apply(setup, m.discover(MIGRATIONS))
    try:
        _exercise_turn_claims(lambda: m.connect(db), setup)
    finally:
        setup.close()


@PG_REQUIRED
def test_pg_turn_claim_keeps_one_active_per_thread() -> None:
    setup = open_connection(PG_DSN)
    try:
        m.apply(setup, m.discover(MIGRATIONS, dialect="postgresql"))
        _exercise_turn_claims(lambda: open_connection(PG_DSN), setup)
    finally:
        setup.close()


def _exercise_outbox_once(
    connect: Callable[[], Any], setup: Any,
) -> None:
    topic = "p006_" + secrets.token_hex(4)
    tenant = "p006o_" + secrets.token_hex(4)
    now = int(time.time())
    for index in range(12):
        setup.execute(
            "INSERT INTO outbox (tenant_id, event_id, topic, payload_json,"
            " status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
            (tenant, f"{topic}:{index}", topic, json.dumps({"i": index}), now),
        )
    setup.commit()
    leased: list[str] = []
    errors: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(4)

    def worker() -> None:
        conn = connect()
        box = Outbox(conn)
        try:
            barrier.wait(timeout=20)
            while True:
                items = box.lease_batch(
                    lease_seconds=30, limits={topic: 100},
                )
                if not items:
                    break
                for item in items:
                    with lock:
                        leased.append(item.event_id)
                    time.sleep(0.002)
                    if not box.mark_sent(item):
                        with lock:
                            errors.append("mark_sent_lost_lease")
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(repr(exc))
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    assert len(leased) == 12
    assert len(set(leased)) == 12
    rows = setup.execute(
        "SELECT COUNT(*) AS n, MIN(attempts) AS min_attempts,"
        " MAX(attempts) AS max_attempts FROM outbox"
        " WHERE topic = ? AND status = 'sent'",
        (topic,),
    ).fetchone()
    assert rows is not None
    assert (
        int(rows["n"]), int(rows["min_attempts"]), int(rows["max_attempts"]),
    ) == (12, 1, 1)


def test_sqlite_outbox_concurrent_leases_deliver_each_item_once(
    tmp_path: Path,
) -> None:
    db = tmp_path / "outboxp006.db"
    setup = m.connect(db)
    m.apply(setup, m.discover(MIGRATIONS))
    try:
        _exercise_outbox_once(lambda: m.connect(db), setup)
    finally:
        setup.close()


@PG_REQUIRED
def test_pg_outbox_concurrent_leases_deliver_each_item_once() -> None:
    setup = open_connection(PG_DSN)
    try:
        m.apply(setup, m.discover(MIGRATIONS, dialect="postgresql"))
        _exercise_outbox_once(lambda: open_connection(PG_DSN), setup)
    finally:
        setup.close()


def test_job_lease_token_fences_same_owner_and_default_identity_is_unique(
    tmp_path: Path,
) -> None:
    conn = _sqlite(tmp_path, "jobtoken.db")
    try:
        runtime_a = JobRuntime(conn, owner="worker-a", lease_seconds=10)
        runtime_b = JobRuntime(conn, owner="worker-a", lease_seconds=10)
        job = runtime_a.enqueue("lease.token", {}, now=1_000)
        claimed = runtime_a.claim(now=1_000)
        assert claimed is not None and claimed.lease_token
        stale = claimed.lease_token
        taken = runtime_b.claim(now=1_011)
        assert taken is not None and taken.lease_owner == "worker-a"
        assert taken.lease_token and taken.lease_token != stale
        assert runtime_a.heartbeat(
            job.job_id, owner="worker-a", lease_token=stale, now=1_012,
        ) is False
        assert runtime_a.update_result(
            job.job_id, owner="worker-a", lease_token=stale,
            result={"late": True}, now=1_012,
        ) is False
        assert runtime_a.complete(
            job.job_id, owner="worker-a", lease_token=stale, now=1_012,
        ) is False
        assert runtime_a.fail(
            job.job_id, owner="worker-a", lease_token=stale,
            error="late", now=1_012,
        ) == ""
        assert runtime_b.complete(
            job.job_id, owner="worker-a",
            lease_token=taken.lease_token or "", now=1_012,
        ) is True
        owners = {JobRuntime(conn).owner for _ in range(2)}
        assert len(owners) == 2
    finally:
        conn.close()


def _exercise_report_once(connect: Callable[[], Any], setup: Any) -> None:
    tenant = "p006r_" + secrets.token_hex(4)
    report_id = "rp_" + secrets.token_hex(6)
    now = int(time.time())
    setup.execute(
        "INSERT INTO report_documents (tenant_id, report_id, filename, mime,"
        " size, created_by, created_at, updated_at)"
        " VALUES (?, ?, 'report.md', 'text/markdown', 1, 'u', ?, ?)",
        (tenant, report_id, now, now),
    )
    setup.commit()
    runs: list[str] = []
    errors: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(10)

    def worker() -> None:
        conn = connect()
        try:
            barrier.wait(timeout=20)
            run = report_service.create_extraction(
                conn, tenant_id=tenant, report_id=report_id,
                user_id="u", template_id="flood_impact_v1",
            )
            with lock:
                runs.append(str(run["runId"]))
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(repr(exc))
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    assert len(runs) == 10 and len(set(runs)) == 1
    active = setup.execute(
        "SELECT COUNT(*) FROM report_extraction_runs WHERE tenant_id = ?"
        " AND report_id = ? AND status IN ('queued', 'running')",
        (tenant, report_id),
    ).fetchone()
    assert active is not None and int(active[0]) == 1
    jobs = setup.execute(
        "SELECT COUNT(*) FROM jobs WHERE tenant_id = ?"
        " AND queue = 'report.extract'",
        (tenant,),
    ).fetchone()
    assert jobs is not None and int(jobs[0]) == 1
    first = runs[0]
    row = setup.execute(
        "SELECT job_id FROM report_extraction_runs WHERE tenant_id = ?"
        " AND run_id = ?",
        (tenant, first),
    ).fetchone()
    assert row is not None and str(row[0])
    setup.execute(
        "UPDATE report_extraction_runs SET status = 'done'"
        " WHERE tenant_id = ? AND run_id = ?",
        (tenant, first),
    )
    setup.commit()
    again = report_service.create_extraction(
        setup, tenant_id=tenant, report_id=report_id,
        user_id="u", template_id="flood_impact_v1",
    )
    assert str(again["runId"]) == first
    forced = report_service.create_extraction(
        setup, tenant_id=tenant, report_id=report_id,
        user_id="u", template_id="flood_impact_v1", force=True,
    )
    assert str(forced["runId"]) != first
    current = setup.execute(
        "SELECT COUNT(*) FROM report_extraction_runs WHERE tenant_id = ?"
        " AND report_id = ? AND status IN ('queued', 'running')",
        (tenant, report_id),
    ).fetchone()
    assert current is not None and int(current[0]) == 1


def test_sqlite_report_create_is_idempotent_and_force_reruns(
    tmp_path: Path,
) -> None:
    db = tmp_path / "reportp006.db"
    setup = m.connect(db)
    m.apply(setup, m.discover(MIGRATIONS))
    try:
        _exercise_report_once(lambda: m.connect(db), setup)
    finally:
        setup.close()


@PG_REQUIRED
def test_pg_report_create_is_idempotent_and_force_reruns() -> None:
    setup = open_connection(PG_DSN)
    try:
        m.apply(setup, m.discover(MIGRATIONS, dialect="postgresql"))
        _exercise_report_once(lambda: open_connection(PG_DSN), setup)
    finally:
        setup.close()


def _child_state(
    *,
    tenant: str,
    parent_turn: str,
    index: int,
    token: str,
) -> _ChildState:
    return _ChildState(
        delegation_id=f"sg_{token}_{index}",
        tenant_id=tenant,
        thread_id=f"th_{token}",
        parent_turn_id=parent_turn,
        parent_run_id=f"run_{token}",
        parent_call_id=f"call_{token}_{index}",
        parent_args_json="{}",
        agent_id="researcher",
        agent_name="researcher",
        child_model="fake",
        task="quota probe",
        parent_user="quota probe",
        messages=[],
    )


def _exercise_child_quota(connect: Callable[[], Any], setup: Any) -> None:
    token = secrets.token_hex(4)
    tenant = "p006c_" + token
    parent_turn = "tu_" + token
    successes: list[str] = []
    errors: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(16)

    def worker(index: int) -> None:
        conn = connect()
        state = _child_state(
            tenant=tenant, parent_turn=parent_turn, index=index, token=token,
        )
        try:
            barrier.wait(timeout=20)
            _reserve_child_run(
                conn, state, parent_limit=3, tenant_limit=3,
            )
            with lock:
                successes.append(state.delegation_id)
        except ToolError as exc:
            if exc.code != "SUBAGENT_CONCURRENCY_LIMIT":
                with lock:
                    errors.append(exc.code)
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(repr(exc))
        finally:
            conn.close()

    threads = [
        threading.Thread(target=worker, args=(index,)) for index in range(16)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors
    assert len(successes) == 3
    rows = setup.execute(
        "SELECT COUNT(*) FROM subagent_runs WHERE tenant_id = ?"
        " AND status = 'running'",
        (tenant,),
    ).fetchone()
    assert rows is not None and int(rows[0]) == 3


def test_sqlite_child_concurrency_quota_is_atomic(tmp_path: Path) -> None:
    db = tmp_path / "childquota.db"
    setup = m.connect(db)
    m.apply(setup, m.discover(MIGRATIONS))
    try:
        _exercise_child_quota(lambda: m.connect(db), setup)
    finally:
        setup.close()


@PG_REQUIRED
def test_pg_child_concurrency_quota_is_atomic() -> None:
    setup = open_connection(PG_DSN)
    try:
        m.apply(setup, m.discover(MIGRATIONS, dialect="postgresql"))
        _exercise_child_quota(lambda: open_connection(PG_DSN), setup)
    finally:
        setup.close()


class _DelegatingParent:
    def __init__(self, child_id: str) -> None:
        self.child_id = child_id
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        if len(self.requests) == 1:
            yield gt.ToolCallDelta(
                id="tc_p006_child", name="subagent_delegate",
                arguments_json=json.dumps({
                    "agent_id": self.child_id,
                    "task": "等待并发观测",
                }, ensure_ascii=False),
            )
            yield gt.UsageDelta(input_tokens=3, output_tokens=1)
            yield gt.FinishDelta(reason="tool_calls")
            return
        yield gt.TextDelta(text="父代理完成")
        yield gt.UsageDelta(input_tokens=2, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


class _BlockingChild:
    def __init__(
        self, started: threading.Event, release: threading.Event,
    ) -> None:
        self.started = started
        self.release = release
        self.requests: list[gt.ModelRequest] = []

    def capabilities(self, model: str) -> gt.ModelCaps:
        return gt.ModelCaps()

    async def stream(self, req: gt.ModelRequest) -> AsyncIterator[gt.ModelDelta]:
        self.requests.append(req)
        self.started.set()
        while not self.release.is_set():
            await asyncio.sleep(0.01)
        yield gt.TextDelta(text="子代理完成")
        yield gt.UsageDelta(input_tokens=2, output_tokens=1)
        yield gt.FinishDelta(reason="stop")


def test_child_running_row_is_visible_while_first_model_call_blocks(
    tmp_path: Path,
) -> None:
    db = tmp_path / "childvisible.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    try:
        parent = agents.create_agent(
            conn, tenant_id=TENANT, created_by="u", name="并发父专家",
            model="fake", system_prompt="父专家。", workspace_root=workspace,
        )
        parent_id = str(parent["agentId"])
        child = subagents.create_subagent(
            conn, tenant_id=TENANT, agent_id=parent_id, slug="blocker",
            name="阻塞子智能体", description="等待模型调用",
            instructions="先等待。", model="fake",
            capabilities={"tools": ["fs.read"]}, by="u",
        )
        child_id = str(child["subagentId"])
        agents.publish_agent(
            conn, tenant_id=TENANT, agent_id=parent_id, by="u",
            workspace_root=workspace,
        )
        thread = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id="u", title="并发子代理",
            agent_id=parent_id,
        )
        conversations.update_thread(
            conn, tenant_id=TENANT, owner_id="u", thread_id=thread.thread_id,
            settings={"subagentIds": [child_id]},
        )
        store = EventStore(conn)
        turn_id, _ = conversations.post_turn(
            conn, store, tenant_id=TENANT, owner_id="u",
            thread_id=thread.thread_id, content="请委派子智能体",
        )
        started = threading.Event()
        release = threading.Event()
        child_model = _BlockingChild(started, release)
        outcomes: list[str] = []
        errors: list[BaseException] = []

        def run() -> None:
            try:
                outcomes.append(asyncio.run(engine.run_turn(
                    conn, store, turn_id, owner="test",
                    model=_DelegatingParent(child_id),
                    config=engine.EngineConfig(
                        workspace=workspace, subagent_model=child_model,
                    ),
                )))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        thread_worker = threading.Thread(target=run)
        thread_worker.start()
        assert started.wait(timeout=10)
        observer = m.connect(db)
        try:
            row = observer.execute(
                "SELECT status FROM subagent_runs WHERE tenant_id = ?"
                " AND parent_turn_id = ?",
                (TENANT, turn_id),
            ).fetchone()
            assert row is not None and str(row["status"]) == "running"
        finally:
            observer.close()
        release.set()
        thread_worker.join(timeout=20)
        assert not thread_worker.is_alive()
        assert not errors
        assert outcomes == ["completed"]
    finally:
        conn.close()


def test_slow_side_effect_timeout_is_indeterminate_and_not_replayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _sqlite(tmp_path, "timeoutp006.db")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    calls: list[str] = []
    lock = threading.Lock()

    def slow_dispatch(
        internal: str, root: Path, arguments_json: str, **kwargs: object,
    ) -> ToolResult:
        with lock:
            calls.append(internal)
        time.sleep(0.2)
        return ToolResult(ok=True, output={"path": "slow.txt", "content": "x"})

    monkeypatch.setattr(tool_loop, "dispatch", slow_dispatch)
    try:
        store = EventStore(conn)
        kwargs: dict[str, Any] = {
            "internal": "fs.write",
            "arguments_json": json.dumps({
                "path": "slow.txt", "content": "x",
            }),
            "call_id": "tc_slow_p006",
            "risk": "high",
            "run_id": "run_p006",
            "thread_id": "th_p006",
            "turn_id": "tu_p006",
            "tenant_id": TENANT,
            "tool_round": 1,
            "workspace": workspace,
        }
        output_json, ok = tool_loop._execute_call(
            conn, store, **kwargs, timeout_seconds=0.05,
        )
        assert ok is False
        assert '"indeterminate": true' in output_json
        replay_json, replay_ok = tool_loop._execute_call(
            conn, store, **kwargs, timeout_seconds=0.05,
        )
        assert replay_ok is False
        assert '"indeterminate": true' in replay_json
        time.sleep(0.3)
        assert calls == ["fs.write"]
        events = conn.execute(
            "SELECT type, payload_json FROM events"
            " WHERE run_id = 'run_p006' AND type LIKE 'tool.%'"
            " ORDER BY id",
        ).fetchall()
        types = [str(row["type"]) for row in events]
        assert "tool.indeterminate" in types
        assert "tool.failed" not in types
        payloads = [json.loads(str(row["payload_json"])) for row in events]
        assert any(
            item.get("indeterminate") is True
            and str(item.get("idempotency_key") or "").startswith("tool:")
            for item in payloads
        )
        ledger = conn.execute(
            "SELECT status, idempotency_key FROM tool_ledger"
            " WHERE tenant_id = ? AND run_id = ? AND call_id = ?",
            (TENANT, "run_p006", "tc_slow_p006"),
        ).fetchone()
        assert ledger is not None
        assert str(ledger["status"]) == "indeterminate"
        assert str(ledger["idempotency_key"]).startswith("tool:")
        step = conn.execute(
            "SELECT status FROM steps WHERE run_id = ? AND kind = 'tool'",
            ("run_p006",),
        ).fetchone()
        assert step is not None and str(step["status"]) == "indeterminate"
        assert runs_svc._step_failed(
            "indeterminate", {"error": "tool.timeout"},
        ) is False
    finally:
        conn.close()

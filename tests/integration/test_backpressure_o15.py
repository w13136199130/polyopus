"""O-15: queue admission, tenant fairness, team/subagent caps and ticket queue."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import service as conversations
from polyopus.domains.orchestration import service as orchestration
from polyopus.domains.subagents import service as subagents
from polyopus.domains.tickets import service as tickets
from polyopus.kernel.tools import ToolError
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers import delegation, ticket_loop, worker_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "o15.db")
    m.apply(c, m.discover(MIGRATIONS))
    yield c
    c.close()


def _thread(conn: sqlite3.Connection, tenant_id: str = "default") -> str:
    return str(conversations.create_thread(
        conn, tenant_id=tenant_id, owner_id="u", title="o15",
    ).thread_id)


def test_queue_admission_returns_429_queue_full_with_retry_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_MAX_PENDING_TURNS_PER_TENANT", "2")
    monkeypatch.setenv("POLY_MAX_PENDING_TURNS_GLOBAL", "0")
    monkeypatch.setenv("POLY_QUEUE_RETRY_AFTER_SECONDS", "7")
    db = tmp_path / "queue-full.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    conn.close()
    settings = Settings(
        db_path=db, secret_key="s", embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        assert client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "p",
        }).status_code == 200
        thread_id = client.post(
            "/api/v1/threads", json={"title": "queue"},
        ).json()["threadId"]
        for index in range(2):
            ok = client.post(
                f"/api/v1/threads/{thread_id}/turns",
                json={"content": f"queued {index}"},
            )
            assert ok.status_code == 202, ok.text
        full = client.post(
            f"/api/v1/threads/{thread_id}/turns",
            json={"content": "queued 3"},
        )
        assert full.status_code == 429, full.text
        assert full.headers["Retry-After"] == "7"
        payload = full.json()["error"]
        assert payload["code"] == "QUEUE_FULL"
        assert payload["details"]["reason"] == "queue_full"
        assert payload["details"]["scope"] == "tenant"
        assert payload["details"]["limit"] == 2
        assert payload["details"]["pending"] == 2
        # Queue depth is unchanged.
        conn = m.connect(db)
        try:
            assert conn.execute(
                "SELECT COUNT(*) FROM turns WHERE status = 'queued'",
            ).fetchone()[0] == 2
        finally:
            conn.close()


def test_turn_claim_is_tenant_fair(conn: sqlite3.Connection) -> None:
    store = EventStore(conn)
    thread_a = _thread(conn, "tenant_a")
    thread_a2 = _thread(conn, "tenant_a")
    thread_b = _thread(conn, "tenant_b")
    a1, _ = conversations.post_turn(
        conn, store, tenant_id="tenant_a", owner_id="u",
        thread_id=thread_a, content="a1",
    )
    a2, _ = conversations.post_turn(
        conn, store, tenant_id="tenant_a", owner_id="u",
        thread_id=thread_a2, content="a2",
    )
    b1, _ = conversations.post_turn(
        conn, store, tenant_id="tenant_b", owner_id="u",
        thread_id=thread_b, content="b1",
    )
    first = worker_loop.claim_next(conn)
    assert first == a1
    # tenant_a now has an active turn; tenant_b goes before tenant_a's next
    # eligible turn even though a2 was queued earlier.
    second = worker_loop.claim_next(conn)
    assert second == b1
    conn.execute(
        "UPDATE turns SET status = 'completed', updated_at = ? WHERE turn_id = ?",
        (int(time.time()) + 10, a1),
    )
    conn.execute(
        "UPDATE turns SET status = 'completed', updated_at = ? WHERE turn_id = ?",
        (int(time.time()) + 20, b1),
    )
    conn.commit()
    assert worker_loop.claim_next(conn) == a2


def test_team_per_run_and_tenant_concurrency_and_pending_rejection(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_TEAM_MAX_CONCURRENT_PER_RUN", "2")
    monkeypatch.setenv("POLY_TEAM_MAX_CONCURRENT_PER_TENANT", "2")
    monkeypatch.setenv("POLY_TEAM_MAX_PENDING_PER_TENANT", "4")
    lead = str(agents.create_agent(
        conn, tenant_id="default", created_by="u", name="lead",
    )["agentId"])
    member = str(agents.create_agent(
        conn, tenant_id="default", created_by="u", name="worker",
    )["agentId"])
    agents.publish_agent(conn, tenant_id="default", agent_id=lead, by="u")
    agents.publish_agent(conn, tenant_id="default", agent_id=member, by="u")
    team = orchestration.create_team(
        conn, tenant_id="default", created_by="u", name="o15-team",
        lead_id=lead, member_ids=[member],
    )
    plan = [{
        "id": f"t{i}", "memberAgentId": member,
        "task": f"task {i}", "dependsOn": [], "priority": i,
    } for i in range(3)]
    store = EventStore(conn)
    run = orchestration.start_team_run(
        conn, store, tenant_id="default", team_id=team["teamId"],
        task="backpressure", by="u", plan=plan,
    )
    claimed = orchestration.claim_pending(conn, limit=10, store=store)
    assert len(claimed) == 2
    # Concurrent cap reached; remaining task stays pending.
    assert orchestration.claim_pending(conn, limit=10, store=store) == []
    conn.execute(
        "UPDATE delegations SET state = 'ended' WHERE delegation_id = ?",
        (claimed[0]["delegation_id"],),
    )
    conn.commit()
    more = orchestration.claim_pending(conn, limit=10, store=store)
    assert len(more) == 1
    # Queue admission rejects a new run once pending+running reaches the cap.
    monkeypatch.setenv("POLY_TEAM_MAX_PENDING_PER_TENANT", "1")
    with pytest.raises(AppError) as exc:
        orchestration.start_team_run(
            conn, store, tenant_id="default", team_id=team["teamId"],
            task="another", by="u", plan=plan[:1],
        )
    assert exc.value.code == "QUEUE_FULL"
    assert exc.value.retry_after is not None
    assert exc.value.details["reason"] == "team_queue_full"
    assert run["runId"]


def test_inline_subagent_concurrency_limit_rejects_explicitly(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv("POLY_SUBAGENT_MAX_CONCURRENT_PER_PARENT", "1")
    parent = str(agents.create_agent(
        conn, tenant_id="default", created_by="u", name="parent",
    )["agentId"])
    sub = subagents.create_subagent(
        conn, tenant_id="default", agent_id=parent, slug="sa-o15",
        name="helper", description="helper", instructions="read only", by="u",
    )
    sub_id = str(sub["subagentId"])
    agents.publish_agent(conn, tenant_id="default", agent_id=parent, by="u")
    thread_id = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="parent",
        agent_id=parent,
    ).thread_id
    conversations.update_thread(
        conn, tenant_id="default", owner_id="u", thread_id=thread_id,
        settings={"subagentIds": [sub_id]},
    )
    store = EventStore(conn)
    turn_id, _ = conversations.post_turn(
        conn, store, tenant_id="default", owner_id="u",
        thread_id=thread_id, content="delegate",
    )
    now = int(time.time())
    conn.execute(
        "INSERT INTO subagent_runs (delegation_id, tenant_id, thread_id,"
        " parent_turn_id, parent_run_id, parent_call_id, parent_args_json,"
        " agent_id, agent_name, child_model, task, parent_user, messages_json,"
        " usage_json, tools_json, rounds, status, created_at, updated_at)"
        " VALUES ('sg_active', 'default', ?, ?, 'rn_x', 'tc_x', '{}',"
        " ?, 'helper', 'fake', 't', 'u', '[]', '{}', '[]', 0, 'running', ?, ?)",
        (thread_id, turn_id, parent, now, now),
    )
    conn.commit()
    with pytest.raises(ToolError) as exc:
        asyncio.run(delegation._delegate_to_subagent(
            conn, store, tenant_id="default", thread_id=thread_id,
            parent_turn_id=turn_id, run_id="rn_x", call_id="tc_new",
            owner="o", parent_agent_id=parent,
            arguments_json=json.dumps({"agent_id": sub_id, "task": "new"}),
            parent_user="delegate", workspace=tmp_path, registry=None,
            cfg=delegation.EngineConfig(),
        ))
    assert exc.value.code == "SUBAGENT_CONCURRENCY_LIMIT"


def test_ticket_loop_enqueues_turn_and_observes_completion(
    conn: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLY_WORKSPACE_DIR", str(tmp_path / "ws"))
    store = EventStore(conn)
    ticket_id = tickets.create_manual(
        conn, store, tenant_id="default", created_by="u",
        title="queued ticket", content="只读总结",
    )
    db_path = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    started = ticket_loop.process_next(conn, store)
    assert started == "queued"
    assignment = conn.execute(
        "SELECT state FROM assignments WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()
    assert assignment["state"] == "running"
    thread_id = tickets.thread_of_ticket(conn, ticket_id)
    turn = conn.execute(
        "SELECT turn_id, status FROM turns WHERE thread_id = ?"
        " ORDER BY id DESC LIMIT 1", (thread_id,),
    ).fetchone()
    assert turn["status"] == "queued"
    assert conn.execute(
        "SELECT COUNT(*) FROM reports WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()[0] == 0

    stop = threading.Event()
    processed = worker_loop.run_worker_loop(
        lambda: db_path, stop=stop, max_turns=1, poll_seconds=0.05,
    )
    assert processed == 1
    assert ticket_loop.ticket_tick(conn) >= 1
    ticket = conn.execute(
        "SELECT state, bucket FROM tickets WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()
    assert (ticket["state"], ticket["bucket"]) == ("ended", "done")
    report = conn.execute(
        "SELECT state FROM reports WHERE ticket_id = ? ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    assert report is not None and report["state"] == "ready"
    assignment = conn.execute(
        "SELECT state FROM assignments WHERE ticket_id = ?", (ticket_id,),
    ).fetchone()
    assert assignment["state"] == "ended"

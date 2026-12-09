"""Deferred memory extraction worker + conflict resolution."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import service as conversations
from polyopus.domains.memory import api as memory_api
from polyopus.domains.memory import service as memory_svc
from polyopus.platform.db import migrator as m
from polyopus.workers import memory_loop

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _env(tmp_path: Path) -> sqlite3.Connection:
    conn = m.connect(tmp_path / "memory-worker.db")
    m.apply(conn, m.discover(MIGRATIONS))
    return conn


def _thread(conn: sqlite3.Connection) -> tuple[str, str]:
    agent = agents.create_agent(
        conn, tenant_id="default", created_by="u", name="记忆专家",
    )
    agent_id = str(agent["agentId"])
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="记忆任务",
        agent_id=agent_id,
    )
    return agent_id, thread.thread_id


def _raw(conn: sqlite3.Connection, thread_id: str, text: str) -> str:
    event_id = "me_raw_test"
    conn.execute(
        "INSERT INTO memory_events"
        " (event_id, tenant_id, atom_id, kind, payload_json, created_at)"
        " VALUES (?, 'default', ?, 'raw', ?, ?)",
        (
            event_id, f"raw:{thread_id}",
            json.dumps({
                "thread_id": thread_id, "turn_id": "tu_test",
                "role": "user", "text": text,
            }, ensure_ascii=False),
            int(time.time()),
        ),
    )
    conn.commit()
    return event_id


def test_idle_worker_extracts_pending_raw(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    agent_id, thread_id = _thread(conn)
    _raw(conn, thread_id, "记住：我喜欢回答先给结论")
    memory_api.set_settings(
        conn, "default", "u", agent_id=agent_id,
        enabled=True, capture_mode="idle",
        idle_minutes=0, interval_minutes=60,
    )

    handled = memory_loop.memory_once(conn, now=int(time.time()) + 1)
    assert handled == 1
    atoms = conn.execute(
        "SELECT kind, status, text FROM memory_atoms WHERE agent_id = ?",
        (agent_id,),
    ).fetchall()
    assert atoms
    assert any(row["status"] == "active" for row in atoms)
    assert memory_svc.pending_raw(conn, "default") == []

    # A second run has nothing new to consume.
    assert memory_loop.memory_once(conn, now=int(time.time()) + 2) == 0
    conn.close()


def test_conflict_resolution_keeps_new_or_old(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    agent_id, _ = _thread(conn)
    now = int(time.time())
    for atom_id, text, status, supersedes in (
        ("ma_old", "回答用英文", "pending_review", None),
        ("ma_new", "回答用中文", "pending_review", "ma_old"),
    ):
        conn.execute(
            "INSERT INTO memory_atoms"
            " (atom_id, tenant_id, agent_id, kind, text, confidence, status,"
            "  valid_from, supersedes, source, evidence_json, created_at, updated_at)"
            " VALUES (?, 'default', ?, 'preference', ?, 0.9, ?, ?, ?,"
            "  'explicit_user', '{}', ?, ?)",
            (atom_id, agent_id, text, status, now, supersedes, now, now),
        )
    conn.commit()

    resolved = memory_api.resolve_conflict(
        conn, "default", "ma_new", keep="new", by="u",
    )
    assert resolved is not None and resolved["status"] == "active"
    old = conn.execute(
        "SELECT status FROM memory_atoms WHERE atom_id = 'ma_old'",
    ).fetchone()
    assert old["status"] == "retired"
    conn.close()

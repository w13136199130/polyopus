"""D-12: explicit conversation upgrade to the latest published expert version."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents import service as agents
from polyopus.domains.capabilities.snapshot import load_snapshot
from polyopus.domains.conversations import context as conversation_context
from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


def _setup(tmp_path: Path):
    db = tmp_path / "d12.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    _user, _password = ensure_admin(conn, password="d12-pw")
    admin = conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()
    assert admin is not None
    owner = str(admin[0])
    workspace = tmp_path / "ws"
    workspace.mkdir()
    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by=owner, name="升级专家",
        model="fake", system_prompt="v1 prompt",
        workspace_root=workspace,
    )
    agent_id = str(agent["agentId"])
    agents.publish_agent(
        conn, tenant_id=TENANT, agent_id=agent_id, by=owner,
        workspace_root=workspace,
    )
    return conn, db, owner, workspace, agent_id


def _published_version_id(conn, agent_id: str) -> str:
    row = conn.execute(
        "SELECT id FROM agent_versions WHERE tenant_id = ? AND agent_id = ?"
        " AND is_current = 1 ORDER BY version DESC LIMIT 1",
        (TENANT, agent_id),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _publish_next(conn, owner: str, workspace: Path, agent_id: str, prompt: str) -> str:
    agents.update_agent(
        conn, tenant_id=TENANT, agent_id=agent_id,
        system_prompt=prompt, by=owner,
    )
    agents.publish_agent(
        conn, tenant_id=TENANT, agent_id=agent_id, by=owner,
        workspace_root=workspace,
    )
    return _published_version_id(conn, agent_id)


def test_turn_snapshots_and_explicit_upgrade(tmp_path: Path) -> None:
    conn, _db, owner, workspace, agent_id = _setup(tmp_path)
    try:
        v1 = _published_version_id(conn, agent_id)
        thread = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id=owner, agent_id=agent_id,
            title="D-12 会话",
        )
        assert thread.agent_version_id == v1
        store = EventStore(conn)
        turn1, _ = conversations.post_turn(
            conn, store, tenant_id=TENANT, owner_id=owner,
            thread_id=thread.thread_id, content="第一轮",
        )
        row1 = conn.execute(
            "SELECT agent_version_id FROM turns WHERE turn_id = ?", (turn1,),
        ).fetchone()
        assert row1 is not None and str(row1[0]) == v1
        ctx1 = conversation_context.agent_context(
            conn, tenant_id=TENANT, thread_id=thread.thread_id, version_id=v1,
        )
        assert "v1 prompt" in ctx1.system_prompt

        v2 = _publish_next(conn, owner, workspace, agent_id, "v2 prompt")
        assert v2 != v1
        # Capability snapshots also follow the explicit turn version override.
        assert load_snapshot(
            conn, tenant_id=TENANT, thread_id=thread.thread_id, version_id=v1,
        ).version_id == v1
        assert load_snapshot(
            conn, tenant_id=TENANT, thread_id=thread.thread_id, version_id=v2,
        ).version_id == v2
        # Publishing alone does not move the thread or its old turn.
        unchanged = conversations.get_thread(
            conn, tenant_id=TENANT, owner_id=owner, thread_id=thread.thread_id,
        )
        assert unchanged.agent_version_id == v1
        turn2, _ = conversations.post_turn(
            conn, store, tenant_id=TENANT, owner_id=owner,
            thread_id=thread.thread_id, content="第二轮",
        )
        row2 = conn.execute(
            "SELECT agent_version_id FROM turns WHERE turn_id = ?", (turn2,),
        ).fetchone()
        assert row2 is not None and str(row2[0]) == v1

        upgraded = conversations.upgrade_thread_agent_version(
            conn, tenant_id=TENANT, owner_id=owner,
            thread_id=thread.thread_id, by=owner,
        )
        assert upgraded.agent_version_id == v2
        # Existing turns keep their snapshots; the next turn uses v2.
        for turn_id in (turn1, turn2):
            row = conn.execute(
                "SELECT agent_version_id FROM turns WHERE turn_id = ?", (turn_id,),
            ).fetchone()
            assert row is not None and str(row[0]) == v1
        turn3, _ = conversations.post_turn(
            conn, store, tenant_id=TENANT, owner_id=owner,
            thread_id=thread.thread_id, content="第三轮",
        )
        row3 = conn.execute(
            "SELECT agent_version_id FROM turns WHERE turn_id = ?", (turn3,),
        ).fetchone()
        assert row3 is not None and str(row3[0]) == v2
        ctx3 = conversation_context.agent_context(
            conn, tenant_id=TENANT, thread_id=thread.thread_id, version_id=v2,
        )
        assert "v2 prompt" in ctx3.system_prompt
        # Still pinned v1 when the engine is given the older turn snapshot.
        old_ctx = conversation_context.agent_context(
            conn, tenant_id=TENANT, thread_id=thread.thread_id, version_id=v1,
        )
        assert "v1 prompt" in old_ctx.system_prompt

        # Idempotent repeat: same version, no extra audit row.
        audit_before = conn.execute(
            "SELECT count(*) FROM audit_log"
            " WHERE action = 'thread.agent_version.upgrade'"
            " AND resource_id = ?", (thread.thread_id,),
        ).fetchone()[0]
        again = conversations.upgrade_thread_agent_version(
            conn, tenant_id=TENANT, owner_id=owner,
            thread_id=thread.thread_id, by=owner,
        )
        assert again.agent_version_id == v2
        audit_after = conn.execute(
            "SELECT count(*) FROM audit_log"
            " WHERE action = 'thread.agent_version.upgrade'"
            " AND resource_id = ?", (thread.thread_id,),
        ).fetchone()[0]
        assert int(audit_after) == int(audit_before)
    finally:
        conn.close()


def test_upgrade_rejects_draft_only_agent_and_agentless_thread(tmp_path: Path) -> None:
    conn, _db, owner, workspace, _agent_id = _setup(tmp_path)
    try:
        draft = agents.create_agent(
            conn, tenant_id=TENANT, created_by=owner, name="草稿专家",
            model="fake", system_prompt="draft",
            workspace_root=workspace,
        )
        draft_id = str(draft["agentId"])
        thread = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id=owner, agent_id=draft_id,
        )
        with pytest.raises(AppError) as draft_error:
            conversations.upgrade_thread_agent_version(
                conn, tenant_id=TENANT, owner_id=owner,
                thread_id=thread.thread_id, by=owner,
            )
        assert draft_error.value.code == "CONFLICT"
        assert draft_error.value.details["reason"] == "agent_not_published"

        agentless = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id=owner, title="无专家会话",
        )
        with pytest.raises(AppError) as no_agent:
            conversations.upgrade_thread_agent_version(
                conn, tenant_id=TENANT, owner_id=owner,
                thread_id=agentless.thread_id, by=owner,
            )
        assert no_agent.value.code == "VALIDATION_FAILED"
        assert no_agent.value.details["reason"] == "thread_has_no_agent"
    finally:
        conn.close()


def test_upgrade_endpoint_returns_thread_and_is_idempotent(tmp_path: Path) -> None:
    conn, db, owner, workspace, agent_id = _setup(tmp_path)
    try:
        v1 = _published_version_id(conn, agent_id)
        thread = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id=owner, agent_id=agent_id,
        )
        assert thread.agent_version_id == v1
        v2 = _publish_next(conn, owner, workspace, agent_id, "v2 prompt")
        assert v2 != v1
    finally:
        conn.close()
    settings = Settings(
        db_path=db, workspace_dir=workspace, secret_key="d12-secret",
        access_ttl_seconds=3600, session_ttl_seconds=86400,
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "d12-pw",
        })
        assert login.status_code == 200, login.text
        response = client.post(
            f"/api/v1/threads/{thread.thread_id}/upgrade-agent-version",
        )
        assert response.status_code == 200, response.text
        assert response.json()["agentVersionId"] == v2
        repeat = client.post(
            f"/api/v1/threads/{thread.thread_id}/upgrade-agent-version",
        )
        assert repeat.status_code == 200, repeat.text
        assert repeat.json()["agentVersionId"] == v2

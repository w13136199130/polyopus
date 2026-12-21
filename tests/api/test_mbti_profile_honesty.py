"""P2-05: MBTI uses fixed 16-type style profiles, not fake scores/percentages."""

from __future__ import annotations

import json
from pathlib import Path

from polyopus.domains.agents import persona
from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import context
from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


def test_fixed_profiles_cover_all_types_without_percentages() -> None:
    assert len(persona.PROFILES) == 16
    assert persona.MBTI_TYPES == frozenset(persona.PROFILES)
    rendered: set[str] = set()
    for code, profile in persona.PROFILES.items():
        assert profile.code == code
        assert profile.name and profile.nickname and profile.description
        assert len(profile.dimensions) == 4
        for field in (
            profile.answer_style, profile.casual_chat, profile.conflict,
            profile.creativity, profile.emotion, profile.planning,
        ):
            assert field.strip()
        block = persona.render_mbti_prompt(code, subject="用户偏好")
        assert f"MBTI {code}" in block
        assert "不是心理测评结果" in block
        assert profile.answer_style in block
        assert profile.planning in block
        assert "%" not in block
        assert persona.render_mbti_prompt(code.lower(), subject="用户偏好") == block
        rendered.add(block)
    assert len(rendered) == 16
    assert persona.render_mbti_prompt("XXXX", subject="用户偏好") == ""


def test_context_prefers_expert_profile_then_user_profile(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "mbti.db")
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="p")
    workspace = tmp_path / "workspace"
    try:
        user_id = str(conn.execute(
            "SELECT user_id FROM users WHERE username = 'admin'"
        ).fetchone()["user_id"])
        conn.execute(
            "UPDATE users SET preferences_json = ? WHERE tenant_id = ? AND user_id = ?",
            (json.dumps({"mbti": "ENFP"}), TENANT, user_id),
        )
        conn.commit()

        agent = agents.create_agent(
            conn, tenant_id=TENANT, created_by=user_id, name="风格专家",
            system_prompt="你是风格专家。", workspace_root=workspace,
        )
        agent_id = str(agent["agentId"])
        updated = agents.update_agent(
            conn, tenant_id=TENANT, agent_id=agent_id, mbti="intj",
            by=user_id,
        )
        assert updated["mbti"] == "INTJ"
        agent_thread = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id=user_id, title="专家风格",
            agent_id=agent_id,
        )
        expert_ctx = context.agent_context(
            conn, tenant_id=TENANT, thread_id=agent_thread.thread_id,
            workspace_root=workspace,
        )
        assert "专家人格偏好 MBTI INTJ" in expert_ctx.system_prompt
        assert persona.PROFILES["INTJ"].answer_style in expert_ctx.system_prompt
        assert "%" not in expert_ctx.system_prompt
        assert "ENFP" not in expert_ctx.system_prompt

        plain_agent = agents.create_agent(
            conn, tenant_id=TENANT, created_by=user_id, name="普通专家",
            system_prompt="你是普通专家。", workspace_root=workspace,
        )
        plain_thread = conversations.create_thread(
            conn, tenant_id=TENANT, owner_id=user_id, title="用户风格",
            agent_id=str(plain_agent["agentId"]),
        )
        user_ctx = context.agent_context(
            conn, tenant_id=TENANT, thread_id=plain_thread.thread_id,
            workspace_root=workspace,
        )
        assert "用户偏好 MBTI ENFP" in user_ctx.system_prompt
        assert persona.PROFILES["ENFP"].planning in user_ctx.system_prompt
        assert "%" not in user_ctx.system_prompt
    finally:
        conn.close()

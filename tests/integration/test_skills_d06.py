"""D-06 remaining: transition prompt switch, usage records and dependency checks."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings, app_config_json, normalize_app_config
from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import context
from polyopus.domains.conversations import service as conversations
from polyopus.domains.skills import runtime as skill_runtime
from polyopus.domains.skills import service as skill_service
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.events.store import EventStore
from polyopus.workers.tool_loop import _execute_call

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def api(tmp_path: Path) -> Iterator[tuple[TestClient, Path, Path]]:
    workspace = tmp_path / "workspace"
    db = tmp_path / "app.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="test-pass")
    conn.close()
    settings = Settings(
        db_path=db,
        workspace_dir=workspace,
        secret_key="test-secret",
        access_ttl_seconds=3600,
        session_ttl_seconds=86400,
        skill_market_mode="local",
    )
    skill_runtime.clear_read_cache()
    with TestClient(create_app(settings)) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "test-pass"},
        )
        assert login.status_code == 200, login.text
        yield client, db, workspace
    skill_runtime.clear_read_cache()


def _create_skill(
    client: TestClient,
    *,
    name: str,
    content: str,
    description: str = "",
    version: str | None = None,
    dependencies: list[str] | None = None,
) -> dict[str, object]:
    pack = client.post("/api/v1/skill-packs", json={"name": f"{name}包"})
    assert pack.status_code == 201, pack.text
    body: dict[str, object] = {
        "name": name, "description": description, "emoji": "",
        "content": content,
    }
    if version is not None:
        body["version"] = version
    if dependencies is not None:
        body["dependencies"] = dependencies
    response = client.post(
        f"/api/v1/skill-packs/{pack.json()['packId']}/skills", json=body,
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_skill_prompt_mode_transition_switch(tmp_path: Path) -> None:
    settings = Settings()
    raw = app_config_json(settings)
    assert raw["skill_prompt_mode"] == "index"
    normalized, updates = normalize_app_config({
        **raw, "skill_prompt_mode": "full",
    })
    assert normalized["skill_prompt_mode"] == "full"
    assert updates["skill_prompt_mode"] == "full"
    with pytest.raises(ValueError):
        normalize_app_config({**raw, "skill_prompt_mode": "bogus"})

    workspace = tmp_path / "workspace"
    conn = m.connect(tmp_path / "prompt-mode.db")
    m.apply(conn, m.discover(MIGRATIONS))
    try:
        pack = skill_service.create_pack(
            workspace, tenant_id="default", name="模式包", description="",
            shared=True, owner_id="u1", owner_name="U1",
        )
        body_marker = "LEGACY_FULL_BODY_MARKER"
        skill = skill_service.create_skill(
            workspace, tenant_id="default", pack_id=str(pack["packId"]),
            name="模式技能", description="模式描述", emoji="",
            content=(
                "---\nwhen_to_use: 切换模式时\nversion: 3.0.0\n---\n\n"
                f"# 模式技能\n\n{body_marker}\n"
            ),
        )
        skill_id = str(skill["skillId"])
        agent = agents.create_agent(
            conn, tenant_id="default", created_by="u1", name="模式专家",
            system_prompt="你是模式专家。", workspace_root=workspace,
        )
        agent_id = str(agent["agentId"])
        skill_service.set_agent_bindings(
            conn, tenant_id="default", agent_id=agent_id,
            skill_ids=[skill_id], by="u1", workspace_root=workspace,
        )
        agents.publish_agent(
            conn, tenant_id="default", agent_id=agent_id, by="u1",
            workspace_root=workspace,
        )
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id="u1", title="模式会话",
            agent_id=agent_id,
        )
        indexed = context.agent_context(
            conn, tenant_id="default", thread_id=thread.thread_id,
            workspace_root=workspace, prompt_mode="index",
        )
        assert indexed.skill_prompt_mode == "index"
        assert "## Skills" in indexed.system_prompt
        assert "skill.read" in indexed.system_prompt
        assert "切换模式时" in indexed.system_prompt
        assert body_marker not in indexed.system_prompt

        full = context.agent_context(
            conn, tenant_id="default", thread_id=thread.thread_id,
            workspace_root=workspace, prompt_mode="full",
        )
        assert full.skill_prompt_mode == "full"
        assert "## Skills" in full.system_prompt
        assert "模式技能" in full.system_prompt
        assert body_marker in full.system_prompt
        assert "skill.read" not in full.system_prompt
    finally:
        conn.close()


def test_skill_usage_recorded_and_exposed(
    api: tuple[TestClient, Path, Path],
) -> None:
    client, db, workspace = api
    content = (
        "---\nname: 用量技能\ndescription: 使用记录\n"
        "when_to_use: 提供用量记录时\nversion: 2.1.0\n"
        "allowed-tools:\n  - fs.read\n---\n\n"
        "# 用量技能\n\nUSAGE_BODY_MARKER\n"
    )
    skill = _create_skill(
        client, name="用量技能", description="使用记录", content=content,
    )
    skill_id = str(skill["skillId"])
    agent = client.post("/api/v1/agents", json={"name": "用量专家"}).json()
    agent_id = str(agent["agentId"])
    bound = client.put(
        f"/api/v1/agents/{agent_id}/skills",
        json={"skillIds": [skill_id]},
    )
    assert bound.status_code == 200, bound.text
    assert client.post(f"/api/v1/agents/{agent_id}/publish").status_code == 200
    thread = client.post(
        "/api/v1/threads",
        json={"title": "用量会话", "agentId": agent_id},
    )
    assert thread.status_code == 201, thread.text
    thread_id = str(thread.json()["threadId"])

    detail = client.get(f"/api/v1/skills/{skill_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["version"] == "2.1.0"
    assert body["allowedTools"] == ["fs.read"]
    assert body["whenToUse"] == "提供用量记录时"
    assert body["dependencyStatus"]["ok"] is True

    with m.connect(db) as conn:
        conn.execute(
            "INSERT INTO messages"
            " (tenant_id, message_id, thread_id, turn_id, role, content,"
            "  content_json, status, seq, created_at, updated_at)"
            " VALUES ('default', 'msg_skill_usage', ?, 'tu_skill_use',"
            "  'assistant', '已读取技能', '[]', 'completed', 1, 1, 1)",
            (thread_id,),
        )
        conn.commit()
        store = EventStore(conn)
        output_json, ok = _execute_call(
            conn, store,
            internal="skill.read",
            arguments_json=json.dumps({"slug": skill_id}),
            call_id="tc_usage_1", risk="low", run_id="run_usage_1",
            thread_id=thread_id, turn_id="tu_skill_use",
            tenant_id="default", tool_round=1, workspace=workspace,
            allowed_skills={skill_id}, skill_workspace_root=workspace,
        )
        assert ok is True, output_json
        output = json.loads(output_json)
        assert "USAGE_BODY_MARKER" in output["content"]
        content_hash = output["content_hash"]

        # Same skill/turn is idempotent (cache hit still updates one row).
        _, again_ok = _execute_call(
            conn, store,
            internal="skill.read",
            arguments_json=json.dumps({"slug": skill_id}),
            call_id="tc_usage_2", risk="low", run_id="run_usage_1",
            thread_id=thread_id, turn_id="tu_skill_use",
            tenant_id="default", tool_round=2, workspace=workspace,
            allowed_skills={skill_id}, skill_workspace_root=workspace,
        )
        assert again_ok is True
        count = conn.execute(
            "SELECT COUNT(*) FROM skill_usage WHERE skill_id = ?",
            (skill_id,),
        ).fetchone()[0]
        assert count == 1

        # A later turn adds a second record.
        _, second_ok = _execute_call(
            conn, store,
            internal="skill.read",
            arguments_json=json.dumps({"slug": skill_id}),
            call_id="tc_usage_3", risk="low", run_id="run_usage_2",
            thread_id=thread_id, turn_id="tu_skill_use_2",
            tenant_id="default", tool_round=1, workspace=workspace,
            allowed_skills={skill_id}, skill_workspace_root=workspace,
        )
        assert second_ok is True

    usage = client.get(f"/api/v1/skills/{skill_id}/usage")
    assert usage.status_code == 200, usage.text
    data = usage.json()
    assert data["skillId"] == skill_id
    assert data["total"] == 2
    assert isinstance(data["lastUsedAt"], int)
    assert len(data["items"]) == 2
    latest = data["items"][0]
    assert latest["turnId"] == "tu_skill_use_2"
    assert latest["skillName"] == "用量技能"
    assert latest["skillVersion"] == "2.1.0"
    assert latest["contentHash"] == content_hash
    assert latest["reason"] == "skill.read"
    assert data["items"][1]["turnId"] == "tu_skill_use"

    messages = client.get(f"/api/v1/threads/{thread_id}/messages")
    assert messages.status_code == 200, messages.text
    assistant = messages.json()["items"][0]
    assert assistant["usedSkills"]
    used = assistant["usedSkills"][0]
    assert used["skillId"] == skill_id
    assert used["skillName"] == "用量技能"
    assert used["reason"] == "skill.read"


def test_skill_dependency_validation_enable_and_bind(
    api: tuple[TestClient, Path, Path],
) -> None:
    client, _db, _workspace = api
    base = _create_skill(
        client, name="基础技能", content="# 基础技能\n\n基础正文。",
    )
    base_id = str(base["skillId"])
    dependent = _create_skill(
        client, name="依赖技能", description="依赖基础",
        content=(
            "---\nname: 依赖技能\ndescription: 依赖基础\n"
            "when_to_use: 需要依赖技能时\nversion: 1.2.0\n"
            "dependencies:\n"
            f"  - skill:{base_id}\n"
            "allowed-tools:\n  - fs.read\n---\n\n"
            "# 依赖技能\n\n依赖正文。\n"
        ),
    )
    dependent_id = str(dependent["skillId"])
    detail = client.get(f"/api/v1/skills/{dependent_id}").json()
    assert detail["version"] == "1.2.0"
    assert detail["dependencies"] == [f"skill:{base_id}"]
    assert detail["allowedTools"] == ["fs.read"]
    assert detail["whenToUse"] == "需要依赖技能时"
    assert detail["dependencyStatus"]["ok"] is True

    missing = _create_skill(
        client, name="缺失依赖", content="# 缺失依赖\n\n正文。",
        dependencies=["skill:sk_missing_00000000"],
    )
    missing_id = str(missing["skillId"])
    assert client.get(f"/api/v1/skills/{missing_id}").json()[
        "dependencyStatus"
    ]["ok"] is False
    rejected = client.put(
        f"/api/v1/skills/{missing_id}/enabled", json={"enabled": True},
    )
    assert rejected.status_code == 409, rejected.text
    error = rejected.json()["error"]
    assert error["code"] == "SKILL_DEPENDENCY_MISSING"
    assert error["details"]["skillId"] == missing_id
    assert error["details"]["missingDependencies"] == [
        "skill:sk_missing_00000000",
    ]
    assert error["details"]["issues"][0]["reason"] == "not_found"

    bad_tool = _create_skill(
        client, name="缺失工具", content="# 缺失工具\n\n正文。",
        dependencies=["tool:no.such.tool"],
    )
    bad_tool_id = str(bad_tool["skillId"])
    rejected_tool = client.put(
        f"/api/v1/skills/{bad_tool_id}/enabled", json={"enabled": True},
    )
    assert rejected_tool.status_code == 409, rejected_tool.text
    tool_issue = rejected_tool.json()["error"]["details"]["issues"][0]
    assert tool_issue["kind"] == "tool"
    assert tool_issue["reason"] == "not_found"

    good_tool = _create_skill(
        client, name="工具依赖", content="# 工具依赖\n\n正文。",
        dependencies=["tool:web.search"],
    )
    good_tool_id = str(good_tool["skillId"])
    assert client.put(
        f"/api/v1/skills/{good_tool_id}/enabled", json={"enabled": True},
    ).status_code == 200

    agent = client.post("/api/v1/agents", json={"name": "依赖专家"}).json()
    agent_id = str(agent["agentId"])
    unbound = client.put(
        f"/api/v1/agents/{agent_id}/skills",
        json={"skillIds": [dependent_id]},
    )
    assert unbound.status_code == 409, unbound.text
    issue = unbound.json()["error"]["details"]["issues"][0]
    assert issue["kind"] == "skill"
    assert issue["reason"] == "not_bound"
    assert unbound.json()["error"]["details"]["missingDependencies"] == [
        f"skill:{base_id}",
    ]

    # A tool dependency also needs the tool enabled for that expert.
    # web.search is baseline-enabled for new experts, so disable it here first.
    toggled = client.patch(
        f"/api/v1/agents/{agent_id}/tools",
        json={"items": [{"toolKey": "web.search", "enabled": False}]},
    )
    assert toggled.status_code == 200, toggled.text
    tool_disabled = client.put(
        f"/api/v1/agents/{agent_id}/skills",
        json={"skillIds": [good_tool_id]},
    )
    assert tool_disabled.status_code == 409, tool_disabled.text
    assert tool_disabled.json()["error"]["details"]["issues"][0]["reason"] == (
        "not_enabled"
    )

    assert client.put(
        f"/api/v1/agents/{agent_id}/skills",
        json={"skillIds": [dependent_id, base_id]},
    ).status_code == 200

    # Disabled dependency blocks enabling the dependent skill.
    assert client.put(
        f"/api/v1/skills/{base_id}/enabled", json={"enabled": False},
    ).status_code == 200
    disabled = client.put(
        f"/api/v1/skills/{dependent_id}/enabled", json={"enabled": True},
    )
    assert disabled.status_code == 409, disabled.text
    assert disabled.json()["error"]["details"]["issues"][0]["reason"] == "disabled"
    assert client.put(
        f"/api/v1/skills/{base_id}/enabled", json={"enabled": True},
    ).status_code == 200
    assert client.put(
        f"/api/v1/skills/{dependent_id}/enabled", json={"enabled": True},
    ).status_code == 200

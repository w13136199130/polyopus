"""P2-04: progressive skill disclosure (index-only prompt + skill.read guards)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.conversations import context
from polyopus.domains.conversations import service as conversations
from polyopus.domains.skills import runtime as skill_runtime
from polyopus.domains.skills import service as skill_service
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore
from polyopus.workers.tool_loop import _execute_call
from polyopus.workers.tool_runtime import _runtime_tools

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"


@pytest.fixture()
def world(tmp_path: Path) -> Iterator[tuple[sqlite3.Connection, Path]]:
    workspace = tmp_path / "workspace"
    conn = m.connect(tmp_path / "skill-progressive.db")
    m.apply(conn, m.discover(MIGRATIONS))
    skill_runtime.clear_read_cache()
    yield conn, workspace
    conn.close()
    skill_runtime.clear_read_cache()


def _seed_agent_thread_with_files(
    conn: sqlite3.Connection, files: dict[str, str],
) -> str:
    conn.execute(
        "INSERT INTO agents (tenant_id, agent_id, name, description, model,"
        " backend, status, visibility, draft_version, created_by,"
        " created_at, updated_at) VALUES"
        " ('default','ag_idx','索引专家','', '', 'builtin','published','private',"
        " 1,'u1',1,1)"
    )
    cur = conn.execute(
        "INSERT INTO agent_versions (tenant_id, agent_id, version, config_json,"
        " files_json, published_at, is_current)"
        " VALUES ('default','ag_idx',1,?,?,1,1)",
        (
            json.dumps({"systemPrompt": "你是索引专家。", "model": ""}),
            json.dumps(files, ensure_ascii=False),
        ),
    )
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, agent_id,"
        " agent_version_id, title, status, created_at, updated_at)"
        " VALUES ('default','th_idx','u1','ag_idx',?,'索引会话','active',1,1)",
        (str(cur.lastrowid),),
    )
    conn.commit()
    return "th_idx"


def test_fifty_skills_only_grow_the_prompt_index(
    world: tuple[sqlite3.Connection, Path],
) -> None:
    conn, workspace = world
    files: dict[str, str] = {}
    names: list[str] = []
    markers: list[str] = []
    for index in range(50):
        slug = f"sk_{index:016d}"
        name = f"技能{index:02d}"
        when = f"当任务涉及主题{index:02d}时使用"
        marker = f"BODY_SECRET_{index:02d}"
        names.append(name)
        markers.append(marker)
        body = f"# {name}\n\n{marker}\n" + ("很长的正文内容" * 400)
        if index == 0:
            # No manifest when_to_use: frontmatter must supply the index field.
            body = (
                "---\nname: 技能00\ndescription: 描述00\n"
                f"when_to_use: {when}\n---\n\n{body}"
            )
            manifest = {
                "slug": slug, "name": name, "description": "描述00",
                "enabled": True,
            }
        else:
            manifest = {
                "slug": slug, "name": name, "description": f"描述{index:02d}",
                "when_to_use": when, "enabled": True,
            }
        files[f"skills/{slug}/SKILL.md"] = body
        files[f"skills/{slug}/manifest.json"] = json.dumps(
            manifest, ensure_ascii=False,
        )
    _seed_agent_thread_with_files(conn, files)

    ctx = context.agent_context(
        conn, tenant_id=TENANT, thread_id="th_idx",
        workspace_root=workspace,
    )
    prompt = ctx.system_prompt
    assert "## Skills" in prompt
    assert "skill.read" in prompt
    assert len(ctx.skills) == 50
    assert len(prompt) < 20_000  # only one compact index line per skill
    for index in range(50):
        assert names[index] in prompt
        assert f"主题{index:02d}" in prompt
        assert markers[index] not in prompt
        assert "很长的正文内容" not in prompt


def test_skill_index_and_read_happy_path(
    world: tuple[sqlite3.Connection, Path],
) -> None:
    conn, workspace = world
    pack = skill_service.create_pack(
        workspace, tenant_id=TENANT, name="发布包", description="",
        shared=True, owner_id="u1", owner_name="U1",
    )
    content = (
        "---\nname: 发布手册\ndescription: 上线检查清单\n"
        "when_to_use: 准备上线或发布版本时\n---\n\n"
        "发布前先跑回归测试。\n"
    )
    skill = skill_service.create_skill(
        workspace, tenant_id=TENANT, pack_id=pack["packId"],
        name="发布手册", description="上线检查清单", emoji="🚀",
        content=content,
    )
    slug = str(skill["skillId"])
    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by="u1", name="发布专家",
        system_prompt="你是发布专家。", workspace_root=workspace,
    )
    agent_id = str(agent["agentId"])
    skill_service.set_agent_bindings(
        conn, tenant_id=TENANT, agent_id=agent_id, skill_ids=[slug],
        by="u1", workspace_root=workspace,
    )
    agents.publish_agent(
        conn, tenant_id=TENANT, agent_id=agent_id, by="u1",
        workspace_root=workspace,
    )
    thread = conversations.create_thread(
        conn, tenant_id=TENANT, owner_id="u1", title="发布会话",
        agent_id=agent_id,
    )
    ctx = context.agent_context(
        conn, tenant_id=TENANT, thread_id=thread.thread_id,
        workspace_root=workspace,
    )
    assert "发布手册" in ctx.system_prompt
    assert "准备上线或发布版本时" in ctx.system_prompt
    assert f"slug: {slug}" in ctx.system_prompt
    assert "发布前先跑回归测试。" not in ctx.system_prompt

    snapshot = conn.execute(
        "SELECT files_json FROM agent_versions WHERE agent_id = ?"
        " ORDER BY version DESC LIMIT 1",
        (agent_id,),
    ).fetchone()
    manifest = json.loads(json.loads(snapshot["files_json"])[
        f"skills/{slug}/manifest.json"
    ])
    assert manifest["when_to_use"] == "准备上线或发布版本时"
    assert manifest["content_hash"] == hashlib.sha256(
        content.encode("utf-8"),
    ).hexdigest()

    read = skill_runtime.read_skill(
        conn, tenant_id=TENANT, thread_id=thread.thread_id, slug=slug,
        allowed_skills=ctx.skills, workspace_root=workspace,
    )
    assert read["content"] == content
    assert read["name"] == "发布手册"
    assert read["when_to_use"] == "准备上线或发布版本时"
    assert read["content_hash"] == manifest["content_hash"]
    again = skill_runtime.read_skill(
        conn, tenant_id=TENANT, thread_id=thread.thread_id, slug=slug,
        allowed_skills=ctx.skills, workspace_root=workspace,
    )
    assert again == read

    # The runtime tool list exposes skill.read with the low-risk policy.
    runtime_tools = _runtime_tools(
        conn, tenant_id=TENANT, workspace=workspace, agent_id=agent_id,
        session={}, allowed_skills=frozenset(ctx.skills),
    )
    assert "skill.read" in runtime_tools
    assert runtime_tools["skill.read"].policy.risk == "low"
    without_skills = _runtime_tools(
        conn, tenant_id=TENANT, workspace=workspace, agent_id=agent_id,
        session={}, allowed_skills=frozenset(),
    )
    assert "skill.read" not in without_skills

    # End-to-end through the worker execution path.
    output_json, ok = _execute_call(
        conn, EventStore(conn),
        internal="skill.read",
        arguments_json=json.dumps({"slug": slug}),
        call_id="tc_skill_1", risk="low", run_id="run_skill",
        thread_id=thread.thread_id, turn_id="turn_skill", tenant_id=TENANT,
        tool_round=1, workspace=workspace, allowed_skills=ctx.skills,
    )
    assert ok is True
    output = json.loads(output_json)
    assert output["content"] == content
    assert output["content_hash"] == manifest["content_hash"]


def test_skill_read_rejects_unbound_allowlist_disabled_traversal_and_size(
    world: tuple[sqlite3.Connection, Path],
) -> None:
    conn, workspace = world
    pack = skill_service.create_pack(
        workspace, tenant_id=TENANT, name="守卫包", description="",
        shared=True, owner_id="u1", owner_name="U1",
    )
    allowed = skill_service.create_skill(
        workspace, tenant_id=TENANT, pack_id=pack["packId"],
        name="允许技能", description="允许读取", emoji="",
        content="# 允许技能\n\n允许正文。",
    )
    other = skill_service.create_skill(
        workspace, tenant_id=TENANT, pack_id=pack["packId"],
        name="未绑定技能", description="未绑定", emoji="",
        content="# 未绑定技能\n\n秘密正文。",
    )
    huge = skill_service.create_skill(
        workspace, tenant_id=TENANT, pack_id=pack["packId"],
        name="超大技能", description="超过32KB", emoji="",
        content="超大正文" * 12_000,
    )
    allowed_id = str(allowed["skillId"])
    other_id = str(other["skillId"])
    huge_id = str(huge["skillId"])
    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by="u1", name="守卫专家",
        system_prompt="你是守卫专家。", workspace_root=workspace,
    )
    agent_id = str(agent["agentId"])
    skill_service.set_agent_bindings(
        conn, tenant_id=TENANT, agent_id=agent_id,
        skill_ids=[allowed_id, huge_id], by="u1", workspace_root=workspace,
    )
    agents.publish_agent(
        conn, tenant_id=TENANT, agent_id=agent_id, by="u1",
        workspace_root=workspace,
    )
    thread = conversations.create_thread(
        conn, tenant_id=TENANT, owner_id="u1", title="守卫会话",
        agent_id=agent_id,
    )
    ctx = context.agent_context(
        conn, tenant_id=TENANT, thread_id=thread.thread_id,
        workspace_root=workspace,
    )
    assert allowed_id in ctx.skills
    assert other_id not in ctx.skills

    def read(slug: object, allowed_skills: set[str] | None = None) -> None:
        skill_runtime.read_skill(
            conn, tenant_id=TENANT, thread_id=thread.thread_id,
            slug=slug,  # type: ignore[arg-type]
            allowed_skills=ctx.skills if allowed_skills is None else allowed_skills,
            workspace_root=workspace,
        )

    with pytest.raises(AppError) as unbound:
        read(other_id)
    assert unbound.value.code == "NOT_FOUND"

    with pytest.raises(AppError) as narrowed:
        read(allowed_id, allowed_skills=set())
    assert narrowed.value.code == "NOT_FOUND"

    with pytest.raises(AppError) as traversal:
        read("../secret")
    assert traversal.value.code == "VALIDATION_FAILED"
    for bad in ("skills/allowed", "..\\secret", "/etc/passwd", "", "a..b"):
        with pytest.raises(AppError) as invalid:
            read(bad)
        assert invalid.value.code == "VALIDATION_FAILED"

    with pytest.raises(AppError) as too_large:
        read(huge_id)
    assert too_large.value.code == "PAYLOAD_TOO_LARGE"
    assert too_large.value.details["limit"] == 32 * 1024

    # Disabling is bidirectional: index removal + SKILL_DISABLED on read.
    skill_service.set_skill_enabled(
        workspace, tenant_id=TENANT, skill_id=allowed_id, enabled=False,
    )
    disabled_ctx = context.agent_context(
        conn, tenant_id=TENANT, thread_id=thread.thread_id,
        workspace_root=workspace,
    )
    assert "允许技能" not in disabled_ctx.system_prompt
    assert allowed_id not in disabled_ctx.skills
    with pytest.raises(AppError) as disabled:
        read(allowed_id)
    assert disabled.value.code == "SKILL_DISABLED"

    output_json, ok = _execute_call(
        conn, EventStore(conn),
        internal="skill.read",
        arguments_json=json.dumps({"slug": allowed_id}),
        call_id="tc_skill_denied", risk="low", run_id="run_skill_denied",
        thread_id=thread.thread_id, turn_id="turn_skill_denied",
        tenant_id=TENANT, tool_round=1, workspace=workspace,
        allowed_skills=ctx.skills, skill_workspace_root=workspace,
    )
    assert ok is False
    assert json.loads(output_json)["error"] == "SKILL_DISABLED"

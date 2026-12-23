"""Skill packs, expert assembly, publish snapshots and prompt injection."""

# covers: T-EXP-04

from __future__ import annotations

import base64
import io
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    db = tmp_path / "app.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="test-pass")
    conn.close()
    settings = Settings(
        db_path=db,
        workspace_dir=tmp_path / "workspace",
        secret_key="test-secret",
        access_ttl_seconds=3600,
        session_ttl_seconds=86400,
        skill_market_mode="local",
    )
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def login(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": "test-pass"}
    )
    assert response.status_code == 200, response.text


def test_pack_and_skill_crud(client: TestClient) -> None:
    login(client)
    pack = client.post(
        "/api/v1/skill-packs", json={"name": "运维技能包", "description": "共用"},
    )
    assert pack.status_code == 201, pack.text
    pack_id = pack.json()["packId"]
    assert pack.json()["skillCount"] == 0
    fetched = client.get(f"/api/v1/skill-packs/{pack_id}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "运维技能包"

    created = client.post(
        f"/api/v1/skill-packs/{pack_id}/skills",
        json={
            "name": "查询天气", "description": "按位置查询天气",
            "emoji": "🌤️", "content": "## 步骤\n\n1. 查询天气\n",
        },
    )
    assert created.status_code == 201, created.text
    skill_id = created.json()["skillId"]
    assert created.json()["path"] == "/skills/查询天气/SKILL.md"
    detail = client.get(f"/api/v1/skills/{skill_id}")
    assert detail.status_code == 200
    assert "查询天气" in detail.json()["content"]

    listing = client.get(f"/api/v1/skill-packs/{pack_id}/skills")
    assert listing.json()["items"][0]["name"] == "查询天气"
    assert client.get("/api/v1/skill-packs").json()["items"][0]["skillCount"] == 1

    updated = client.put(
        f"/api/v1/skill-packs/{pack_id}/skills/{skill_id}",
        json={"name": "天气查询", "content": "## 步骤\n\n2. 输出表格\n"},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "天气查询"
    assert "输出表格" in client.get(
        f"/api/v1/skill-packs/{pack_id}/skills/{skill_id}"
    ).json()["content"]

    assert client.delete(
        f"/api/v1/skill-packs/{pack_id}/skills/{skill_id}"
    ).status_code == 200
    assert client.get(
        f"/api/v1/skill-packs/{pack_id}/skills/{skill_id}"
    ).status_code == 404
    assert client.delete(f"/api/v1/skill-packs/{pack_id}").status_code == 200
    assert client.get(f"/api/v1/skill-packs/{pack_id}").status_code == 404


def test_expert_assembly_survives_publish_and_injects_prompt(
    client: TestClient, tmp_path: Path,
) -> None:
    from polyopus.domains.conversations import context
    from polyopus.domains.conversations import service as conversations

    login(client)
    pack = client.post("/api/v1/skill-packs", json={"name": "共享包"}).json()
    pack_id = pack["packId"]
    skill = client.post(
        f"/api/v1/skill-packs/{pack_id}/skills",
        json={"name": "发布手册", "emoji": "🚀", "content": "发布前先跑回归测试。"},
    ).json()
    skill_id = skill["skillId"]

    agent = client.post("/api/v1/agents", json={"name": "装配专家"}).json()
    agent_id = agent["agentId"]
    bound = client.put(
        f"/api/v1/agents/{agent_id}/skills", json={"skillIds": [skill_id]},
    )
    assert bound.status_code == 200, bound.text
    assert bound.json()["items"][0]["name"] == "发布手册"

    assert client.post(f"/api/v1/agents/{agent_id}/publish").status_code == 200
    snapshot = client.get(f"/api/v1/agents/{agent_id}/versions/1").json()
    assert snapshot["files"][f"skills/{skill_id}/SKILL.md"] == "发布前先跑回归测试。"
    assert "发布手册" in snapshot["files"][f"skills/{skill_id}/manifest.json"]

    with m.connect(tmp_path / "app.db") as conn:
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id="us_test",
            title="装配会话", agent_id=agent_id,
        )
        ctx = context.agent_context(
            conn, tenant_id="default", thread_id=thread.thread_id,
            workspace_root=tmp_path / "workspace",
        )
    assert "## Skills" in ctx.system_prompt
    assert "发布手册" in ctx.system_prompt
    assert f"slug: {skill_id}" in ctx.system_prompt
    assert "skill.read" in ctx.system_prompt
    assert "发布前先跑回归测试。" not in ctx.system_prompt
    assert "🚀" not in ctx.system_prompt


def test_pack_export_and_import_roundtrip(client: TestClient) -> None:
    login(client)
    pack = client.post(
        "/api/v1/skill-packs",
        json={"name": "可搬运包", "description": "导出后导入"},
    ).json()
    pack_id = pack["packId"]
    client.post(
        f"/api/v1/skill-packs/{pack_id}/skills",
        json={
            "name": "打包技能", "emoji": "📦",
            "content": "# 打包技能\n\n先跑测试。",
        },
    )

    exported = client.get(f"/api/v1/skill-packs/{pack_id}/export")
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        names = set(archive.namelist())
        assert "pack.json" in names
        assert any(name.endswith("/skill.json") for name in names)
        assert any(name.endswith("/SKILL.md") for name in names)

    imported = client.post(
        "/api/v1/skill-packs/import",
        json={
            "filename": "可搬运包.zip",
            "contentBase64": base64.b64encode(exported.content).decode(),
        },
    )
    assert imported.status_code == 201, imported.text
    imported_pack = imported.json()
    assert imported_pack["name"] == "可搬运包"
    assert imported_pack["packId"] != pack_id
    skills = client.get(
        f"/api/v1/skill-packs/{imported_pack['packId']}/skills",
    ).json()["items"]
    assert skills[0]["name"] == "打包技能"
    detail = client.get(
        f"/api/v1/skill-packs/{imported_pack['packId']}/skills/{skills[0]['skillId']}",
    ).json()
    assert "先跑测试" in detail["content"]

    assert client.post(
        "/api/v1/skill-packs/import",
        json={
            "filename": "bad.zip",
            "contentBase64": base64.b64encode(b"not a zip").decode(),
        },
    ).status_code == 400

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../escape/pack.json", '{"name": "x"}')
    escaped = client.post(
        "/api/v1/skill-packs/import",
        json={
            "filename": "escape.zip",
            "contentBase64": base64.b64encode(buffer.getvalue()).decode(),
        },
    )
    assert escaped.status_code == 400


def test_local_skill_market_lists_and_installs(client: TestClient) -> None:
    login(client)
    listing = client.get("/api/v1/skill-market")
    assert listing.status_code == 200, listing.text
    entries = {item["entryId"]: item for item in listing.json()["items"]}
    assert "ops-toolkit" in entries
    assert entries["ops-toolkit"]["name"] == "运维排障包"
    assert entries["ops-toolkit"]["skillCount"] == 2
    assert "运维" in entries["ops-toolkit"]["tags"]
    assert listing.json()["statsSource"] == "none"
    # O-24: local catalog has no real telemetry, so stats stay empty/honest.
    assert entries["ops-toolkit"]["trending"] is False
    assert entries["ops-toolkit"]["downloads"] == 0
    assert entries["ops-toolkit"]["statsSource"] == "none"
    assert "日志排查" in entries["ops-toolkit"]["skills"]
    for category in ("trending", "downloads"):
        ranked = client.get(f"/api/v1/skill-market?category={category}")
        assert ranked.status_code == 200
        assert ranked.json()["items"] == []

    installed = client.post("/api/v1/skill-market/ops-toolkit/install")
    assert installed.status_code == 201, installed.text
    pack = installed.json()
    assert pack["name"] == "运维排障包"
    assert pack["skillCount"] == 2
    skills = client.get(
        f"/api/v1/skill-packs/{pack['packId']}/skills",
    ).json()["items"]
    assert {item["name"] for item in skills} == {"日志排查", "发布前检查"}

    # Installing again creates a new pack rather than overwriting.
    again = client.post("/api/v1/skill-market/ops-toolkit/install")
    assert again.status_code == 201
    assert again.json()["packId"] != pack["packId"]

    assert client.post(
        "/api/v1/skill-market/not-in-catalog/install",
    ).status_code == 404


def test_market_skills_can_be_toggled_and_uninstalled(client: TestClient) -> None:
    login(client)
    pack = client.post("/api/v1/skill-market/ops-toolkit/install").json()
    skills = client.get(
        f"/api/v1/skill-packs/{pack['packId']}/skills",
    ).json()["items"]
    assert len(skills) == 2
    skill_id = str(skills[0]["skillId"])

    catalog = {
        item["skillId"]: item
        for item in client.get("/api/v1/skills").json()["items"]
    }
    assert catalog[skill_id]["source"] == "market"
    assert catalog[skill_id]["enabled"] is True

    disabled = client.put(
        f"/api/v1/skills/{skill_id}/enabled", json={"enabled": False},
    )
    assert disabled.status_code == 200, disabled.text
    assert client.get(f"/api/v1/skills/{skill_id}").json()["enabled"] is False

    agent = client.post("/api/v1/agents", json={"name": "市场技能专家"}).json()
    agent_id = agent["agentId"]
    assert client.put(
        f"/api/v1/agents/{agent_id}/skills",
        json={"skillIds": [skill_id]},
    ).status_code == 200
    assert client.post(f"/api/v1/agents/{agent_id}/publish").status_code == 200
    snapshot = client.get(f"/api/v1/agents/{agent_id}/versions/1").json()
    assert f"skills/{skill_id}/SKILL.md" not in snapshot["files"]

    removed = client.delete(
        f"/api/v1/skill-packs/{pack['packId']}/skills/{skill_id}",
    )
    assert removed.status_code == 200, removed.text
    catalog = {
        item["skillId"]: item
        for item in client.get("/api/v1/skills").json()["items"]
    }
    assert skill_id not in catalog
    assert client.delete(f"/api/v1/skill-packs/{pack['packId']}").status_code == 200


def test_skill_display_metadata_and_polish_guard(client: TestClient) -> None:
    login(client)
    pack = client.post("/api/v1/skill-packs", json={"name": "展示字段"}).json()
    pack_id = pack["packId"]
    created = client.post(
        f"/api/v1/skill-packs/{pack_id}/skills",
        json={
            "name": "weather-query",
            "description": "查询天气",
            "content": "# 查询天气\n",
            "display": {
                "zh": {"name": "查询天气", "description": "按位置查询天气"},
                "en": {"name": "Weather query", "description": "Look up weather"},
            },
            "metadata": {"category": "utility", "owner": "ops"},
        },
    )
    assert created.status_code == 201, created.text
    skill_id = created.json()["skillId"]
    detail = client.get(
        f"/api/v1/skill-packs/{pack_id}/skills/{skill_id}",
    ).json()
    assert detail["display"]["en"]["name"] == "Weather query"
    assert detail["metadata"] == {"category": "utility", "owner": "ops"}

    updated = client.put(
        f"/api/v1/skill-packs/{pack_id}/skills/{skill_id}",
        json={
            "display": {"zh": {"name": "天气查询", "description": "查天气"}},
            "metadata": {"category": "weather"},
        },
    )
    assert updated.status_code == 200
    assert updated.json()["display"]["zh"]["name"] == "天气查询"
    assert updated.json()["display"].get("en") is None
    assert updated.json()["metadata"] == {"category": "weather"}

    exported = client.get(f"/api/v1/skill-packs/{pack_id}/export")
    imported = client.post(
        "/api/v1/skill-packs/import",
        json={
            "filename": "display.zip",
            "contentBase64": base64.b64encode(exported.content).decode(),
        },
    )
    assert imported.status_code == 201, imported.text
    imported_skills = client.get(
        f"/api/v1/skill-packs/{imported.json()['packId']}/skills",
    ).json()["items"]
    imported_detail = client.get(
        f"/api/v1/skill-packs/{imported.json()['packId']}"
        f"/skills/{imported_skills[0]['skillId']}",
    ).json()
    assert imported_detail["display"]["zh"]["name"] == "天气查询"
    assert imported_detail["metadata"] == {"category": "weather"}

    polished = client.post(
        f"/api/v1/skill-packs/{pack_id}/skills/polish",
        json={"text": "查询天气", "field": "displayName", "locale": "zh"},
    )
    assert polished.status_code in (400, 409, 503)
    assert "MODEL_NOT_CONFIGURED" in polished.text


def test_markdown_structure_fingerprint_ignores_wording() -> None:
    from polyopus.api.routers.skills_api import _markdown_structure

    original = "# 技能\n\n## 步骤\n\n1. 先检查日志\n\n```bash\nls\n```\n"
    reworded = "# 技能\n\n## 步骤\n\n1. 先查看日志内容\n\n```bash\nls\n```\n"
    changed = "# 技能\n\n### 步骤\n\n1. 先检查日志\n\n```bash\nls\n```\n"
    assert _markdown_structure(original) == _markdown_structure(reworded)
    assert _markdown_structure(original) != _markdown_structure(changed)


def test_builtin_expert_templates_are_rich(client: TestClient) -> None:
    login(client)
    data = client.get("/api/v1/agents").json()
    templates = {item["id"]: item for item in data["templates"]}
    assert {"general", "engineer", "analyst", "writer", "ops", "researcher"} <= set(templates)
    engineer = templates["engineer"]
    assert engineer["emoji"] == "🛠️"
    assert "工程" in engineer["tags"]
    assert engineer["systemPrompt"]


def test_personality_preference_and_prompt_injection(
    client: TestClient, tmp_path: Path,
) -> None:
    login(client)
    me = client.get("/api/v1/auth/me").json()["user"]
    assert client.get("/api/v1/auth/me/personality").json() == {"mbti": None}
    saved = client.put(
        "/api/v1/auth/me/personality", json={"mbti": "intj"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["mbti"] == "INTJ"
    assert client.get(
        "/api/v1/auth/me/personality"
    ).json()["mbti"] == "INTJ"
    assert client.put(
        "/api/v1/auth/me/personality", json={"mbti": "XXXX"},
    ).status_code == 400

    from polyopus.domains.conversations import context
    from polyopus.domains.conversations import service as conversations

    agent = client.post("/api/v1/agents", json={"name": "MBTI 专家"}).json()
    with m.connect(tmp_path / "app.db") as conn:
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id=me["userId"],
            title="MBTI 会话", agent_id=agent["agentId"],
        )
        ctx = context.agent_context(
            conn, tenant_id="default", thread_id=thread.thread_id,
            workspace_root=tmp_path / "workspace",
        )
    assert "MBTI INTJ" in ctx.system_prompt

    cleared = client.put(
        "/api/v1/auth/me/personality", json={"mbti": None},
    )
    assert cleared.json()["mbti"] is None


def test_builtin_skills_can_be_assembled_and_snapshotted(
    client: TestClient, tmp_path: Path,
) -> None:
    from polyopus.domains.conversations import context
    from polyopus.domains.conversations import service as conversations

    login(client)
    catalog = client.get("/api/v1/skills").json()["items"]
    builtin = next(item for item in catalog if item["skillId"] == "bi_planning")
    assert builtin["builtin"] is True
    assert builtin["source"] == "builtin"
    assert builtin["packName"] == "内置技能"
    builtin_detail = client.get("/api/v1/skills/bi_planning")
    assert builtin_detail.status_code == 200
    assert builtin_detail.json()["builtin"] is True
    assert "# 任务拆解" in builtin_detail.json()["content"]

    agent = client.post("/api/v1/agents", json={"name": "内置技能专家"}).json()
    agent_id = agent["agentId"]
    bound = client.put(
        f"/api/v1/agents/{agent_id}/skills",
        json={"skillIds": ["bi_planning"]},
    )
    assert bound.status_code == 200, bound.text
    assert client.post(f"/api/v1/agents/{agent_id}/publish").status_code == 200
    snapshot = client.get(f"/api/v1/agents/{agent_id}/versions/1").json()
    assert "# 任务拆解" in snapshot["files"]["skills/bi_planning/SKILL.md"]

    me = client.get("/api/v1/auth/me").json()["user"]
    with m.connect(tmp_path / "app.db") as conn:
        thread = conversations.create_thread(
            conn, tenant_id="default", owner_id=me["userId"],
            title="内置技能会话", agent_id=agent_id,
        )
        ctx = context.agent_context(
            conn, tenant_id="default", thread_id=thread.thread_id,
            workspace_root=tmp_path / "workspace",
        )
    assert "任务拆解" in ctx.system_prompt


def test_builtin_skill_can_be_disabled_and_stops_injection(
    client: TestClient, tmp_path: Path,
) -> None:
    login(client)
    disabled = client.put(
        "/api/v1/skills/bi_planning/enabled", json={"enabled": False},
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json() == {"skillId": "bi_planning", "enabled": False}
    catalog = {
        item["skillId"]: item
        for item in client.get("/api/v1/skills").json()["items"]
    }
    assert catalog["bi_planning"]["enabled"] is False
    assert client.get(
        "/api/v1/skills/bi_planning"
    ).json()["enabled"] is False

    agent = client.post("/api/v1/agents", json={"name": "停用技能专家"}).json()
    agent_id = agent["agentId"]
    assert client.put(
        f"/api/v1/agents/{agent_id}/skills",
        json={"skillIds": ["bi_planning"]},
    ).status_code == 200
    assert client.post(f"/api/v1/agents/{agent_id}/publish").status_code == 200
    snapshot = client.get(f"/api/v1/agents/{agent_id}/versions/1").json()
    assert "skills/bi_planning/SKILL.md" not in snapshot["files"]

    assert client.put(
        "/api/v1/skills/bi_planning/enabled", json={"enabled": True},
    ).json()["enabled"] is True
    assert client.post(f"/api/v1/agents/{agent_id}/publish").status_code == 200
    snapshot = client.get(f"/api/v1/agents/{agent_id}/versions/2").json()
    assert "skills/bi_planning/SKILL.md" in snapshot["files"]

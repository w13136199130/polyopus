"""N-05: localized tool/skill label endpoints and fallback behavior."""

from __future__ import annotations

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
PASSWORD = "labels-pw"


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    db = tmp_path / "labels.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, workspace_dir=tmp_path / "ws",
        secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as test_client:
        login = test_client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield test_client


def test_tool_labels_locale_trees_align(client: TestClient) -> None:
    zh = client.get("/api/v1/tool-labels", params={"locale": "zh"})
    en = client.get("/api/v1/tool-labels", params={"locale": "en"})
    assert zh.status_code == 200, zh.text
    assert en.status_code == 200, en.text
    zh_body, en_body = zh.json(), en.json()
    assert zh_body["locale"] == "zh-CN"
    assert en_body["locale"] == "en"
    zh_map = {item["key"]: item for item in zh_body["entries"]}
    en_map = {item["key"]: item for item in en_body["entries"]}
    assert zh_map.keys() == en_map.keys()
    assert zh_map["fs.read"]["label"] == "读取文件"
    assert en_map["fs.read"]["label"] == "Read file"
    assert zh_map["fs.read"]["icon"]
    # Unknown locale falls back to en, matching i18n runtime behavior.
    fallback = client.get("/api/v1/tool-labels", params={"locale": "fr-FR"})
    assert fallback.status_code == 200
    assert fallback.json()["locale"] == "en"


def test_skill_labels_use_requested_display_locale(client: TestClient) -> None:
    pack = client.post("/api/v1/skill-packs", json={"name": "标签技能包"})
    assert pack.status_code == 201, pack.text
    pack_id = pack.json()["packId"]
    created = client.post(f"/api/v1/skill-packs/{pack_id}/skills", json={
        "name": "规范名",
        "description": "规范描述",
        "emoji": "📘",
        "content": "## 步骤\n\n1. 检查\n",
        "display": {
            "zh": {"name": "中文显示名", "description": "中文描述"},
            "en": {"name": "English name", "description": "English description"},
        },
    })
    assert created.status_code == 201, created.text
    skill_id = created.json()["skillId"]
    fallback = client.post(f"/api/v1/skill-packs/{pack_id}/skills", json={
        "name": "Only canonical",
        "description": "无本地化显示",
        "content": "## 步骤\n\n1. 执行\n",
    })
    assert fallback.status_code == 201, fallback.text
    fallback_id = fallback.json()["skillId"]

    en = client.get("/api/v1/skill-labels", params={"locale": "en"})
    zh = client.get("/api/v1/skill-labels", params={"locale": "zh-CN"})
    assert en.status_code == 200, en.text
    assert zh.status_code == 200, zh.text
    en_map = {item["key"]: item for item in en.json()["entries"]}
    zh_map = {item["key"]: item for item in zh.json()["entries"]}
    assert en_map[skill_id]["label"] == "English name"
    assert en_map[skill_id]["icon"] == "📘"
    assert zh_map[skill_id]["label"] == "中文显示名"
    assert en_map[fallback_id]["label"] == "Only canonical"

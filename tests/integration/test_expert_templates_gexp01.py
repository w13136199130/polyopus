"""G-EXP-01: persisted expert template library and create-from-template.

covers: T-EXP-11
"""

from __future__ import annotations

import json
import sqlite3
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
PASSWORD = "templates-pw"


@pytest.fixture()
def world(tmp_path: Path) -> Iterator[tuple[TestClient, sqlite3.Connection]]:
    db = tmp_path / "templates.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    settings = Settings(
        db_path=db, workspace_dir=tmp_path / "ws",
        secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield client, conn
    conn.close()


def test_template_library_is_persisted_and_searchable(
    world: tuple[TestClient, sqlite3.Connection],
) -> None:
    client, conn = world
    assert conn.execute(
        "SELECT COUNT(*) FROM expert_templates WHERE source = 'builtin'",
    ).fetchone()[0] == 0

    listed = client.get("/api/v1/experts/templates")
    assert listed.status_code == 200, listed.text
    items = {item["id"]: item for item in listed.json()["items"]}
    assert {"general", "engineer", "analyst", "writer", "ops", "researcher"} <= set(items)
    engineer = items["engineer"]
    assert engineer["tier"] == "standard"
    assert engineer["version"] == "1.0.0"
    assert engineer["source"] == "builtin"
    assert "fs.edit" in engineer["requiredTools"]
    assert engineer["quickPrompts"]
    assert conn.execute(
        "SELECT COUNT(*) FROM expert_templates WHERE source = 'builtin'",
    ).fetchone()[0] >= 6

    search = client.get("/api/v1/experts/templates", params={"q": "工程"})
    assert search.status_code == 200, search.text
    assert [item["id"] for item in search.json()["items"]] == ["engineer"]
    tagged = client.get("/api/v1/experts/templates", params={"tag": "分析"})
    assert {item["id"] for item in tagged.json()["items"]} == {"analyst", "researcher"}

    # Imported/custom rows survive the built-in refresh and are listed too.
    now = 1
    conn.execute(
        "INSERT INTO expert_templates"
        " (template_id, name, version, manifest_json, source, installed_at)"
        " VALUES ('legal', '法务助手', '1.0.0', ?, 'import', ?)",
        (json.dumps({
            "description": "合同审查",
            "systemPrompt": "你是法务审查助手。",
            "model": "",
            "emoji": "⚖️",
            "tier": "basic",
            "tags": ["法务"],
        }, ensure_ascii=False), now),
    )
    conn.commit()
    refreshed = client.get("/api/v1/experts/templates")
    assert "legal" in {item["id"] for item in refreshed.json()["items"]}
    assert conn.execute(
        "SELECT source FROM expert_templates WHERE template_id = 'legal'",
    ).fetchone()[0] == "import"

    # The legacy list payload still exposes the same table-backed library.
    agents = client.get("/api/v1/agents")
    assert agents.status_code == 200, agents.text
    assert "legal" in {item["id"] for item in agents.json()["templates"]}


def test_create_agent_from_template_copies_server_fields(
    world: tuple[TestClient, sqlite3.Connection],
) -> None:
    client, conn = world
    template = next(
        item for item in client.get("/api/v1/experts/templates").json()["items"]
        if item["id"] == "engineer"
    )
    created = client.post("/api/v1/agents/from-template", json={
        "templateId": "engineer",
        "name": "我的工程助手",
    })
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "我的工程助手"
    assert body["status"] == "draft"
    assert body["systemPrompt"] == template["systemPrompt"]
    assert body["description"] == template["description"]
    assert body["model"] == template["model"]

    defaulted = client.post("/api/v1/agents/from-template", json={
        "template_id": "writer",
    })
    assert defaulted.status_code == 201, defaulted.text
    assert defaulted.json()["name"] == "写作助手"

    before = conn.execute(
        "SELECT COUNT(*) FROM agents WHERE deleted_at IS NULL",
    ).fetchone()[0]
    missing = client.post("/api/v1/agents/from-template", json={
        "templateId": "does-not-exist",
    })
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "EXPERT_TEMPLATE_NOT_FOUND"
    after = conn.execute(
        "SELECT COUNT(*) FROM agents WHERE deleted_at IS NULL",
    ).fetchone()[0]
    assert after == before


def test_templates_and_from_template_require_auth(
    world: tuple[TestClient, sqlite3.Connection],
) -> None:
    client, _conn = world
    client.cookies.clear()
    assert client.get("/api/v1/experts/templates").status_code == 401
    assert client.post("/api/v1/agents/from-template", json={
        "templateId": "engineer",
    }).status_code == 401
    assert client.post("/api/v1/experts/templates/import", json={
        "template": {"name": "x", "systemPrompt": "y"},
    }).status_code == 401


def test_template_export_import_round_trip_and_builtin_protection(
    world: tuple[TestClient, sqlite3.Connection],
) -> None:
    client, conn = world
    exported = client.get("/api/v1/experts/templates/engineer/export")
    assert exported.status_code == 200, exported.text
    envelope = exported.json()
    assert envelope["format"] == "polyopus.expert-template"
    assert envelope["version"] == 1
    assert envelope["template"]["name"] == "工程助手"
    assert envelope["template"]["systemPrompt"]

    template = dict(envelope["template"])
    template["id"] = "custom-ops"
    template["name"] = "自定义运维模板"
    template["systemPrompt"] = "你是自定义运维助手。"
    imported = client.post("/api/v1/experts/templates/import", json={
        "template": template,
    })
    assert imported.status_code == 201, imported.text
    body = imported.json()
    assert body["id"] == "custom-ops"
    assert body["source"] == "import"
    assert body["systemPrompt"] == "你是自定义运维助手。"
    assert conn.execute(
        "SELECT source FROM expert_templates WHERE template_id = 'custom-ops'",
    ).fetchone()[0] == "import"

    # Built-in ids are immutable even when overwrite is requested.
    conflict = client.post("/api/v1/experts/templates/import", json={
        "template": template, "templateId": "engineer", "overwrite": True,
    })
    assert conflict.status_code == 409
    assert conflict.json()["error"]["details"]["reason"] == "template_id_taken"

    # Auto-derived id avoids collisions without requiring an explicit id.
    autogenerated = client.post("/api/v1/experts/templates/import", json={
        "template": {
            "name": "自动命名模板",
            "systemPrompt": "你是自动命名模板助手。",
        },
    })
    assert autogenerated.status_code == 201, autogenerated.text
    assert autogenerated.json()["id"]
    assert autogenerated.json()["source"] == "import"

"""G-EXP-02: .poly expert package export/import and dependency checklist.

covers: T-EXP-10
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
from polyopus.domains.agents import bundle as agent_bundle
from polyopus.domains.agents import service as agents
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"
PASSWORD = "poly-pw"


def _seed_world(tmp_path: Path) -> tuple[TestClient, sqlite3.Connection, str]:
    db = tmp_path / "poly.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    admin_id = str(conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()[0])
    workspace = tmp_path / "ws"
    workspace.mkdir()
    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by=admin_id,
        name="可导出专家", model="fake", system_prompt="你是可导出专家。",
        workspace_root=workspace,
    )
    agent_id = str(agent["agentId"])
    agents.publish_agent(
        conn, tenant_id=TENANT, agent_id=agent_id, by=admin_id,
        workspace_root=workspace,
    )
    settings = Settings(
        db_path=db, workspace_dir=workspace, secret_key="s",
        access_ttl_seconds=3600, session_ttl_seconds=86400,
        embedded_worker=False,
    )
    client = TestClient(create_app(settings))
    login = client.post("/api/v1/auth/login", json={
        "username": "admin", "password": PASSWORD,
    })
    assert login.status_code == 200, login.text
    return client, conn, agent_id


@pytest.fixture()
def world(tmp_path: Path) -> Iterator[tuple[TestClient, sqlite3.Connection, str]]:
    client, conn, agent_id = _seed_world(tmp_path)
    try:
        yield client, conn, agent_id
    finally:
        client.close()
        conn.close()


def test_poly_export_downloads_attachment_with_dependencies_and_audit(
    world: tuple[TestClient, sqlite3.Connection, str],
) -> None:
    client, conn, agent_id = world
    exported = client.get(f"/api/v1/agents/{agent_id}/export")
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith(
        "application/vnd.polyopus.expert+json",
    )
    assert "attachment" in exported.headers["content-disposition"]
    assert ".poly" in exported.headers["content-disposition"]
    assert exported.headers["cache-control"] == "no-store"
    payload = json.loads(exported.text)
    assert payload["format"] == agent_bundle.BUNDLE_FORMAT
    assert payload["agent"]["name"] == "可导出专家"
    assert set(payload["dependencies"]) == {
        "tools", "skills", "knowledge", "connectors", "channels",
    }
    assert payload["dependencies"]["tools"] == payload["manifest"]["tools"]
    assert payload["signature"]["alg"] == agent_bundle.SIGNATURE_ALG
    assert payload["signature"]["keyId"]
    assert len(payload["signature"]["value"]) == 64

    audit = conn.execute(
        "SELECT action, resource_type, resource_id FROM audit_log"
        " WHERE action = 'agent.export'",
    ).fetchone()
    assert audit is not None
    assert (audit[1], audit[2]) == ("agent", agent_id)

    clients = TestClient(client.app)
    assert clients.get(f"/api/v1/agents/{agent_id}/export").status_code == 401
    clients.close()


def test_poly_import_round_trip_matches_hash_and_writes_audit(
    world: tuple[TestClient, sqlite3.Connection, str],
) -> None:
    client, conn, agent_id = world
    exported = json.loads(
        client.get(f"/api/v1/agents/{agent_id}/export").text,
    )
    imported = client.post("/api/v1/agents/import", json={
        "bundle": exported,
        "name": "poly 导入专家",
    })
    assert imported.status_code == 201, imported.text
    body = imported.json()
    assert body["name"] == "poly 导入专家"
    assert body["hashMatched"] is True
    assert body["capabilitiesHash"] == body["sourceHash"]
    assert conn.execute(
        "SELECT COUNT(*) FROM audit_log WHERE action = 'agent.import'"
        " AND resource_id = ?", (body["agentId"],),
    ).fetchone()[0] == 1


def test_poly_signature_rejects_tampered_or_unsigned_packages(
    world: tuple[TestClient, sqlite3.Connection, str],
) -> None:
    from polyopus.platform.security import secretbox

    client, conn, agent_id = world
    exported = client.get(f"/api/v1/agents/{agent_id}/export").json()

    tampered = json.loads(json.dumps(exported))
    tampered["agent"]["name"] = "被篡改专家"
    rejected = client.post("/api/v1/agents/import", json={"bundle": tampered})
    assert rejected.status_code == 400, rejected.text
    error = rejected.json()["error"]
    assert error["details"]["reason"] == "bundle_signature_invalid"

    unsigned = json.loads(json.dumps(exported))
    unsigned.pop("signature", None)
    missing = client.post("/api/v1/agents/import", json={"bundle": unsigned})
    assert missing.status_code == 400
    assert missing.json()["error"]["details"]["reason"] == (
        "bundle_signature_required"
    )
    before = conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]
    assert before >= 1

    # Legacy /import-bundle accepts unsigned legacy files but warns.
    legacy = client.post("/api/v1/agents/import-bundle", json={
        "bundle": unsigned, "name": "旧版导入",
    })
    assert legacy.status_code == 201, legacy.text
    assert any("未签名" in item for item in legacy.json()["warnings"])
    # Re-signing with the instance key passes full validation.
    resigned = agent_bundle.sign_bundle(
        tampered, secretbox.Keyring.single("s"),
    )
    ok = client.post("/api/v1/agents/import", json={"bundle": resigned})
    assert ok.status_code == 201, ok.text


def test_poly_import_missing_dependencies_returns_checklist(
    world: tuple[TestClient, sqlite3.Connection, str],
) -> None:
    from polyopus.platform.security import secretbox

    client, conn, agent_id = world
    exported = client.get(f"/api/v1/agents/{agent_id}/export").json()
    exported["manifest"]["tools"] = ["ghost.tool"]
    exported["manifest"]["knowledge"] = ["kb_ghost"]
    exported = agent_bundle.sign_bundle(
        exported, secretbox.Keyring.single("s"),
    )
    before = conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]
    imported = client.post("/api/v1/agents/import", json={"bundle": exported})
    assert imported.status_code == 400, imported.text
    error = imported.json()["error"]
    assert error["code"] == "VALIDATION_FAILED"
    assert error["details"]["missing"] == [
        "knowledge:kb_ghost", "tools:ghost.tool",
    ]
    assert conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == before

    bad_format = client.post("/api/v1/agents/import", json={
        "bundle": {"format": "wrong", "version": 1},
    })
    assert bad_format.status_code == 400
    assert bad_format.json()["error"]["code"] == "VALIDATION_FAILED"

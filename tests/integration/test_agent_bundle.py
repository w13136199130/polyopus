"""CAP-23: one-expert bundle export/import stays capability-identical."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.agents import bundle as agent_bundle
from polyopus.domains.agents import service as agents
from polyopus.domains.capabilities.manifest import capabilities_hash
from polyopus.domains.capabilities.resolver import resolve_capabilities
from polyopus.domains.skills import service as skills
from polyopus.domains.subagents import service as subagents
from polyopus.domains.tools import service as tools
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
TENANT = "default"
PASSWORD = "bundle-pass"
SKILL = "bi_summary01"


@dataclass(frozen=True)
class World:
    db: Path
    conn: sqlite3.Connection
    workspace: Path
    admin_id: str
    agent_id: str


def _kb(conn: sqlite3.Connection, kb_id: str) -> None:
    now = int(time.time())
    conn.execute(
        "INSERT INTO knowledge_bases"
        " (tenant_id, kb_id, name, status, created_at, updated_at)"
        " VALUES (?, ?, ?, 'ready', ?, ?)",
        (TENANT, kb_id, kb_id, now, now),
    )
    conn.commit()


@pytest.fixture()
def world(tmp_path: Path) -> Iterator[World]:
    db = tmp_path / "bundle.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    admin_id = str(conn.execute(
        "SELECT user_id FROM users WHERE username = 'admin'",
    ).fetchone()[0])
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    agent = agents.create_agent(
        conn, tenant_id=TENANT, created_by=admin_id,
        name="可移植专家", model="fake", system_prompt="你是可移植专家。",
        workspace_root=workspace,
    )
    agent_id = str(agent["agentId"])
    subagents.create_subagent(
        conn, tenant_id=TENANT, agent_id=agent_id,
        slug="reviewer", name="审查员", description="只读审查。",
        instructions="只给结论和未解决项。", model="fake",
        capabilities={"tools": ["fs.read"], "skills": [], "knowledge": []},
        by=admin_id,
    )
    skills.set_agent_bindings(
        conn, tenant_id=TENANT, agent_id=agent_id,
        skill_ids=[SKILL], enabled={SKILL: True}, by=admin_id,
        workspace_root=workspace,
    )
    _kb(conn, "kb_bundle")
    agents.update_agent(
        conn, tenant_id=TENANT, agent_id=agent_id,
        knowledge=["kb_bundle"], by=admin_id,
    )
    tools.seed_agent_defaults(conn, tenant_id=TENANT, agent_id=agent_id)
    agents.publish_agent(
        conn, tenant_id=TENANT, agent_id=agent_id, by=admin_id,
        workspace_root=workspace,
    )
    try:
        yield World(
            db=db, conn=conn, workspace=workspace,
            admin_id=admin_id, agent_id=agent_id,
        )
    finally:
        conn.close()


def test_export_import_round_trip_keeps_internal_hash(world: World) -> None:
    exported = agent_bundle.export_bundle(
        world.conn, tenant_id=TENANT, agent_id=world.agent_id,
        workspace_root=world.workspace,
    )
    assert exported["format"] == agent_bundle.BUNDLE_FORMAT
    assert exported["agent"]["systemPrompt"] == "你是可移植专家。"
    assert SKILL in exported["manifest"]["skills"]
    assert "reviewer" in exported["manifest"]["subagentSpecs"]
    assert "kb_bundle" in exported["manifest"]["knowledge"]
    assert "secrets" not in repr(exported)
    source_hash = capabilities_hash(exported["manifest"])

    imported = agent_bundle.import_bundle(
        world.conn, tenant_id=TENANT, bundle=exported,
        created_by=world.admin_id, name="导入专家",
        workspace_root=world.workspace,
    )
    assert imported["hashMatched"] is True
    assert imported["capabilitiesHash"] == source_hash
    assert imported["name"] == "导入专家"

    resolved = resolve_capabilities(
        world.conn, tenant_id=TENANT, agent_id=imported["agentId"],
        workspace_root=world.workspace,
    )
    assert resolved.skills == (SKILL,)
    assert resolved.knowledge == ("kb_bundle",)
    assert resolved.subagents == ("general-purpose", "reviewer")
    assert resolved.subagent_specs["reviewer"]["model"] == "fake"
    assert capabilities_hash(
        agent_bundle.export_bundle(
            world.conn, tenant_id=TENANT, agent_id=imported["agentId"],
            workspace_root=world.workspace,
        )["manifest"],
    ) == source_hash


def test_missing_reference_fails_before_creating_the_agent(world: World) -> None:
    exported = agent_bundle.export_bundle(
        world.conn, tenant_id=TENANT, agent_id=world.agent_id,
        workspace_root=world.workspace,
    )
    exported["manifest"]["tools"] = ["ghost.tool"]
    before = world.conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]
    with pytest.raises(AppError) as raised:
        agent_bundle.import_bundle(
            world.conn, tenant_id=TENANT, bundle=exported,
            created_by=world.admin_id, workspace_root=world.workspace,
        )
    assert raised.value.code == "VALIDATION_FAILED"
    assert "ghost.tool" in str(raised.value.details)
    after = world.conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0]
    assert after == before


def test_api_exports_and_imports_a_bundle(world: World) -> None:
    settings = Settings(
        db_path=world.db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        exported = client.get(
            f"/api/v1/agents/{world.agent_id}/bundle",
        )
        assert exported.status_code == 200, exported.text
        payload = exported.json()
        imported = client.post("/api/v1/agents/import-bundle", json={
            "bundle": payload, "name": "API 导入专家",
        })
    assert imported.status_code == 201, imported.text
    assert imported.json()["hashMatched"] is True
    assert imported.json()["capabilitiesHash"] == capabilities_hash(
        payload["manifest"],
    )


def test_templates_reference_a_known_tier() -> None:
    tier_ids = {tier["id"] for tier in agent_bundle.CAPABILITY_TIERS}
    assert tier_ids == {"basic", "standard", "unrestricted"}
    for template in agents.BUILTIN_TEMPLATES:
        assert template["tier"] in tier_ids

# T-CAP-EXP-09

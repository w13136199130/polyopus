"""Subagent definitions: CRUD, per-expert isolation, catalog and migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from polyopus.domains.agents import service as agents
from polyopus.domains.subagents import catalog
from polyopus.domains.subagents import service as subagents
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _env(tmp_path: Path) -> sqlite3.Connection:
    conn = m.connect(tmp_path / "subagents.db")
    m.apply(conn, m.discover(MIGRATIONS))
    return conn


def _agent(conn: sqlite3.Connection, name: str) -> str:
    row = agents.create_agent(
        conn, tenant_id="default", created_by="u", name=name,
    )
    return str(row["agentId"])


def _definition(conn: sqlite3.Connection, agent_id: str, name: str) -> dict:
    return subagents.create_subagent(
        conn, tenant_id="default", agent_id=agent_id,
        slug="research-assistant", name=name, description="做调查",
        instructions="先列问题，再给结论。", emoji="🔎", color="#2563EB",
        by="u",
    )


def test_definition_crud_and_per_expert_isolation(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    first = _agent(conn, "专家 A")
    second = _agent(conn, "专家 B")

    created = _definition(conn, first, "研究助手")
    assert created["subagentId"] == "research-assistant"
    assert created["agentId"] == first
    assert created["source"] == "created"
    assert created["enabled"] is True

    assert {row["subagentId"] for row in subagents.list_subagents(
        conn, tenant_id="default", agent_id=first,
    )} == {"research-assistant", "general-purpose"}
    assert [row["subagentId"] for row in subagents.list_subagents(
        conn, tenant_id="default", agent_id=second,
    )] == ["general-purpose"]
    assert subagents.get_subagent(
        conn, tenant_id="default", agent_id=first,
        subagent_id="general-purpose",
    )["name"] == "通用子智能体"

    updated = subagents.update_subagent(
        conn, tenant_id="default", agent_id=first,
        subagent_id="research-assistant", name="研究助手 v2",
        instructions="先给结论，再列依据。",
    )
    assert updated["name"] == "研究助手 v2"
    assert updated["instructions"] == "先给结论，再列依据。"

    with pytest.raises(AppError) as taken:
        _definition(conn, first, "重复")
    assert taken.value.code == "CONFLICT"
    assert taken.value.details["reason"] == "slug_taken"

    subagents.delete_subagent(
        conn, tenant_id="default", agent_id=first,
        subagent_id="research-assistant",
    )
    assert [row["subagentId"] for row in subagents.list_subagents(
        conn, tenant_id="default", agent_id=first,
    )] == ["general-purpose"]
    with pytest.raises(AppError) as missing:
        subagents.get_subagent(
            conn, tenant_id="default", agent_id=first,
            subagent_id="research-assistant",
        )
    assert missing.value.code == "NOT_FOUND"
    conn.close()


def test_definition_field_validation(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    agent_id = _agent(conn, "校验专家")

    cases = [
        ({"slug": "Bad Slug"}, "slug"),
        ({"name": ""}, "name"),
        ({"description": ""}, "description"),
        ({"instructions": ""}, "instructions"),
        ({"color": "red"}, "color"),
    ]
    for patch, field in cases:
        payload = {
            "slug": "valid-slug",
            "name": "名称",
            "description": "描述",
            "instructions": "指令",
            **patch,
        }
        with pytest.raises(AppError) as error:
            subagents.create_subagent(
                conn, tenant_id="default", agent_id=agent_id,
                description=payload["description"], name=payload["name"],
                slug=payload["slug"], instructions=payload["instructions"],
                color=payload.get("color", ""), by="u",
            )
        assert error.value.code == "VALIDATION_FAILED"
        assert error.value.details["field"] == field
    conn.close()


def test_catalog_install_is_idempotent_and_editable(tmp_path: Path) -> None:
    conn = _env(tmp_path)
    agent_id = _agent(conn, "目录专家")

    payload = catalog.catalog_payload()
    assert len(payload["items"]) == 70
    assert sum(item["count"] for item in payload["categories"]) == 70
    general = next(
        item for item in payload["categories"] if item["key"] == "general"
    )
    assert general["count"] == 3
    engineering = catalog.catalog_payload(category="engineering")
    assert len(engineering["items"]) == 12
    assert all(item["category"] == "engineering" for item in engineering["items"])

    installed = subagents.install_catalog(
        conn, tenant_id="default", agent_id=agent_id,
        catalog_id="code-reviewer", by="u",
    )
    assert installed["source"] == "catalog"
    assert installed["catalogId"] == "code-reviewer"

    again = subagents.install_catalog(
        conn, tenant_id="default", agent_id=agent_id,
        catalog_id="code-reviewer", by="u",
    )
    assert again["subagentId"] == installed["subagentId"]
    assert len(subagents.list_subagents(
        conn, tenant_id="default", agent_id=agent_id,
    )) == 2  # built-in 通用子智能体 + code-reviewer

    edited = subagents.update_subagent(
        conn, tenant_id="default", agent_id=agent_id,
        subagent_id=installed["subagentId"], name="代码审查（本地）",
    )
    assert edited["name"] == "代码审查（本地）"
    assert edited["catalogId"] == "code-reviewer"

    library_entry = catalog.get_entry("engineering-code-reviewer")
    assert library_entry is not None
    assert len(library_entry["instructions"]) > 800
    imported = subagents.install_catalog(
        conn, tenant_id="default", agent_id=agent_id,
        catalog_id="engineering-code-reviewer", by="u",
    )
    assert imported["catalogId"] == "engineering-code-reviewer"
    assert len(imported["instructions"]) > 800

    with pytest.raises(AppError) as missing:
        subagents.install_catalog(
            conn, tenant_id="default", agent_id=agent_id,
            catalog_id="not-a-real-entry", by="u",
        )
    assert missing.value.code == "NOT_FOUND"
    conn.close()


def test_migration_converts_legacy_agent_bindings(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "legacy.db")
    migrations = m.discover(MIGRATIONS)
    m.apply(conn, [item for item in migrations if item.version <= 45])
    parent = _agent(conn, "旧主专家")
    child = _agent(conn, "旧子专家")
    conn.execute(
        "INSERT INTO agent_subagents"
        " (tenant_id, agent_id, subagent_id, enabled, config_json,"
        "  created_at, updated_at) VALUES (?, ?, ?, 1, NULL, 0, 0)",
        ("default", parent, child),
    )
    conn.commit()

    m.apply(conn, [item for item in migrations if item.version >= 46])
    rows = {
        row["subagentId"]: row
        for row in subagents.list_subagents(
            conn, tenant_id="default", agent_id=parent,
        )
    }
    assert set(rows) == {child, "general-purpose"}
    assert rows[child]["name"] == "旧子专家"
    assert rows[child]["source"] == "migrated"
    assert rows[child]["instructions"] == ""
    assert rows["general-purpose"]["catalogId"] == "general-purpose"
    assert conn.execute(
        "SELECT count(*) FROM sqlite_master WHERE type='table'"
        " AND name='agent_subagents'"
    ).fetchone()[0] == 0
    conn.close()

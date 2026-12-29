"""Real PostgreSQL runtime API smoke across core domains.

Runs against an isolated database created on the PostgreSQL server named by
``POLY_TEST_PG_DSN``. This catches SQLite-only SQL and response assembly
regressions that SQLite integration tests cannot see.
"""

from __future__ import annotations

import os
import urllib.parse
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from polyopus.config import Settings
from polyopus.platform.db import migrator as m
from polyopus.platform.db.connection import open_connection
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def isolated_pg_dsn() -> Iterator[str]:
    base = os.environ.get("POLY_TEST_PG_DSN", "").strip()
    if not base:
        pytest.skip("POLY_TEST_PG_DSN is not configured")
    psycopg = pytest.importorskip("psycopg")
    name = "polyopus_smoke_" + uuid.uuid4().hex[:10]
    try:
        admin = psycopg.connect(base, autocommit=True)
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"PostgreSQL unavailable: {exc}")
    try:
        admin.execute(f'CREATE DATABASE "{name}"')
    except Exception as exc:  # noqa: BLE001
        admin.close()
        pytest.skip(f"cannot create isolated PostgreSQL database: {exc}")
    parts = urllib.parse.urlsplit(base)
    dsn = urllib.parse.urlunsplit((
        parts.scheme, parts.netloc, "/" + name, parts.query, parts.fragment,
    ))
    try:
        yield dsn
    finally:
        try:
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE datname = %s AND pid <> pg_backend_pid()",
                (name,),
            )
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        finally:
            admin.close()


def _login(client: Any, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={
        "username": "admin", "password": password,
    })
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


def test_pg_runtime_core_api_smoke(
    isolated_pg_dsn: str, tmp_path: Path,
) -> None:
    from fastapi.testclient import TestClient

    from polyopus.api.app import create_app
    from polyopus.domains.agents import service as agents

    conn = open_connection(isolated_pg_dsn)
    try:
        m.apply(conn, m.discover(MIGRATIONS, dialect="postgresql"))
        ensure_admin(conn, password="pg-smoke-pw")
        admin_user = conn.execute(
            "SELECT user_id FROM users WHERE username = 'admin'",
        ).fetchone()
        assert admin_user is not None
        created_agent = agents.create_agent(
            conn,
            tenant_id="default",
            created_by=str(admin_user["user_id"]),
            name="pg-smoke-agent",
            description="smoke agent",
            system_prompt="smoke",
            workspace_root=tmp_path / "workspace",
        )
        agent_id = str(created_agent["agentId"])
        conn.commit()
    finally:
        conn.close()
    settings = Settings(
        env="test",
        db_driver="postgresql",
        database_url=isolated_pg_dsn,
        config_file=tmp_path / "config.json",
        secret_key="pg-smoke-secret",
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        headers = _login(client, "pg-smoke-pw")
        paths = [
            "/api/v1/auth/me",
            "/api/v1/admin/app",
            "/api/v1/admin/audit",
            "/api/v1/admin/backup",
            "/api/v1/admin/data-jobs",
            "/api/v1/admin/memory-metrics",
            "/api/v1/admin/model-prices",
            "/api/v1/admin/overview",
            "/api/v1/admin/providers",
            "/api/v1/admin/quotas",
            "/api/v1/admin/security",
            "/api/v1/admin/settings",
            "/api/v1/admin/source-actors",
            "/api/v1/admin/storage?sizes=false",
            "/api/v1/admin/storage/backends",
            "/api/v1/admin/storage/migration-runs",
            "/api/v1/admin/storage/trash",
            "/api/v1/agents",
            "/api/v1/attentions",
            "/api/v1/channels",
            "/api/v1/connectors/catalog",
            "/api/v1/connectors/instances",
            "/api/v1/cron-jobs",
            "/api/v1/delegations",
            "/api/v1/expert-market",
            "/api/v1/experts/templates",
            "/api/v1/groups",
            "/api/v1/groups/options",
            "/api/v1/invites",
            "/api/v1/knowledge-bases",
            "/api/v1/me/api-keys",
            "/api/v1/memories",
            "/api/v1/memories/settings",
            "/api/v1/memories/summary",
            "/api/v1/memories/topics",
            "/api/v1/models",
            "/api/v1/notifications",
            "/api/v1/outbox",
            "/api/v1/plugins",
            "/api/v1/plugins/market",
            "/api/v1/proactive/settings",
            "/api/v1/resource-grants/principals",
            "/api/v1/roles",
            "/api/v1/skill-labels",
            "/api/v1/skill-packs",
            "/api/v1/skills",
            "/api/v1/slash/commands",
            "/api/v1/sources",
            "/api/v1/storage/backends",
            "/api/v1/subagent-catalog",
            "/api/v1/teams",
            "/api/v1/threads",
            "/api/v1/tickets",
            "/api/v1/tickets/counts",
            "/api/v1/tool-labels",
            "/api/v1/tools",
            "/api/v1/triggers",
            "/api/v1/usage/summary",
            "/api/v1/users",
        ]
        failures: list[tuple[str, int, str]] = []
        for path in paths:
            response = client.get(path, headers=headers)
            if response.status_code != 200:
                failures.append((path, response.status_code, response.text[:300]))
        assert not failures, failures

        grants = client.get("/api/v1/resource-grants", headers=headers, params={
            "resourceType": "agent", "resourceKey": agent_id,
        })
        assert grants.status_code == 200, grants.text
        assert grants.json()["visibility"] in ("owner", "groups", "all")
        assert isinstance(grants.json().get("items"), list)

        created = client.post("/api/v1/groups", headers=headers, json={
            "name": "PG Smoke Group",
        })
        assert created.status_code == 201, created.text
        group_id = str(created.json()["groupId"])
        assert client.get(
            f"/api/v1/groups/{group_id}/members", headers=headers,
        ).status_code == 200

        # Exercise a write/read/delete flow after migrations on PostgreSQL.
        note = client.post("/api/v1/workspace/folder", headers=headers, json={
            "path": "pg-smoke-dir",
        })
        assert note.status_code in (200, 201), note.text
        tree = client.get("/api/v1/workspace/tree", headers=headers)
        assert tree.status_code == 200, tree.text
        assert "pg-smoke-dir" in tree.text

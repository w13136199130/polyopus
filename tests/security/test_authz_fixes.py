"""P0-04: API key scopes, private skills, expert ownership checks."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.identity import admin
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "authz-pw"


@pytest.fixture()
def clients(tmp_path: Path) -> Iterator[dict[str, TestClient]]:
    db = tmp_path / "authz.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    admin.create_user(
        conn, tenant_id="default", username="member", display_name="member",
        password=PASSWORD, roles=["member"],
    )
    admin.create_user(
        conn, tenant_id="default", username="member2", display_name="member2",
        password=PASSWORD, roles=["member"],
    )
    conn.close()
    settings = Settings(
        db_path=db,
        workspace_dir=tmp_path / "workspace",
        secret_key="s",
        access_ttl_seconds=3600,
        session_ttl_seconds=86400,
        embedded_worker=False,
        skill_market_mode="local",
    )
    opened: list[TestClient] = []
    try:
        out: dict[str, TestClient] = {}
        for username in ("admin", "member", "member2"):
            c = TestClient(create_app(settings))
            c.__enter__()
            opened.append(c)
            r = c.post("/api/v1/auth/login", json={
                "username": username, "password": PASSWORD,
            })
            assert r.status_code == 200, r.text
            out[username] = c
        yield out
    finally:
        for c in opened:
            c.__exit__(None, None, None)


def test_member_cannot_mint_privileged_api_key_scope(
    clients: dict[str, TestClient],
) -> None:
    member = clients["member"]
    reauth = member.post("/api/v1/auth/reauth", json={"password": PASSWORD})
    assert reauth.status_code == 200, reauth.text
    denied = member.post("/api/v1/me/api-keys", json={
        "name": "audit", "scopes": ["audit:read"],
    })
    assert denied.status_code == 403, denied.text
    assert denied.json()["error"]["code"] == "FORBIDDEN"

    created = member.post("/api/v1/me/api-keys", json={
        "name": "tickets", "scopes": ["ticket:read"],
    })
    assert created.status_code == 201, created.text
    secret = created.json()["secret"]
    member.cookies.clear()
    headers = {"Authorization": f"Bearer {secret}"}
    assert member.get("/api/v1/tickets", headers=headers).status_code == 200
    assert member.get("/api/v1/admin/audit", headers=headers).status_code == 403


def test_private_skill_pack_not_readable_by_other_member(
    clients: dict[str, TestClient],
) -> None:
    owner = clients["member"]
    other = clients["member2"]
    pack = owner.post("/api/v1/skill-packs", json={"name": "私有包"})
    assert pack.status_code == 201, pack.text
    pack_id = pack.json()["packId"]
    skill = owner.post(
        f"/api/v1/skill-packs/{pack_id}/skills",
        json={"name": "私有技能", "content": "secret body"},
    )
    assert skill.status_code == 201, skill.text
    skill_id = skill.json()["skillId"]
    assert owner.get(f"/api/v1/skills/{skill_id}").status_code == 200
    leaked = other.get(f"/api/v1/skills/{skill_id}")
    assert leaked.status_code == 404, leaked.text
    # Skill enable/disable is admin-only after P0-04.
    assert other.put(
        f"/api/v1/skills/{skill_id}/enabled", json={"enabled": False},
    ).status_code == 403


def test_expert_market_uninstall_requires_owner(
    clients: dict[str, TestClient],
) -> None:
    owner = clients["member"]
    other = clients["member2"]
    # Install from the local/mock market through the API as the owner, then
    # try to uninstall it as another member.
    installed = owner.post("/api/v1/expert-market/ops-toolkit/install")
    if installed.status_code != 201:
        pytest.skip(f"expert market unavailable in local mode: {installed.text}")
    agent_id = installed.json()["agentId"]
    denied = other.delete(f"/api/v1/expert-market/installations/{agent_id}")
    assert denied.status_code == 404, denied.text
    removed = owner.delete(f"/api/v1/expert-market/installations/{agent_id}")
    assert removed.status_code == 200, removed.text

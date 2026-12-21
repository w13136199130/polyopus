"""D-01: source_actors admin mapping API, ingestion creation, quota resolution."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.identity import source_actors
from polyopus.domains.intake import service as intake
from polyopus.domains.usage import quota
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.events.store import EventStore

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "actors-pw"


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, TestClient, str]]:
    db = tmp_path / "actors.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    admin_id = str(
        conn.execute(
            "SELECT user_id FROM users WHERE username = 'admin'"
        ).fetchone()[0]
    )
    conn.close()
    settings = Settings(
        db_path=db, secret_key="actors-secret", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield db, client, admin_id


def test_admin_source_actor_crud_links_user_and_resolves_quota(
    env: tuple[Path, TestClient, str],
) -> None:
    db, client, admin_id = env
    created = client.post("/api/v1/admin/source-actors", json={
        "sourceKind": "feishu",
        "externalId": "ou_actor_1",
        "displayName": "外部张三",
        "kind": "human",
        "linkedUserId": admin_id,
    })
    assert created.status_code == 201, created.text
    actor = created.json()
    assert actor["actorId"] == "ou_actor_1"
    assert actor["linkedUserId"] == admin_id
    assert actor["linkedUsername"] == "admin"

    listed = client.get("/api/v1/admin/source-actors", params={"q": "张三"})
    assert listed.status_code == 200
    assert [item["actorId"] for item in listed.json()["items"]] == ["ou_actor_1"]

    conn = m.connect(db)
    try:
        assert quota.subject_for_actor(
            conn, tenant_id="default", actor_id="ou_actor_1",
        ) == admin_id
    finally:
        conn.close()

    cleared = client.patch(
        "/api/v1/admin/source-actors/ou_actor_1",
        json={"linkedUserId": None, "displayName": "外部李四"},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["linkedUserId"] is None
    assert cleared.json()["displayName"] == "外部李四"
    conn = m.connect(db)
    try:
        assert quota.subject_for_actor(
            conn, tenant_id="default", actor_id="ou_actor_1",
        ) is None
    finally:
        conn.close()

    deleted = client.delete("/api/v1/admin/source-actors/ou_actor_1")
    assert deleted.status_code == 200
    assert deleted.json()["status"] == "deleted"
    assert client.get("/api/v1/admin/source-actors").json()["items"][0]["status"] == "deleted"

    duplicate = client.post("/api/v1/admin/source-actors", json={
        "sourceKind": "feishu", "externalId": "ou_actor_1",
    })
    assert duplicate.status_code == 409
    missing_user = client.post("/api/v1/admin/source-actors", json={
        "sourceKind": "webhook", "externalId": "ext_missing",
        "linkedUserId": "us_missing",
    })
    assert missing_user.status_code == 404


def test_ingestion_creates_source_actor_and_mapping_links_quota(
    env: tuple[Path, TestClient, str],
) -> None:
    db, client, admin_id = env
    conn = m.connect(db)
    try:
        now = int(time.time())
        conn.execute(
            "INSERT INTO sources"
            " (tenant_id, source_id, kind, name, config_json, status,"
            "  created_by, created_at, updated_at)"
            " VALUES ('default', 'src_actor_test', 'webhook', 'actor-test',"
            "  '{}', 'active', ?, ?, ?)",
            (admin_id, now, now),
        )
        conn.commit()
        source = conn.execute(
            "SELECT * FROM sources WHERE source_id = 'src_actor_test'",
        ).fetchone()
        assert source is not None
        trigger_id, _, duplicate = intake.receive(
            conn, EventStore(conn), source,
            {"actor": {"id": "webhook_user_7", "kind": "user"}, "text": "hi"},
            None,
        )
        assert duplicate is False
        trigger = conn.execute(
            "SELECT actor_id FROM triggers WHERE trigger_id = ?",
            (trigger_id,),
        ).fetchone()
        rows = conn.execute(
            "SELECT actor_id, source_kind, external_id, linked_user_id"
            " FROM source_actors WHERE external_id = 'webhook_user_7'",
        ).fetchall()
        assert len(rows) == 1
        assert rows[0]["actor_id"] == trigger["actor_id"]
        assert rows[0]["source_kind"] == "webhook"
        assert rows[0]["linked_user_id"] is None
        assert quota.subject_for_actor(
            conn, tenant_id="default", actor_id=rows[0]["actor_id"],
        ) is None
    finally:
        conn.close()

    listed = client.get(
        "/api/v1/admin/source-actors",
        params={"sourceKind": "webhook", "q": "webhook_user_7"},
    )
    assert listed.status_code == 200
    items = listed.json()["items"]
    assert len(items) == 1
    actor_id = items[0]["actorId"]
    updated = client.patch(
        f"/api/v1/admin/source-actors/{actor_id}",
        json={"linkedUserId": admin_id},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["linkedUserId"] == admin_id
    conn = m.connect(db)
    try:
        assert quota.subject_for_actor(
            conn, tenant_id="default", actor_id=actor_id,
        ) == admin_id
    finally:
        conn.close()


def test_source_actor_domain_ensure_is_idempotent(env: tuple[Path, TestClient, str]) -> None:
    db, _client, _admin_id = env
    conn = m.connect(db)
    try:
        first = source_actors.ensure_actor(
            conn, tenant_id="default", source_kind="webhook",
            external_id="same_actor",
        )
        second = source_actors.ensure_actor(
            conn, tenant_id="default", source_kind="webhook",
            external_id="same_actor",
        )
        assert first["actorId"] == second["actorId"] == "same_actor"
        assert first["status"] == "active"
        with pytest.raises(AppError) as conflict:
            source_actors.create_actor(
                conn, tenant_id="default", source_kind="webhook",
                external_id="same_actor",
            )
        assert conflict.value.code == "CONFLICT"
    finally:
        conn.close()

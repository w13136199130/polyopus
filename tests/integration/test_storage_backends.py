"""Storage backend model, expert binding and workspace routing."""

from __future__ import annotations

import hashlib
import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "storage-pw"


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def _etag(self, key: str) -> str:
        return hashlib.md5(self.objects[key]).hexdigest()

    def list_objects_v2(
        self, *, Bucket: str, Prefix: str, MaxKeys: int = 1000,
    ) -> dict[str, Any]:
        assert Bucket == "bucket"
        contents = [
            {"Key": key, "Size": len(value), "ETag": f'"{self._etag(key)}"'}
            for key, value in sorted(self.objects.items())
            if key.startswith(Prefix)
        ][:MaxKeys]
        return {"Contents": contents}

    def get_paginator(self, name: str) -> FakeS3:
        assert name == "list_objects_v2"
        return self

    def paginate(self, *, Bucket: str, Prefix: str) -> list[dict[str, Any]]:
        return [self.list_objects_v2(Bucket=Bucket, Prefix=Prefix, MaxKeys=1000)]

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        assert Bucket == "bucket"
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: Any) -> dict[str, Any]:
        assert Bucket == "bucket"
        data = Body.read() if hasattr(Body, "read") else bytes(Body)
        self.objects[Key] = data
        return {"ETag": f'"{self._etag(Key)}"'}

    def delete_objects(self, *, Bucket: str, Delete: dict[str, Any]) -> None:
        assert Bucket == "bucket"
        for item in Delete["Objects"]:
            self.objects.pop(str(item["Key"]), None)

    def copy_object(
        self, *, Bucket: str, CopySource: dict[str, str], Key: str,
    ) -> None:
        assert Bucket == "bucket"
        self.objects[Key] = self.objects[CopySource["Key"]]


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    db = tmp_path / "storage.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="storage-secret",
        access_ttl_seconds=3600,
        session_ttl_seconds=86400,
        embedded_worker=False,
    )
    with TestClient(create_app(settings)) as c:
        login = c.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        yield c


def _user_id(client: TestClient) -> str:
    return str(client.get("/api/v1/auth/me").json()["user"]["userId"])


def _backends(client: TestClient) -> list[dict[str, object]]:
    response = client.get("/api/v1/admin/storage/backends")
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


def test_default_backend_and_local_crud(client: TestClient, tmp_path: Path) -> None:
    items = _backends(client)
    assert len(items) == 1
    default = items[0]
    assert default["isDefault"] is True
    assert default["kind"] == "local"
    assert str(tmp_path / "workspace") in str(default["rootHint"])

    root = tmp_path / "backend-a"
    created = client.post("/api/v1/admin/storage/backends", json={
        "name": "本地 A",
        "kind": "local",
        "config": {"rootDir": str(root)},
    })
    assert created.status_code == 201, created.text
    row = created.json()
    assert row["status"] == "active"
    assert row["config"]["rootDir"] == str(root.resolve())
    assert root.is_dir()

    duplicate = client.post("/api/v1/admin/storage/backends", json={
        "name": "本地 A", "kind": "local", "config": {"rootDir": str(root)},
    })
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "STORAGE_BACKEND_NAME_TAKEN"

    updated = client.patch(
        f"/api/v1/admin/storage/backends/{row['backendId']}",
        json={"name": "本地 A2"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "本地 A2"

    probed = client.post(
        f"/api/v1/admin/storage/backends/{row['backendId']}/probe"
    )
    assert probed.status_code == 200, probed.text
    assert probed.json()["ok"] is True

    default_delete = client.delete(
        f"/api/v1/admin/storage/backends/{default['backendId']}"
    )
    assert default_delete.status_code == 409

    removed = client.delete(f"/api/v1/admin/storage/backends/{row['backendId']}")
    assert removed.status_code == 200, removed.text
    assert root.is_dir()  # deleting a binding never deletes the directory


def test_s3_secret_is_write_only(client: TestClient, tmp_path: Path) -> None:
    with patch(
        "polyopus.domains.storage.service.probe_config",
        return_value=(True, 1, "ok"),
    ):
        created = client.post("/api/v1/admin/storage/backends", json={
            "name": "对象存储",
            "kind": "s3",
            "config": {
                "endpoint": "https://s3.example.com",
                "region": "us-east-1",
                "bucket": "workspaces",
                "prefix": "polyopus",
                "accessKeyId": "AKIA_TEST",
                "forcePathStyle": True,
            },
            "secretAccessKey": "super-secret",
        })
    assert created.status_code == 201, created.text
    row = created.json()
    assert row["hasSecret"] is True
    assert row["rootHint"] == "s3://workspaces/polyopus"
    assert "secretAccessKey" not in json.dumps(row)
    assert "super-secret" not in json.dumps(row)

    settings = client.app.state.settings
    conn = m.connect(settings.resolved_db_path())
    try:
        stored = conn.execute(
            "SELECT secret_enc FROM storage_backends WHERE backend_id = ?",
            (row["backendId"],),
        ).fetchone()
    finally:
        conn.close()
    assert stored is not None
    assert stored[0]
    assert "super-secret" not in str(stored[0])


def test_binding_routes_workspace_and_blocks_delete(
    client: TestClient, tmp_path: Path,
) -> None:
    root = tmp_path / "backend-b"
    backend = client.post("/api/v1/admin/storage/backends", json={
        "name": "本地 B", "kind": "local", "config": {"rootDir": str(root)},
    }).json()

    agent = client.post("/api/v1/agents", json={
        "name": "绑定专家", "storageBackendId": backend["backendId"],
    })
    assert agent.status_code == 201, agent.text
    body = agent.json()
    agent_id = body["agentId"]
    assert body["storageBackendId"] == backend["backendId"]
    assert body["storageBackend"] == "本地 B"
    assert str(root.resolve()) in body["storageRoot"]
    assert agent_id in body["workspaceDir"]

    blocked = client.delete(
        f"/api/v1/admin/storage/backends/{backend['backendId']}"
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "STORAGE_BACKEND_REFERENCED"
    assert blocked.json()["error"]["details"]["agentCount"] == 1

    written = client.put("/api/v1/workspace/file", json={
        "scope": f"agent:{agent_id}",
        "path": "notes/bound.md",
        "content": "bound",
    })
    assert written.status_code == 200, written.text
    owner = _user_id(client)
    expected = (
        root.resolve() / "tenants" / "default" / "users" / owner
        / "workspaces" / "agents" / agent_id / "notes" / "bound.md"
    )
    assert expected.is_file()
    assert expected.read_text(encoding="utf-8") == "bound"

    switched = client.patch(f"/api/v1/agents/{agent_id}", json={
        "storageBackendId": "",
    })
    assert switched.status_code == 200, switched.text
    assert switched.json()["storageBackendId"] == ""

    after = client.put("/api/v1/workspace/file", json={
        "scope": f"agent:{agent_id}",
        "path": "notes/after.md",
        "content": "after",
    })
    assert after.status_code == 200, after.text
    default_root = tmp_path / "workspace"
    assert (
        default_root / "tenants" / "default" / "users" / owner
        / "workspaces" / "agents" / agent_id / "notes" / "after.md"
    ).is_file()
    # Old backend keeps its file; no copy/migration is performed.
    assert expected.is_file()

    removed = client.delete(f"/api/v1/agents/{agent_id}")
    assert removed.status_code == 200
    deleted = client.delete(
        f"/api/v1/admin/storage/backends/{backend['backendId']}"
    )
    assert deleted.status_code == 200, deleted.text


def test_s3_backend_round_trip_uses_real_workspace_paths(
    client: TestClient,
) -> None:
    fake = FakeS3()
    with patch(
        "polyopus.domains.storage.objects.build_client",
        return_value=fake,
    ):
        backend = client.post("/api/v1/admin/storage/backends", json={
            "name": "S3 工作区",
            "kind": "s3",
            "config": {
                "endpoint": "https://s3.example.com",
                "bucket": "bucket",
                "prefix": "polyopus",
                "accessKeyId": "AKIA_TEST",
                "forcePathStyle": True,
            },
            "secretAccessKey": "secret",
        })
        assert backend.status_code == 201, backend.text
        backend_id = backend.json()["backendId"]
        agent = client.post("/api/v1/agents", json={
            "name": "S3 专家", "storageBackendId": backend_id,
        }).json()
        agent_id = agent["agentId"]
        owner = _user_id(client)
        prefix = (
            f"polyopus/tenants/default/users/{owner}"
            f"/workspaces/agents/{agent_id}"
        )

        written = client.put("/api/v1/workspace/file", json={
            "scope": f"agent:{agent_id}",
            "path": "notes/s3.md",
            "content": "s3",
        })
        assert written.status_code == 200, written.text
        assert fake.objects[f"{prefix}/notes/s3.md"] == b"s3"

        tree = client.get(
            "/api/v1/workspace/tree", params={"scope": f"agent:{agent_id}"},
        )
        assert tree.status_code == 200, tree.text
        assert tree.json()["storageBackend"] == "S3 工作区"
        assert tree.json()["remoteRoot"] == (
            f"s3://bucket/polyopus/tenants/default/users/{owner}"
            f"/workspaces/agents/{agent_id}"
        )

        removed = client.delete("/api/v1/workspace/file", params={
            "scope": f"agent:{agent_id}", "path": "notes/s3.md",
        })
        assert removed.status_code == 200, removed.text
        assert f"{prefix}/notes/s3.md" not in fake.objects

        client.patch(f"/api/v1/agents/{agent_id}", json={"storageBackendId": ""})
        client.delete(f"/api/v1/agents/{agent_id}")
        deleted = client.delete(
            f"/api/v1/admin/storage/backends/{backend_id}"
        )
        assert deleted.status_code == 200, deleted.text


def test_local_path_change_migrates_data_and_blocks_conflicts(
    client: TestClient, tmp_path: Path,
) -> None:
    root_a = tmp_path / "path-a"
    backend = client.post("/api/v1/admin/storage/backends", json={
        "name": "路径迁移", "kind": "local", "config": {"rootDir": str(root_a)},
    }).json()
    agent = client.post("/api/v1/agents", json={
        "name": "迁移专家", "storageBackendId": backend["backendId"],
    }).json()
    agent_id = agent["agentId"]
    owner = _user_id(client)

    written = client.put("/api/v1/workspace/file", json={
        "scope": f"agent:{agent_id}",
        "path": "notes/keep.md",
        "content": "keep-me",
    })
    assert written.status_code == 200, written.text
    rel = (
        Path("tenants") / "default" / "users" / owner / "workspaces"
        / "agents" / agent_id / "notes" / "keep.md"
    )
    old_file = root_a.resolve() / rel
    assert old_file.read_text(encoding="utf-8") == "keep-me"

    root_b = tmp_path / "path-b"
    moved = client.patch(
        f"/api/v1/admin/storage/backends/{backend['backendId']}",
        json={"config": {"rootDir": str(root_b)}, "migrateData": True},
    )
    assert moved.status_code == 200, moved.text
    body = moved.json()
    assert body["config"]["rootDir"] == str(root_b.resolve())
    assert body["migration"]["copiedFiles"] == 1
    assert (root_b.resolve() / rel).read_text(encoding="utf-8") == "keep-me"
    assert old_file.is_file()  # old data is kept as a backup

    root_c = tmp_path / "path-c"
    conflict_file = root_c.resolve() / rel
    conflict_file.parent.mkdir(parents=True, exist_ok=True)
    conflict_file.write_text("existing", encoding="utf-8")
    conflict = client.patch(
        f"/api/v1/admin/storage/backends/{backend['backendId']}",
        json={"config": {"rootDir": str(root_c)}, "migrateData": True},
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "CONFLICT"
    assert conflict_file.read_text(encoding="utf-8") == "existing"
    still_b = client.get("/api/v1/admin/storage/backends").json()["items"]
    current = next(
        item for item in still_b if item["backendId"] == backend["backendId"]
    )
    assert current["config"]["rootDir"] == str(root_b.resolve())

    root_d = tmp_path / "path-d"
    switched = client.patch(
        f"/api/v1/admin/storage/backends/{backend['backendId']}",
        json={"config": {"rootDir": str(root_d)}, "migrateData": False},
    )
    assert switched.status_code == 200, switched.text
    assert not (root_d.resolve() / rel).exists()
    assert (root_b.resolve() / rel).is_file()

    client.delete(f"/api/v1/agents/{agent_id}")
    client.delete(f"/api/v1/admin/storage/backends/{backend['backendId']}")


def test_s3_prefix_change_copies_objects_when_requested(
    client: TestClient,
) -> None:
    fake = FakeS3()
    with patch(
        "polyopus.domains.storage.objects.build_client",
        return_value=fake,
    ):
        backend = client.post("/api/v1/admin/storage/backends", json={
            "name": "S3 迁移",
            "kind": "s3",
            "config": {
                "endpoint": "https://s3.example.com",
                "bucket": "bucket",
                "prefix": "old",
                "accessKeyId": "AKIA_TEST",
                "forcePathStyle": True,
            },
            "secretAccessKey": "secret",
        })
        assert backend.status_code == 201, backend.text
        backend_id = backend.json()["backendId"]
        agent = client.post("/api/v1/agents", json={
            "name": "S3 迁移专家", "storageBackendId": backend_id,
        }).json()
        agent_id = agent["agentId"]
        owner = _user_id(client)
        suffix = (
            f"tenants/default/users/{owner}/workspaces/agents/{agent_id}"
            "/notes/s3.md"
        )
        written = client.put("/api/v1/workspace/file", json={
            "scope": f"agent:{agent_id}",
            "path": "notes/s3.md",
            "content": "s3-migrate",
        })
        assert written.status_code == 200, written.text
        assert fake.objects[f"old/{suffix}"] == b"s3-migrate"

        moved = client.patch(
            f"/api/v1/admin/storage/backends/{backend_id}",
            json={"config": {"prefix": "new"}, "migrateData": True},
        )
        assert moved.status_code == 200, moved.text
        body = moved.json()
        assert body["config"]["prefix"] == "new"
        assert body["migration"]["copiedFiles"] == 1
        assert fake.objects[f"new/{suffix}"] == b"s3-migrate"
        assert fake.objects[f"old/{suffix}"] == b"s3-migrate"

        client.delete(f"/api/v1/agents/{agent_id}")
        client.delete(f"/api/v1/admin/storage/backends/{backend_id}")


def test_set_default_backend_switches_tenant_default(
    client: TestClient,
) -> None:
    fake = FakeS3()
    with patch(
        "polyopus.domains.storage.objects.build_client",
        return_value=fake,
    ):
        created = client.post("/api/v1/admin/storage/backends", json={
            "name": "默认 S3",
            "kind": "s3",
            "config": {
                "endpoint": "https://s3.example.com",
                "bucket": "bucket",
                "prefix": "polyopus",
                "accessKeyId": "AKIA_TEST",
                "forcePathStyle": True,
            },
            "secretAccessKey": "secret",
        })
        assert created.status_code == 201, created.text
        backend_id = created.json()["backendId"]
        switched = client.post(
            f"/api/v1/admin/storage/backends/{backend_id}/default"
        )
        assert switched.status_code == 200, switched.text
        body = switched.json()
        assert body["isDefault"] is True
        assert body["previousDefaultId"]
        assert body["note"]
        rows = _backends(client)
        defaults = [item for item in rows if item["isDefault"]]
        assert [item["backendId"] for item in defaults] == [backend_id]


def test_file_migration_job_api_enqueue_and_cancel(
    client: TestClient,
) -> None:
    fake = FakeS3()
    with patch(
        "polyopus.domains.storage.objects.build_client",
        return_value=fake,
    ):
        created = client.post("/api/v1/admin/storage/backends", json={
            "name": "迁移 S3",
            "kind": "s3",
            "config": {
                "endpoint": "https://s3.example.com",
                "bucket": "bucket",
                "prefix": "polyopus",
                "accessKeyId": "AKIA_TEST",
                "forcePathStyle": True,
            },
            "secretAccessKey": "secret",
        })
        assert created.status_code == 201, created.text
        backend_id = created.json()["backendId"]
        # Default storage is still local, so local -> S3 is the valid
        # direction even when the S3 backend is not the current default.
        started = client.post("/api/v1/admin/storage/migrations", json={
            "direction": "local_to_s3",
            "categories": ["attachments"],
            "dryRun": True,
        })
        assert started.status_code == 202, started.text
        job = started.json()
        job_id = str(job["jobId"])
        assert job["status"] == "pending"
        assert job["categories"] == ["attachments"]
        assert job["dryRun"] is True
        conflict = client.post("/api/v1/admin/storage/migrations", json={
            "direction": "local_to_s3",
            "categories": ["attachments"],
        })
        assert conflict.status_code == 409, conflict.text
        listed = client.get("/api/v1/admin/storage/migrations")
        assert listed.status_code == 200, listed.text
        assert [item["jobId"] for item in listed.json()["items"]] == [job_id]
        fetched = client.get(f"/api/v1/admin/storage/migrations/{job_id}")
        assert fetched.status_code == 200, fetched.text
        assert fetched.json()["jobId"] == job_id
        cancelled = client.post(
            f"/api/v1/admin/storage/migrations/{job_id}/cancel"
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"

        switched = client.post(
            f"/api/v1/admin/storage/backends/{backend_id}/default"
        )
        assert switched.status_code == 200, switched.text
        blocked = client.post("/api/v1/admin/storage/migrations", json={
            "direction": "local_to_s3",
            "categories": ["attachments"],
        })
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["error"]["details"]["reason"] == "direction_unavailable"
        reverse = client.post("/api/v1/admin/storage/migrations", json={
            "direction": "s3_to_local",
            "categories": ["attachments"],
            "dryRun": True,
        })
        assert reverse.status_code == 202, reverse.text
        cancel_reverse = client.post(
            f"/api/v1/admin/storage/migrations/{reverse.json()['jobId']}/cancel"
        )
        assert cancel_reverse.status_code == 200, cancel_reverse.text


def test_forward_migration_run_api_masks_target_and_cancels(
    client: TestClient,
) -> None:
    started = client.post("/api/v1/admin/storage/migration-runs", json={
        "targetDatabaseUrl": "postgresql://u:topsecret@localhost/db",
        "applySwitch": False,
        "fileDirection": "local_to_s3",
        "categories": ["attachments"],
    })
    assert started.status_code == 202, started.text
    assert "topsecret" not in started.text
    run = started.json()
    run_id = str(run["runId"])
    assert run["status"] == "queued"
    assert run["options"]["targetDatabaseUrlMasked"] == (
        "postgresql://u:***@localhost/db"
    )
    conflict = client.post("/api/v1/admin/storage/migration-runs", json={
        "targetDatabaseUrl": "postgresql://u:other@localhost/db",
    })
    assert conflict.status_code == 409, conflict.text
    listed = client.get("/api/v1/admin/storage/migration-runs")
    assert listed.status_code == 200, listed.text
    assert [item["runId"] for item in listed.json()["items"]] == [run_id]
    fetched = client.get(f"/api/v1/admin/storage/migration-runs/{run_id}")
    assert fetched.status_code == 200, fetched.text
    assert len(fetched.json()["steps"]) == 10
    cancelled = client.post(
        f"/api/v1/admin/storage/migration-runs/{run_id}/cancel"
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"
    trash = client.get("/api/v1/admin/storage/trash")
    assert trash.status_code == 200, trash.text
    assert trash.json()["items"] == []


def test_trash_purge_all_filters_and_clears(client: TestClient) -> None:
    settings = client.app.state.settings
    conn = m.connect(settings.db_path)
    try:
        now = 1_700_000_000
        conn.execute(
            "INSERT INTO storage_trash (trash_id, tenant_id, category, key,"
            " trash_key, store_kind, reason, size, created_at)"
            " VALUES ('tr_keep', 'default', 'attachments', 'keep.txt',"
            " 'default/attachments/tr_keep/keep.txt', 'local', 'migration_delete',"
            " 4, ?)",
            (now,),
        )
        for index in range(2):
            conn.execute(
                "INSERT INTO storage_trash (trash_id, tenant_id, category, key,"
                " trash_key, store_kind, reason, size, created_at)"
                " VALUES (?, 'default', 'workspace', ?, ?, 'local',"
                " 'migration_delete', 3, ?)",
                (
                    f"tr_ws_{index}", f"generated-{index}.txt",
                    f"default/workspace/tr_ws_{index}/generated-{index}.txt",
                    now,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    filtered = client.post("/api/v1/admin/storage/trash/purge-all", json={
        "category": "workspace",
        "search": "generated",
    })
    assert filtered.status_code == 200, filtered.text
    assert filtered.json()["purged"] == 2
    assert filtered.json()["failed"] == 0
    remaining = client.get("/api/v1/admin/storage/trash").json()["items"]
    assert [item["trashId"] for item in remaining] == ["tr_keep"]
    cleared = client.post("/api/v1/admin/storage/trash/purge-all", json={})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["purged"] == 1
    assert client.get("/api/v1/admin/storage/trash").json()["items"] == []


def test_write_barrier_blocks_api_mutations(client: TestClient) -> None:
    from polyopus.domains.storage import barrier

    settings = client.app.state.settings
    conn = m.connect(settings.db_path)
    try:
        barrier.open_barrier(
            conn, run_id="mr_api_barrier", tenant_id="default", reason="test",
        )
    finally:
        conn.close()
    blocked = client.post(
        "/api/v1/workspace/folder", json={"path": "blocked-during-barrier"},
    )
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error"]["details"]["reason"] == (
        "storage_migration_barrier"
    )
    conn = m.connect(settings.db_path)
    try:
        assert barrier.release_barrier(conn, run_id="mr_api_barrier") is True
    finally:
        conn.close()
    allowed = client.post(
        "/api/v1/workspace/folder", json={"path": "allowed-after-barrier"},
    )
    assert allowed.status_code == 201, allowed.text


def test_rollback_run_api_masks_source_and_queues(
    client: TestClient,
) -> None:
    settings = client.app.state.settings
    target = str(settings.resolved_db_path()) + ".rollback-target"
    started = client.post(
        "/api/v1/admin/storage/migration-runs/rollback",
        json={
            "sourceDatabaseUrl": "postgresql://u:rollbacksecret@localhost/db",
            "targetSqlitePath": target,
            "applySwitch": True,
            "categories": ["attachments", "workspace"],
        },
    )
    assert started.status_code == 202, started.text
    assert "rollbacksecret" not in started.text
    run = started.json()
    assert run["kind"] == "pg_to_sqlite"
    assert run["status"] == "queued"
    assert run["options"]["targetSqlitePath"] == target
    assert run["options"]["sourceDatabaseUrlMasked"] == (
        "postgresql://u:***@localhost/db"
    )
    assert len(run["steps"]) == 11
    cancelled = client.post(
        f"/api/v1/admin/storage/migration-runs/{run['runId']}/cancel"
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "cancelled"

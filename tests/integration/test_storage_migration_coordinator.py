"""Hot-migration primitives: outbox, barrier, trash, refs and coordinator."""

from __future__ import annotations

import hashlib
import io
import json
import time
from pathlib import Path
from typing import Any

import pytest

from polyopus.config import Settings
from polyopus.domains.conversations import attachments as attachments_svc
from polyopus.domains.plugins import package_storage
from polyopus.domains.storage import (
    barrier,
    coordinator,
    outbox,
    references,
    trash,
)
from polyopus.domains.storage import (
    migrate as storage_migrate,
)
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox
from polyopus.platform.storage import LocalBlobStorage

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class FakeMissing(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def _etag(self, key: str) -> str:
        return hashlib.md5(self.objects[key]).hexdigest()

    def get_paginator(self, name: str) -> FakeS3:
        assert name == "list_objects_v2"
        return self

    def paginate(self, *, Bucket: str, Prefix: str) -> list[dict[str, Any]]:
        del Bucket
        contents = [
            {"Key": key, "Size": len(value), "ETag": f'"{self._etag(key)}"'}
            for key, value in sorted(self.objects.items())
            if key.startswith(Prefix)
        ]
        return [{"Contents": contents}]

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        del Bucket
        if Key not in self.objects:
            raise FakeMissing("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        del Bucket
        if Key not in self.objects:
            raise FakeMissing("404")
        return {
            "ContentLength": len(self.objects[Key]),
            "ETag": f'"{self._etag(Key)}"',
        }

    def put_object(self, *, Bucket: str, Key: str, Body: Any) -> dict[str, Any]:
        del Bucket
        data = Body if isinstance(Body, bytes) else Body.read()
        self.objects[Key] = data
        return {"ETag": f'"{self._etag(Key)}"'}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        del Bucket
        self.objects.pop(Key, None)
        return {}


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[Any, Settings, FakeS3]:
    db = tmp_path / "source.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="pw")
    settings = Settings(
        env="dev",
        db_path=db,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="coord-secret",
        embedded_worker=False,
    )
    fake = FakeS3()
    monkeypatch.setattr(
        "polyopus.domains.storage.objects.build_client",
        lambda *args, **kwargs: fake,
    )
    now = int(time.time())
    secret_enc = secretbox.encrypt(
        "s3-secret", settings.secret_key, purpose="storage",
    )
    conn.execute(
        "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
        " config_json, secret_enc, status, is_default, created_at, updated_at)"
        " VALUES ('sb_coord', 'default', 'MinIO', 's3', ?, ?, 'active', 1,"
        " ?, ?)",
        (
            json.dumps({
                "endpoint": "https://s3.example.com",
                "bucket": "bucket",
                "prefix": "polyopus",
                "accessKeyId": "AKIA",
                "forcePathStyle": True,
            }),
            secret_enc, now, now,
        ),
    )
    conn.commit()
    return conn, settings, fake


def test_outbox_barrier_trash_drain_and_references(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, settings, fake = _setup(tmp_path, monkeypatch)
    data_dir = Path(settings.data_dir)
    workspace_dir = Path(settings.workspace_dir)

    # Barrier blocks attachment writes until released.
    barrier.open_barrier(
        conn, run_id="mr_barrier", tenant_id="default", reason="test",
    )
    with pytest.raises(AppError) as blocked:
        attachments_svc.create_attachment(
            conn,
            tenant_id="default",
            data=b"blocked",
            filename="blocked.txt",
            mime="text/plain",
            data_dir=data_dir,
            max_bytes=1000,
            settings=settings,
        )
    assert blocked.value.code == "CONFLICT"
    assert barrier.release_barrier(conn, run_id="mr_barrier") is True

    # Attachment / plugin writes append durable outbox events.
    local_attachments = LocalBlobStorage(data_dir / "attachments")
    created = attachments_svc.create_attachment(
        conn,
        tenant_id="default",
        data=b"hello-hot-migration",
        filename="hello.txt",
        mime="text/plain",
        data_dir=data_dir,
        max_bytes=1000,
        settings=settings,
        storage=local_attachments,
    )
    attachment_key = f"sha256/{created['sha256'][:2]}/{created['sha256'][2:4]}/{created['sha256']}"
    pending = outbox.list_pending(
        conn, tenant_id="default", categories=("attachments",),
    )
    assert any(item["key"] == attachment_key for item in pending)

    plugin_root = data_dir / "plugins" / "demo"
    plugin_root.mkdir(parents=True)
    (plugin_root / "manifest.json").write_text("{}", encoding="utf-8")
    package_storage.publish_plugin_package(
        conn,
        tenant_id="default",
        plugin_id="demo",
        plugins_dir=data_dir / "plugins",
        settings=settings,
    )
    assert fake.objects["polyopus/plugins/demo/manifest.json"] == b"{}"
    plugin_events = outbox.list_pending(
        conn, tenant_id="default", categories=("plugins",),
    )
    assert {item["key"] for item in plugin_events} == {"demo/manifest.json"}

    # Export + workspace local files and DB references.
    export_path = data_dir / "exports" / "default" / "dj1" / "export.jsonl"
    export_path.parent.mkdir(parents=True)
    export_path.write_bytes(b"{}\n")
    now = int(time.time())
    conn.execute(
        "INSERT INTO data_jobs (job_id, tenant_id, user_id, kind, scope_json,"
        " status, progress, storage_ref, created_at)"
        " VALUES ('dj1', 'default', 'u1', 'export', '{}', 'ready', 1, ?, ?)",
        (str(export_path), now),
    )
    outbox.record_change(
        conn, tenant_id="default", category="exports",
        key="default/dj1/export.jsonl", action="upsert", size=3,
    )
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, created_at,"
        " updated_at) VALUES ('default', 'th_ref', 'u1', ?, ?)",
        (now, now),
    )
    workspace_file = (
        workspace_dir / "tenants" / "default" / "users" / "u1"
        / "workspaces" / "default" / "notes.txt"
    )
    workspace_file.parent.mkdir(parents=True)
    workspace_file.write_bytes(b"notes")
    conn.execute(
        "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, turn_id,"
        " run_id, kind, ref, mime, size, sha256, created_at)"
        " VALUES ('ar_ref', 'default', 'th_ref', NULL, NULL, 'file',"
        " 'notes.txt', 'text/plain', 5, ?, ?)",
        (hashlib.sha256(b"notes").hexdigest(), now),
    )
    outbox.record_change(
        conn, tenant_id="default", category="workspace",
        key="tenants/default/users/u1/workspaces/default/notes.txt",
        action="upsert", size=5,
    )
    conn.commit()

    # Migration delete propagates into the trash instead of deleting physically.
    fake.objects["polyopus/attachments/extra.txt"] = b"old"
    migrated = storage_migrate.migrate_files(
        conn,
        tenant_id="default",
        settings=settings,
        direction="local_to_s3",
        categories=("attachments", "exports", "plugins", "workspace"),
        delete=True,
        client=fake,
    )
    assert migrated["ok"] is True, migrated
    assert "polyopus/attachments/extra.txt" not in fake.objects
    trash_rows = trash.list_trash(conn, tenant_id="default")
    assert any(item["key"] == "extra.txt" for item in trash_rows)
    extra_trash = next(
        item for item in trash_rows if item["key"] == "extra.txt"
    )
    restored = trash.restore_trash(
        conn,
        tenant_id="default",
        trash_id=str(extra_trash["trashId"]),
        settings=settings,
        client=fake,
    )
    assert restored["restoredAt"]
    assert fake.objects["polyopus/attachments/extra.txt"] == b"old"

    # Outbox drain applies late upserts/deletes and records trash tombstones.
    late = data_dir / "attachments" / "sha256" / "ee" / "ff" / "late"
    late.parent.mkdir(parents=True)
    late.write_bytes(b"late-file")
    outbox.record_change(
        conn, tenant_id="default", category="attachments",
        key="sha256/ee/ff/late", action="upsert", size=9,
    )
    fake.objects["polyopus/attachments/gone.txt"] = b"gone"
    outbox.record_change(
        conn, tenant_id="default", category="attachments",
        key="gone.txt", action="delete",
    )
    drained = storage_migrate.drain_outbox(
        conn,
        tenant_id="default",
        settings=settings,
        direction="local_to_s3",
        categories=("attachments", "exports", "plugins", "workspace"),
        client=fake,
        processed_by="mr_test",
    )
    assert drained["ok"] is True, drained
    assert fake.objects["polyopus/attachments/sha256/ee/ff/late"] == b"late-file"
    assert "polyopus/attachments/gone.txt" not in fake.objects
    assert any(
        item["key"] == "gone.txt"
        for item in trash.list_trash(conn, tenant_id="default")
    )
    assert outbox.pending_count(conn, tenant_id="default") == 0

    # DB file-reference validation verifies the migrated target store.
    report = references.validate_file_references(
        conn,
        tenant_id="default",
        settings=settings,
        direction="local_to_s3",
        client=fake,
    )
    assert report["ok"] is True, report
    assert report["checked"] >= 3
    fake.objects.pop(f"polyopus/attachments/{attachment_key}")
    broken = references.validate_file_references(
        conn,
        tenant_id="default",
        settings=settings,
        direction="local_to_s3",
        client=fake,
    )
    assert broken["ok"] is False
    assert any(
        item["category"] == "attachments" and item["key"] == attachment_key
        for item in broken["missing"]
    )
    conn.close()


def test_forward_migration_coordinator_runs_all_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn, settings, fake = _setup(tmp_path, monkeypatch)
    data_dir = Path(settings.data_dir)
    workspace_dir = Path(settings.workspace_dir)

    # Build a small realistic file + DB reference set on local disk.
    local_attachments = LocalBlobStorage(data_dir / "attachments")
    created = attachments_svc.create_attachment(
        conn,
        tenant_id="default",
        data=b"coordinator-attachment",
        filename="coord.txt",
        mime="text/plain",
        data_dir=data_dir,
        max_bytes=10_000,
        settings=settings,
        storage=local_attachments,
    )
    attachment_key = f"sha256/{created['sha256'][:2]}/{created['sha256'][2:4]}/{created['sha256']}"
    export_path = data_dir / "exports" / "default" / "dj_coord" / "export.jsonl"
    export_path.parent.mkdir(parents=True)
    export_path.write_bytes(b"{}\n")
    now = int(time.time())
    conn.execute(
        "INSERT INTO data_jobs (job_id, tenant_id, user_id, kind, scope_json,"
        " status, progress, storage_ref, created_at)"
        " VALUES ('dj_coord', 'default', 'u1', 'export', '{}', 'ready', 1,"
        " ?, ?)",
        (str(export_path), now),
    )
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, created_at,"
        " updated_at) VALUES ('default', 'th_coord', 'u1', ?, ?)",
        (now, now),
    )
    workspace_file = (
        workspace_dir / "tenants" / "default" / "users" / "u1"
        / "workspaces" / "default" / "notes.txt"
    )
    workspace_file.parent.mkdir(parents=True)
    workspace_file.write_bytes(b"coord-notes")
    conn.execute(
        "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, turn_id,"
        " run_id, kind, ref, mime, size, sha256, created_at)"
        " VALUES ('ar_coord', 'default', 'th_coord', NULL, NULL, 'file',"
        " 'notes.txt', 'text/plain', 11, ?, ?)",
        (hashlib.sha256(b"coord-notes").hexdigest(), now),
    )
    conn.commit()

    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({"custom": {"keep": True}}), encoding="utf-8",
    )
    target_db = tmp_path / "target.db"
    run = coordinator.create_forward_run(
        conn,
        tenant_id="default",
        user_id="admin",
        settings=settings,
        options={
            "targetDatabaseUrl": str(target_db),
            "applySwitch": True,
            "configPath": str(config_path),
            "fileDirection": "local_to_s3",
            "tables": [
                "tenants", "users", "threads", "attachments", "artifacts",
                "data_jobs",
            ],
        },
    )
    assert run["status"] == "queued"
    assert run["options"]["targetDatabaseUrlMasked"] == str(target_db)
    assert run["options"]["applySwitch"] is True
    with pytest.raises(AppError) as conflict:
        coordinator.create_forward_run(
            conn,
            tenant_id="default",
            user_id="admin",
            settings=settings,
            options={"targetDatabaseUrl": str(target_db)},
        )
    assert conflict.value.code == "CONFLICT"

    result = coordinator.run_forward_migration(
        conn, str(run["runId"]), settings,
    )
    assert result["status"] == "done", result
    assert all(step["status"] == "done" for step in result["steps"]), result["steps"]
    assert barrier.active_barrier(conn, tenant_id="default") is None
    assert outbox.pending_count(conn, tenant_id="default") == 0
    assert fake.objects[f"polyopus/attachments/{attachment_key}"] == (
        b"coordinator-attachment"
    )
    assert fake.objects[
        "polyopus/exports/default/dj_coord/export.jsonl"
    ] == b"{}\n"
    assert fake.objects[
        "polyopus/tenants/default/users/u1/workspaces/default/notes.txt"
    ] == b"coord-notes"

    # Config atomically switched to the target, preserving other sections.
    switched = json.loads(config_path.read_text(encoding="utf-8"))
    assert switched["custom"] == {"keep": True}
    assert switched["database"]["driver"] == "sqlite"
    assert switched["database"]["sqlite_path"] == str(target_db)

    # Shadow target received the DB rows and comparison passed.
    target_conn = m.connect(target_db)
    try:
        assert target_conn.execute(
            "SELECT count(*) FROM attachments WHERE attachment_id = ?",
            (created["attachmentId"],),
        ).fetchone()[0] == 1
        assert target_conn.execute(
            "SELECT count(*) FROM data_jobs WHERE job_id = 'dj_coord'",
        ).fetchone()[0] == 1
        assert target_conn.execute(
            "SELECT count(*) FROM artifacts WHERE artifact_id = 'ar_coord'",
        ).fetchone()[0] == 1
    finally:
        target_conn.close()
    conn.close()

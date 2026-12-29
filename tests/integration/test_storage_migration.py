"""Local file categories migrate to S3 and back with verification."""

from __future__ import annotations

import hashlib
import io
import json
import time
from pathlib import Path
from typing import Any

import pytest

from polyopus.config import Settings
from polyopus.domains.storage import migrate as storage_migrate
from polyopus.platform.db import migrator as m
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def _etag(self, key: str) -> str:
        return hashlib.md5(self.objects[key]).hexdigest()

    def get_paginator(self, name: str) -> FakeS3:
        assert name == "list_objects_v2"
        return self

    def paginate(self, *, Bucket: str, Prefix: str) -> list[dict[str, Any]]:
        contents = [
            {"Key": key, "Size": len(value), "ETag": f'"{self._etag(key)}"'}
            for key, value in sorted(self.objects.items())
            if key.startswith(Prefix)
        ]
        return [{"Contents": contents}]

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeMissing("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeMissing("404")
        return {"ContentLength": len(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: Any) -> dict[str, Any]:
        data = Body if isinstance(Body, bytes) else Body.read()
        self.objects[Key] = data
        return {"ETag": f'"{self._etag(Key)}"'}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.objects.pop(Key, None)
        return {}


class FakeMissing(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


def test_all_file_categories_round_trip(tmp_path: Path) -> None:
    db = tmp_path / "migration.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    settings = Settings(
        env="dev",
        db_path=db,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="migration-secret",
        embedded_worker=False,
    )
    data_dir = Path(settings.data_dir)
    workspace_dir = Path(settings.workspace_dir)
    files = {
        data_dir / "attachments" / "sha256" / "aa" / "bb" / "blob": b"attachment",
        data_dir / "exports" / "default" / "dj1" / "export.jsonl": b"{}\n",
        data_dir / "plugins" / "demo" / "ui" / "index.html": b"<h1>ui</h1>",
        workspace_dir / "tenants" / "default" / "users" / "u1"
        / "workspaces" / "default" / "notes.txt": b"workspace",
    }
    for path, body in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    now = int(time.time())
    secret_enc = secretbox.encrypt(
        "s3-secret", settings.secret_key, purpose="storage",
    )
    conn.execute(
        "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
        " config_json, secret_enc, status, is_default, created_at, updated_at)"
        " VALUES ('sb_migrate', 'default', 'MinIO', 's3', ?, ?, 'active', 1,"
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
    fake = FakeS3()
    result = storage_migrate.migrate_files(
        conn,
        tenant_id="default",
        settings=settings,
        direction="local_to_s3",
        delete=False,
        client=fake,
    )
    assert result["ok"] is True, result
    assert fake.objects["polyopus/attachments/sha256/aa/bb/blob"] == b"attachment"
    assert fake.objects["polyopus/exports/default/dj1/export.jsonl"] == b"{}\n"
    assert fake.objects["polyopus/plugins/demo/ui/index.html"] == b"<h1>ui</h1>"
    assert (
        fake.objects[
            "polyopus/tenants/default/users/u1/workspaces/default/notes.txt"
        ]
        == b"workspace"
    )

    # Reverse: remove local copies, then materialize everything from S3.
    for path in files:
        if path.exists():
            path.unlink()
    restored = storage_migrate.migrate_files(
        conn,
        tenant_id="default",
        settings=settings,
        direction="s3_to_local",
        delete=False,
        client=fake,
    )
    assert restored["ok"] is True, restored
    for category, info in restored["categories"].items():
        assert info["sync"].copied == 1, (category, info["sync"])
    for path, body in files.items():
        assert path.read_bytes() == body
    conn.close()


def test_migration_job_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = tmp_path / "jobs.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    settings = Settings(
        env="dev",
        db_path=db,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="migration-secret",
        embedded_worker=False,
    )
    attachment = (
        Path(settings.data_dir) / "attachments" / "sha256" / "aa" / "bb" / "blob"
    )
    attachment.parent.mkdir(parents=True, exist_ok=True)
    attachment.write_bytes(b"attachment")
    # Without an S3 default the API refuses to enqueue.
    with pytest.raises(AppError) as missing:
        storage_migrate.start_migration_job(
            conn, tenant_id="default", user_id="u1", settings=settings,
            direction="local_to_s3",
        )
    assert missing.value.code == "STORAGE_BACKEND_UNAVAILABLE"

    now = int(time.time())
    secret_enc = secretbox.encrypt(
        "s3-secret", settings.secret_key, purpose="storage",
    )
    conn.execute(
        "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
        " config_json, secret_enc, status, is_default, created_at, updated_at)"
        " VALUES ('sb_job', 'default', 'MinIO', 's3', ?, ?, 'active', 0,"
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
    job = storage_migrate.start_migration_job(
        conn, tenant_id="default", user_id="u1", settings=settings,
        direction="local_to_s3", categories=["attachments"],
    )
    assert job["status"] == "pending"
    assert job["direction"] == "local_to_s3"
    with pytest.raises(AppError) as conflict:
        storage_migrate.start_migration_job(
            conn, tenant_id="default", user_id="u1", settings=settings,
            direction="local_to_s3", categories=["attachments"],
        )
    assert conflict.value.code == "CONFLICT"

    fake = FakeS3()

    def fake_target(
        _conn: Any, *, tenant_id: str, settings: Settings,
        category: str, client: Any | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        del tenant_id, settings, client
        from polyopus.platform.storage import S3BlobStorage

        prefix = storage_migrate._s3_prefix(category, "polyopus")
        return S3BlobStorage(
            client=fake, bucket="bucket", prefix=prefix,
            cache_root=tmp_path / "cache" / category, backend_id="sb_job",
        ), {"backendId": "sb_job", "bucket": "bucket", "prefix": prefix}

    monkeypatch.setattr(storage_migrate, "_s3_target", fake_target)
    import polyopus.config as config_module
    from polyopus.workers import jobs_loop

    monkeypatch.setattr(config_module, "load_settings", lambda: settings)
    stats = jobs_loop.process_once(
        conn, queues=("storage.migrate",), adopt=False, max_jobs=1,
    )
    assert stats["done"] == 1, stats
    done = storage_migrate.get_migration_job(
        conn, tenant_id="default", job_id=str(job["jobId"]),
    )
    assert done["status"] == "done"
    assert done["progress"]["percent"] == 100.0
    assert done["summary"]["ok"] is True
    assert done["summary"]["categories"]["attachments"]["copied"] == 1
    assert (
        fake.objects["polyopus/attachments/sha256/aa/bb/blob"] == b"attachment"
    )
    listed = storage_migrate.list_migration_jobs(
        conn, tenant_id="default",
    )
    assert [item["jobId"] for item in listed] == [job["jobId"]]

    # Current default is local, so S3 -> local cannot be selected.
    with pytest.raises(AppError) as reverse_blocked:
        storage_migrate.start_migration_job(
            conn, tenant_id="default", user_id="u1", settings=settings,
            direction="s3_to_local", categories=["attachments"], dry_run=True,
        )
    assert reverse_blocked.value.code == "CONFLICT"
    assert reverse_blocked.value.details["reason"] == "direction_unavailable"

    conn.execute(
        "UPDATE storage_backends SET is_default = 1 WHERE backend_id = 'sb_job'",
    )
    conn.commit()
    # Current default is now S3, so local -> S3 is blocked instead.
    with pytest.raises(AppError) as forward_blocked:
        storage_migrate.start_migration_job(
            conn, tenant_id="default", user_id="u1", settings=settings,
            direction="local_to_s3", categories=["attachments"], dry_run=True,
        )
    assert forward_blocked.value.code == "CONFLICT"
    pending = storage_migrate.start_migration_job(
        conn, tenant_id="default", user_id="u1", settings=settings,
        direction="s3_to_local", categories=["attachments"], dry_run=True,
    )
    cancelled = storage_migrate.cancel_migration_job(
        conn, tenant_id="default", job_id=str(pending["jobId"]),
    )
    assert cancelled["status"] == "cancelled"
    conn.close()

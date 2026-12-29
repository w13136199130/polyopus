"""Real PostgreSQL forward-coordinator integration test (KV2-02)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import time
import urllib.parse
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from polyopus.config import Settings, read_config_database_url
from polyopus.domains.conversations import attachments as attachments_svc
from polyopus.domains.storage import barrier, coordinator, outbox
from polyopus.platform.db import migrator as m
from polyopus.platform.db.connection import open_connection
from polyopus.platform.db.seed import ensure_admin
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


@pytest.fixture()
def isolated_pg_dsn() -> Iterator[str]:
    base = os.environ.get("POLY_TEST_PG_DSN", "").strip()
    if not base:
        pytest.skip("POLY_TEST_PG_DSN is not configured")
    psycopg = pytest.importorskip("psycopg")
    name = "polyopus_coord_" + uuid.uuid4().hex[:10]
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


def test_forward_coordinator_against_real_postgresql(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_pg_dsn: str,
) -> None:
    db = tmp_path / "source.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="pw")
    settings = Settings(
        env="dev",
        db_path=db,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="pg-coord-secret",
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
        " VALUES ('sb_pg_coord', 'default', 'MinIO', 's3', ?, ?, 'active', 1,"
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
    created = attachments_svc.create_attachment(
        conn,
        tenant_id="default",
        data=b"pg-coordinator-attachment",
        filename="coord.txt",
        mime="text/plain",
        data_dir=Path(settings.data_dir),
        max_bytes=10_000,
        settings=settings,
        storage=LocalBlobStorage(Path(settings.data_dir) / "attachments"),
    )
    attachment_key = (
        f"sha256/{created['sha256'][:2]}/{created['sha256'][2:4]}"
        f"/{created['sha256']}"
    )
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, created_at,"
        " updated_at) VALUES ('default', 'th_pg_coord', 'u1', ?, ?)",
        (now, now),
    )
    workspace_file = (
        Path(settings.workspace_dir) / "tenants" / "default" / "users" / "u1"
        / "workspaces" / "default" / "notes.txt"
    )
    workspace_file.parent.mkdir(parents=True)
    workspace_file.write_bytes(b"postgres-notes")
    conn.execute(
        "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, turn_id,"
        " run_id, kind, ref, mime, size, sha256, created_at)"
        " VALUES ('ar_pg_coord', 'default', 'th_pg_coord', NULL, NULL,"
        " 'file', 'notes.txt', 'text/plain', 13, ?, ?)",
        (hashlib.sha256(b"postgres-notes").hexdigest(), now),
    )
    conn.commit()
    config_path = tmp_path / "config.json"
    run = coordinator.create_forward_run(
        conn,
        tenant_id="default",
        user_id="admin",
        settings=settings,
        options={
            "targetDatabaseUrl": isolated_pg_dsn,
            "applySwitch": True,
            "configPath": str(config_path),
            "fileDirection": "local_to_s3",
            "categories": ["attachments", "workspace"],
            "tables": [
                "tenants", "users", "threads", "attachments", "artifacts",
            ],
        },
    )
    result = coordinator.run_forward_migration(
        conn, str(run["runId"]), settings,
    )
    assert result["status"] == "done", result
    assert all(step["status"] == "done" for step in result["steps"])
    assert barrier.any_active_barrier(conn) is None
    assert outbox.pending_count(conn, tenant_id="default") == 0
    assert fake.objects[f"polyopus/attachments/{attachment_key}"] == (
        b"pg-coordinator-attachment"
    )
    switched = json.loads(config_path.read_text(encoding="utf-8"))
    assert switched["database"]["driver"] == "postgresql"
    assert switched["database"]["url"] != isolated_pg_dsn
    assert "url_enc" in switched["database"]
    assert read_config_database_url(switched, settings.secret_key) == isolated_pg_dsn

    pg = open_connection(isolated_pg_dsn)
    try:
        assert pg.execute(
            "SELECT count(*) FROM attachments WHERE attachment_id = ?",
            (created["attachmentId"],),
        ).fetchone()[0] == 1
        assert pg.execute(
            "SELECT count(*) FROM artifacts WHERE artifact_id = 'ar_pg_coord'",
        ).fetchone()[0] == 1
        marker = pg.execute(
            "SELECT switch_id, state FROM migration_commit_markers"
            " WHERE run_id = ?",
            (str(run["runId"]),),
        ).fetchone()
        assert marker is not None
        assert str(marker["state"]) == "committed"
        versions = pg.execute("SELECT COUNT(*) FROM schema_migrations")
        assert int(versions.fetchone()[0]) == len(
            m.discover(MIGRATIONS, dialect="postgresql"),
        )
    finally:
        pg.close()
    conn.close()


def test_full_table_forward_coordinator_closes_target_runtime_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_pg_dsn: str,
) -> None:
    db = tmp_path / "full-source.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password="pw")
    settings = Settings(
        env="dev",
        db_path=db,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="pg-full-coord-secret",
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
        " VALUES ('sb_full_s3', 'default', 'MinIO', 's3', ?, ?, 'active', 1,"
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
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, created_at,"
        " updated_at) VALUES ('default', 'th_seq_source', 'u1', ?, ?)",
        (now, now),
    )
    conn.commit()
    config_path = tmp_path / "config.json"
    run = coordinator.create_forward_run(
        conn,
        tenant_id="default",
        user_id="admin",
        settings=settings,
        options={
            "targetDatabaseUrl": isolated_pg_dsn,
            "applySwitch": True,
            "configPath": str(config_path),
            "fileDirection": "local_to_s3",
            "categories": ["attachments"],
        },
    )
    result = coordinator.run_forward_migration(
        conn, str(run["runId"]), settings,
    )
    assert result["status"] == "done", result
    assert all(step["status"] == "done" for step in result["steps"])
    pg = open_connection(isolated_pg_dsn)
    try:
        target_run = pg.execute(
            "SELECT status FROM migration_runs WHERE run_id = ?",
            (str(run["runId"]),),
        ).fetchone()
        assert target_run is not None
        assert str(target_run["status"]) == "done"
        open_barriers = pg.execute(
            "SELECT COUNT(*) AS count FROM migration_barriers"
            " WHERE status IN ('pausing', 'open')",
        ).fetchone()
        assert int(open_barriers["count"]) == 0
        target_job = pg.execute(
            "SELECT status, lease_owner FROM jobs WHERE job_id = ?",
            (str(run["jobId"]),),
        ).fetchone()
        assert target_job is not None
        assert str(target_job["status"]) == "done"
        assert target_job["lease_owner"] is None
        assert int(pg.execute(
            "SELECT COUNT(*) AS count FROM worker_leases",
        ).fetchone()["count"]) == 0
        # Identity/serial sequences must advance past explicitly copied ids.
        pg.execute(
            "INSERT INTO threads (tenant_id, thread_id, owner_id, created_at,"
            " updated_at) VALUES (?, ?, ?, ?, ?)",
            ("default", "th_seq_after", "u1", now, now),
        )
        inserted = pg.execute(
            "SELECT id FROM threads WHERE thread_id = ?",
            ("th_seq_after",),
        ).fetchone()
        assert inserted is not None
        assert int(inserted["id"]) > 1
    finally:
        pg.close()
    conn.close()

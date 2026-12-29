"""Real PostgreSQL + S3 -> SQLite + local rollback integration test."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sqlite3
import time
import urllib.parse
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from polyopus.config import Settings, read_config_database_url
from polyopus.domains.conversations import attachments as attachments_svc
from polyopus.domains.storage import barrier, coordinator, outbox, rollback
from polyopus.platform.db import migrator as m
from polyopus.platform.db.connection import open_connection
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.security import secretbox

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
    name = "polyopus_rollback_" + uuid.uuid4().hex[:10]
    try:
        admin = psycopg.connect(base, autocommit=True)
        admin.execute(f'CREATE DATABASE "{name}"')
    except Exception as exc:  # noqa: BLE001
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


def test_pg_s3_to_sqlite_local_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_pg_dsn: str,
) -> None:
    fake = FakeS3()
    monkeypatch.setattr(
        "polyopus.domains.storage.objects.build_client",
        lambda *args, **kwargs: fake,
    )
    target_sqlite = tmp_path / "old-polyopus.db"
    old = sqlite3.connect(str(target_sqlite))
    old.execute("CREATE TABLE old_sentinel (id INTEGER PRIMARY KEY, note TEXT)")
    old.execute("INSERT INTO old_sentinel (note) VALUES ('pre-rollback')")
    old.commit()
    old.close()
    settings = Settings(
        env="dev",
        db_driver="postgresql",
        database_url=isolated_pg_dsn,
        db_path=target_sqlite,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="rollback-secret",
        embedded_worker=False,
    )
    conn = open_connection(isolated_pg_dsn)
    try:
        m.apply(conn, m.discover(MIGRATIONS, dialect="postgresql"))
        ensure_admin(conn, password="pw")
        now = int(time.time())
        secret_enc = secretbox.encrypt(
            "s3-secret", settings.secret_key, purpose="storage",
        )
        conn.execute(
            "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
            " config_json, secret_enc, status, is_default, created_at,"
            " updated_at)"
            " VALUES ('sb_rb', 'default', 'Shared MinIO', 's3', ?, ?,"
            " 'active', 1, ?, ?)",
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
            " updated_at) VALUES ('default', 'th_rb', 'u1', ?, ?)",
            (now, now),
        )
        conn.commit()
        attachment_payload = b"rollback-attachment"
        created = attachments_svc.create_attachment(
            conn,
            tenant_id="default",
            data=attachment_payload,
            filename="rb.txt",
            mime="text/plain",
            data_dir=tmp_path / "data",
            max_bytes=10_000,
            settings=settings,
        )
        attachment_key = (
            f"sha256/{created['sha256'][:2]}/{created['sha256'][2:4]}"
            f"/{created['sha256']}"
        )
        # Remove the write-through cache so the rollback really restores from S3.
        cached_attachment = (
            tmp_path / "data" / "attachments" / attachment_key
        )
        cached_attachment.unlink(missing_ok=True)

        workspace_key = (
            "tenants/default/users/u1/workspaces/default/notes.txt"
        )
        fake.objects[f"polyopus/{workspace_key}"] = b"workspace-from-s3"
        conn.execute(
            "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, turn_id,"
            " run_id, kind, ref, mime, size, sha256, created_at)"
            " VALUES ('ar_rb', 'default', 'th_rb', NULL, NULL, 'file',"
            " 'notes.txt', 'text/plain', 17, ?, ?)",
            (hashlib.sha256(b"workspace-from-s3").hexdigest(), now),
        )
        export_key = "default/dj_rb/export.jsonl"
        fake.objects[f"polyopus/exports/{export_key}"] = b"{}\n"
        conn.execute(
            "INSERT INTO data_jobs (job_id, tenant_id, user_id, kind,"
            " scope_json, status, progress, storage_ref, created_at)"
            " VALUES ('dj_rb', 'default', 'u1', 'export', '{}', 'ready', 1,"
            " ?, ?)",
            (
                f"s3://bucket/polyopus/exports/{export_key}",
                now,
            ),
        )
        conn.commit()
        config_path = tmp_path / "rollback-config.json"
        config_path.write_text(json.dumps({
            "custom": {"preserve": True},
            "database": {
                "driver": "postgresql",
                "url": isolated_pg_dsn,
                "sqlite_path": str(target_sqlite),
            },
        }), encoding="utf-8")
        run = rollback.create_rollback_run(
            conn,
            tenant_id="default",
            user_id="admin",
            settings=settings,
            options={
                "sourceDatabaseUrl": isolated_pg_dsn,
                "targetSqlitePath": str(target_sqlite),
                "applySwitch": True,
                "configPath": str(config_path),
                "categories": ["attachments", "exports", "workspace"],
            },
        )
        assert run["kind"] == "pg_to_sqlite"
        assert run["status"] == "queued"
        assert run["options"]["targetSqlitePath"] == str(target_sqlite)
        assert "rollback-secret" not in str(run)
        result = rollback.run_rollback_migration(
            conn, str(run["runId"]), settings,
        )
        assert result["status"] == "done", result
        assert all(step["status"] == "done" for step in result["steps"]), (
            result["steps"]
        )
        assert len(result["steps"]) == 11
        assert barrier.any_active_barrier(conn) is None
        assert outbox.pending_count(conn, tenant_id="default") == 0

        # Files restored into the local default directories.
        assert (tmp_path / "data" / "attachments" / attachment_key).read_bytes() == (
            attachment_payload
        )
        assert (tmp_path / "workspace" / workspace_key).read_bytes() == (
            b"workspace-from-s3"
        )
        assert (
            tmp_path / "data" / "exports" / export_key
        ).read_bytes() == b"{}\n"

        # Old SQLite file kept as backup; target replaced by the PG snapshot.
        backup = Path(result["summary"]["cutover"]["backupPath"])
        assert backup.is_file()
        backup_conn = sqlite3.connect(str(backup))
        try:
            assert backup_conn.execute(
                "SELECT note FROM old_sentinel",
            ).fetchone()[0] == "pre-rollback"
        finally:
            backup_conn.close()
        target = m.connect(target_sqlite)
        try:
            assert target.execute(
                "SELECT count(*) FROM attachments WHERE attachment_id = ?",
                (created["attachmentId"],),
            ).fetchone()[0] == 1
            assert target.execute(
                "SELECT count(*) FROM artifacts WHERE artifact_id = 'ar_rb'",
            ).fetchone()[0] == 1
            marker = target.execute(
                "SELECT state, switch_id FROM migration_commit_markers"
                " WHERE run_id = ?",
                (str(run["runId"]),),
            ).fetchone()
            assert marker is not None
            assert str(marker["state"]) == "rolled_back"
        finally:
            target.close()
        switched = json.loads(config_path.read_text(encoding="utf-8"))
        assert switched["custom"] == {"preserve": True}
        assert switched["database"]["driver"] == "sqlite"
        assert switched["database"]["sqlite_path"] == str(target_sqlite)
        assert switched["database"]["url"] != isolated_pg_dsn
        assert read_config_database_url(switched, settings.secret_key) == (
            isolated_pg_dsn
        )
        pg_marker = conn.execute(
            "SELECT state, switch_id FROM migration_commit_markers"
            " WHERE run_id = ?",
            (str(run["runId"]),),
        ).fetchone()
        assert pg_marker is not None
        assert str(pg_marker["state"]) == "rolled_back"

        # Crash recovery with the rollback marker repairs config back to SQLite.
        config_path.write_text(json.dumps({
            "database": {
                "driver": "postgresql",
                "url": isolated_pg_dsn,
                "sqlite_path": str(target_sqlite),
            },
        }), encoding="utf-8")
        barrier.start_barrier(
            conn, run_id=str(run["runId"]), tenant_id="default",
            reason="simulated rollback crash",
        )
        conn.execute(
            "UPDATE migration_runs SET status = 'running' WHERE run_id = ?",
            (str(run["runId"]),),
        )
        conn.execute(
            "UPDATE jobs SET status = 'running', lease_owner = 'crashed',"
            " lease_until = ? WHERE job_id = ?",
            (now - 1, str(run["jobId"])),
        )
        conn.commit()
        recovered = coordinator.recover_migration_state(conn, settings)
        assert any(
            item["runId"] == str(run["runId"])
            for item in recovered["repairedConfigs"]
        )
        assert barrier.any_active_barrier(conn) is None
        repaired_config = json.loads(config_path.read_text(encoding="utf-8"))
        assert repaired_config["database"]["driver"] == "sqlite"
        assert repaired_config["database"]["sqlite_path"] == str(target_sqlite)
    finally:
        conn.close()

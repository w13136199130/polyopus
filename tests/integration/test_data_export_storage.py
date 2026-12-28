"""Data export files can use the shared BlobStorage abstraction (S3 path)."""

from __future__ import annotations

import hashlib
import io
import json
import time
from pathlib import Path
from typing import Any

from polyopus.config import load_settings
from polyopus.domains.data_jobs import service as data_jobs
from polyopus.platform.db import migrator as m
from polyopus.platform.security import secretbox

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: Any) -> dict[str, Any]:
        self.objects[Key] = Body if isinstance(Body, bytes) else Body.read()
        return {"ETag": hashlib.md5(self.objects[Key]).hexdigest()}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeMissing("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeMissing("404")
        return {"ContentLength": len(self.objects[Key])}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.objects.pop(Key, None)
        return {}


class FakeMissing(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


def test_export_runs_against_default_s3_backend(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    db = tmp_path / "exports.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    settings = load_settings()
    tenant = "tenant_export_s3"
    now = int(time.time())
    secret_enc = secretbox.encrypt(
        "s3-secret-key", settings.secret_key, purpose="storage",
    )
    conn.execute(
        "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
        " config_json, secret_enc, status, is_default, created_at, updated_at)"
        " VALUES (?, ?, ?, 's3', ?, ?, 'active', 1, ?, ?)",
        (
            "sb_export_s3", tenant, "S3",
            json.dumps({
                "endpoint": "https://s3.example.com",
                "region": "us-east-1",
                "bucket": "bucket",
                "prefix": "polyopus",
                "accessKeyId": "AKIA",
                "forcePathStyle": True,
            }),
            secret_enc, now, now,
        ),
    )
    conn.commit()
    client = FakeS3()
    monkeypatch.setattr(
        "polyopus.domains.storage.objects.build_client",
        lambda *_args, **_kwargs: client,
    )
    created = data_jobs.create_export(
        conn, tenant_id=tenant, user_id="u_export", fmt="jsonl",
    )
    data_jobs.run_pending(conn, tmp_path / "data")
    job = data_jobs.get_job(
        conn, tenant_id=tenant, job_id=str(created["jobId"]), user_id="u_export",
    )
    ref = str(job["storageRef"])
    assert ref.startswith("s3://bucket/polyopus/exports/")
    assert any(key.endswith("/export.jsonl") for key in client.objects)
    materialized = data_jobs.download_path(
        conn, tenant_id=tenant, job_id=str(created["jobId"]),
        user_id="u_export", data_dir=tmp_path / "data",
        settings=settings,
    )
    assert materialized.is_file()
    assert "user" in materialized.read_text(encoding="utf-8")
    conn.close()

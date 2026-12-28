"""Artifacts written on one instance are readable by another via shared S3."""

from __future__ import annotations

import hashlib
import io
import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

from polyopus.config import Settings
from polyopus.domains.conversations import service as conversations
from polyopus.domains.storage import scope as storage_scope
from polyopus.kernel.tools.artifact_read import artifact_read as read_artifact
from polyopus.platform.db import migrator as m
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
        return {"Body": io.BytesIO(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: Any) -> dict[str, Any]:
        data = Body.read() if hasattr(Body, "read") else bytes(Body)
        self.objects[Key] = data
        return {"ETag": f'"{self._etag(Key)}"'}

    def delete_objects(self, *, Bucket: str, Delete: dict[str, Any]) -> None:
        for item in Delete["Objects"]:
            self.objects.pop(str(item["Key"]), None)

    def copy_object(
        self, *, Bucket: str, CopySource: dict[str, str], Key: str,
    ) -> None:
        self.objects[Key] = self.objects[CopySource["Key"]]


def _settings(db: Path, data_dir: Path) -> Settings:
    return Settings(
        db_path=db,
        data_dir=data_dir,
        workspace_dir=data_dir / "workspace",
        secret_key="artifact-secret",
        embedded_worker=False,
    )


def test_artifact_written_on_instance_a_reads_on_instance_b(tmp_path: Path) -> None:
    db = tmp_path / "artifacts.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    settings_a = _settings(db, tmp_path / "instance-a")
    settings_b = _settings(db, tmp_path / "instance-b")
    now = int(time.time())
    secret_enc = secretbox.encrypt(
        "s3-secret", settings_a.secret_key, purpose="storage",
    )
    conn.execute(
        "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
        " config_json, secret_enc, status, is_default, created_at, updated_at)"
        " VALUES ('sb_shared', 'default', 'Shared S3', 's3', ?, ?, 'active', 1,"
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
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u1", title="shared artifacts",
    )
    conn.commit()
    fake = FakeS3()
    with patch(
        "polyopus.domains.storage.objects.build_client",
        return_value=fake,
    ):
        scope_a = storage_scope.scope_for_thread(
            conn, settings=settings_a, tenant_id="default",
            thread_id=thread.thread_id, base=settings_a.workspace_dir,
        )
        artifact_rel = "tool_outputs/thread/ar_remote.txt"
        artifact_file = scope_a.path / artifact_rel
        artifact_file.parent.mkdir(parents=True, exist_ok=True)
        artifact_file.write_text("cross-instance artifact body", encoding="utf-8")
        conn.execute(
            "INSERT INTO artifacts (artifact_id, tenant_id, thread_id, kind,"
            " ref, mime, size, sha256, created_at)"
            " VALUES ('ar_remote', 'default', ?, 'report', ?, 'text/plain', ?,"
            " ?, ?)",
            (
                thread.thread_id, artifact_rel,
                artifact_file.stat().st_size,
                hashlib.sha256(artifact_file.read_bytes()).hexdigest(), now,
            ),
        )
        conn.commit()
        storage_scope.sync_path_for_thread(
            conn, settings=settings_a, tenant_id="default",
            thread_id=thread.thread_id, rel=artifact_rel,
        )
        assert any(
            key.endswith("/tool_outputs/thread/ar_remote.txt")
            for key in fake.objects
        )

        # Instance B has a fresh local cache but the same shared bucket.
        scope_b = storage_scope.scope_for_thread(
            conn, settings=settings_b, tenant_id="default",
            thread_id=thread.thread_id, base=settings_b.workspace_dir,
        )
        scope_b.ensure_ready(force=True)
        result = read_artifact(
            scope_b.path, conn=conn, tenant_id="default",
            artifact_id="ar_remote", offset=0, limit=1000,
        )
        assert result.ok
        assert result.output["content"] == "cross-instance artifact body"
    conn.close()

"""Default S3 workspace backend applies to threads without an expert binding."""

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


def test_unbound_thread_uses_default_s3_workspace(tmp_path: Path) -> None:
    db = tmp_path / "default-s3.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    settings = Settings(
        db_path=db,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="workspace-secret",
        embedded_worker=False,
    )
    now = int(time.time())
    secret_enc = secretbox.encrypt(
        "s3-secret", settings.secret_key, purpose="storage",
    )
    conn.execute(
        "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
        " config_json, secret_enc, status, is_default, created_at, updated_at)"
        " VALUES ('sb_default_s3', 'default', 'S3 Default', 's3', ?, ?,"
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
    conn.commit()
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u1", title="default s3",
    )
    fake = FakeS3()
    with patch(
        "polyopus.domains.storage.objects.build_client",
        return_value=fake,
    ):
        scope = storage_scope.scope_for_thread(
            conn, settings=settings, tenant_id="default",
            thread_id=thread.thread_id, base=tmp_path / "base",
        )
        assert scope.kind == "s3"
        assert str(scope.remote_root or "").startswith("s3://bucket/polyopus/")
        target = scope.path / "notes" / "a.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("default-s3", encoding="utf-8")
        storage_scope.sync_path_for_thread(
            conn, settings=settings, tenant_id="default",
            thread_id=thread.thread_id, rel="notes/a.txt",
        )
    key = (
        "polyopus/tenants/default/users/u1/workspaces/default/notes/a.txt"
    )
    assert fake.objects[key] == b"default-s3"
    conn.close()

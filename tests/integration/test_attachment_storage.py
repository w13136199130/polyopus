"""Attachment CAS can use the shared BlobStorage abstraction (S3 path)."""

from __future__ import annotations

import hashlib
import io
import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

from polyopus.config import Settings
from polyopus.domains.conversations import attachments
from polyopus.domains.conversations import service as conversations
from polyopus.platform.db import migrator as m
from polyopus.platform.security import secretbox
from polyopus.platform.storage import S3BlobStorage

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: Any) -> dict[str, Any]:
        self.objects[Key] = Body if isinstance(Body, bytes) else Body.read()
        return {"ETag": hashlib.md5(self.objects[Key]).hexdigest()}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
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


def test_attachment_uses_s3_blob_storage_and_local_cache(tmp_path: Path) -> None:
    db = tmp_path / "attachments.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    thread = conversations.create_thread(
        conn, tenant_id="default", owner_id="u", title="storage",
    )
    data_dir = tmp_path / "data"
    client = FakeS3()
    store = S3BlobStorage(
        client=client,
        bucket="bucket",
        prefix="attachments",
        cache_root=data_dir / "attachments",
        backend_id="sb_test",
    )
    payload = b"shared attachment bytes"
    created = attachments.create_attachment(
        conn,
        tenant_id="default",
        data=payload,
        filename="note.txt",
        mime="text/plain",
        thread_id=thread.thread_id,
        data_dir=data_dir,
        max_bytes=1024,
        storage=store,
    )
    sha = hashlib.sha256(payload).hexdigest()
    remote_key = f"attachments/sha256/{sha[:2]}/{sha[2:4]}/{sha}"
    assert client.objects[remote_key] == payload
    cache = data_dir / "attachments" / "sha256" / sha[:2] / sha[2:4] / sha
    assert cache.read_bytes() == payload

    cache.unlink()
    row = attachments.get_row(
        conn, tenant_id="default", attachment_id=str(created["id"]),
    )
    materialized = attachments.download_path(
        conn, row, data_dir=data_dir, storage=store,
    )
    assert materialized.read_bytes() == payload
    conn.close()


def test_attachment_resolves_default_s3_backend(tmp_path: Path) -> None:
    db = tmp_path / "attachments-s3.db"
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    tenant = "tenant_s3"
    now = int(time.time())
    settings = Settings(secret_key="s3-settings-secret")
    secret_enc = secretbox.encrypt(
        "s3-secret-key", settings.secret_key, purpose="storage",
    )
    conn.execute(
        "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
        " config_json, secret_enc, status, is_default, created_at, updated_at)"
        " VALUES (?, ?, ?, 's3', ?, ?, 'active', 1, ?, ?)",
        (
            "sb_s3", tenant, "S3",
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
    with patch(
        "polyopus.domains.storage.objects.build_client",
        return_value=client,
    ):
        store = attachments._storage_for(
            conn, tenant_id=tenant, data_dir=tmp_path / "data",
            settings=settings,
        )
    assert isinstance(store, S3BlobStorage)
    assert store.kind == "s3"
    assert store.prefix == "polyopus/attachments"
    assert store.bucket == "bucket"
    conn.close()

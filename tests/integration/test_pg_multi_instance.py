"""Two PolyOpus instances sharing PostgreSQL + object storage."""

from __future__ import annotations

import base64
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
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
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
    name = "polyopus_multi_" + uuid.uuid4().hex[:10]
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


def _settings(tmp_path: Path, dsn: str, name: str) -> Settings:
    return Settings(
        env="dev",
        db_driver="postgresql",
        database_url=dsn,
        db_path=tmp_path / f"{name}.sqlite",
        data_dir=tmp_path / f"data-{name}",
        workspace_dir=tmp_path / f"workspace-{name}",
        secret_key="multi-instance-secret",
        embedded_worker=False,
    )


def test_two_instances_share_pg_rows_and_s3_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_pg_dsn: str,
) -> None:
    fake = FakeS3()
    monkeypatch.setattr(
        "polyopus.domains.storage.objects.build_client",
        lambda *args, **kwargs: fake,
    )
    seed = open_connection(isolated_pg_dsn)
    try:
        m.apply(seed, m.discover(MIGRATIONS, dialect="postgresql"))
        ensure_admin(seed, password="multi-pw")
        now = int(time.time())
        secret_enc = secretbox.encrypt(
            "s3-secret", "multi-instance-secret", purpose="storage",
        )
        seed.execute(
            "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
            " config_json, secret_enc, status, is_default, created_at,"
            " updated_at)"
            " VALUES ('sb_multi', 'default', 'Shared MinIO', 's3', ?, ?,"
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
        seed.commit()
    finally:
        seed.close()

    settings_a = _settings(tmp_path, isolated_pg_dsn, "a")
    settings_b = _settings(tmp_path, isolated_pg_dsn, "b")
    with (
        TestClient(create_app(settings_a)) as client_a,
        TestClient(create_app(settings_b)) as client_b,
    ):
        login = client_a.post("/api/v1/auth/login", json={
            "username": "admin", "password": "multi-pw",
        })
        assert login.status_code == 200, login.text
        token = str(login.json()["accessToken"])
        headers = {"Authorization": f"Bearer {token}"}

        # Shared PG session token also works on the second instance.
        me = client_b.get("/api/v1/auth/me", headers=headers)
        assert me.status_code == 200, me.text
        assert me.json()["user"]["username"] == "admin"

        # Attachment written by instance A is readable from instance B via S3.
        payload = b"cross-instance-attachment"
        uploaded = client_a.post(
            "/api/v1/attachments",
            headers=headers,
            json={
                "name": "cross.txt",
                "mime": "text/plain",
                "contentBase64": base64.b64encode(payload).decode("ascii"),
            },
        )
        assert uploaded.status_code in (200, 201), uploaded.text
        attachment_id = str(uploaded.json()["attachmentId"])
        downloaded = client_b.get(
            f"/api/v1/attachments/{attachment_id}", headers=headers,
        )
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content == payload

        # Workspace write by A is readable from B's independent local cache.
        wrote = client_a.put(
            "/api/v1/workspace/file",
            headers=headers,
            json={
                "scope": "user",
                "path": "outputs/shared.txt",
                "content": "written-by-instance-a",
            },
        )
        assert wrote.status_code == 200, wrote.text
        read = client_b.get(
            "/api/v1/workspace/file",
            headers=headers,
            params={"scope": "user", "path": "outputs/shared.txt"},
        )
        assert read.status_code == 200, read.text
        assert read.json()["content"] == "written-by-instance-a"

        # Both instances start the PostgreSQL LISTEN/NOTIFY bridge.
        listener_a = getattr(client_a.app.state, "pg_notify_listener", None)
        listener_b = getattr(client_b.app.state, "pg_notify_listener", None)
        assert listener_a is not None and listener_a.running
        assert listener_b is not None and listener_b.running

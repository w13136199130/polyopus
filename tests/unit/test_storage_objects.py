"""S3-compatible store: cache download and write-through sync."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any

from polyopus.domains.storage.objects import S3Store


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def _etag(self, key: str) -> str:
        return hashlib.md5(self.objects[key]).hexdigest()

    def get_paginator(self, name: str) -> FakeS3:
        assert name == "list_objects_v2"
        return self

    def paginate(self, *, Bucket: str, Prefix: str) -> list[dict[str, Any]]:
        assert Bucket == "bucket"
        matches = [
            {"Key": key, "Size": len(value), "ETag": f'"{self._etag(key)}"'}
            for key, value in sorted(self.objects.items())
            if key.startswith(Prefix)
        ]
        return [{"Contents": matches}]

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
        assert CopySource["Bucket"] == "bucket"
        self.objects[Key] = self.objects[CopySource["Key"]]


def _store(tmp_path: Path, fake: FakeS3) -> S3Store:
    local = tmp_path / "cache" / "tenants" / "t" / "users" / "u" / "workspaces" / "agents" / "a"
    local.mkdir(parents=True, exist_ok=True)
    return S3Store(
        client=fake,
        bucket="bucket",
        base_prefix="polyopus",
        scope_key="tenants/t/users/u/workspaces/agents/a",
        local_root=local,
        display_root="s3://bucket/polyopus",
        backend_id="sb_test",
    )


def test_ensure_ready_downloads_and_skips_hidden(tmp_path: Path) -> None:
    fake = FakeS3()
    prefix = "polyopus/tenants/t/users/u/workspaces/agents/a"
    fake.objects[f"{prefix}/notes/a.md"] = b"hello"
    fake.objects[f"{prefix}/uploads/b.bin"] = b"bin"
    fake.objects[f"{prefix}/notes/.keep"] = b""
    store = _store(tmp_path, fake)

    store.ensure_ready(force=True)

    assert (store.local_root / "notes" / "a.md").read_bytes() == b"hello"
    assert (store.local_root / "uploads" / "b.bin").read_bytes() == b"bin"
    assert not (store.local_root / "notes" / ".keep").exists()

    # A second call within the TTL must not re-download; force does.
    (store.local_root / "notes" / "a.md").write_bytes(b"local")
    store.ensure_ready()
    assert (store.local_root / "notes" / "a.md").read_bytes() == b"local"
    store.ensure_ready(force=True)
    assert (store.local_root / "notes" / "a.md").read_bytes() == b"hello"


def test_sync_up_delete_and_rename(tmp_path: Path) -> None:
    fake = FakeS3()
    prefix = "polyopus/tenants/t/users/u/workspaces/agents/a"
    store = _store(tmp_path, fake)
    store.ensure_ready(force=True)

    target = store.local_root / "notes" / "new.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("new", encoding="utf-8")
    store.sync_up("notes/new.md")
    assert fake.objects[f"{prefix}/notes/new.md"] == b"new"

    store.mkdir("reports")
    assert f"{prefix}/reports/.keep" in fake.objects

    store.rename("notes/new.md", "notes/renamed.md")
    assert f"{prefix}/notes/new.md" not in fake.objects
    assert fake.objects[f"{prefix}/notes/renamed.md"] == b"new"
    assert (store.local_root / "notes" / "renamed.md").is_file()

    store.delete("notes/renamed.md")
    assert f"{prefix}/notes/renamed.md" not in fake.objects
    assert not (store.local_root / "notes" / "renamed.md").exists()

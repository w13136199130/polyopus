"""Incremental local <-> S3 file sync and verification."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any

from polyopus.platform.storage import LocalBlobStorage, S3BlobStorage
from polyopus.platform.storage_sync import (
    build_manifest,
    manifest_json,
    sync_files,
    verify_sync,
)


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


def _s3(tmp_path: Path, client: FakeS3, prefix: str = "polyopus") -> S3BlobStorage:
    return S3BlobStorage(
        client=client, bucket="bucket", prefix=prefix,
        cache_root=tmp_path / "cache", backend_id="sb_test",
    )


def test_local_to_s3_is_incremental_and_can_delete(tmp_path: Path) -> None:
    local = LocalBlobStorage(tmp_path / "local")
    local.put("a.txt", b"alpha")
    local.put("nested/b.txt", b"beta")
    client = FakeS3()
    s3 = _s3(tmp_path, client)

    first = sync_files(local, s3)
    assert first.ok and first.copied == 2 and first.skipped == 0
    assert client.objects["polyopus/a.txt"] == b"alpha"
    assert client.objects["polyopus/nested/b.txt"] == b"beta"

    second = sync_files(local, s3)
    assert second.ok and second.copied == 0 and second.skipped == 2

    local.put("a.txt", b"alpha-v2")
    local.delete("nested/b.txt")
    changed = sync_files(local, s3)
    assert changed.copied == 1 and changed.deleted == 0
    assert client.objects["polyopus/a.txt"] == b"alpha-v2"
    assert "polyopus/nested/b.txt" in client.objects

    deleted = sync_files(local, s3, delete=True)
    assert deleted.deleted == 1
    assert "polyopus/nested/b.txt" not in client.objects
    assert deleted.tombstones == ["nested/b.txt"]

    report = verify_sync(local, s3)
    assert report.ok
    assert report.source_files == report.target_files == 1


def test_s3_to_local_reverse_sync_and_verify(tmp_path: Path) -> None:
    source_local = LocalBlobStorage(tmp_path / "source")
    source_local.put("x.txt", b"x")
    source_local.put("y/z.txt", b"z")
    client = FakeS3()
    upstream = _s3(tmp_path / "upstream", client)
    assert sync_files(source_local, upstream).ok

    target = LocalBlobStorage(tmp_path / "restored")
    restored = sync_files(upstream, target)
    assert restored.copied == 2 and restored.failed == 0
    assert target.get("x.txt") == b"x"
    assert (tmp_path / "restored" / "y" / "z.txt").read_bytes() == b"z"

    # A file deleted in the new system is removed on rollback.
    upstream.delete("y/z.txt")
    rollback = sync_files(upstream, target, delete=True)
    assert rollback.deleted == 1 and rollback.tombstones == ["y/z.txt"]
    assert not target.exists("y/z.txt")
    assert verify_sync(upstream, target).ok


def test_dry_run_and_progress_do_not_mutate_target(tmp_path: Path) -> None:
    local = LocalBlobStorage(tmp_path / "local")
    local.put("a.txt", b"a")
    client = FakeS3()
    s3 = _s3(tmp_path, client)
    events = []
    result = sync_files(
        local, s3, dry_run=True,
        progress=lambda item: events.append((item.index, item.key, item.action)),
    )
    assert result.copied == 1 and not client.objects
    assert not build_manifest(s3)
    assert events == [(1, "a.txt", "copy")]
    text = manifest_json(build_manifest(local))
    assert '"sha256"' in text and '"key": "a.txt"' in text


def test_manifest_and_delete_sync_do_not_truncate_large_directories(
    tmp_path: Path,
) -> None:
    source = LocalBlobStorage(tmp_path / "source")
    target = LocalBlobStorage(tmp_path / "target")
    for index in range(1005):
        target.put(f"extras/{index:04d}.txt", b"x")
    assert len(target.list("extras/")) == 1005
    assert len(build_manifest(target, prefix="extras/")) == 1005

    deleted = sync_files(source, target, delete=True)
    assert deleted.ok
    assert deleted.deleted == 1005
    report = verify_sync(source, target)
    assert report.ok
    assert report.target_files == 0

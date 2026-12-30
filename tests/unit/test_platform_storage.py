"""Canonical blob storage primitives (LocalFS + S3-compatible)."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any

import pytest

from polyopus.platform.errors import AppError
from polyopus.platform.storage import (
    LocalBlobStorage,
    S3BlobStorage,
    cas_key,
    clean_key,
)


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def _etag(self, key: str) -> str:
        return hashlib.md5(self.objects[key]).hexdigest()

    def put_object(self, *, Bucket: str, Key: str, Body: Any) -> dict[str, Any]:
        self.objects[Key] = Body if isinstance(Body, bytes) else Body.read()
        return {"ETag": f'"{self._etag(Key)}"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeClientError("NoSuchKey")
        return {"Body": io.BytesIO(self.objects[Key])}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise FakeClientError("404")
        return {
            "ContentLength": len(self.objects[Key]),
            "ETag": f'"{self._etag(Key)}"',
        }

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.objects.pop(Key, None)
        return {}

    def get_paginator(self, name: str) -> FakeS3:
        assert name == "list_objects_v2"
        return self

    def paginate(self, *, Bucket: str, Prefix: str) -> list[dict[str, Any]]:
        contents = [
            {"Key": key, "Size": len(value)}
            for key, value in sorted(self.objects.items())
            if key.startswith(Prefix)
        ]
        return [{"Contents": contents}]


class FakeClientError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


def test_clean_key_rejects_traversal() -> None:
    assert clean_key("/a/b\\c/") == "a/b/c"
    for bad in ("", "../x", "a/../b", "/", "a//b"):
        with pytest.raises(AppError):
            clean_key(bad)


def test_local_blob_roundtrip_and_cas_key(tmp_path: Path) -> None:
    store = LocalBlobStorage(tmp_path / "blobs")
    data = b"hello shared storage"
    key = cas_key(data)
    stored = store.put(key, data)
    assert stored.size == len(data)
    assert store.exists(key)
    assert store.get(key) == data
    assert store.materialize(key).read_bytes() == data
    assert store.list("sha256/") == [key]
    assert store.stat(key)["sha256"] == hashlib.sha256(data).hexdigest()
    store.delete(key)
    assert not store.exists(key)
    with pytest.raises(AppError) as exc:
        store.get(key)
    assert exc.value.code == "NOT_FOUND"


def test_s3_blob_roundtrip_cache_and_delete(tmp_path: Path) -> None:
    client = FakeS3()
    store = S3BlobStorage(
        client=client, bucket="bucket", prefix="polyopus",
        cache_root=tmp_path / "cache", backend_id="sb_test",
    )
    data = b"s3 payload"
    key = "workspace/tenant/a.txt"
    stored = store.put(key, data)
    assert stored.key == key
    assert client.objects["polyopus/workspace/tenant/a.txt"] == data
    assert store.exists(key)
    assert store.stat(key)["size"] == len(data)
    assert store.get(key) == data
    assert (tmp_path / "cache" / key).read_bytes() == data
    assert store.list("workspace/") == [key]

    # Cache is used unless refresh is requested.
    client.objects["polyopus/workspace/tenant/a.txt"] = b"remote-new"
    assert store.get(key) == data
    assert store.get(key, refresh=True) == b"remote-new"

    store.delete(key)
    assert not store.exists(key)
    assert not (tmp_path / "cache" / key).exists()


def test_put_file_streams_local_and_s3(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    payload = b"streamed-blob" * 100_000
    source.write_bytes(payload)
    expected_sha = hashlib.sha256(payload).hexdigest()

    local = LocalBlobStorage(tmp_path / "local")
    stored_local = local.put_file("a/source.bin", source)
    assert stored_local.sha256 == expected_sha
    assert stored_local.size == len(payload)
    assert local.get("a/source.bin") == payload

    client = FakeS3()
    s3 = S3BlobStorage(
        client=client, bucket="bucket", prefix="polyopus",
        cache_root=tmp_path / "cache", backend_id="sb_test",
    )
    stored_s3 = s3.put_file("a/source.bin", source)
    assert stored_s3.sha256 == expected_sha
    assert client.objects["polyopus/a/source.bin"] == payload
    assert (tmp_path / "cache" / "a" / "source.bin").read_bytes() == payload


def test_s3_blob_missing_maps_not_found(tmp_path: Path) -> None:
    store = S3BlobStorage(
        client=FakeS3(), bucket="bucket", prefix="p",
        cache_root=tmp_path / "cache",
    )
    with pytest.raises(AppError) as exc:
        store.get("missing.txt")
    assert exc.value.code == "NOT_FOUND"

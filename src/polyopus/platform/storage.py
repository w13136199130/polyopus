"""Dialect-neutral blob storage primitives for shared/multi-instance files.

Keys are canonical relative POSIX paths (for example
``sha256/ab/cd/<digest>``). Local and S3-compatible backends expose the same
small surface so application code can stop depending on absolute local paths.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from polyopus.platform.errors import AppError

_READ_CHUNK = 1024 * 1024


def clean_key(key: str) -> str:
    value = str(key or "").replace("\\", "/").strip().strip("/")
    if not value or value == ".":
        raise AppError("VALIDATION_FAILED", details={"field": "storageKey"})
    parts = value.split("/")
    if any(part in ("", ".", "..") or "\x00" in part for part in parts):
        raise AppError("VALIDATION_FAILED", details={"field": "storageKey"})
    return "/".join(parts)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(_READ_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cas_key(data: bytes) -> str:
    sha = sha256_bytes(data)
    return f"sha256/{sha[:2]}/{sha[2:4]}/{sha}"


@dataclass(frozen=True)
class StoredBlob:
    key: str
    size: int
    sha256: str
    etag: str | None = None


class BlobStorage(Protocol):
    kind: str

    def put(self, key: str, data: bytes) -> StoredBlob: ...

    def put_file(self, key: str, source: Path) -> StoredBlob: ...

    def get(self, key: str, *, refresh: bool = False) -> bytes: ...

    def materialize(
        self, key: str, *, refresh: bool = False,
    ) -> Path: ...

    def exists(self, key: str) -> bool: ...

    def stat(self, key: str) -> dict[str, Any]: ...

    def delete(self, key: str) -> None: ...

    def list(self, prefix: str = "", *, limit: int | None = None) -> list[str]: ...


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def _atomic_copy(source: Path, target: Path) -> tuple[int, str]:
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(handle, "wb") as out, source.open("rb") as src:
            for chunk in iter(lambda: src.read(_READ_CHUNK), b""):
                out.write(chunk)
                digest.update(chunk)
                size += len(chunk)
        os.replace(temp_name, target)
        return size, digest.hexdigest()
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


class LocalBlobStorage:
    kind = "local"

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        target = (self.root / clean_key(key)).resolve()
        if not target.is_relative_to(self.root):
            raise AppError("VALIDATION_FAILED", details={"field": "storageKey"})
        return target

    def put(self, key: str, data: bytes) -> StoredBlob:
        clean = clean_key(key)
        target = self._path(clean)
        _atomic_write(target, data)
        return StoredBlob(
            key=clean, size=len(data), sha256=sha256_bytes(data),
        )

    def put_file(self, key: str, source: Path) -> StoredBlob:
        clean = clean_key(key)
        target = self._path(clean)
        size, digest = _atomic_copy(Path(source), target)
        return StoredBlob(key=clean, size=size, sha256=digest)

    def get(self, key: str, *, refresh: bool = False) -> bytes:
        del refresh
        target = self._path(key)
        if not target.is_file():
            raise AppError(
                "NOT_FOUND", details={"key": key, "reason": "blob_missing"},
            )
        return target.read_bytes()

    def materialize(self, key: str, *, refresh: bool = False) -> Path:
        target = self._path(key)
        if not target.is_file():
            raise AppError(
                "NOT_FOUND", details={"key": key, "reason": "blob_missing"},
            )
        return target

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def stat(self, key: str) -> dict[str, Any]:
        target = self.materialize(key)
        stat = target.stat()
        return {
            "key": clean_key(key),
            "size": int(stat.st_size),
            "sha256": sha256_file(target),
            "etag": None,
        }

    def delete(self, key: str) -> None:
        target = self._path(key)
        try:
            target.unlink()
        except FileNotFoundError:
            return

    def list(self, prefix: str = "", *, limit: int | None = None) -> list[str]:
        prefix_clean = prefix.replace("\\", "/").strip("/")
        keys: list[str] = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(self.root).as_posix()
            if prefix_clean and not rel.startswith(prefix_clean):
                continue
            keys.append(rel)
            if limit is not None and len(keys) >= max(1, int(limit)):
                break
        return keys


class S3BlobStorage:
    kind = "s3"

    def __init__(
        self,
        *,
        client: Any,
        bucket: str,
        prefix: str = "",
        cache_root: Path | str | None = None,
        backend_id: str = "s3",
    ) -> None:
        if not bucket:
            raise AppError("VALIDATION_FAILED", details={"field": "bucket"})
        self.client = client
        self.bucket = bucket
        self.prefix = str(prefix or "").replace("\\", "/").strip("/")
        self.cache_root = (
            Path(cache_root).expanduser().resolve()
            if cache_root is not None else None
        )
        self.backend_id = backend_id

    def _object_key(self, key: str) -> str:
        clean = clean_key(key)
        return f"{self.prefix}/{clean}" if self.prefix else clean

    def _cache_path(self, key: str) -> Path | None:
        if self.cache_root is None:
            return None
        target = (self.cache_root / clean_key(key)).resolve()
        if not target.is_relative_to(self.cache_root):
            raise AppError("VALIDATION_FAILED", details={"field": "storageKey"})
        return target

    def _fail(self, exc: Exception) -> AppError:
        return AppError(
            "STORAGE_IO_FAILED",
            details={"backendId": self.backend_id, "reason": str(exc)[:300]},
        )

    @staticmethod
    def _is_missing(exc: Exception) -> bool:
        response = getattr(exc, "response", None)
        if isinstance(response, dict):
            code = str(
                (response.get("Error") or {}).get("Code") or ""
            )
            if code in ("NoSuchKey", "404", "NotFound"):
                return True
        return False

    def put(self, key: str, data: bytes) -> StoredBlob:
        clean = clean_key(key)
        object_key = self._object_key(clean)
        try:
            response = self.client.put_object(
                Bucket=self.bucket, Key=object_key, Body=data,
            )
        except Exception as exc:  # noqa: BLE001 - normalized storage error
            raise self._fail(exc) from exc
        cache = self._cache_path(clean)
        if cache is not None:
            _atomic_write(cache, data)
        etag = response.get("ETag") if isinstance(response, dict) else None
        return StoredBlob(
            key=clean,
            size=len(data),
            sha256=sha256_bytes(data),
            etag=str(etag).strip('"') if etag else None,
        )

    def put_file(self, key: str, source: Path) -> StoredBlob:
        clean = clean_key(key)
        source_path = Path(source)
        object_key = self._object_key(clean)
        size = source_path.stat().st_size
        digest = sha256_file(source_path)
        try:
            upload_file = getattr(self.client, "upload_file", None)
            if callable(upload_file):
                upload_file(str(source_path), self.bucket, object_key)
                response: dict[str, Any] = {}
            else:
                with source_path.open("rb") as stream:
                    response = self.client.put_object(
                        Bucket=self.bucket, Key=object_key, Body=stream,
                    )
        except Exception as exc:  # noqa: BLE001 - normalized storage error
            raise self._fail(exc) from exc
        cache = self._cache_path(clean)
        if cache is not None:
            _atomic_copy(source_path, cache)
        etag = response.get("ETag") if isinstance(response, dict) else None
        return StoredBlob(
            key=clean,
            size=size,
            sha256=digest,
            etag=str(etag).strip('"') if etag else None,
        )

    def get(self, key: str, *, refresh: bool = False) -> bytes:
        clean = clean_key(key)
        cache = self._cache_path(clean)
        if cache is not None and not refresh and cache.is_file():
            return cache.read_bytes()
        try:
            body = self.client.get_object(
                Bucket=self.bucket, Key=self._object_key(clean),
            )["Body"].read()
        except Exception as exc:  # noqa: BLE001
            if self._is_missing(exc):
                raise AppError(
                    "NOT_FOUND",
                    details={"key": clean, "reason": "blob_missing"},
                ) from exc
            raise self._fail(exc) from exc
        if cache is not None:
            _atomic_write(cache, body)
        return bytes(body)

    def materialize(self, key: str, *, refresh: bool = False) -> Path:
        clean = clean_key(key)
        cache = self._cache_path(clean)
        if cache is None:
            raise AppError(
                "STORAGE_IO_FAILED",
                details={"backendId": self.backend_id, "reason": "cache_required"},
            )
        if not refresh and cache.is_file():
            return cache
        self.get(clean, refresh=True)
        return cache

    def exists(self, key: str) -> bool:
        try:
            self.client.head_object(
                Bucket=self.bucket, Key=self._object_key(key),
            )
            return True
        except Exception as exc:  # noqa: BLE001
            if self._is_missing(exc):
                return False
            raise self._fail(exc) from exc

    def stat(self, key: str) -> dict[str, Any]:
        clean = clean_key(key)
        try:
            head = self.client.head_object(
                Bucket=self.bucket, Key=self._object_key(clean),
            )
        except Exception as exc:  # noqa: BLE001
            if self._is_missing(exc):
                raise AppError(
                    "NOT_FOUND",
                    details={"key": clean, "reason": "blob_missing"},
                ) from exc
            raise self._fail(exc) from exc
        etag = head.get("ETag") if isinstance(head, dict) else None
        return {
            "key": clean,
            "size": int((head or {}).get("ContentLength") or 0),
            "sha256": None,
            "etag": str(etag).strip('"') if etag else None,
        }

    def delete(self, key: str) -> None:
        clean = clean_key(key)
        try:
            self.client.delete_object(
                Bucket=self.bucket, Key=self._object_key(clean),
            )
        except Exception as exc:  # noqa: BLE001
            if not self._is_missing(exc):
                raise self._fail(exc) from exc
        cache = self._cache_path(clean)
        if cache is not None:
            try:
                cache.unlink()
            except FileNotFoundError:
                pass

    def list(self, prefix: str = "", *, limit: int | None = None) -> list[str]:
        clean_prefix = prefix.replace("\\", "/").strip("/")
        full_prefix = self._object_key(clean_prefix) if clean_prefix else (
            f"{self.prefix}/" if self.prefix else ""
        )
        keys: list[str] = []
        try:
            paginator = self.client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=full_prefix):
                for item in page.get("Contents") or []:
                    object_key = str(item.get("Key") or "")
                    if not object_key or object_key.endswith("/"):
                        continue
                    rel = object_key
                    if self.prefix and rel.startswith(f"{self.prefix}/"):
                        rel = rel[len(self.prefix) + 1:]
                    keys.append(rel)
                    if limit is not None and len(keys) >= max(1, int(limit)):
                        return keys
        except Exception as exc:  # noqa: BLE001
            raise self._fail(exc) from exc
        return keys


__all__ = [
    "BlobStorage",
    "LocalBlobStorage",
    "S3BlobStorage",
    "StoredBlob",
    "cas_key",
    "clean_key",
    "sha256_bytes",
    "sha256_file",
]

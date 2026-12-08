"""S3-compatible object storage with a local write-through cache.

The rest of the application (kernel tools, workspace Dock) expects a local
``Path``. For S3 backends we keep a cache under ``data/storage-cache`` that is
populated from the bucket on scope open and written back immediately after each
mutation. The bucket remains the source of truth for data written elsewhere.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from polyopus.platform.errors import AppError

MAX_SYNC_FILES = 5_000
MAX_SYNC_BYTES = 200 * 1024 * 1024
MAX_LIST_KEYS = 20_000
MANIFEST = ".polyopus-sync.json"
SYNC_TTL_SECONDS = 5


def build_client(config: dict[str, Any], secret_access_key: str) -> Any:
    """Build a boto3 S3 client for AWS S3 or an S3-compatible OSS/COS."""
    try:
        import boto3  # type: ignore[import-untyped]
        from botocore.config import Config  # type: ignore[import-untyped]
    except ImportError as exc:  # pragma: no cover - dependency is in pyproject
        raise AppError(
            "STORAGE_PROBE_FAILED",
            details={"reason": "boto3_missing", "message": str(exc)},
        ) from exc
    endpoint = str(config.get("endpoint") or "").strip() or None
    addressing = "path" if config.get("forcePathStyle", True) else "auto"
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=str(config.get("region") or "").strip() or None,
        aws_access_key_id=str(config.get("accessKeyId") or "").strip() or None,
        aws_secret_access_key=secret_access_key or None,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": addressing},
        ),
    )


def probe(client: Any, *, bucket: str, prefix: str) -> None:
    client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1)


def _clean_rel(rel: str) -> str:
    value = (rel or "").replace("\\", "/").strip().strip("/")
    if value in ("", "."):
        return ""
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise AppError("VALIDATION_FAILED", details={"field": "path"})
    return "/".join(parts)


def _io_failed(exc: Exception, backend_id: str) -> AppError:
    return AppError(
        "STORAGE_IO_FAILED",
        details={"backendId": backend_id, "reason": str(exc)[:300]},
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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


class LocalStore:
    kind = "local"

    def __init__(self, *, scope_root: Path, display_root: str) -> None:
        self.scope_root = Path(scope_root)
        self.display_root = display_root

    def ensure_ready(self, *, force: bool = False) -> None:
        self.scope_root.mkdir(parents=True, exist_ok=True)

    def sync_up(self, rel: str) -> None:
        return None

    def delete(self, rel: str) -> None:
        return None

    def rename(self, old: str, new: str) -> None:
        return None

    def mkdir(self, rel: str) -> None:
        return None


class S3Store:
    kind = "s3"

    def __init__(
        self,
        *,
        client: Any,
        bucket: str,
        base_prefix: str,
        scope_key: str,
        local_root: Path,
        display_root: str,
        backend_id: str,
    ) -> None:
        self.client = client
        self.bucket = bucket
        self.base_prefix = _clean_rel(base_prefix)
        self.scope_key = _clean_rel(scope_key)
        self.local_root = Path(local_root)
        self.display_root = display_root
        self.backend_id = backend_id
        self._manifest_path = self.local_root / MANIFEST

    @property
    def remote_prefix(self) -> str:
        return "/".join(part for part in (self.base_prefix, self.scope_key) if part)

    def _remote_prefix(self) -> str:
        prefix = self.remote_prefix
        return f"{prefix}/" if prefix else ""

    def _key(self, rel: str) -> str:
        clean = _clean_rel(rel)
        prefix = self.remote_prefix
        if not clean:
            return prefix
        return f"{prefix}/{clean}" if prefix else clean

    def _rel_from_key(self, key: str) -> str:
        prefix = self._remote_prefix()
        if not key.startswith(prefix):
            return ""
        return key[len(prefix):].lstrip("/")

    def _load_manifest(self) -> dict[str, dict[str, Any]]:
        try:
            raw = json.loads(self._manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {
            str(key): value
            for key, value in raw.items()
            if isinstance(value, dict)
        }

    def _save_manifest(self, entries: dict[str, dict[str, Any]]) -> None:
        _atomic_write(
            self._manifest_path,
            json.dumps(entries, ensure_ascii=False, sort_keys=True).encode("utf-8"),
        )

    def _list_objects(self, prefix: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            paginator = self.client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                contents = page.get("Contents") or []
                out.extend(item for item in contents if isinstance(item, dict))
                if len(out) > MAX_LIST_KEYS:
                    raise AppError(
                        "STORAGE_IO_FAILED",
                        details={"backendId": self.backend_id, "reason": "too_many_keys"},
                    )
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001 - normalized storage error
            raise _io_failed(exc, self.backend_id) from exc
        return out

    def ensure_ready(self, *, force: bool = False) -> None:
        self.local_root.mkdir(parents=True, exist_ok=True)
        if not force:
            try:
                if (
                    self._manifest_path.exists()
                    and time.time() - self._manifest_path.stat().st_mtime
                    < SYNC_TTL_SECONDS
                ):
                    return
            except OSError:
                pass
        old = self._load_manifest()
        objects = self._list_objects(self._remote_prefix())
        entries: dict[str, dict[str, Any]] = {}
        files = 0
        total = 0
        for item in objects:
            key = str(item.get("Key") or "")
            if not key or key.endswith("/"):
                continue
            rel = self._rel_from_key(key)
            if not rel or any(part.startswith(".") for part in rel.split("/")):
                continue
            size = int(item.get("Size") or 0)
            files += 1
            total += size
            if files > MAX_SYNC_FILES or total > MAX_SYNC_BYTES:
                raise AppError(
                    "STORAGE_IO_FAILED",
                    details={
                        "backendId": self.backend_id,
                        "reason": "scope_too_large",
                        "files": files,
                        "bytes": total,
                    },
                )
            etag = str(item.get("ETag") or "").strip('"')
            entries[rel] = {"etag": etag, "size": size}
            local = self.local_root / rel
            try:
                if (
                    local.is_file()
                    and local.stat().st_size == size
                    and old.get(rel, {}).get("etag") == etag
                    and old.get(rel, {}).get("sha256") == _sha256(local)
                ):
                    entries[rel]["sha256"] = old[rel]["sha256"]
                    continue
            except OSError:
                pass
            try:
                body = self.client.get_object(
                    Bucket=self.bucket, Key=key,
                )["Body"].read()
                _atomic_write(local, body)
                entries[rel]["sha256"] = hashlib.sha256(body).hexdigest()
            except Exception as exc:  # noqa: BLE001
                raise _io_failed(exc, self.backend_id) from exc
        # Remote is authoritative for files we previously synced. Local files
        # that were never in the manifest are left alone (pending writes).
        for rel in set(old) - set(entries):
            target = self.local_root / rel
            try:
                if target.is_file():
                    target.unlink()
            except OSError:
                pass
        self._save_manifest(entries)

    def _put_file(self, path: Path, rel: str) -> None:
        try:
            with path.open("rb") as stream:
                response = self.client.put_object(
                    Bucket=self.bucket, Key=self._key(rel), Body=stream,
                )
        except Exception as exc:  # noqa: BLE001
            raise _io_failed(exc, self.backend_id) from exc
        manifest = self._load_manifest()
        manifest[rel] = {
            "etag": str(response.get("ETag") or "").strip('"'),
            "size": path.stat().st_size,
            "sha256": _sha256(path),
        }
        self._save_manifest(manifest)

    def sync_up(self, rel: str) -> None:
        clean = _clean_rel(rel)
        target = self.local_root / clean if clean else self.local_root
        if target.is_file():
            self._put_file(target, clean)
            return
        if target.is_dir():
            for path in sorted(target.rglob("*")):
                if not path.is_file():
                    continue
                child = path.relative_to(self.local_root).as_posix()
                if any(part.startswith(".") for part in child.split("/")):
                    continue
                self._put_file(path, child)

    def _delete_keys(self, keys: list[str]) -> None:
        for start in range(0, len(keys), 1000):
            batch = keys[start:start + 1000]
            try:
                self.client.delete_objects(
                    Bucket=self.bucket,
                    Delete={"Objects": [{"Key": key} for key in batch]},
                )
            except Exception as exc:  # noqa: BLE001
                raise _io_failed(exc, self.backend_id) from exc

    def delete(self, rel: str) -> None:
        clean = _clean_rel(rel)
        prefix = f"{self._key(clean)}/"
        if clean:
            objects = self._list_objects(prefix)
            objects.append({"Key": self._key(clean)})
            keys = sorted({str(item.get("Key")) for item in objects if item.get("Key")})
        else:
            keys = sorted({str(item.get("Key")) for item in self._list_objects(prefix) if item.get("Key")})
        if keys:
            self._delete_keys(keys)
        target = self.local_root / clean if clean else self.local_root
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink(missing_ok=True)
        except OSError:
            pass
        manifest = self._load_manifest()
        kept = {
            key: value for key, value in manifest.items()
            if not (key == clean or (clean and key.startswith(f"{clean}/")))
        }
        self._save_manifest(kept)

    def rename(self, old: str, new: str) -> None:
        old_rel = _clean_rel(old)
        new_rel = _clean_rel(new)
        if not old_rel or not new_rel:
            raise AppError("VALIDATION_FAILED", details={"field": "path"})
        old_key = self._key(old_rel)
        new_key = self._key(new_rel)
        source = self.local_root / old_rel
        if source.is_dir():
            keys = [
                str(item.get("Key"))
                for item in self._list_objects(f"{old_key}/")
                if item.get("Key")
            ]
            for key in keys:
                suffix = key[len(old_key) + 1:]
                self._copy(key, f"{new_key}/{suffix}")
            if keys:
                self._delete_keys(keys)
        else:
            self._copy(old_key, new_key)
            self._delete_keys([old_key])
        try:
            target = self.local_root / new_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                raise AppError("CONFLICT", details={"reason": "exists", "path": new_rel})
            source.rename(target)
        except AppError:
            raise
        except OSError as exc:
            raise _io_failed(exc, self.backend_id) from exc
        manifest = self._load_manifest()
        updated: dict[str, dict[str, Any]] = {}
        for key, value in manifest.items():
            if key == old_rel or key.startswith(f"{old_rel}/"):
                updated[f"{new_rel}{key[len(old_rel):]}"] = value
            else:
                updated[key] = value
        self._save_manifest(updated)

    def _copy(self, source_key: str, target_key: str) -> None:
        try:
            self.client.copy_object(
                Bucket=self.bucket,
                CopySource={"Bucket": self.bucket, "Key": source_key},
                Key=target_key,
            )
        except Exception as exc:  # noqa: BLE001
            raise _io_failed(exc, self.backend_id) from exc

    def mkdir(self, rel: str) -> None:
        clean = _clean_rel(rel)
        (self.local_root / clean).mkdir(parents=True, exist_ok=True)
        try:
            self.client.put_object(
                Bucket=self.bucket, Key=f"{self._key(clean)}/.keep", Body=b"",
            )
        except Exception as exc:  # noqa: BLE001
            raise _io_failed(exc, self.backend_id) from exc

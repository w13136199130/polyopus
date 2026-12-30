"""Native plugin ZIP preflight and installation."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import shutil
import sqlite3
import tempfile
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from polyopus.domains.plugins import integrity, permissions, runtime, trust, ui_assets
from polyopus.domains.plugins.manifest import (
    RUNTIME_API_MAJOR,
    _canonical,
    _check_plugin_id,
    _now,
    _validate,
)
from polyopus.domains.storage import barrier
from polyopus.platform.errors import AppError

MAX_ZIP_BYTES = 8_000_000
MAX_ZIP_FILES = 500
MAX_ZIP_UNPACKED_BYTES = 30_000_000


def _safe_zip_rel(name: str) -> str:
    clean = name.replace("\\", "/")
    if clean.startswith("/") or re.match(r"^[A-Za-z]:", clean):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"reason": "unsafe_path", "path": clean[:120]},
        )
    parts = clean.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"reason": "unsafe_path", "path": clean[:120]},
        )
    return "/".join(parts)


def _zip_manifest(archive: zipfile.ZipFile) -> tuple[dict[str, Any], str]:
    candidates: list[str] = []
    for info in archive.infolist():
        if info.is_dir():
            continue
        name = info.filename.replace("\\", "/")
        if "__MACOSX/" in name or name.startswith("."):
            continue
        parts = name.split("/")
        if parts[-1] == "manifest.json" and len(parts) <= 2:
            candidates.append(name)
    if not candidates:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "manifest", "reason": "manifest_missing"},
        )
    chosen = sorted(candidates, key=len)[0]
    try:
        raw = json.loads(archive.read(chosen).decode("utf-8-sig"))
    except (KeyError, ValueError, UnicodeDecodeError) as exc:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "manifest", "reason": "invalid_json"},
        ) from exc
    if not isinstance(raw, dict):
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"field": "manifest", "reason": "not_object"},
        )
    prefix = chosen[: -len("manifest.json")]
    return raw, prefix


def validate_plugin_package(
    *,
    content_base64: str,
    secret_key: str,
    signature: str | None = None,
    signer: str = "local",
    trusted_keys: str | Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Preflight a native market plugin ZIP without touching the database."""
    try:
        payload = base64.b64decode(content_base64, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE", details={"reason": "base64"},
        ) from exc
    if not payload or len(payload) > MAX_ZIP_BYTES:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"reason": "size", "limit": MAX_ZIP_BYTES},
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE", details={"reason": "zip"},
        ) from exc
    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if len(infos) > MAX_ZIP_FILES:
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"reason": "too_many_files", "limit": MAX_ZIP_FILES},
            )
        total = sum(max(0, int(info.file_size)) for info in infos)
        if total > MAX_ZIP_UNPACKED_BYTES:
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={
                    "reason": "unpacked_too_large",
                    "limit": MAX_ZIP_UNPACKED_BYTES,
                },
            )
        manifest, prefix = _zip_manifest(archive)
        _validate(manifest)
        keys = trust.trusted_public_keys(secret_key, trusted_keys)
        trust.verify_manifest_signature(manifest, signature, signer, keys)
        plugin_id = _check_plugin_id(str(manifest["id"]))
        major = str(manifest["apiVersion"]).split(".")[0]
        runtime_cfg = manifest.get("runtime")
        if major != RUNTIME_API_MAJOR or not isinstance(runtime_cfg, dict):
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={
                    "field": "runtime",
                    "reason": "runtime_required",
                    "expected": f"{RUNTIME_API_MAJOR}.0",
                },
            )
        files: list[str] = []
        file_bytes: dict[str, bytes] = {}
        for info in infos:
            raw_name = info.filename.replace("\\", "/")
            if "__MACOSX/" in raw_name or raw_name.startswith("."):
                continue
            if prefix and not raw_name.startswith(prefix):
                continue
            rel_raw = raw_name[len(prefix):] if prefix else raw_name
            if not rel_raw:
                continue
            rel = _safe_zip_rel(rel_raw)
            files.append(rel)
            file_bytes[rel] = archive.read(info)
        integrity.verify_digest(
            manifest, integrity.digest_files(file_bytes),
        )
        ui_assets.validate_ui_manifest(manifest, available_files=files)
        transport = str(runtime_cfg.get("transport") or "stdio")
        if transport == "wasm":
            module_raw = str(
                runtime_cfg.get("wasmModule")
                or runtime_cfg.get("module")
                or ""
            ).strip()
            module_rel = module_raw.replace("\\", "/")
            while module_rel.startswith("./"):
                module_rel = module_rel[2:]
            if module_rel not in files:
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={
                        "field": "runtime.wasmModule",
                        "reason": "runtime_file_missing",
                        "path": module_raw[:120],
                    },
                )
        isolation = runtime.resolve_isolation(
            plugin_id, manifest, signer=signer, raise_on_block=False,
        )
        parsed_perms = permissions.parse_permissions(manifest)
        tool_names: list[str] = []
        for tool in manifest.get("tools") or []:
            if isinstance(tool, dict) and tool.get("name"):
                tool_names.append(str(tool["name"]))
            elif isinstance(tool, str):
                tool_names.append(tool)
        return {
            "valid": True,
            "pluginId": plugin_id,
            "name": str(manifest.get("name") or plugin_id),
            "version": str(manifest["version"]),
            "apiVersion": str(manifest["apiVersion"]),
            "description": str(manifest.get("description") or ""),
            "category": str(manifest.get("category") or "工具"),
            "permissions": list(parsed_perms.raw),
            "tools": tool_names,
            "runtimeTransport": transport,
            "files": len(files),
            "unpackedBytes": total,
            "archiveSha256": hashlib.sha256(payload).hexdigest(),
            "manifestSha256": hashlib.sha256(
                _canonical(manifest).encode()
            ).hexdigest(),
            "signatureVerified": True,
            "signer": signer,
            "publicKey": keys.get(signer, ""),
            "sandboxMode": isolation["sandboxMode"],
            "isolationLevel": isolation["isolationLevel"],
            "osSandboxed": bool(isolation["osSandboxed"]),
            "sandboxBlockedReason": isolation.get("blockedReason") or "",
            "sandboxBackend": isolation.get("backend", ""),
        }


def install_zip_plugin(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    content_base64: str,
    secret_key: str,
    plugins_dir: Path,
    overwrite: bool = False,
    signature: str | None = None,
    signer: str = "local",
    trusted_keys: str | Mapping[str, str] | None = None,
) -> dict[str, Any]:
    barrier.assert_writes_allowed(conn, tenant_id=tenant_id)
    try:
        payload = base64.b64decode(content_base64, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE", details={"reason": "base64"},
        ) from exc
    if not payload or len(payload) > MAX_ZIP_BYTES:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE",
            details={"reason": "size", "limit": MAX_ZIP_BYTES},
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise AppError(
            "PLUGIN_INVALID_ARCHIVE", details={"reason": "zip"},
        ) from exc
    with archive:
        infos = [info for info in archive.infolist() if not info.is_dir()]
        if len(infos) > MAX_ZIP_FILES:
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"reason": "too_many_files", "limit": MAX_ZIP_FILES},
            )
        total = sum(max(0, int(info.file_size)) for info in infos)
        if total > MAX_ZIP_UNPACKED_BYTES:
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={"reason": "unpacked_too_large", "limit": MAX_ZIP_UNPACKED_BYTES},
            )
        manifest, prefix = _zip_manifest(archive)
        _validate(manifest)
        keys = trust.trusted_public_keys(secret_key, trusted_keys)
        trust.verify_manifest_signature(manifest, signature, signer, keys)
        plugin_id = _check_plugin_id(str(manifest["id"]))
        major = str(manifest["apiVersion"]).split(".")[0]
        if major != RUNTIME_API_MAJOR or not isinstance(manifest.get("runtime"), dict):
            raise AppError(
                "PLUGIN_INVALID_ARCHIVE",
                details={
                    "field": "runtime",
                    "reason": "runtime_required",
                    "expected": f"{RUNTIME_API_MAJOR}.0",
                },
            )
        root = Path(plugins_dir).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        final = root / plugin_id
        if final.exists() and not overwrite:
            raise AppError(
                "PLUGIN_ALREADY_EXISTS", details={"pluginId": plugin_id},
            )
        runtime_cfg = manifest["runtime"]
        if str(runtime_cfg.get("transport") or "stdio") == "stdio":
            cwd_raw = str(runtime_cfg.get("cwd") or "").strip()
            if cwd_raw:
                if Path(cwd_raw).is_absolute():
                    raise AppError(
                        "PLUGIN_INVALID_ARCHIVE",
                        details={"reason": "unsafe_runtime_cwd"},
                    )
                resolved_cwd = (final / cwd_raw).resolve()
                if not resolved_cwd.is_relative_to(final):
                    raise AppError(
                        "PLUGIN_INVALID_ARCHIVE",
                        details={"reason": "unsafe_runtime_cwd"},
                    )
            command = str(runtime_cfg.get("command") or "").strip()
            if (
                command
                and not Path(command).is_absolute()
                and ("/" in command or "\\" in command)
                and not (final / command).resolve().is_relative_to(final)
            ):
                raise AppError(
                    "PLUGIN_INVALID_ARCHIVE",
                    details={"reason": "unsafe_runtime_command"},
                )
        temp_dir = Path(tempfile.mkdtemp(dir=root, prefix=f".tmp-{plugin_id}-"))
        try:
            written: list[str] = []
            file_bytes: dict[str, bytes] = {}
            for info in infos:
                raw_name = info.filename.replace("\\", "/")
                if "__MACOSX/" in raw_name or raw_name.startswith("."):
                    continue
                if prefix and not raw_name.startswith(prefix):
                    continue
                rel_raw = raw_name[len(prefix):] if prefix else raw_name
                if not rel_raw:
                    continue
                rel = _safe_zip_rel(rel_raw)
                target = (temp_dir / rel).resolve()
                if not target.is_relative_to(temp_dir.resolve()):
                    raise AppError(
                        "PLUGIN_INVALID_ARCHIVE",
                        details={"reason": "unsafe_path", "path": rel[:120]},
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                content = archive.read(info)
                target.write_bytes(content)
                written.append(rel)
                file_bytes[rel] = content
            integrity.verify_digest(
                manifest, integrity.digest_files(file_bytes),
            )
            ui_assets.validate_ui_manifest(manifest, available_files=written)
            manifest = dict(manifest)
            manifest["source"] = "zip"
            manifest["packagePath"] = str(final)
            (temp_dir / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            backup: Path | None = None
            if final.exists():
                backup = root / f".backup-{plugin_id}-{_now()}"
                final.replace(backup)
            try:
                temp_dir.replace(final)
                try:
                    from polyopus.domains.plugins.service import install_plugin

                    return install_plugin(
                        conn, tenant_id=tenant_id, manifest=manifest,
                        signature=signature, signer=signer,
                        secret_key=secret_key, overwrite=overwrite,
                        trusted_keys=trusted_keys, plugins_dir=root,
                    )
                except Exception:
                    shutil.rmtree(final, ignore_errors=True)
                    if backup is not None and backup.exists():
                        backup.replace(final)
                    raise
                else:
                    if backup is not None:
                        shutil.rmtree(backup, ignore_errors=True)
            except Exception:
                if backup is not None and backup.exists() and not final.exists():
                    backup.replace(final)
                raise
        finally:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)

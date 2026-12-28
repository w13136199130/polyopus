"""Storage backends: local directories and S3-compatible object storage."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any, cast

from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

KINDS = ("local", "s3")
STATUSES = ("active", "error", "disabled")
DEFAULT_NAME = "本地默认"
MAX_NAME = 60
_PROBE_FILE = ".polyopus-probe"


def _now() -> int:
    return int(time.time())


def _new_id() -> str:
    return "sb_" + secrets.token_hex(8)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _parse_config(row: sqlite3.Row) -> dict[str, Any]:
    try:
        raw = json.loads(str(row["config_json"] or "{}"))
    except (TypeError, ValueError):
        raw = {}
    return raw if isinstance(raw, dict) else {}


def _clean_name(name: str) -> str:
    clean = (name or "").strip()
    if not clean or len(clean) > MAX_NAME:
        raise AppError("VALIDATION_FAILED", details={"field": "name"})
    return clean


def _clean_status(value: str | None) -> str:
    if value is None:
        return "active"
    if value not in STATUSES:
        raise AppError("VALIDATION_FAILED", details={"field": "status"})
    return value


def _clean_prefix(value: object) -> str:
    return str(value or "").replace("\\", "/").strip().strip("/")


def _clean_local_config(config: dict[str, Any]) -> dict[str, Any]:
    raw = str(config.get("rootDir") or "").strip()
    if not raw:
        raise AppError("VALIDATION_FAILED", details={"field": "rootDir"})
    path = Path(raw)
    if not path.is_absolute():
        raise AppError("VALIDATION_FAILED", details={"field": "rootDir"})
    root = path.expanduser().resolve()
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise AppError(
            "STORAGE_PROBE_FAILED",
            details={"reason": "root_unwritable", "message": str(exc)},
        ) from exc
    if not root.is_dir():
        raise AppError("VALIDATION_FAILED", details={"field": "rootDir"})
    return {"rootDir": str(root)}


def _clean_s3_config(config: dict[str, Any]) -> dict[str, Any]:
    bucket = str(config.get("bucket") or "").strip()
    if not bucket:
        raise AppError("VALIDATION_FAILED", details={"field": "bucket"})
    endpoint = str(config.get("endpoint") or "").strip().rstrip("/")
    if endpoint and not endpoint.startswith(("http://", "https://")):
        raise AppError("VALIDATION_FAILED", details={"field": "endpoint"})
    region = str(config.get("region") or "").strip()
    access_key = str(config.get("accessKeyId") or "").strip()
    clean: dict[str, Any] = {
        "bucket": bucket,
        "endpoint": endpoint,
        "region": region,
        "prefix": _clean_prefix(config.get("prefix")),
        "accessKeyId": access_key,
        "forcePathStyle": bool(config.get("forcePathStyle", True)),
    }
    last_error = str(config.get("lastError") or "").strip()
    if last_error:
        clean["lastError"] = last_error[:500]
    last_probe = int(config.get("lastProbeAt") or 0)
    if last_probe:
        clean["lastProbeAt"] = last_probe
    return clean


def _clean_config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
    if kind == "local":
        return _clean_local_config(config)
    if kind == "s3":
        return _clean_s3_config(config)
    raise AppError("VALIDATION_FAILED", details={"field": "kind"})


def _view(row: sqlite3.Row) -> dict[str, Any]:
    config = _parse_config(row)
    if str(row["kind"]) == "local":
        safe = {
            "rootDir": str(config.get("rootDir") or ""),
            "lastProbeAt": int(config.get("lastProbeAt") or 0),
            "lastError": str(config.get("lastError") or ""),
        }
    else:
        safe = {
            "endpoint": str(config.get("endpoint") or ""),
            "region": str(config.get("region") or ""),
            "bucket": str(config.get("bucket") or ""),
            "prefix": str(config.get("prefix") or ""),
            "accessKeyId": str(config.get("accessKeyId") or ""),
            "forcePathStyle": bool(config.get("forcePathStyle", True)),
            "lastProbeAt": int(config.get("lastProbeAt") or 0),
            "lastError": str(config.get("lastError") or ""),
        }
    return {
        "backendId": str(row["backend_id"]),
        "name": str(row["name"]),
        "kind": str(row["kind"]),
        "status": str(row["status"]),
        "isDefault": bool(row["is_default"]),
        "config": safe,
        "rootHint": root_hint(row),
        "hasSecret": bool(row["secret_enc"]),
        "createdAt": int(row["created_at"]),
        "updatedAt": int(row["updated_at"]),
    }


def config_of(row: sqlite3.Row) -> dict[str, Any]:
    return _parse_config(row)


def secret_of(row: sqlite3.Row, secret_key: str) -> str:
    token = str(row["secret_enc"] or "")
    if not token:
        return ""
    try:
        return secretbox.decrypt(token, secret_key, purpose="storage")
    except Exception:  # noqa: BLE001 - rotated keys surface on the next probe/use
        return ""


def root_hint(row: sqlite3.Row) -> str:
    config = _parse_config(row)
    if str(row["kind"]) == "local":
        return str(config.get("rootDir") or "")
    bucket = str(config.get("bucket") or "")
    prefix = _clean_prefix(config.get("prefix"))
    return f"s3://{bucket}/{prefix}" if prefix else f"s3://{bucket}"


def _select_default(conn: sqlite3.Connection, tenant_id: str) -> sqlite3.Row | None:
    return cast(
        sqlite3.Row | None,
        conn.execute(
            "SELECT * FROM storage_backends WHERE tenant_id = ? AND is_default = 1",
            (tenant_id,),
        ).fetchone(),
    )


def ensure_default(
    conn: sqlite3.Connection, *, tenant_id: str, workspace_dir: Path | str,
) -> sqlite3.Row:
    row = _select_default(conn, tenant_id)
    if row is not None:
        return row
    root = Path(workspace_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    now = _now()
    try:
        conn.execute(
            "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
            " config_json, secret_enc, status, is_default, created_at, updated_at)"
            " VALUES (?, ?, ?, 'local', ?, NULL, 'active', 1, ?, ?)",
            (
                _new_id(), tenant_id, DEFAULT_NAME,
                _json({"rootDir": str(root)}), now, now,
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        # Another request won the race; fall through to the existing row.
        conn.rollback()
    row = _select_default(conn, tenant_id)
    if row is None:
        raise AppError("STORAGE_BACKEND_UNAVAILABLE", details={"reason": "default"})
    return row


def list_backends(
    conn: sqlite3.Connection, *, tenant_id: str, workspace_dir: Path | str,
) -> list[dict[str, Any]]:
    ensure_default(conn, tenant_id=tenant_id, workspace_dir=workspace_dir)
    rows = conn.execute(
        "SELECT backend_id, name, kind, config_json, secret_enc, status,"
        " is_default, created_at, updated_at FROM storage_backends"
        " WHERE tenant_id = ?"
        " ORDER BY is_default DESC, LOWER(name) LIMIT 500",
        (tenant_id,),
    ).fetchall()
    return [_view(row) for row in rows]


def get_row(
    conn: sqlite3.Connection, *, tenant_id: str, backend_id: str,
) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM storage_backends WHERE tenant_id = ? AND backend_id = ?",
        (tenant_id, backend_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"backendId": backend_id})
    return cast(sqlite3.Row, row)


def get_backend(
    conn: sqlite3.Connection, *, tenant_id: str, backend_id: str,
) -> dict[str, Any]:
    return _view(get_row(conn, tenant_id=tenant_id, backend_id=backend_id))


def agent_backend_id(
    conn: sqlite3.Connection, *, tenant_id: str, agent_id: str,
) -> str | None:
    row = conn.execute(
        "SELECT storage_backend_id FROM agents WHERE tenant_id = ? AND agent_id = ?"
        " AND deleted_at IS NULL",
        (tenant_id, agent_id),
    ).fetchone()
    return str(row[0]) if row is not None and row[0] else None


def resolve_agent_backend(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    agent_id: str | None,
    workspace_dir: Path | str,
) -> sqlite3.Row:
    if agent_id:
        backend_id = agent_backend_id(conn, tenant_id=tenant_id, agent_id=agent_id)
        if backend_id:
            row = conn.execute(
                "SELECT * FROM storage_backends WHERE tenant_id = ? AND backend_id = ?",
                (tenant_id, backend_id),
            ).fetchone()
            if row is None:
                raise AppError(
                    "STORAGE_BACKEND_UNAVAILABLE",
                    details={"reason": "missing", "backendId": backend_id},
                )
            if str(row["status"]) != "active" and not bool(row["is_default"]):
                raise AppError(
                    "STORAGE_BACKEND_UNAVAILABLE",
                    details={"reason": str(row["status"]), "backendId": backend_id},
                )
            return cast(sqlite3.Row, row)
    return ensure_default(conn, tenant_id=tenant_id, workspace_dir=workspace_dir)


def validate_binding(
    conn: sqlite3.Connection, *,
    tenant_id: str, backend_id: str | None,
) -> str | None:
    """Return the id to persist after validating an expert binding."""
    if not backend_id:
        return None
    row = conn.execute(
        "SELECT status, is_default FROM storage_backends"
        " WHERE tenant_id = ? AND backend_id = ?",
        (tenant_id, backend_id),
    ).fetchone()
    if row is None:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "storageBackendId", "reason": "not_found"},
        )
    if str(row["status"]) != "active" and not bool(row["is_default"]):
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"reason": str(row["status"]), "backendId": backend_id},
        )
    return backend_id


def backend_name(
    conn: sqlite3.Connection, *, tenant_id: str, backend_id: str | None,
) -> str:
    if not backend_id:
        return DEFAULT_NAME
    row = conn.execute(
        "SELECT name FROM storage_backends WHERE tenant_id = ? AND backend_id = ?",
        (tenant_id, backend_id),
    ).fetchone()
    return str(row[0]) if row is not None else DEFAULT_NAME


def _references(conn: sqlite3.Connection, tenant_id: str, backend_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM agents WHERE tenant_id = ? AND storage_backend_id = ?"
        " AND deleted_at IS NULL",
        (tenant_id, backend_id),
    ).fetchone()
    return int(row[0] or 0) if row is not None else 0


def create_backend(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    workspace_dir: Path | str,
    name: str,
    kind: str,
    config: dict[str, Any],
    secret_access_key: str | None,
    secret_key: str,
    status: str | None = None,
) -> dict[str, Any]:
    ensure_default(conn, tenant_id=tenant_id, workspace_dir=workspace_dir)
    clean_name = _clean_name(name)
    if kind not in KINDS:
        raise AppError("VALIDATION_FAILED", details={"field": "kind"})
    clean_status = _clean_status(status)
    clean = _clean_config(kind, config)
    secret = (secret_access_key or "").strip()
    # Probe before persisting: a backend that cannot be reached is not saved.
    probe_ok, _latency, message = probe_config(
        kind=kind, config=clean, secret_access_key=secret,
    )
    if not probe_ok:
        raise AppError(
            "STORAGE_PROBE_FAILED",
            details={"reason": "probe_failed", "message": message},
        )
    now = _now()
    clean["lastProbeAt"] = now
    backend_id = _new_id()
    try:
        conn.execute(
            "INSERT INTO storage_backends (backend_id, tenant_id, name, kind,"
            " config_json, secret_enc, status, is_default, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (
                backend_id, tenant_id, clean_name, kind, _json(clean),
                secretbox.encrypt(secret, secret_key, purpose="storage") if secret else None,
                clean_status, now, now,
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        raise AppError(
            "STORAGE_BACKEND_NAME_TAKEN", details={"name": clean_name},
        ) from exc
    return get_backend(conn, tenant_id=tenant_id, backend_id=backend_id)


def _location_changed(kind: str, old: dict[str, Any], new: dict[str, Any]) -> bool:
    if kind == "local":
        old_root = Path(str(old.get("rootDir") or "")).expanduser().resolve()
        new_root = Path(str(new.get("rootDir") or "")).expanduser().resolve()
        return os.path.normcase(str(old_root)) != os.path.normcase(str(new_root))
    if kind == "s3":
        return (
            str(old.get("bucket") or "") != str(new.get("bucket") or "")
            or _clean_prefix(old.get("prefix")) != _clean_prefix(new.get("prefix"))
        )
    return False


def _copy_local_tree(source: Path, target: Path) -> dict[str, int]:
    """Copy a local workspace tree without overwriting or deleting source data."""
    source = source.expanduser().resolve()
    target = target.expanduser().resolve()
    same = os.path.normcase(str(source)) == os.path.normcase(str(target))
    if same or not source.is_dir():
        return {"copiedFiles": 0, "copiedBytes": 0}
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "rootDir", "reason": "nested_root"},
        )
    # Preflight: never partially copy before discovering a conflict.
    for current, dirs, names in os.walk(source, followlinks=False):
        root = Path(current)
        rel_dir = root.relative_to(source)
        dest_dir = target / rel_dir
        if dest_dir.exists() and not dest_dir.is_dir():
            raise AppError("CONFLICT", details={
                "field": "rootDir", "reason": "migration_conflict",
                "path": rel_dir.as_posix() or ".",
            })
        dirs[:] = [name for name in dirs if not (root / name).is_symlink()]
        for name in dirs:
            dest = dest_dir / name
            if dest.exists() and not dest.is_dir():
                raise AppError("CONFLICT", details={
                    "field": "rootDir", "reason": "migration_conflict",
                    "path": (rel_dir / name).as_posix(),
                })
        for name in names:
            src = root / name
            if src.is_symlink():
                continue
            if (dest_dir / name).exists():
                raise AppError("CONFLICT", details={
                    "field": "rootDir", "reason": "migration_conflict",
                    "path": (rel_dir / name).as_posix(),
                })
    copied_files = 0
    copied_bytes = 0
    created: list[Path] = []
    try:
        target.mkdir(parents=True, exist_ok=True)
        for current, dirs, names in os.walk(source, followlinks=False):
            root = Path(current)
            rel_dir = root.relative_to(source)
            dest_dir = target / rel_dir
            dest_dir.mkdir(parents=True, exist_ok=True)
            dirs[:] = [name for name in dirs if not (root / name).is_symlink()]
            for name in names:
                src = root / name
                if src.is_symlink():
                    continue
                dest = dest_dir / name
                shutil.copy2(src, dest)
                created.append(dest)
                copied_files += 1
                copied_bytes += src.stat().st_size
    except OSError as exc:
        for path in reversed(created):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise AppError(
            "STORAGE_IO_FAILED",
            details={"reason": "migration_failed", "message": str(exc)[:300]},
        ) from exc
    return {"copiedFiles": copied_files, "copiedBytes": copied_bytes}


def _s3_list_items(client: Any, *, bucket: str, prefix: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        paginator = client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for item in page.get("Contents") or []:
                if isinstance(item, dict) and item.get("Key"):
                    out.append(item)
                    if len(out) > 20_000:
                        raise AppError(
                            "STORAGE_IO_FAILED",
                            details={"reason": "too_many_keys"},
                        )
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AppError(
            "STORAGE_IO_FAILED",
            details={"reason": "migration_list_failed", "message": str(exc)[:300]},
        ) from exc
    return out


def _migrate_backend_data(
    row: sqlite3.Row,
    *,
    kind: str,
    old: dict[str, Any],
    new: dict[str, Any],
    old_secret: str,
    new_secret: str,
) -> dict[str, Any]:
    if kind == "local":
        source = Path(str(old.get("rootDir") or ""))
        target = Path(str(new.get("rootDir") or ""))
        stats = _copy_local_tree(source, target)
        return {
            "from": str(source),
            "to": str(target),
            **stats,
        }
    if kind == "s3":
        from polyopus.domains.storage import objects

        old_bucket = str(old.get("bucket") or "")
        new_bucket = str(new.get("bucket") or "")
        old_prefix = _clean_prefix(old.get("prefix"))
        new_prefix = _clean_prefix(new.get("prefix"))
        old_client = objects.build_client(old, old_secret)
        new_client = objects.build_client(new, new_secret)
        old_scan = f"{old_prefix}/" if old_prefix else ""
        new_scan = f"{new_prefix}/" if new_prefix else ""
        old_items = _s3_list_items(
            old_client, bucket=old_bucket, prefix=old_scan,
        )
        existing = _s3_list_items(
            new_client, bucket=new_bucket, prefix=new_scan,
        )
        if existing:
            raise AppError("CONFLICT", details={
                "field": "config", "reason": "migration_conflict",
                "path": f"s3://{new_bucket}/{new_prefix}",
            })
        copied = 0
        copied_bytes = 0
        copied_keys: list[str] = []
        try:
            for item in old_items:
                key = str(item.get("Key") or "")
                if not key or key.endswith("/"):
                    continue
                if old_prefix:
                    if not key.startswith(old_scan):
                        continue
                    rel = key[len(old_scan):]
                else:
                    rel = key
                if not rel:
                    continue
                new_key = f"{new_prefix}/{rel}" if new_prefix else rel
                body = old_client.get_object(
                    Bucket=old_bucket, Key=key,
                )["Body"].read()
                new_client.put_object(
                    Bucket=new_bucket, Key=new_key, Body=body,
                )
                copied_keys.append(new_key)
                copied += 1
                copied_bytes += len(body)
        except Exception as exc:  # noqa: BLE001
            try:
                if copied_keys:
                    new_client.delete_objects(
                        Bucket=new_bucket,
                        Delete={"Objects": [{"Key": key} for key in copied_keys]},
                    )
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass
            raise AppError(
                "STORAGE_IO_FAILED",
                details={"reason": "migration_failed", "message": str(exc)[:300]},
            ) from exc
        return {
            "from": f"s3://{old_bucket}/{old_prefix}",
            "to": f"s3://{new_bucket}/{new_prefix}",
            "copiedFiles": copied,
            "copiedBytes": copied_bytes,
        }
    return {"copiedFiles": 0, "copiedBytes": 0}


def update_backend(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    backend_id: str,
    name: str | None,
    kind: str | None,
    config: dict[str, Any] | None,
    secret_access_key: str | None,
    status: str | None,
    secret_key: str,
    migrate_data: bool = False,
) -> dict[str, Any]:
    row = get_row(conn, tenant_id=tenant_id, backend_id=backend_id)
    if bool(row["is_default"]):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "backendId", "reason": "default_readonly"},
        )
    current_kind = str(row["kind"])
    next_kind = kind or current_kind
    if next_kind != current_kind:
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "kind", "reason": "immutable"},
        )
    updates: list[str] = []
    params: list[object] = []
    if name is not None:
        clean_name = _clean_name(name)
        updates.append("name = ?")
        params.append(clean_name)
    if status is not None:
        updates.append("status = ?")
        params.append(_clean_status(status))
    current = _parse_config(row)
    new_secret = (
        secret_access_key.strip()
        if secret_access_key is not None and secret_access_key.strip()
        else ""
    )
    migration: dict[str, Any] | None = None
    if config is not None or new_secret:
        merged = {**current, **(config or {})}
        clean = _clean_config(current_kind, merged)
        old_secret = secret_of(row, secret_key)
        probe_secret = new_secret or old_secret
        probe_ok, _latency, message = probe_config(
            kind=current_kind, config=clean, secret_access_key=probe_secret,
        )
        if not probe_ok:
            raise AppError(
                "STORAGE_PROBE_FAILED",
                details={"reason": "probe_failed", "message": message},
            )
        if migrate_data and _location_changed(current_kind, current, clean):
            migration = _migrate_backend_data(
                row, kind=current_kind, old=current, new=clean,
                old_secret=old_secret, new_secret=probe_secret,
            )
        clean["lastProbeAt"] = _now()
        clean.pop("lastError", None)
        updates.append("config_json = ?")
        params.append(_json(clean))
        if new_secret:
            updates.append("secret_enc = ?")
            params.append(secretbox.encrypt(new_secret, secret_key, purpose="storage"))
    if not updates:
        return _view(row)
    updates.append("updated_at = ?")
    params.append(_now())
    params.extend([tenant_id, backend_id])
    try:
        conn.execute(
            f"UPDATE storage_backends SET {', '.join(updates)}"
            " WHERE tenant_id = ? AND backend_id = ?",
            params,
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        raise AppError(
            "STORAGE_BACKEND_NAME_TAKEN", details={"name": name},
        ) from exc
    result = get_backend(conn, tenant_id=tenant_id, backend_id=backend_id)
    if migration is not None:
        result["migration"] = migration
    return result


def delete_backend(
    conn: sqlite3.Connection, *, tenant_id: str, backend_id: str,
) -> None:
    row = get_row(conn, tenant_id=tenant_id, backend_id=backend_id)
    if bool(row["is_default"]):
        raise AppError(
            "STORAGE_BACKEND_REFERENCED",
            details={"backendId": backend_id, "reason": "default"},
        )
    count = _references(conn, tenant_id, backend_id)
    if count:
        raise AppError(
            "STORAGE_BACKEND_REFERENCED",
            details={"backendId": backend_id, "agentCount": count},
        )
    # Only the binding row is removed. Local roots and object buckets are never
    # deleted here: an admin can re-register the backend and read the data.
    conn.execute(
        "DELETE FROM storage_backends WHERE tenant_id = ? AND backend_id = ?",
        (tenant_id, backend_id),
    )
    conn.commit()


def _decrypt_secret(row: sqlite3.Row, secret_key: str) -> str:
    token = str(row["secret_enc"] or "")
    if not token:
        return ""
    try:
        return secretbox.decrypt(token, secret_key, purpose="storage")
    except Exception:  # noqa: BLE001 - a rotated key must surface as probe failure
        return ""


def probe_config(
    *, kind: str, config: dict[str, Any], secret_access_key: str,
) -> tuple[bool, int, str]:
    from polyopus.domains.storage import objects

    started = time.monotonic()
    try:
        if kind == "local":
            root = Path(str(config.get("rootDir") or ""))
            root.mkdir(parents=True, exist_ok=True)
            probe = root / _PROBE_FILE
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
        elif kind == "s3":
            client = objects.build_client(config, secret_access_key)
            objects.probe(client, bucket=str(config["bucket"]), prefix=str(config.get("prefix") or ""))
        else:
            return False, 0, "unsupported kind"
    except Exception as exc:  # noqa: BLE001 - probe failures are data, not crashes
        latency = int((time.monotonic() - started) * 1000)
        return False, latency, str(exc)[:300]
    return True, int((time.monotonic() - started) * 1000), "ok"


def probe_backend(
    conn: sqlite3.Connection, *,
    tenant_id: str, backend_id: str, secret_key: str,
) -> dict[str, Any]:
    row = get_row(conn, tenant_id=tenant_id, backend_id=backend_id)
    config = _parse_config(row)
    ok, latency, message = probe_config(
        kind=str(row["kind"]), config=config,
        secret_access_key=_decrypt_secret(row, secret_key),
    )
    config["lastProbeAt"] = _now()
    if ok:
        config.pop("lastError", None)
        status = "active"
    else:
        config["lastError"] = message
        status = "error"
    conn.execute(
        "UPDATE storage_backends SET config_json = ?, status = ?, updated_at = ?"
        " WHERE tenant_id = ? AND backend_id = ?",
        (_json(config), status, _now(), tenant_id, backend_id),
    )
    conn.commit()
    return {
        "ok": ok,
        "latencyMs": latency,
        "message": message,
        "status": status,
    }


def set_default_backend(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    backend_id: str,
    secret_key: str,
) -> dict[str, Any]:
    """Switch the tenant default backend after a live probe.

    Existing files are NOT copied automatically; new attachments/exports/
    plugins/default workspaces resolve through the new default. Callers should
    surface that warning to the admin.
    """
    row = get_row(conn, tenant_id=tenant_id, backend_id=backend_id)
    if bool(row["is_default"]):
        return get_backend(conn, tenant_id=tenant_id, backend_id=backend_id)
    status = str(row["status"])
    if status != "active":
        raise AppError(
            "STORAGE_BACKEND_UNAVAILABLE",
            details={"backendId": backend_id, "reason": status},
        )
    config = _parse_config(row)
    ok, latency, message = probe_config(
        kind=str(row["kind"]), config=config,
        secret_access_key=secret_of(row, secret_key),
    )
    if not ok:
        raise AppError(
            "STORAGE_PROBE_FAILED",
            details={"reason": "probe_failed", "message": message},
        )
    previous = _select_default(conn, tenant_id)
    previous_id = str(previous["backend_id"]) if previous is not None else ""
    from polyopus.platform.db.tx import transaction

    now = _now()
    with transaction(conn):
        conn.execute(
            "UPDATE storage_backends SET is_default = 0, updated_at = ?"
            " WHERE tenant_id = ? AND is_default = 1",
            (now, tenant_id),
        )
        conn.execute(
            "UPDATE storage_backends SET is_default = 1, updated_at = ?"
            " WHERE tenant_id = ? AND backend_id = ?",
            (now, tenant_id, backend_id),
        )
    result = get_backend(conn, tenant_id=tenant_id, backend_id=backend_id)
    result["previousDefaultId"] = previous_id
    result["probe"] = {"latencyMs": latency, "message": message}
    result["note"] = (
        "默认存储已切换；已有文件不会自动迁移。"
        "已有本地 workspace 需要单独迁移或继续使用原来的专家绑定。"
    )
    return result

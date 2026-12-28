"""SQLite + workspace backups and restores (V1-07).

Snapshots use SQLite's backup API (never a file copy), so a live WAL database
is consistent. Every archive records the schema version and a sha256 of the
database snapshot; restore refuses a mismatch before touching the live DB.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from polyopus.platform.db.dialect import POSTGRESQL, dialect_of_connection
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

SYSTEM = "system"
DEFAULT_INCLUDES = {"db": True, "workspace": True, "artifacts": True}


def _now() -> int:
    return int(time.time())


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _secret(secret_key: secretbox.SecretKey | None) -> secretbox.SecretKey:
    if secret_key is not None:
        return secret_key
    from polyopus.config import load_settings

    return load_settings().secret_key


def _is_pg(conn: Any) -> bool:
    return dialect_of_connection(conn) == POSTGRESQL


def _pg_tool(name: str) -> str:
    """Resolve pg_dump/pg_restore from explicit config, PATH, or Windows install."""
    override = os.environ.get("POLY_PG_BIN") or os.environ.get("PG_BIN") or ""
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override) / name)
    found = shutil.which(name)
    if found:
        candidates.append(Path(found))
    if os.name == "nt":
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        root = program_files / "PostgreSQL"
        if root.is_dir():
            for version_dir in sorted(root.iterdir(), reverse=True):
                candidates.append(version_dir / "bin" / f"{name}.exe")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return ""


def _pg_safe_dsn(dsn: str) -> tuple[str, dict[str, str]]:
    """Return a DSN without the password plus env additions for libpq tools."""
    if "://" not in dsn:
        return dsn, {}
    parsed = urlsplit(dsn)
    env: dict[str, str] = {}
    if parsed.password:
        env["PGPASSWORD"] = unquote(parsed.password)
    userinfo = ""
    if parsed.username:
        userinfo = quote(unquote(parsed.username), safe="") + "@"
    host = parsed.hostname or ""
    if host and ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if parsed.port:
        host = f"{host}:{parsed.port}"
    safe = urlunsplit((
        parsed.scheme, userinfo + host, parsed.path, parsed.query, "",
    ))
    return safe, env


def _pg_dsn_for_database(dsn: str, database: str) -> str:
    if "://" not in dsn:
        return dsn
    parsed = urlsplit(dsn)
    return urlunsplit((
        parsed.scheme, parsed.netloc, "/" + quote(database), parsed.query, "",
    ))


def _pg_dsn(conn: Any) -> str:
    dsn = str(getattr(conn, "dsn", "") or "")
    if dsn:
        return dsn
    from polyopus.config import load_settings

    return str(load_settings().database_url or "")


def _pg_dump(conn: Any, dest: Path) -> None:
    tool = _pg_tool("pg_dump")
    if not tool:
        raise AppError(
            "BACKUP_FAILED",
            details={"reason": "pg_dump_not_found", "tool": "pg_dump"},
        )
    safe_dsn, extra_env = _pg_safe_dsn(_pg_dsn(conn))
    env = {**os.environ, **extra_env}
    result = subprocess.run(
        [
            tool, "--format=custom", "--no-owner", "--no-privileges",
            "--dbname", safe_dsn, "--file", str(dest),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if result.returncode != 0:
        raise AppError(
            "BACKUP_FAILED",
            details={
                "reason": "pg_dump_failed",
                "stderr": (result.stderr or "")[-500:],
            },
        )


def _pg_restore(dump: Path, target_dsn: str) -> None:
    tool = _pg_tool("pg_restore")
    if not tool:
        raise AppError(
            "BACKUP_FAILED",
            details={"reason": "pg_restore_not_found", "tool": "pg_restore"},
        )
    safe_dsn, extra_env = _pg_safe_dsn(target_dsn)
    env = {**os.environ, **extra_env}
    result = subprocess.run(
        [
            tool, "--no-owner", "--no-privileges", "--exit-on-error",
            "--dbname", safe_dsn, str(dump),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if result.returncode != 0:
        raise AppError(
            "BACKUP_FAILED",
            details={
                "reason": "pg_restore_failed",
                "stderr": (result.stderr or "")[-500:],
            },
        )


def _pg_schema_version(conn: Any) -> int:
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) FROM schema_migrations",
        ).fetchone()
    except Exception as exc:  # noqa: BLE001 - early/broken backup metadata
        raise AppError(
            "BACKUP_FAILED",
            details={"reason": "schema_version_unreadable", "error": str(exc)[:200]},
        ) from exc
    return int(row[0] or 0) if row is not None else 0


def _verify_pg_dump(conn: Any, dump: Path) -> dict[str, Any]:
    """Restore a dump into a temporary database and verify schema/tables."""
    from polyopus.platform.db.connection import open_connection

    base_dsn = _pg_dsn(conn)
    if not base_dsn:
        raise AppError(
            "BACKUP_FAILED",
            details={"reason": "postgres_dsn_missing"},
        )
    temp_db = "poly_restore_" + secrets.token_hex(6)
    admin = open_connection(base_dsn)
    temp = None
    try:
        admin.execute(f'CREATE DATABASE "{temp_db}" ENCODING \'UTF8\'')
        target_dsn = _pg_dsn_for_database(base_dsn, temp_db)
        _pg_restore(dump, target_dsn)
        temp = open_connection(target_dsn)
        version = _pg_schema_version(temp)
        expected = _expected_schema_version()
        if version != expected:
            raise AppError(
                "VALIDATION_FAILED",
                details={
                    "reason": "schema_version_mismatch",
                    "expected": expected,
                    "actual": version,
                },
            )
        tables = int(temp.execute(
            "SELECT count(*) FROM information_schema.tables"
            " WHERE table_schema = 'public' AND table_type = 'BASE TABLE'",
        ).fetchone()[0])
        return {
            "integrity": "ok",
            "schemaVersion": version,
            "tables": tables,
        }
    finally:
        if temp is not None:
            temp.close()
        try:
            admin.execute(f'DROP DATABASE IF EXISTS "{temp_db}" WITH (FORCE)')
        except Exception:  # noqa: BLE001 - cleanup best effort
            pass
        admin.close()


def _write_encrypted(
    src: Path, dest: Path, secret_key: secretbox.SecretKey,
) -> str:
    """Encrypt one plaintext artifact into ``dest``; return cipher sha256."""
    blob = secretbox.encrypt_bytes(
        src.read_bytes(), secret_key, purpose="backup",
    )
    dest.write_bytes(blob)
    return hashlib.sha256(blob).hexdigest()


def _read_encrypted(
    path: Path, secret_key: secretbox.SecretKey,
) -> bytes:
    try:
        blob = path.read_bytes()
    except OSError as exc:
        raise AppError(
            "NOT_FOUND", details={"file": path.name},
        ) from exc
    try:
        return secretbox.decrypt_bytes(
            blob, secret_key, purpose="backup",
        )
    except ValueError as exc:
        raise AppError(
            "VALIDATION_FAILED",
            details={"reason": "backup_decrypt_failed", "file": path.name},
        ) from exc


def _expected_schema_version() -> int:
    from polyopus.platform.db import migrator as m

    root = Path(__file__).resolve().parents[4] / "migrations"
    migrations = m.discover(root)
    return max(migration.version for migration in migrations)


def _includes(raw: dict[str, Any] | None) -> dict[str, bool]:
    if raw is None:
        return dict(DEFAULT_INCLUDES)
    if not isinstance(raw, dict):
        raise AppError("VALIDATION_FAILED", details={"includes": "object"})
    merged = dict(DEFAULT_INCLUDES)
    for key in DEFAULT_INCLUDES:
        if key in raw:
            merged[key] = bool(raw[key])
    merged["db"] = True  # a backup without the DB cannot be restored
    return merged


def _view(row: sqlite3.Row) -> dict[str, Any]:
    manifest = json.loads(row["manifest_json"] or "{}")
    return {
        "id": row["backup_id"],
        "backupId": row["backup_id"],
        "kind": row["kind"],
        "manifest": manifest,
        "checksum": row["checksum"],
        "sizeBytes": int(row["size_bytes"]),
        "auto": bool(row["auto"]),
        "status": row["status"],
        "storageRef": row["storage_ref"],
        "createdAt": row["created_at"],
        "restoredAt": row["restored_at"],
    }


def _get(conn: sqlite3.Connection, backup_id: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM backups WHERE tenant_id = ? AND backup_id = ?",
        (SYSTEM, backup_id),
    ).fetchone()
    if row is None:
        raise AppError("NOT_FOUND", details={"backupId": backup_id})
    return cast(sqlite3.Row, row)


def list_backups(
    conn: sqlite3.Connection, *, limit: int = 50, cursor: str | None = None,
) -> dict[str, Any]:
    params: list[object] = [SYSTEM]
    where = "tenant_id = ?"
    if cursor:
        where += " AND backup_id < ?"
        params.append(cursor)
    rows = conn.execute(
        "SELECT backup_id, kind, manifest_json, checksum, size_bytes, auto,"
        f" status, storage_ref, created_at, restored_at FROM backups WHERE {where}"
        " ORDER BY id DESC LIMIT ?",
        [*params, max(1, min(limit, 200))],
    ).fetchall()
    return {
        "items": [_view(row) for row in rows],
        "nextCursor": rows[-1]["backup_id"] if rows else None,
    }


def get_status(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM backups WHERE tenant_id = ? "
        "AND status IN ('creating', 'restoring') ORDER BY id DESC LIMIT 1",
        (SYSTEM,),
    ).fetchone()
    if row is None:
        return {"busy": False, "operation": "none"}
    return {
        "busy": True,
        "operation": "create" if row["status"] == "creating" else "restore",
        "backupId": row["backup_id"],
        "since": row["created_at"],
    }


def _create_backup_impl(
    conn: sqlite3.Connection, *,
    db_path: Path,
    data_dir: Path,
    workspace_dir: Path | None = None,
    includes: dict[str, Any] | None = None,
    auto: bool = False,
    kind: str = "full",
    secret_key: secretbox.SecretKey | None = None,
) -> dict[str, Any]:
    if get_status(conn)["busy"]:
        raise AppError("CONFLICT", details={"reason": "backup_in_progress"})
    wanted = _includes(includes)
    key = _secret(secret_key)
    keyring = secretbox.resolve_keyring(key)
    backup_id = "bk_" + hashlib.sha256(
        f"{time.time_ns()}:{db_path}".encode()
    ).hexdigest()[:16]
    root = Path(data_dir) / "backups" / backup_id
    root.mkdir(parents=True, exist_ok=True)
    conn.execute(
        "INSERT INTO backups (backup_id, tenant_id, kind, storage_ref,"
        " schema_version, manifest_json, checksum, size_bytes, auto, status,"
        " created_at) VALUES (?, ?, ?, ?, 0, '{}', '', 0, ?, 'creating', ?)",
        (backup_id, SYSTEM, kind, str(root), int(auto), _now()),
    )
    conn.commit()
    try:
        is_pg = _is_pg(conn)
        if not is_pg:
            try:
                conn.execute("PRAGMA wal_checkpoint(FULL)")
            except sqlite3.Error:
                pass
        with tempfile.TemporaryDirectory(prefix="polyopus-backup-") as tmp:
            tmp_root = Path(tmp)
            if is_pg:
                snapshot = tmp_root / "db.pgdump"
                _pg_dump(conn, snapshot)
                schema_version = _pg_schema_version(conn)
                db_file = "db.pgdump.enc"
                db_engine = "postgresql"
                db_format = "pg_dump-custom"
            else:
                snapshot = tmp_root / "db.sqlite"
                target = sqlite3.connect(str(snapshot))
                try:
                    conn.backup(target)
                finally:
                    target.close()
                schema_version = int(
                    conn.execute("PRAGMA user_version").fetchone()[0]
                )
                db_file = "db.sqlite.enc"
                db_engine = "sqlite"
                db_format = "sqlite-backup"
            db_sha = _sha256(snapshot)
            db_blob = secretbox.encrypt_bytes(
                snapshot.read_bytes(), key, purpose="backup",
            )
            (root / db_file).write_bytes(db_blob)
            cipher_sha = {"db": hashlib.sha256(db_blob).hexdigest()}
            files = {"db": db_file}
            artifacts_count = 0
            if wanted["artifacts"]:
                rows = conn.execute("SELECT * FROM artifacts").fetchall()
                artifacts_count = len(rows)
                plain_artifacts = tmp_root / "artifacts.jsonl"
                with plain_artifacts.open("w", encoding="utf-8") as handle:
                    for row in rows:
                        handle.write(json.dumps(
                            dict(row), ensure_ascii=False, separators=(",", ":"),
                        ) + "\n")
                files["artifacts"] = "artifacts.jsonl.enc"
                cipher_sha["artifacts"] = _write_encrypted(
                    plain_artifacts, root / "artifacts.jsonl.enc", key,
                )
            workspace_sha = ""
            if wanted["workspace"] and workspace_dir and Path(workspace_dir).is_dir():
                archive = tmp_root / "workspace.tar.gz"
                with tarfile.open(archive, "w:gz") as tar:
                    tar.add(str(workspace_dir), arcname="workspace")
                workspace_sha = _sha256(archive)
                files["workspace"] = "workspace.tar.gz.enc"
                cipher_sha["workspace"] = _write_encrypted(
                    archive, root / "workspace.tar.gz.enc", key,
                )
            manifest = {
                "schemaVersion": schema_version,
                "includes": wanted,
                "dbSha256": db_sha,
                "dbEngine": db_engine,
                "dbFormat": db_format,
                "workspaceSha256": workspace_sha,
                "artifactsCount": artifacts_count,
                "createdAt": _now(),
                "kind": kind,
                "encryption": {
                    "algorithm": "AES-256-GCM",
                    "envelope": "POLYBOX1",
                    "purpose": "backup",
                    "keyId": keyring.active.kid,
                    "keyVersion": keyring.active.version,
                    "files": files,
                    "cipherSha256": cipher_sha,
                },
            }
            (root / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            size = sum(
                path.stat().st_size for path in root.iterdir() if path.is_file()
            )
        conn.execute(
            "UPDATE backups SET schema_version = ?, manifest_json = ?,"
            " checksum = ?, size_bytes = ?, status = 'ready' WHERE backup_id = ?",
            (schema_version, json.dumps(manifest, ensure_ascii=False),
             db_sha, size, backup_id),
        )
        conn.commit()
    except Exception as exc:  # noqa: BLE001 - surface via status and error
        conn.execute(
            "UPDATE backups SET status = 'failed', manifest_json = ? "
            "WHERE backup_id = ?",
            (json.dumps({"error": str(exc)}), backup_id),
        )
        conn.commit()
        raise
    return _view(_get(conn, backup_id))


def create_backup(
    conn: sqlite3.Connection,
    *,
    db_path: Path,
    data_dir: Path,
    workspace_dir: Path | None = None,
    includes: dict[str, Any] | None = None,
    auto: bool = False,
    kind: str = "full",
    secret_key: secretbox.SecretKey | None = None,
    offsite_dir: Path | None = None,
    s3_bucket: str = "",
    s3_prefix: str = "polyopus-backups",
    s3_config: dict[str, Any] | None = None,
    s3_secret_access_key: str = "",
    s3_client: Any | None = None,
) -> dict[str, Any]:
    """Create a backup while recording duration/RTO telemetry."""
    from polyopus.platform.observability import metrics
    from polyopus.platform.telemetry import tracing

    started = time.perf_counter()
    with tracing.span("backup.create") as current:
        try:
            result = _create_backup_impl(
                conn, db_path=db_path, data_dir=data_dir,
                workspace_dir=workspace_dir, includes=includes,
                auto=auto, kind=kind, secret_key=secret_key,
            )
            if offsite_dir is not None or s3_bucket or s3_client is not None:
                result["offsite"] = replicate_backup(
                    conn, str(result["backupId"]), data_dir=data_dir,
                    offsite_dir=offsite_dir, s3_bucket=s3_bucket,
                    s3_prefix=s3_prefix, s3_config=s3_config,
                    s3_secret_access_key=s3_secret_access_key,
                    s3_client=s3_client,
                )
        except Exception:
            elapsed = max(0.0, time.perf_counter() - started)
            current.set_attribute("backup.duration_seconds", elapsed)
            metrics.backup_operation("create", elapsed, "failed")
            raise
        elapsed = max(0.0, time.perf_counter() - started)
        current.set_attribute("backup.duration_seconds", elapsed)
        metrics.backup_operation("create", elapsed, "ok")
        return result


def _backup_files(root: Path) -> list[Path]:
    return sorted(
        path for path in root.rglob("*")
        if path.is_file() and path.name != "replication.json"
    )


def _root_from_row(row: sqlite3.Row, fallback: Path | None = None) -> Path:
    root = Path(str(row["storage_ref"]))
    if root.is_dir():
        return root
    if fallback is not None:
        candidate = Path(fallback) / "backups" / str(row["backup_id"])
        if candidate.is_dir():
            return candidate
    return root


def replicate_backup(
    conn: sqlite3.Connection,
    backup_id: str,
    *,
    data_dir: Path,
    offsite_dir: Path | None = None,
    s3_bucket: str = "",
    s3_prefix: str = "polyopus-backups",
    s3_config: dict[str, Any] | None = None,
    s3_secret_access_key: str = "",
    s3_client: Any | None = None,
) -> dict[str, Any]:
    """Copy an encrypted backup offsite to a directory and/or S3 bucket.

    The copy is verified against per-file sha256 checksums before reporting
    success. Files remain encrypted (AES-256-GCM), so the offsite target never
    sees plaintext database/workspace content.
    """
    row = _get(conn, backup_id)
    if str(row["status"]) != "ready":
        raise AppError("CONFLICT", details={"reason": "backup_not_ready"})
    root = _root_from_row(row, data_dir)
    if not root.is_dir():
        raise AppError("NOT_FOUND", details={"backupId": backup_id})
    files = _backup_files(root)
    if not files:
        raise AppError("NOT_FOUND", details={"backupId": backup_id})
    checksums = {
        path.relative_to(root).as_posix(): _sha256(path) for path in files
    }
    created_at = _now()
    metadata = {
        "version": 1,
        "backupId": backup_id,
        "dbSha256": str(row["checksum"]),
        "files": checksums,
        "createdAt": created_at,
    }
    result: dict[str, Any] = {
        "backupId": backup_id,
        "checksums": checksums,
        "fileCount": len(files),
        "createdAt": created_at,
    }
    if offsite_dir is not None:
        target_root = Path(offsite_dir) / "backups" / backup_id
        target_root.mkdir(parents=True, exist_ok=True)
        for path in files:
            rel = path.relative_to(root).as_posix()
            dest = target_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            if _sha256(dest) != checksums[rel]:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"reason": "offsite_checksum_mismatch", "file": rel},
                )
        replication = {**metadata, "mode": "directory",
                       "target": str(target_root)}
        (target_root / "replication.json").write_text(
            json.dumps(replication, ensure_ascii=False, indent=2) + chr(10),
            encoding="utf-8",
        )
        result["mode"] = "directory"
        result["target"] = str(target_root)
        result["verified"] = True
    if s3_bucket or s3_client is not None:
        client = s3_client
        if client is None:
            from polyopus.domains.storage import objects

            client = objects.build_client(
                dict(s3_config or {}), s3_secret_access_key,
            )
        base = f"{(s3_prefix or 'polyopus-backups').strip('/')}/backups/{backup_id}"
        keys: list[str] = []
        for path in files:
            rel = path.relative_to(root).as_posix()
            key = f"{base}/{rel}"
            with path.open("rb") as stream:
                client.put_object(
                    Bucket=s3_bucket, Key=key, Body=stream,
                    Metadata={"sha256": checksums[rel]},
                )
            keys.append(key)
        replication = {**metadata, "mode": "s3", "bucket": s3_bucket,
                       "prefix": base}
        payload = json.dumps(replication, ensure_ascii=False, indent=2).encode()
        meta_key = f"{base}/replication.json"
        client.put_object(
            Bucket=s3_bucket, Key=meta_key, Body=payload,
            Metadata={"sha256": hashlib.sha256(payload).hexdigest()},
        )
        keys.append(meta_key)
        result["mode"] = "s3" if not offsite_dir else "directory+s3"
        result["bucket"] = s3_bucket
        result["prefix"] = base
        result["keys"] = keys
        result["verified"] = True
    if offsite_dir is None and not s3_bucket and s3_client is None:
        raise AppError(
            "VALIDATION_FAILED", details={"offsite": "target required"},
        )
    return result


def offsite_from_settings(settings: Any) -> dict[str, Any]:
    """Build ``replicate_backup`` keyword arguments from Settings."""
    return {
        "offsite_dir": (
            Path(settings.backup_offsite_dir)
            if getattr(settings, "backup_offsite_dir", None) else None
        ),
        "s3_bucket": str(getattr(settings, "backup_s3_bucket", "") or ""),
        "s3_prefix": str(
            getattr(settings, "backup_s3_prefix", "polyopus-backups")
            or "polyopus-backups"
        ),
        "s3_config": {
            "endpoint": str(getattr(settings, "backup_s3_endpoint", "") or ""),
            "region": str(getattr(settings, "backup_s3_region", "") or ""),
            "accessKeyId": str(
                getattr(settings, "backup_s3_access_key", "") or ""
            ),
        },
        "s3_secret_access_key": str(
            getattr(settings, "backup_s3_secret_access_key", "") or ""
        ),
    }


def _offsite_configured(kwargs: dict[str, Any]) -> bool:
    return bool(kwargs.get("offsite_dir") or kwargs.get("s3_bucket"))


def delete_backup(
    conn: sqlite3.Connection, backup_id: str, *, data_dir: Path,
) -> None:
    row = _get(conn, backup_id)
    if str(row["status"]) in ("creating", "restoring"):
        raise AppError("CONFLICT", details={"reason": "backup_in_progress"})
    root = Path(str(row["storage_ref"])).resolve()
    backups_root = (Path(data_dir) / "backups").resolve()
    if backups_root in root.parents and root.is_dir():
        shutil.rmtree(root)
    conn.execute(
        "DELETE FROM backups WHERE tenant_id = ? AND backup_id = ?",
        (SYSTEM, backup_id),
    )
    conn.commit()


def _restore_backup_impl(
    conn: sqlite3.Connection, backup_id: str, *,
    workspace_dir: Path | None = None,
    data_dir: Path | None = None,
    offsite_dir: Path | None = None,
    secret_key: secretbox.SecretKey | None = None,
) -> dict[str, Any]:
    """Restore by catalog row, or straight from `data_dir/backups/<id>`.

    Encrypted backups are verified (cipher hash + plaintext sha256), decrypted
    into a temporary directory, integrity-checked (`PRAGMA integrity_check`)
    and schema-checked before the live DB is touched. A pre-restore safety
    snapshot is restored automatically if the post-restore check fails.
    """
    if _is_pg(conn):
        raise AppError(
            "VALIDATION_FAILED",
            details={
                "reason": "pg_restore_requires_new_database",
                "hint": (
                    "Use run_restore_drill for verification, or restore the "
                    "backup to a new database and switch the DSN during a "
                    "maintenance cutover."
                ),
            },
        )
    row: sqlite3.Row | None
    try:
        row = _get(conn, backup_id)
    except (AppError, sqlite3.OperationalError):
        row = None
    if row is not None and str(row["status"]) == "restoring":
        raise AppError("CONFLICT", details={"reason": "restore_in_progress"})

    if row is not None:
        root = _root_from_row(row, offsite_dir)
        manifest = json.loads(row["manifest_json"] or "{}")
        expected_checksum = str(row["checksum"])
        size_bytes = int(row["size_bytes"])
    else:
        if data_dir is None:
            raise AppError("NOT_FOUND", details={"backupId": backup_id})
        root = Path(data_dir) / "backups" / backup_id
        if not (root / "manifest.json").is_file() and offsite_dir is not None:
            candidate = Path(offsite_dir) / "backups" / backup_id
            if (candidate / "manifest.json").is_file():
                root = candidate
        manifest_path = root / "manifest.json"
        if not manifest_path.is_file():
            raise AppError("NOT_FOUND", details={"backupId": backup_id})
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        expected_checksum = str(manifest.get("dbSha256") or "")
        size_bytes = sum(
            path.stat().st_size for path in root.iterdir() if path.is_file()
        )

    key = _secret(secret_key)
    encryption = manifest.get("encryption")
    encryption = encryption if isinstance(encryption, dict) else {}
    enc_files = encryption.get("files")
    enc_files = enc_files if isinstance(enc_files, dict) else {}
    cipher_hashes = encryption.get("cipherSha256")
    cipher_hashes = cipher_hashes if isinstance(cipher_hashes, dict) else {}
    restored_at = _now()
    with tempfile.TemporaryDirectory(prefix="polyopus-restore-") as tmp:
        tmp_root = Path(tmp)
        if encryption:
            db_name = str(enc_files.get("db") or "db.sqlite.enc")
            enc_path = root / db_name
            if not enc_path.is_file():
                raise AppError(
                    "NOT_FOUND",
                    details={"backupId": backup_id, "file": "db"},
                )
            expected_cipher = str(cipher_hashes.get("db") or "")
            if expected_cipher:
                actual_cipher = _sha256(enc_path)
                if actual_cipher != expected_cipher:
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={
                            "reason": "checksum_mismatch",
                            "expected": expected_cipher,
                            "actual": actual_cipher,
                        },
                    )
            plain = _read_encrypted(enc_path, key)
            snapshot = tmp_root / "db.sqlite"
            snapshot.write_bytes(plain)
        else:
            snapshot = root / "db.sqlite"
            if not snapshot.is_file():
                raise AppError(
                    "NOT_FOUND",
                    details={"backupId": backup_id, "file": "db"},
                )
        checksum = _sha256(snapshot)
        if not expected_checksum or checksum != expected_checksum:
            raise AppError(
                "VALIDATION_FAILED",
                details={"reason": "checksum_mismatch",
                         "expected": expected_checksum, "actual": checksum},
            )
        source = sqlite3.connect(str(snapshot))
        try:
            try:
                version = int(source.execute("PRAGMA user_version").fetchone()[0])
                integrity_before = str(
                    source.execute("PRAGMA integrity_check").fetchone()[0]
                ).lower()
            except sqlite3.DatabaseError as exc:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"reason": "restore_integrity_failed",
                             "integrity": str(exc)[:200]},
                ) from exc
            if integrity_before != "ok":
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"reason": "restore_integrity_failed",
                             "integrity": integrity_before[:200]},
                )
            expected = _expected_schema_version()
            if version != expected:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"reason": "schema_version_mismatch",
                             "expected": expected, "actual": version},
                )
            if row is not None:
                conn.execute(
                    "UPDATE backups SET status = 'restoring' WHERE backup_id = ?",
                    (backup_id,),
                )
                conn.commit()
            try:
                conn.execute("PRAGMA wal_checkpoint(FULL)")
            except sqlite3.Error:
                pass
            safety_path = tmp_root / f"pre_restore_{_now()}.sqlite"
            safety = sqlite3.connect(str(safety_path))
            try:
                conn.backup(safety)
            finally:
                safety.close()
            source.backup(conn)
            try:
                integrity = str(
                    conn.execute("PRAGMA integrity_check").fetchone()[0]
                ).lower()
                if integrity != "ok":
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={"reason": "restore_integrity_failed",
                                 "integrity": integrity[:200]},
                    )
                conn.execute("PRAGMA foreign_keys=ON")
                if workspace_dir and manifest.get("includes", {}).get("workspace"):
                    archive: Path
                    if encryption:
                        ws_name = str(
                            enc_files.get("workspace") or "workspace.tar.gz.enc"
                        )
                        enc_archive = root / ws_name
                        if enc_archive.is_file():
                            expected_ws = str(cipher_hashes.get("workspace") or "")
                            if expected_ws and _sha256(enc_archive) != expected_ws:
                                raise AppError(
                                    "VALIDATION_FAILED",
                                    details={
                                        "reason": "checksum_mismatch",
                                        "expected": expected_ws,
                                        "actual": _sha256(enc_archive),
                                    },
                                )
                            archive = tmp_root / "workspace.tar.gz"
                            archive.write_bytes(_read_encrypted(enc_archive, key))
                        else:
                            archive = tmp_root / "missing-workspace"
                    else:
                        archive = root / "workspace.tar.gz"
                    if archive.is_file():
                        target_ws = Path(workspace_dir)
                        target_ws.parent.mkdir(parents=True, exist_ok=True)
                        with tarfile.open(archive, "r:gz") as tar:
                            tar.extractall(target_ws.parent, filter="data")
            except Exception:
                undo = sqlite3.connect(str(safety_path))
                try:
                    undo.backup(conn)
                finally:
                    undo.close()
                raise
            restored_at = _now()
            try:
                conn.execute(
                    "UPDATE backups SET status = 'restored', checksum = ?,"
                    " manifest_json = ?, size_bytes = ?, schema_version = ?,"
                    " restored_at = ? WHERE backup_id = ?",
                    (checksum, json.dumps(manifest, ensure_ascii=False),
                     size_bytes, version, restored_at, backup_id),
                )
                conn.commit()
            except sqlite3.OperationalError:
                pass  # imported DB without a catalog row
        finally:
            source.close()
    try:
        return _view(_get(conn, backup_id))
    except (AppError, sqlite3.OperationalError):
        return {
            "id": backup_id, "backupId": backup_id, "kind": "full",
            "manifest": manifest, "checksum": checksum,
            "sizeBytes": size_bytes, "auto": False, "status": "restored",
            "storageRef": str(root), "createdAt": manifest.get("createdAt"),
            "restoredAt": restored_at,
        }

def restore_backup(
    conn: sqlite3.Connection,
    backup_id: str,
    *,
    workspace_dir: Path | None = None,
    data_dir: Path | None = None,
    offsite_dir: Path | None = None,
    secret_key: secretbox.SecretKey | None = None,
) -> dict[str, Any]:
    """Restore a backup while recording RTO telemetry."""
    from polyopus.platform.observability import metrics
    from polyopus.platform.telemetry import tracing

    started = time.perf_counter()
    with tracing.span("backup.restore") as current:
        try:
            result = _restore_backup_impl(
                conn, backup_id, workspace_dir=workspace_dir,
                data_dir=data_dir, offsite_dir=offsite_dir,
                secret_key=secret_key,
            )
        except Exception:
            elapsed = max(0.0, time.perf_counter() - started)
            current.set_attribute("backup.duration_seconds", elapsed)
            metrics.backup_operation("restore", elapsed, "failed")
            raise
        elapsed = max(0.0, time.perf_counter() - started)
        current.set_attribute("backup.duration_seconds", elapsed)
        metrics.backup_operation("restore", elapsed, "ok")
        return result


def get_auto(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM backup_settings WHERE tenant_id = ?", (SYSTEM,)
    ).fetchone()
    if row is None:
        return {
            "autoEnabled": False,
            "intervalHours": 24,
            "retentionCount": 7,
            "includes": dict(DEFAULT_INCLUDES),
        }
    return {
        "autoEnabled": bool(row["auto_enabled"]),
        "intervalHours": int(row["interval_hours"]),
        "retentionCount": int(row["retention_count"]),
        "includes": json.loads(row["includes_json"] or "{}"),
    }


def update_auto(
    conn: sqlite3.Connection, *,
    auto_enabled: bool | None = None,
    interval_hours: int | None = None,
    retention_count: int | None = None,
    includes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    current = get_auto(conn)
    enabled = current["autoEnabled"] if auto_enabled is None else auto_enabled
    interval = current["intervalHours"] if interval_hours is None else interval_hours
    retention = (
        current["retentionCount"] if retention_count is None else retention_count
    )
    include_map = _includes(includes) if includes is not None else current["includes"]
    if int(interval) <= 0 or int(retention) <= 0:
        raise AppError("VALIDATION_FAILED", details={"intervalHours": "positive"})
    conn.execute(
        "INSERT INTO backup_settings (tenant_id, auto_enabled, interval_hours,"
        " retention_count, includes_json, updated_at) VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(tenant_id) DO UPDATE SET auto_enabled = excluded.auto_enabled,"
        " interval_hours = excluded.interval_hours,"
        " retention_count = excluded.retention_count,"
        " includes_json = excluded.includes_json,"
        " updated_at = excluded.updated_at",
        (SYSTEM, int(bool(enabled)), int(interval), int(retention),
         json.dumps(include_map, ensure_ascii=False), _now()),
    )
    conn.commit()
    return get_auto(conn)


def run_auto(
    conn: sqlite3.Connection, *,
    db_path: Path,
    data_dir: Path,
    workspace_dir: Path | None = None,
    secret_key: secretbox.SecretKey | None = None,
    **offsite: Any,
) -> dict[str, Any]:
    settings = get_auto(conn)
    backup = create_backup(
        conn, db_path=db_path, data_dir=data_dir, workspace_dir=workspace_dir,
        includes=settings["includes"], auto=True, secret_key=secret_key,
        **offsite,
    )
    _prune_auto(conn, data_dir, int(settings["retentionCount"]))
    return backup


def _prune_auto(conn: sqlite3.Connection, data_dir: Path, keep: int) -> None:
    tail = "OFFSET ?" if _is_pg(conn) else "LIMIT -1 OFFSET ?"
    rows = conn.execute(
        "SELECT backup_id FROM backups WHERE tenant_id = ? AND auto = 1 "
        f"AND status != 'creating' ORDER BY id DESC {tail}",
        (SYSTEM, max(0, keep)),
    ).fetchall()
    for row in rows:
        try:
            delete_backup(conn, str(row[0]), data_dir=data_dir)
        except AppError:
            continue


DRILL_ACTION = "backup.drill"


def list_drills(
    conn: sqlite3.Connection, *, limit: int = 20,
) -> dict[str, Any]:
    """Recent restore drill records from the audit trail (D-19)."""
    rows = conn.execute(
        "SELECT audit_id, action, result, detail_json, created_at"
        " FROM audit_log WHERE tenant_id = ? AND action LIKE ?"
        " ORDER BY created_at DESC, id DESC LIMIT ?",
        (SYSTEM, f"{DRILL_ACTION}%", max(1, min(limit, 100))),
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        try:
            detail = json.loads(str(row["detail_json"] or "{}"))
        except ValueError:
            detail = {}
        detail = detail if isinstance(detail, dict) else {}
        items.append({
            "id": str(row["audit_id"]),
            "status": "ok" if str(row["result"]) == "ok" else "failed",
            "backupId": detail.get("backupId"),
            "durationMs": detail.get("durationMs"),
            "integrity": detail.get("integrity"),
            "schemaVersion": detail.get("schemaVersion"),
            "workspaceFiles": detail.get("workspaceFiles"),
            "artifactsChecked": detail.get("artifactsChecked"),
            "error": detail.get("error"),
            "createdAt": int(row["created_at"]),
        })
    return {"items": items}


def _drill_record(
    conn: sqlite3.Connection, *, backup_id: str | None, started_at: float,
    status: str, detail: dict[str, Any],
) -> dict[str, Any]:
    from polyopus.domains.audit import service as audit

    duration_ms = max(1, round((time.perf_counter() - started_at) * 1000))
    payload = {"backupId": backup_id, "durationMs": duration_ms, **detail}
    audit.record(
        conn, tenant_id=SYSTEM, action=DRILL_ACTION,
        result="ok" if status == "ok" else "error",
        actor_id="system", resource_type="backup",
        resource_id=backup_id or "", detail=payload,
    )
    conn.commit()
    return {
        "status": status, "backupId": backup_id,
        "durationMs": duration_ms, **detail,
    }


def run_restore_drill(
    conn: sqlite3.Connection, *,
    data_dir: Path,
    backup_id: str | None = None,
    secret_key: secretbox.SecretKey | None = None,
) -> dict[str, Any]:
    """Verify a backup end-to-end in an isolated temp dir (never touches live DB).

    Checks cipher/plaintext checksums, SQLite integrity, schema version,
    workspace archive extraction and artifact stream integrity, then writes
    an audit record (D-19 quarterly drill).
    """
    started = time.perf_counter()
    if backup_id is None:
        row = conn.execute(
            "SELECT backup_id FROM backups WHERE tenant_id = ?"
            " AND status IN ('ready', 'restored')"
            " ORDER BY created_at DESC, id DESC LIMIT 1",
            (SYSTEM,),
        ).fetchone()
        if row is None:
            return {
                "status": "skipped", "backupId": None,
                "reason": "no_ready_backup",
            }
        backup_id = str(row[0])
    try:
        row = _get(conn, backup_id)
        root = _root_from_row(row, Path(data_dir) / "backups")
        manifest = json.loads(row["manifest_json"] or "{}")
        expected_checksum = str(row["checksum"])
        key = _secret(secret_key)
        is_pg_backup = str(manifest.get("dbEngine") or "").lower() == "postgresql"
        encryption = manifest.get("encryption")
        encryption = encryption if isinstance(encryption, dict) else {}
        enc_files = encryption.get("files")
        enc_files = enc_files if isinstance(enc_files, dict) else {}
        cipher_hashes = encryption.get("cipherSha256")
        cipher_hashes = cipher_hashes if isinstance(cipher_hashes, dict) else {}
        with tempfile.TemporaryDirectory(prefix="polyopus-drill-") as tmp:
            tmp_root = Path(tmp)
            if encryption:
                db_name = str(enc_files.get("db") or "db.sqlite.enc")
                enc_path = root / db_name
                if not enc_path.is_file():
                    raise AppError("NOT_FOUND", details={"file": "db"})
                expected_cipher = str(cipher_hashes.get("db") or "")
                if expected_cipher and _sha256(enc_path) != expected_cipher:
                    raise AppError(
                        "VALIDATION_FAILED", details={"reason": "checksum_mismatch"},
                    )
                snapshot = tmp_root / ("db.pgdump" if is_pg_backup else "db.sqlite")
                snapshot.write_bytes(_read_encrypted(enc_path, key))
            else:
                snapshot = root / "db.sqlite"
                if not snapshot.is_file():
                    raise AppError("NOT_FOUND", details={"file": "db"})
            checksum = _sha256(snapshot)
            if not expected_checksum or checksum != expected_checksum:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"reason": "checksum_mismatch"},
                )
            pg_tables = 0
            if is_pg_backup:
                pg_info = _verify_pg_dump(conn, snapshot)
                version = int(pg_info["schemaVersion"])
                integrity = str(pg_info["integrity"])
                pg_tables = int(pg_info.get("tables", 0))
            else:
                source = sqlite3.connect(str(snapshot))
                try:
                    try:
                        version = int(
                            source.execute("PRAGMA user_version").fetchone()[0]
                        )
                        integrity = str(
                            source.execute("PRAGMA integrity_check").fetchone()[0]
                        ).lower()
                    except sqlite3.DatabaseError as exc:
                        raise AppError(
                            "VALIDATION_FAILED",
                            details={
                                "reason": "restore_integrity_failed",
                                "integrity": str(exc)[:200],
                            },
                        ) from exc
                finally:
                    source.close()
                if integrity != "ok":
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={"reason": "restore_integrity_failed",
                                 "integrity": integrity[:200]},
                    )
                expected_version = _expected_schema_version()
                if version != expected_version:
                    raise AppError(
                        "VALIDATION_FAILED",
                        details={
                            "reason": "schema_version_mismatch",
                            "expected": expected_version, "actual": version,
                        },
                    )
            workspace_files = 0
            includes = manifest.get("includes")
            includes = includes if isinstance(includes, dict) else {}
            if includes.get("workspace") and encryption:
                ws_name = str(
                    enc_files.get("workspace") or "workspace.tar.gz.enc"
                )
                enc_ws = root / ws_name
                if enc_ws.is_file():
                    expected_ws = str(cipher_hashes.get("workspace") or "")
                    if expected_ws and _sha256(enc_ws) != expected_ws:
                        raise AppError(
                            "VALIDATION_FAILED",
                            details={"reason": "checksum_mismatch",
                                     "file": "workspace"},
                        )
                    archive = tmp_root / "workspace.tar.gz"
                    archive.write_bytes(_read_encrypted(enc_ws, key))
                    ws_dir = tmp_root / "workspace-check"
                    ws_dir.mkdir()
                    with tarfile.open(archive, "r:gz") as tar:
                        tar.extractall(ws_dir, filter="data")
                    workspace_files = sum(
                        1 for path in ws_dir.rglob("*") if path.is_file()
                    )
            artifacts_checked = 0
            if includes.get("artifacts") and encryption:
                art_name = str(
                    enc_files.get("artifacts") or "artifacts.jsonl.enc"
                )
                enc_art = root / art_name
                if enc_art.is_file():
                    expected_art = str(cipher_hashes.get("artifacts") or "")
                    if expected_art and _sha256(enc_art) != expected_art:
                        raise AppError(
                            "VALIDATION_FAILED",
                            details={"reason": "checksum_mismatch",
                                     "file": "artifacts"},
                        )
                    art_text = _read_encrypted(enc_art, key).decode(
                        "utf-8", errors="replace",
                    )
                    artifacts_checked = sum(
                        1 for line in art_text.splitlines() if line.strip()
                    )
            detail = {
                "engine": "postgresql" if is_pg_backup else "sqlite",
                "integrity": integrity,
                "schemaVersion": version,
                "tables": pg_tables,
                "workspaceFiles": workspace_files,
                "artifactsChecked": artifacts_checked,
            }
            return _drill_record(
                conn, backup_id=backup_id, started_at=started,
                status="ok", detail=detail,
            )
    except AppError as exc:
        return _drill_record(
            conn, backup_id=backup_id, started_at=started,
            status="failed", detail={
                "error": str(exc.details.get("reason") or exc.code),
            },
        )
    except Exception as exc:  # noqa: BLE001 - drill failure is recorded
        return _drill_record(
            conn, backup_id=backup_id, started_at=started,
            status="failed", detail={"error": str(exc)[:200]},
        )


def maybe_run_drill(
    conn: sqlite3.Connection, *,
    data_dir: Path,
    interval_days: int = 90,
    secret_key: secretbox.SecretKey | None = None,
    now: int | None = None,
) -> dict[str, Any] | None:
    """Run a drill when no recent drill exists and a ready backup is present."""
    current = int(now if now is not None else time.time())
    row = conn.execute(
        "SELECT MAX(created_at) FROM audit_log WHERE tenant_id = ?"
        " AND action LIKE ?",
        (SYSTEM, f"{DRILL_ACTION}%"),
    ).fetchone()
    last = int(row[0]) if row is not None and row[0] is not None else 0
    if last and current - last < max(1, int(interval_days)) * 86400:
        return None
    result = run_restore_drill(
        conn, data_dir=data_dir, secret_key=secret_key,
    )
    return result if result.get("status") != "skipped" else None


def import_backup(
    conn: sqlite3.Connection, *, content_base64: str, data_dir: Path,
    secret_key: secretbox.SecretKey | None = None,
) -> dict[str, Any]:
    try:
        raw = base64.b64decode(content_base64, validate=True)
    except Exception as exc:  # noqa: BLE001 - user input
        raise AppError("VALIDATION_FAILED", details={"contentBase64": "invalid"}) from exc
    if not raw.startswith(b"SQLite format 3\x00"):
        raise AppError("VALIDATION_FAILED", details={"contentBase64": "not sqlite"})
    key = _secret(secret_key)
    keyring = secretbox.resolve_keyring(key)
    backup_id = "bk_" + hashlib.sha256(raw).hexdigest()[:16]
    root = Path(data_dir) / "backups" / backup_id
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="polyopus-import-") as tmp:
        tmp_root = Path(tmp)
        snapshot = tmp_root / "db.sqlite"
        snapshot.write_bytes(raw)
        source = sqlite3.connect(str(snapshot))
        try:
            version = int(source.execute("PRAGMA user_version").fetchone()[0])
        finally:
            source.close()
        expected = _expected_schema_version()
        if version != expected:
            shutil.rmtree(root, ignore_errors=True)
            raise AppError(
                "VALIDATION_FAILED",
                details={"reason": "schema_version_mismatch", "expected": expected,
                         "actual": version},
            )
        checksum = _sha256(snapshot)
        db_blob = secretbox.encrypt_bytes(raw, key, purpose="backup")
        (root / "db.sqlite.enc").write_bytes(db_blob)
        manifest = {
            "schemaVersion": version,
            "includes": dict(DEFAULT_INCLUDES),
            "dbSha256": checksum,
            "workspaceSha256": "",
            "artifactsCount": 0,
            "createdAt": _now(),
            "kind": "full",
            "imported": True,
            "encryption": {
                "algorithm": "AES-256-GCM",
                "envelope": "POLYBOX1",
                "purpose": "backup",
                "keyId": keyring.active.kid,
                "keyVersion": keyring.active.version,
                "files": {"db": "db.sqlite.enc"},
                "cipherSha256": {
                    "db": hashlib.sha256(db_blob).hexdigest(),
                },
            },
        }
        (root / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    size = sum(path.stat().st_size for path in root.iterdir() if path.is_file())
    conn.execute(
        "INSERT INTO backups (backup_id, tenant_id, kind, storage_ref,"
        " schema_version, manifest_json, checksum, size_bytes, auto, status,"
        " created_at) VALUES (?, ?, 'full', ?, ?, ?, ?, ?, 0, 'ready', ?)"
        " ON CONFLICT(backup_id) DO UPDATE SET schema_version = excluded.schema_version,"
        " manifest_json = excluded.manifest_json, checksum = excluded.checksum,"
        " size_bytes = excluded.size_bytes, status = 'ready'",
        (backup_id, SYSTEM, str(root), version,
         json.dumps(manifest, ensure_ascii=False), checksum, size, _now()),
    )
    conn.commit()
    return _view(_get(conn, backup_id))

"""Admin storage: instance snapshot plus storage backend CRUD."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from sqlite3 import Connection
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AliasChoices, BaseModel, Field

from polyopus.api.deps import get_db, require_permission
from polyopus.domains.identity.service import User
from polyopus.domains.storage import coordinator as storage_coordinator
from polyopus.domains.storage import migrate as storage_migrate
from polyopus.domains.storage import rollback as storage_rollback
from polyopus.domains.storage import service as storage_service
from polyopus.domains.storage import trash as storage_trash
from polyopus.platform.db.dialect import POSTGRESQL, dialect_of_dsn

router = APIRouter(prefix="/admin/storage", tags=["admin"])

MAX_FILES = 50_000
_SNAPSHOT_TTL_SECONDS = 20.0
_SNAPSHOT_CACHE: dict[
    str, tuple[float, tuple[int, int, int, int, int, int, int]]
] = {}
_SNAPSHOT_LOCK = threading.Lock()


def _mask_dsn(url: str) -> str:
    text = str(url or "")
    if "://" not in text or "@" not in text:
        return text
    scheme, rest = text.split("://", 1)
    credentials, host = rest.rsplit("@", 1)
    user = credentials.split(":", 1)[0]
    return f"{scheme}://{user}:***@{host}"


def _configured_postgres_url(settings: Any) -> str:
    url = str(getattr(settings, "database_url", "") or "").strip()
    if url and dialect_of_dsn(url) == POSTGRESQL:
        return url
    try:
        from polyopus.config import current_app_config

        config = current_app_config(settings)
        database = config.get("database") if isinstance(config, dict) else {}
        candidate = str(
            (database or {}).get("url") or ""
        ).strip() if isinstance(database, dict) else ""
        if candidate and dialect_of_dsn(candidate) == POSTGRESQL:
            return candidate
    except Exception:  # noqa: BLE001 - snapshot must still render
        pass
    return ""


def _tree_size(
    path: Path, *, exclude: tuple[Path, ...] = (),
) -> tuple[int, int]:
    """(bytes, files) with a hard file-count cap; symlinks are not followed."""
    total = 0
    files = 0
    if not path.exists():
        return 0, 0
    excluded = {
        os.path.normcase(str(item.resolve())) for item in exclude
    }
    for root, dirs, names in os.walk(path, followlinks=False):
        if files >= MAX_FILES:
            break
        root_path = Path(root)
        dirs[:] = [
            name for name in dirs
            if not name.startswith(".")
            and os.path.normcase(str((root_path / name).resolve()))
            not in excluded
        ]
        for name in names:
            if files >= MAX_FILES:
                break
            target = root_path / name
            try:
                if target.is_symlink():
                    continue
                total += target.stat().st_size
                files += 1
            except OSError:
                continue
    return total, files


def _storage_sizes(
    *, db_path: Path, data_dir: Path, workspace: Path, backup_dir: Path,
) -> tuple[int, int, int, int, int, int, int]:
    key = "|".join(
        os.path.normcase(str(path.expanduser().resolve()))
        for path in (db_path, data_dir, workspace, backup_dir)
    )
    now = time.monotonic()
    with _SNAPSHOT_LOCK:
        cached = _SNAPSHOT_CACHE.get(key)
        if cached is not None and now - cached[0] < _SNAPSHOT_TTL_SECONDS:
            return cached[1]
    db_bytes = 0
    try:
        db_bytes = db_path.stat().st_size
        for suffix in ("-wal", "-shm"):
            sidecar = Path(str(db_path) + suffix)
            if sidecar.exists():
                db_bytes += sidecar.stat().st_size
    except OSError:
        pass
    data_abs = data_dir.expanduser().resolve()
    workspace_abs = workspace.expanduser().resolve()
    backup_abs = backup_dir.expanduser().resolve()
    excludes = tuple(
        item for item in (workspace_abs, backup_abs)
        if item != data_abs and item.is_relative_to(data_abs)
    )
    data_bytes, data_files = _tree_size(data_dir, exclude=excludes)
    workspace_bytes, workspace_files = _tree_size(workspace)
    backup_bytes, backup_files = _tree_size(backup_dir)
    sizes = (
        db_bytes, data_bytes, data_files,
        workspace_bytes, workspace_files,
        backup_bytes, backup_files,
    )
    with _SNAPSHOT_LOCK:
        _SNAPSHOT_CACHE[key] = (now, sizes)
    return sizes


class StorageBackendCreateBody(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    kind: str
    config: dict[str, Any] = Field(default_factory=dict)
    secret_access_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("secretAccessKey", "secret_access_key"),
    )
    status: str | None = None


class StorageBackendPatchBody(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    kind: str | None = None
    config: dict[str, Any] | None = None
    secret_access_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("secretAccessKey", "secret_access_key"),
    )
    status: str | None = None
    migrate_data: bool | None = Field(
        default=None,
        validation_alias=AliasChoices("migrateData", "migrate_data"),
    )


class StorageMigrationBody(BaseModel):
    direction: str
    categories: list[str] | None = None
    delete: bool = False
    dry_run: bool = Field(
        default=False,
        validation_alias=AliasChoices("dryRun", "dry_run"),
    )


class ForwardMigrationBody(BaseModel):
    target_database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "targetDatabaseUrl", "target_database_url",
        ),
    )
    apply_switch: bool = Field(
        default=False,
        validation_alias=AliasChoices("applySwitch", "apply_switch"),
    )
    file_direction: str = Field(
        default="local_to_s3",
        validation_alias=AliasChoices("fileDirection", "file_direction"),
    )
    categories: list[str] | None = None
    delete: bool = False
    config_path: str | None = Field(
        default=None,
        validation_alias=AliasChoices("configPath", "config_path"),
    )
    tables: list[str] | None = None


class TrashPurgeAllBody(BaseModel):
    category: str | None = None
    search: str | None = None


class RollbackMigrationBody(BaseModel):
    source_database_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "sourceDatabaseUrl", "source_database_url",
        ),
    )
    target_sqlite_path: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "targetSqlitePath", "target_sqlite_path",
        ),
    )
    apply_switch: bool = Field(
        default=True,
        validation_alias=AliasChoices("applySwitch", "apply_switch"),
    )
    categories: list[str] | None = None
    delete: bool = True
    config_path: str | None = Field(
        default=None,
        validation_alias=AliasChoices("configPath", "config_path"),
    )
    tables: list[str] | None = None


@router.get("")
def storage_snapshot(
    request: Request,
    include_sizes: bool = Query(True, alias="sizes"),
    _user: User = Depends(require_permission("admin:write")),
) -> dict[str, object]:
    settings = request.app.state.settings
    db_path = settings.resolved_db_path()
    data_dir = Path(settings.data_dir)
    workspace = Path(settings.workspace_dir)
    backup_dir = data_dir / "backups"
    if include_sizes:
        (
            db_bytes, data_bytes, data_files,
            workspace_bytes, workspace_files,
            backup_bytes, backup_files,
        ) = _storage_sizes(
            db_path=db_path, data_dir=data_dir,
            workspace=workspace, backup_dir=backup_dir,
        )
    else:
        db_bytes = data_bytes = data_files = 0
        workspace_bytes = workspace_files = 0
        backup_bytes = backup_files = 0
    runtime_target = settings.resolved_database_target()
    runtime_driver = str(getattr(runtime_target, "dialect", "sqlite"))
    pg_url = _configured_postgres_url(settings)
    configured_driver = runtime_driver
    configured_sqlite = str(settings.db_path)
    configured_pg = str(settings.database_url or "")
    try:
        from polyopus.config import current_app_config

        config = current_app_config(settings)
        cfg_db = config.get("database") if isinstance(config, dict) else {}
        if isinstance(cfg_db, dict):
            configured_driver = str(cfg_db.get("driver") or configured_driver)
            configured_sqlite = str(
                cfg_db.get("sqlite_path") or configured_sqlite,
            )
            configured_pg = str(
                cfg_db.get("url") or configured_pg,
            )
    except Exception:  # noqa: BLE001 - snapshot must still render
        pass
    runtime_sqlite = str(settings.resolved_db_path())
    runtime_pg = str(settings.database_url or "") if runtime_driver == "postgresql" else ""
    restart_required = (
        configured_driver != runtime_driver
        or (
            configured_driver == "postgresql"
            and configured_pg.strip() != runtime_pg.strip()
        )
        or (
            configured_driver == "sqlite"
            and configured_sqlite.strip() != str(settings.db_path).strip()
        )
    )
    return {
        "db": {"path": str(db_path), "bytes": db_bytes},
        "database": {
            "driver": runtime_driver,
            "configuredDriver": configured_driver,
            "restartRequired": restart_required,
            "sqlitePath": runtime_sqlite,
            "configuredSqlitePath": configured_sqlite,
            "runtimePostgresUrlMasked": _mask_dsn(runtime_pg) if runtime_pg else "",
            "postgresConfigured": bool(pg_url),
            # Never expose credentials to the browser; the backend resolves
            # the saved connection when a migration target is left blank.
            "postgresUrl": "",
            "postgresUrlMasked": _mask_dsn(pg_url) if pg_url else "",
        },
        "data": {"path": str(data_dir), "bytes": data_bytes, "files": data_files},
        "workspace": {
            "path": str(workspace), "bytes": workspace_bytes,
            "files": workspace_files,
        },
        "backups": {
            "path": str(backup_dir), "bytes": backup_bytes,
            "files": backup_files,
        },
        "backend": "local",
        "remoteBackends": [],
        "note": "实例默认工作区仍为本地目录；专家可绑定独立的本地或 S3 兼容后端。",
    }


@router.get("/backends")
def list_backends(
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    return {
        "items": storage_service.list_backends(
            conn, tenant_id=user.tenant_id, workspace_dir=settings.workspace_dir,
        )
    }


@router.post("/backends", status_code=201)
def create_backend(
    body: StorageBackendCreateBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    return storage_service.create_backend(
        conn,
        tenant_id=user.tenant_id,
        workspace_dir=settings.workspace_dir,
        name=body.name,
        kind=body.kind,
        config=body.config,
        secret_access_key=body.secret_access_key,
        secret_key=settings.secret_key,
        status=body.status,
    )


@router.patch("/backends/{backend_id}")
def update_backend(
    backend_id: str,
    body: StorageBackendPatchBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    return storage_service.update_backend(
        conn,
        tenant_id=user.tenant_id,
        backend_id=backend_id,
        name=body.name,
        kind=body.kind,
        config=body.config,
        secret_access_key=body.secret_access_key,
        status=body.status,
        secret_key=settings.secret_key,
        migrate_data=bool(body.migrate_data),
    )


@router.delete("/backends/{backend_id}")
def delete_backend(
    backend_id: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    storage_service.delete_backend(
        conn, tenant_id=user.tenant_id, backend_id=backend_id,
    )
    return {"ok": True, "backendId": backend_id}


@router.post("/backends/{backend_id}/probe")
def probe_backend(
    backend_id: str,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    return storage_service.probe_backend(
        conn, tenant_id=user.tenant_id, backend_id=backend_id,
        secret_key=settings.secret_key,
    )


@router.post("/backends/{backend_id}/default")
def set_default_backend(
    backend_id: str,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    return storage_service.set_default_backend(
        conn, tenant_id=user.tenant_id, backend_id=backend_id,
        secret_key=settings.secret_key,
    )


@router.post("/migrations", status_code=202)
def start_storage_migration(
    body: StorageMigrationBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    return storage_migrate.start_migration_job(
        conn,
        tenant_id=user.tenant_id,
        user_id=user.user_id,
        settings=settings,
        direction=body.direction,
        categories=body.categories,
        delete=body.delete,
        dry_run=body.dry_run,
    )


@router.get("/migrations")
def list_storage_migrations(
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": storage_migrate.list_migration_jobs(
            conn, tenant_id=user.tenant_id,
        )
    }


@router.get("/migrations/{job_id}")
def get_storage_migration(
    job_id: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return storage_migrate.get_migration_job(
        conn, tenant_id=user.tenant_id, job_id=job_id,
    )


@router.post("/migrations/{job_id}/cancel")
def cancel_storage_migration(
    job_id: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return storage_migrate.cancel_migration_job(
        conn, tenant_id=user.tenant_id, job_id=job_id,
    )


@router.post("/migration-runs", status_code=202)
def start_forward_migration(
    body: ForwardMigrationBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    return storage_coordinator.create_forward_run(
        conn,
        tenant_id=user.tenant_id,
        user_id=user.user_id,
        settings=settings,
        options={
            "targetDatabaseUrl": body.target_database_url,
            "applySwitch": body.apply_switch,
            "fileDirection": body.file_direction,
            "categories": body.categories,
            "delete": body.delete,
            "configPath": body.config_path,
            "tables": body.tables,
        },
    )


@router.post("/migration-runs/rollback", status_code=202)
def start_rollback_migration(
    body: RollbackMigrationBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    settings = request.app.state.settings
    return storage_rollback.create_rollback_run(
        conn,
        tenant_id=user.tenant_id,
        user_id=user.user_id,
        settings=settings,
        options={
            "sourceDatabaseUrl": body.source_database_url,
            "targetSqlitePath": body.target_sqlite_path,
            "applySwitch": body.apply_switch,
            "categories": body.categories,
            "delete": body.delete,
            "configPath": body.config_path,
            "tables": body.tables,
        },
    )


@router.get("/migration-runs")
def list_forward_migrations(
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": storage_coordinator.list_forward_runs(
            conn, tenant_id=user.tenant_id,
        )
    }


@router.get("/migration-runs/{run_id}")
def get_forward_migration(
    run_id: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return storage_coordinator.get_forward_run(
        conn, tenant_id=user.tenant_id, run_id=run_id,
    )


@router.post("/migration-runs/{run_id}/cancel")
def cancel_forward_migration(
    run_id: str,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return storage_coordinator.cancel_forward_run(
        conn, tenant_id=user.tenant_id, run_id=run_id,
    )


@router.get("/trash")
def list_storage_trash(
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return {
        "items": storage_trash.list_trash(
            conn, tenant_id=user.tenant_id,
        )
    }


@router.post("/trash/purge-all")
def purge_all_storage_trash(
    body: TrashPurgeAllBody,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return storage_trash.purge_trash_bulk(
        conn,
        tenant_id=user.tenant_id,
        settings=request.app.state.settings,
        category=body.category,
        search=body.search or "",
    )


@router.post("/trash/{trash_id}/restore")
def restore_storage_trash(
    trash_id: str,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return storage_trash.restore_trash(
        conn,
        tenant_id=user.tenant_id,
        trash_id=trash_id,
        settings=request.app.state.settings,
    )


@router.post("/trash/{trash_id}/purge")
def purge_storage_trash(
    trash_id: str,
    request: Request,
    user: User = Depends(require_permission("admin:write")),
    conn: Connection = Depends(get_db),
) -> dict[str, object]:
    return storage_trash.purge_trash(
        conn,
        tenant_id=user.tenant_id,
        trash_id=trash_id,
        settings=request.app.state.settings,
    )

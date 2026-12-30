"""Agent workspace draft projection (docs/03 "文件即配置", phase 1).

The database (``agent_files`` + ``agent_versions``) stays authoritative for
now. Every expert file is mirrored into a per-tenant draft directory:

    <workspace>/.polyopus/tenants/<tenant>/agents/<agent>/draft/<FILE>

Why mirror at all: the workspace gets the stable, inspectable structure the
prototype shows (AGENTS.md / SOUL.md / … per expert) without changing runtime
behaviour. Publishing snapshots and runtime prompt assembly arrive in the next
batch; until then ``sync_agent_files`` is a best-effort projection.

Mirror failures never fail an API call: the DB write already committed.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from pathlib import Path

from polyopus.platform.errors import AppError

logger = logging.getLogger(__name__)

SYSTEM_DIR = ".polyopus"          # legacy layout (migrated on startup)
TENANTS_DIR = "tenants"
SHARED_DIR = "shared"
SCOPE_DIRS = ("outputs", "notes", "uploads")
MAX_FILE_BYTES = 1_000_000
MAX_UPLOAD_BYTES = 10_000_000
_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def check_file_name(name: str) -> str:
    clean = name.strip()
    if not _FILE_NAME.match(clean):
        raise AppError("VALIDATION_FAILED", details={"field": "name"})
    return clean


def relative_parts(name: str) -> list[str]:
    """Validate a nested config path (config files, skills/...)."""
    clean = name.replace("\\", "/").strip().strip("/")
    parts = clean.split("/")
    if not parts or any(not part or part.startswith(".") for part in parts):
        raise AppError("VALIDATION_FAILED", details={"field": "name"})
    for part in parts:
        if not _SEGMENT.match(part):
            raise AppError("VALIDATION_FAILED", details={"field": "name"})
    return parts


def _segment(value: str, field: str) -> str:
    if not _SEGMENT.match(value or ""):
        raise AppError("VALIDATION_FAILED", details={"field": field})
    return value


def tenant_dir(workspace_root: Path, *, tenant_id: str) -> Path:
    return Path(workspace_root).resolve() / TENANTS_DIR / _segment(
        tenant_id, "tenant_id",
    )


def agent_dir(
    workspace_root: Path, *, tenant_id: str, agent_id: str,
) -> Path:
    return (
        tenant_dir(workspace_root, tenant_id=tenant_id)
        / "agents"
        / _segment(agent_id, "agent_id")
    )


def draft_dir(workspace_root: Path, *, tenant_id: str, agent_id: str) -> Path:
    """Draft config files (was `.polyopus/.../draft` before the layout move)."""
    return agent_dir(workspace_root, tenant_id=tenant_id, agent_id=agent_id) / "config"


def ensure_agent_dir(
    workspace_root: Path, *, tenant_id: str, agent_id: str,
) -> Path:
    path = draft_dir(workspace_root, tenant_id=tenant_id, agent_id=agent_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def user_dir(
    workspace_root: Path, *, tenant_id: str, user_id: str,
) -> Path:
    return (
        tenant_dir(workspace_root, tenant_id=tenant_id)
        / "users"
        / _segment(user_id, "user_id")
    )


def scope_root(
    workspace_root: Path, *, tenant_id: str, user_id: str,
    agent_id: str | None = None,
) -> Path:
    """Tool sandbox for one user, optionally narrowed to one expert."""
    base = user_dir(workspace_root, tenant_id=tenant_id, user_id=user_id) / "workspaces"
    if agent_id:
        return base / "agents" / _segment(agent_id, "agent_id")
    return base / "default"


def ensure_scope_layout(scope: Path) -> Path:
    scope.mkdir(parents=True, exist_ok=True)
    for name in SCOPE_DIRS:
        (scope / name).mkdir(exist_ok=True)
    return scope


def write_file(
    workspace_root: Path, *, tenant_id: str, agent_id: str,
    name: str, content: str,
) -> Path:
    """Atomically write one draft file; rejects traversal and oversized content."""
    clean = check_file_name(name)
    data = content.encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise AppError("VALIDATION_FAILED", details={"field": "content", "reason": "too_large"})
    directory = ensure_agent_dir(workspace_root, tenant_id=tenant_id, agent_id=agent_id)
    target = directory / clean
    handle, temp_name = tempfile.mkstemp(dir=directory, prefix=".tmp-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temp_name, target)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return target


def delete_file(
    workspace_root: Path, *, tenant_id: str, agent_id: str, name: str,
) -> None:
    clean = check_file_name(name)
    target = draft_dir(workspace_root, tenant_id=tenant_id, agent_id=agent_id) / clean
    target.unlink(missing_ok=True)


def purge_agent(workspace_root: Path, *, tenant_id: str, agent_id: str) -> None:
    shutil.rmtree(
        agent_dir(workspace_root, tenant_id=tenant_id, agent_id=agent_id),
        ignore_errors=True,
    )


def sync_agent_files(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    workspace_root: Path,
) -> int:
    """Mirror the DB rows into the draft directory and drop stale files."""
    directory = ensure_agent_dir(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id,
    )
    rows = conn.execute(
        "SELECT name, content FROM agent_files WHERE tenant_id = ? AND agent_id = ?",
        (tenant_id, agent_id),
    ).fetchall()
    wanted: set[str] = set()
    for row in rows:
        name = str(row["name"])
        write_file(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
            name=name, content=str(row["content"]),
        )
        wanted.add(name)
    for path in directory.iterdir():
        if path.is_file() and path.name not in wanted:
            path.unlink(missing_ok=True)
    return len(wanted)


def sync_best_effort(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    agent_id: str,
    workspace_root: Path | None,
) -> None:
    """Projection failures must not break the DB-authoritative API."""
    if workspace_root is None:
        return
    try:
        sync_agent_files(
            conn, tenant_id=tenant_id, agent_id=agent_id,
            workspace_root=workspace_root,
        )
    except (OSError, AppError):
        logger.warning(
            "agent workspace sync failed tenant=%s agent=%s", tenant_id, agent_id,
            exc_info=True,
        )


def purge_best_effort(
    workspace_root: Path | None, *, tenant_id: str, agent_id: str,
) -> None:
    if workspace_root is None:
        return
    try:
        purge_agent(workspace_root, tenant_id=tenant_id, agent_id=agent_id)
    except AppError:
        logger.warning(
            "agent workspace purge skipped tenant=%s agent=%s", tenant_id, agent_id,
            exc_info=True,
        )


def version_dir(
    workspace_root: Path, *, tenant_id: str, agent_id: str, version: int,
) -> Path:
    return (
        agent_dir(workspace_root, tenant_id=tenant_id, agent_id=agent_id)
        / "versions"
        / f"v{int(version)}"
    )


def publish_version(
    workspace_root: Path, *,
    tenant_id: str, agent_id: str, version: int, files: dict[str, str],
) -> Path | None:
    """Materialise one immutable version directory from the DB snapshot."""
    final = version_dir(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id, version=version,
    )
    if final.exists():
        return final
    parent = final.parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=parent, prefix=f".tmp-v{version}-"))
    try:
        for name, content in files.items():
            destination = staging.joinpath(*relative_parts(name))
            data = str(content).encode("utf-8")
            if len(data) > MAX_FILE_BYTES:
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        os.replace(staging, final)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return final


def read_version_files(
    workspace_root: Path, *, tenant_id: str, agent_id: str, version: int,
) -> dict[str, str]:
    """Files of one published version; empty when the snapshot is not on disk."""
    directory = version_dir(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id, version=version,
    )
    if not directory.is_dir():
        return {}
    files: dict[str, str] = {}
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
            rel = path.relative_to(directory).as_posix()
            files[rel] = path.read_text(encoding="utf-8")
        except OSError:
            continue
    return files


def publish_version_best_effort(
    workspace_root: Path | None, *,
    tenant_id: str, agent_id: str, version: int, files: dict[str, str],
) -> None:
    if workspace_root is None:
        return
    try:
        publish_version(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
            version=version, files=files,
        )
    except (OSError, AppError):
        logger.warning(
            "agent version snapshot failed tenant=%s agent=%s version=%s",
            tenant_id, agent_id, version, exc_info=True,
        )


def draft_exists(
    workspace_root: Path, *, tenant_id: str, agent_id: str,
) -> bool:
    return draft_dir(workspace_root, tenant_id=tenant_id, agent_id=agent_id).is_dir()


def read_draft_files(
    workspace_root: Path, *, tenant_id: str, agent_id: str,
) -> dict[str, str] | None:
    """Draft files, or None when the directory has not been materialised yet.

    An existing but empty directory means the user deleted everything: it is
    authoritative and must not fall back to stale DB rows."""
    directory = draft_dir(workspace_root, tenant_id=tenant_id, agent_id=agent_id)
    if not directory.is_dir():
        return None
    files: dict[str, str] = {}
    for path in directory.iterdir():
        if not path.is_file():
            continue
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
            files[path.name] = path.read_text(encoding="utf-8")
        except OSError:
            continue
    return files


def replace_draft_files(
    workspace_root: Path, *, tenant_id: str, agent_id: str,
    files: dict[str, str],
) -> None:
    """Replace the whole draft directory (rollback / migration)."""
    parent = agent_dir(workspace_root, tenant_id=tenant_id, agent_id=agent_id)
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=parent, prefix=".tmp-draft-"))
    try:
        for name, content in files.items():
            target = staging.joinpath(*relative_parts(name))
            data = str(content).encode("utf-8")
            if len(data) > MAX_FILE_BYTES:
                raise AppError(
                    "VALIDATION_FAILED",
                    details={"field": "content", "reason": "too_large"},
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        target = draft_dir(
            workspace_root, tenant_id=tenant_id, agent_id=agent_id,
        )
        if target.exists():
            shutil.rmtree(target)
        os.replace(staging, target)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def ensure_draft_files(
    workspace_root: Path, *, tenant_id: str, agent_id: str,
    db_files: dict[str, str],
) -> dict[str, str]:
    """Materialise legacy DB rows once; afterwards the directory wins."""
    on_disk = read_draft_files(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id,
    )
    if on_disk is not None:
        return on_disk
    replace_draft_files(
        workspace_root, tenant_id=tenant_id, agent_id=agent_id, files=db_files,
    )
    return dict(db_files)


def rename_file(
    workspace_root: Path, *, tenant_id: str, agent_id: str,
    old: str, new: str,
) -> None:
    source_name = check_file_name(old)
    target_name = check_file_name(new)
    directory = ensure_agent_dir(workspace_root, tenant_id=tenant_id, agent_id=agent_id)
    source = directory / source_name
    target = directory / target_name
    if not source.is_file():
        raise AppError("NOT_FOUND", details={"file": source_name})
    if target.exists():
        raise AppError("CONFLICT", details={"reason": "file_exists", "file": target_name})
    os.replace(source, target)


def ensure_layout(workspace_root: Path) -> None:
    """Create the tenants/ and shared/ roots (empty scopes are created lazily)."""
    root = Path(workspace_root)
    root.mkdir(parents=True, exist_ok=True)
    (root / TENANTS_DIR).mkdir(exist_ok=True)
    (root / SHARED_DIR / "legacy").mkdir(parents=True, exist_ok=True)


def upload_dir(scope: Path) -> Path:
    return Path(scope) / "uploads"


def _safe_upload_name(name: str) -> str:
    base = Path(name.replace("\\", "/")).name.strip()
    base = "".join(ch for ch in base if ch >= " " and ch != "\x7f")
    if not base or base in {".", ".."}:
        raise AppError("VALIDATION_FAILED", details={"field": "name"})
    return base[:120]


def save_upload(
    scope: Path, *, name: str, data: bytes, directory: Path | None = None,
    max_bytes: int = MAX_UPLOAD_BYTES,
) -> dict[str, object]:
    if len(data) > max_bytes:
        raise AppError(
            "PAYLOAD_TOO_LARGE", details={"limit": max_bytes},
        )
    safe = _safe_upload_name(name)
    ensure_scope_layout(Path(scope))
    directory = Path(directory) if directory is not None else upload_dir(Path(scope))
    directory.mkdir(parents=True, exist_ok=True)
    stored = f"{secrets.token_hex(4)}-{safe}"
    target = directory / stored
    handle, temp_name = tempfile.mkstemp(dir=directory, prefix=".tmp-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(temp_name, target)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return {
        "name": safe,
        "path": target.relative_to(Path(scope).resolve()).as_posix(),
        "size": len(data),
    }


def save_upload_file(
    scope: Path, *, name: str, source_path: Path, directory: Path | None = None,
    max_bytes: int = MAX_UPLOAD_BYTES,
    prefix: str | None = None,
) -> dict[str, object]:
    """Stream an existing temporary file into the workspace uploads directory."""
    source = Path(source_path)
    size = source.stat().st_size
    if size > max_bytes:
        raise AppError(
            "PAYLOAD_TOO_LARGE", details={"limit": max_bytes},
        )
    safe = _safe_upload_name(name)
    ensure_scope_layout(Path(scope))
    directory = Path(directory) if directory is not None else upload_dir(Path(scope))
    directory.mkdir(parents=True, exist_ok=True)
    clean_prefix = (
        re.sub(r"[^A-Za-z0-9._-]+", "", str(prefix))[:32]
        if prefix is not None else secrets.token_hex(4)
    ) or secrets.token_hex(4)
    stored = f"{clean_prefix}-{safe}"
    target = directory / stored
    handle, temp_name = tempfile.mkstemp(dir=directory, prefix=".tmp-")
    try:
        with os.fdopen(handle, "wb") as out, source.open("rb") as src:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        os.replace(temp_name, target)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
    return {
        "name": safe,
        "path": target.relative_to(Path(scope).resolve()).as_posix(),
        "size": size,
    }


def _move_tree(source: Path, target: Path) -> None:
    """Merge source into target; existing target files win."""
    if not source.is_dir():
        return
    target.mkdir(parents=True, exist_ok=True)
    for entry in source.iterdir():
        destination = target / entry.name
        if entry.is_dir():
            _move_tree(entry, destination)
        elif not destination.exists():
            shutil.move(str(entry), str(destination))


def migrate_layout(workspace_root: Path) -> None:
    """One-way, idempotent move from `.polyopus/...` to the scoped layout."""
    root = Path(workspace_root)
    legacy = root / SYSTEM_DIR / "tenants"
    if legacy.is_dir():
        for tenant_path in legacy.iterdir():
            if not tenant_path.is_dir():
                continue
            tenant_id = tenant_path.name
            agents = tenant_path / "agents"
            if agents.is_dir():
                for agent_path in agents.iterdir():
                    if not agent_path.is_dir():
                        continue
                    agent_id = agent_path.name
                    try:
                        _move_tree(
                            agent_path / "draft",
                            draft_dir(
                                root, tenant_id=tenant_id, agent_id=agent_id,
                            ),
                        )
                        _move_tree(
                            agent_path / "versions",
                            agent_dir(
                                root, tenant_id=tenant_id, agent_id=agent_id,
                            ) / "versions",
                        )
                    except (OSError, AppError):
                        logger.warning(
                            "agent workspace migration failed tenant=%s agent=%s",
                            tenant_id, agent_id, exc_info=True,
                        )

    # Old global uploads/<tenant>/<user>/... -> the user's default scope.
    old_uploads = root / "uploads"
    if old_uploads.is_dir():
        for tenant_path in old_uploads.iterdir():
            if not tenant_path.is_dir():
                continue
            for user_path in tenant_path.iterdir():
                if not user_path.is_dir():
                    continue
                try:
                    scope = ensure_scope_layout(scope_root(
                        root, tenant_id=tenant_path.name,
                        user_id=user_path.name,
                    ))
                    _move_tree(user_path, scope / "uploads")
                except (OSError, AppError):
                    logger.warning(
                        "upload migration failed tenant=%s user=%s",
                        tenant_path.name, user_path.name, exc_info=True,
                    )

    for base in (root / SYSTEM_DIR, old_uploads):
        if not base.exists():
            continue
        for path in sorted(
            (item for item in base.rglob("*") if item.is_dir()),
            key=lambda item: len(item.parts), reverse=True,
        ):
            try:
                path.rmdir()
            except OSError:
                pass
        try:
            base.rmdir()
        except OSError:
            pass


def read_skill_files(
    workspace_root: Path, *, tenant_id: str, agent_id: str,
) -> dict[str, str]:
    """Skill files (skills/<slug>/...) under the expert's config dir."""
    root = draft_dir(workspace_root, tenant_id=tenant_id, agent_id=agent_id) / "skills"
    files: dict[str, str] = {}
    if not root.is_dir():
        return files
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        try:
            files[path.relative_to(root.parent).as_posix()] = path.read_text(
                encoding="utf-8",
            )
        except OSError:
            continue
    return files

"""Resolve an expert/user workspace to a concrete local + optional remote store."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from polyopus.config import Settings
from polyopus.domains.agents import workspace as agent_workspace
from polyopus.domains.storage import barrier, layout, objects, outbox, service
from polyopus.platform.errors import AppError


@dataclass(frozen=True)
class WorkspaceScope:
    path: Path
    backend_id: str
    backend_name: str
    kind: str
    display_root: str
    remote_root: str | None
    store: objects.LocalStore | objects.S3Store
    scope_key: str = ""

    def ensure_ready(self, *, force: bool = False) -> None:
        self.store.ensure_ready(force=force)

    def sync_up(self, rel: str) -> None:
        self.store.sync_up(rel)

    def delete(self, rel: str) -> None:
        self.store.delete(rel)

    def rename(self, old: str, new: str) -> None:
        self.store.rename(old, new)

    def mkdir(self, rel: str) -> None:
        self.store.mkdir(rel)


def _scope_key(
    *, tenant_id: str, user_id: str, agent_id: str | None,
) -> str:
    return layout.workspace_scope_key(
        tenant_id=tenant_id, user_id=user_id, agent_id=agent_id,
    )


def record_scope_change(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    scope: WorkspaceScope,
    rel: str,
    action: str = "upsert",
    source: str = "workspace",
) -> None:
    clean = str(rel or "").replace("\\", "/").strip().strip("/")
    if not clean or not scope.scope_key:
        return
    outbox.record_change(
        conn,
        tenant_id=tenant_id,
        category="workspace",
        key=f"{scope.scope_key}/{clean}",
        action=action,
        source=source,
    )


def record_scope_delete_path(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    scope: WorkspaceScope,
    target: Path,
    rel: str,
    source: str = "workspace.delete",
) -> None:
    """Record delete events for one file or every file under a directory."""
    clean = str(rel or "").replace("\\", "/").strip().strip("/")
    if not clean or not scope.scope_key:
        return
    if target.is_dir():
        for path in sorted(target.rglob("*")):
            if path.is_file():
                child = path.relative_to(scope.path).as_posix()
                outbox.record_change(
                    conn,
                    tenant_id=tenant_id,
                    category="workspace",
                    key=f"{scope.scope_key}/{child}",
                    action="delete",
                    source=source,
                )
    else:
        outbox.record_change(
            conn,
            tenant_id=tenant_id,
            category="workspace",
            key=f"{scope.scope_key}/{clean}",
            action="delete",
            source=source,
        )


def record_scope_path_upserts(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    scope: WorkspaceScope,
    target: Path,
    rel: str,
    source: str = "workspace",
) -> None:
    """Record upsert events for one file or every file under a directory."""
    clean = str(rel or "").replace("\\", "/").strip().strip("/")
    if not clean or not scope.scope_key:
        return
    if target.is_dir():
        for path in sorted(target.rglob("*")):
            if path.is_file():
                child = path.relative_to(scope.path).as_posix()
                outbox.record_change(
                    conn,
                    tenant_id=tenant_id,
                    category="workspace",
                    key=f"{scope.scope_key}/{child}",
                    action="upsert",
                    source=source,
                )
    else:
        outbox.record_change(
            conn,
            tenant_id=tenant_id,
            category="workspace",
            key=f"{scope.scope_key}/{clean}",
            action="upsert",
            source=source,
        )


def assert_scope_writes_allowed(
    conn: sqlite3.Connection, *, tenant_id: str,
) -> None:
    barrier.assert_writes_allowed(conn, tenant_id=tenant_id)


def _s3_uri(bucket: str, prefix: str, scope_key: str) -> str:
    keys = [part.strip("/") for part in (prefix, scope_key) if part.strip("/")]
    return f"s3://{bucket}/" + "/".join(keys) if keys else f"s3://{bucket}"


def workspace_dir_hint(
    row: sqlite3.Row,
    *,
    tenant_id: str,
    user_id: str,
    agent_id: str | None,
) -> str:
    """Display path/URI for the current user's scope, without building a client."""
    config = service.config_of(row)
    scope_key = _scope_key(tenant_id=tenant_id, user_id=user_id, agent_id=agent_id)
    if str(row["kind"]) == "local":
        root = Path(str(config.get("rootDir") or "")).expanduser().resolve()
        return str(agent_workspace.scope_root(
            root, tenant_id=tenant_id, user_id=user_id, agent_id=agent_id,
        ))
    bucket = str(config.get("bucket") or "")
    prefix = str(config.get("prefix") or "")
    return _s3_uri(bucket, prefix, scope_key)


def _build_scope(
    row: sqlite3.Row,
    *,
    settings: Settings,
    tenant_id: str,
    user_id: str,
    agent_id: str | None,
) -> WorkspaceScope:
    config = service.config_of(row)
    kind = str(row["kind"])
    scope_key = _scope_key(tenant_id=tenant_id, user_id=user_id, agent_id=agent_id)
    if kind == "local":
        root = Path(str(config.get("rootDir") or "")).expanduser().resolve()
        path = agent_workspace.scope_root(
            root, tenant_id=tenant_id, user_id=user_id, agent_id=agent_id,
        )
        agent_workspace.ensure_scope_layout(path)
        return WorkspaceScope(
            path=path,
            backend_id=str(row["backend_id"]),
            backend_name=str(row["name"]),
            kind="local",
            display_root=service.root_hint(row),
            remote_root=None,
            store=objects.LocalStore(
                scope_root=path, display_root=service.root_hint(row),
            ),
            scope_key=scope_key,
        )
    if kind == "s3":
        bucket = str(config.get("bucket") or "")
        prefix = str(config.get("prefix") or "")
        if not bucket:
            raise AppError(
                "STORAGE_BACKEND_UNAVAILABLE",
                details={"backendId": str(row["backend_id"]), "reason": "bucket"},
            )
        cache = (
            Path(settings.data_dir).expanduser().resolve()
            / "storage-cache"
            / str(row["backend_id"])
        )
        path = agent_workspace.scope_root(
            cache, tenant_id=tenant_id, user_id=user_id, agent_id=agent_id,
        )
        agent_workspace.ensure_scope_layout(path)
        client = objects.build_client(config, service.secret_of(row, settings.secret_key))
        return WorkspaceScope(
            path=path,
            backend_id=str(row["backend_id"]),
            backend_name=str(row["name"]),
            kind="s3",
            display_root=service.root_hint(row),
            remote_root=_s3_uri(bucket, prefix, scope_key),
            store=objects.S3Store(
                client=client,
                bucket=bucket,
                base_prefix=prefix,
                scope_key=scope_key,
                local_root=path,
                display_root=service.root_hint(row),
                backend_id=str(row["backend_id"]),
            ),
            scope_key=scope_key,
        )
    raise AppError(
        "STORAGE_BACKEND_UNAVAILABLE",
        details={"backendId": str(row["backend_id"]), "reason": "kind"},
    )


def resolve_agent_scope(
    conn: sqlite3.Connection,
    *,
    settings: Settings,
    tenant_id: str,
    user_id: str,
    agent_id: str | None,
) -> WorkspaceScope:
    row = service.resolve_agent_backend(
        conn, tenant_id=tenant_id, agent_id=agent_id,
        workspace_dir=settings.workspace_dir,
    )
    return _build_scope(
        row, settings=settings, tenant_id=tenant_id,
        user_id=user_id, agent_id=agent_id,
    )


def resolve_user_scope(
    conn: sqlite3.Connection,
    *,
    settings: Settings,
    tenant_id: str,
    user_id: str,
) -> WorkspaceScope:
    row = service.resolve_agent_backend(
        conn, tenant_id=tenant_id, agent_id=None,
        workspace_dir=settings.workspace_dir,
    )
    return _build_scope(
        row, settings=settings, tenant_id=tenant_id,
        user_id=user_id, agent_id=None,
    )


def _base_scope(
    *, base: Path, tenant_id: str, user_id: str, agent_id: str | None,
) -> WorkspaceScope:
    root = Path(base).expanduser().resolve()
    path = agent_workspace.scope_root(
        root, tenant_id=tenant_id, user_id=user_id, agent_id=agent_id,
    )
    agent_workspace.ensure_scope_layout(path)
    return WorkspaceScope(
        path=path,
        backend_id="",
        backend_name=service.DEFAULT_NAME,
        kind="local",
        display_root=str(root),
        remote_root=None,
        store=objects.LocalStore(scope_root=path, display_root=str(root)),
        scope_key=_scope_key(
            tenant_id=tenant_id, user_id=user_id, agent_id=agent_id,
        ),
    )


def _default_s3_active(conn: sqlite3.Connection, tenant_id: str) -> bool:
    row = conn.execute(
        "SELECT kind, status FROM storage_backends"
        " WHERE tenant_id = ? AND is_default = 1",
        (tenant_id,),
    ).fetchone()
    return (
        row is not None
        and str(row["kind"]) == "s3"
        and str(row["status"]) == "active"
    )


def _thread_workspace_owner(
    conn: sqlite3.Connection, *, tenant_id: str, thread_id: str, owner_id: str,
) -> str:
    """System-owned execution threads get one workspace per ticket/thread.

    Before P0-04 every ticket thread shared ``users/system/workspaces`` and
    could see/overwrite other tickets' files. A stable synthetic owner key keeps
    those paths isolated (and still passes workspace segment validation).
    """
    if owner_id != "system":
        return owner_id
    row = conn.execute(
        "SELECT ticket_id FROM timeline_events"
        " WHERE tenant_id = ? AND kind = 'execution_thread'"
        " AND json_extract(payload_json, '$.thread_id') = ?"
        " ORDER BY id DESC LIMIT 1",
        (tenant_id, thread_id),
    ).fetchone()
    if row is not None and row[0]:
        return f"ticket_{row[0]}"
    return f"thread_{thread_id}"


def scope_for_thread(
    conn: sqlite3.Connection,
    *,
    settings: Settings,
    tenant_id: str,
    thread_id: str,
    base: Path,
) -> WorkspaceScope:
    """Worker entry point; unbound experts keep using the configured base."""
    row = conn.execute(
        "SELECT owner_id, agent_id FROM threads WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    owner_id = str(row["owner_id"]) if row and row["owner_id"] else "unknown"
    owner_id = _thread_workspace_owner(
        conn, tenant_id=tenant_id, thread_id=thread_id, owner_id=owner_id,
    )
    agent_id = str(row["agent_id"]) if row and row["agent_id"] else None
    if not agent_id:
        if _default_s3_active(conn, tenant_id):
            return resolve_user_scope(
                conn, settings=settings, tenant_id=tenant_id,
                user_id=owner_id,
            )
        return _base_scope(
            base=base, tenant_id=tenant_id, user_id=owner_id, agent_id=None,
        )
    backend_id = service.agent_backend_id(
        conn, tenant_id=tenant_id, agent_id=agent_id,
    )
    if not backend_id:
        if _default_s3_active(conn, tenant_id):
            return resolve_agent_scope(
                conn, settings=settings, tenant_id=tenant_id,
                user_id=owner_id, agent_id=agent_id,
            )
        return _base_scope(
            base=base, tenant_id=tenant_id, user_id=owner_id, agent_id=agent_id,
        )
    return resolve_agent_scope(
        conn, settings=settings, tenant_id=tenant_id,
        user_id=owner_id, agent_id=agent_id,
    )


def sync_path_for_thread(
    conn: sqlite3.Connection,
    *,
    settings: Settings,
    tenant_id: str,
    thread_id: str,
    rel: str,
) -> None:
    """Mirror one path to S3 when applicable and append a workspace outbox event."""
    if not rel:
        return
    assert_scope_writes_allowed(conn, tenant_id=tenant_id)
    row = conn.execute(
        "SELECT owner_id, agent_id FROM threads WHERE tenant_id = ? AND thread_id = ?",
        (tenant_id, thread_id),
    ).fetchone()
    owner_id = str(row["owner_id"]) if row and row["owner_id"] else "unknown"
    owner_id = _thread_workspace_owner(
        conn, tenant_id=tenant_id, thread_id=thread_id, owner_id=owner_id,
    )
    agent_id = str(row["agent_id"]) if row and row["agent_id"] else None
    scope: WorkspaceScope | None = None
    if not agent_id:
        if _default_s3_active(conn, tenant_id):
            scope = resolve_user_scope(
                conn, settings=settings, tenant_id=tenant_id,
                user_id=owner_id,
            )
    else:
        backend_id = service.agent_backend_id(
            conn, tenant_id=tenant_id, agent_id=agent_id,
        )
        if not backend_id:
            if _default_s3_active(conn, tenant_id):
                scope = resolve_agent_scope(
                    conn, settings=settings, tenant_id=tenant_id,
                    user_id=owner_id, agent_id=agent_id,
                )
        else:
            backend = conn.execute(
                "SELECT kind FROM storage_backends"
                " WHERE tenant_id = ? AND backend_id = ?",
                (tenant_id, backend_id),
            ).fetchone()
            if backend is not None and str(backend["kind"]) == "s3":
                scope = resolve_agent_scope(
                    conn, settings=settings, tenant_id=tenant_id,
                    user_id=owner_id, agent_id=agent_id,
                )
    if scope is not None:
        scope.sync_up(rel)
    clean = str(rel).replace("\\", "/").strip().strip("/")
    if clean:
        outbox.record_change(
            conn,
            tenant_id=tenant_id,
            category="workspace",
            key=layout.workspace_key(
                tenant_id=tenant_id, user_id=owner_id,
                agent_id=agent_id, rel=clean,
            ),
            action="upsert",
            source="workspace.tool",
        )


def auto_roots(
    conn: sqlite3.Connection,
    *,
    settings: Settings,
    tenant_id: str,
    user_id: str,
) -> list[Path]:
    """Default scope plus every configured backend for the given owners."""
    roots: list[Path] = []
    owners = (user_id, "system")
    backends = service.list_backends(
        conn, tenant_id=tenant_id, workspace_dir=settings.workspace_dir,
    )
    data_dir = Path(settings.data_dir).expanduser().resolve()
    for backend in backends:
        kind = str(backend["kind"])
        if kind == "local":
            root = Path(str(backend["config"].get("rootDir") or "")).expanduser()
        elif kind == "s3":
            root = data_dir / "storage-cache" / str(backend["backendId"])
        else:
            continue
        for owner in owners:
            roots.append(agent_workspace.scope_root(
                root, tenant_id=tenant_id, user_id=owner,
            ))
            agents = (
                agent_workspace.user_dir(root, tenant_id=tenant_id, user_id=owner)
                / "workspaces"
                / "agents"
            )
            if agents.is_dir():
                roots.extend(
                    sorted(path for path in agents.iterdir() if path.is_dir())
                )
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in roots:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        if resolved in seen or not resolved.is_dir():
            continue
        seen.add(resolved)
        unique.append(resolved)
    return unique

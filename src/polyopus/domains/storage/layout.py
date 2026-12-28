"""Canonical file-category layout shared by migration, trash and verification."""

from __future__ import annotations

from pathlib import Path

from polyopus.platform.errors import AppError

CATEGORIES = ("attachments", "exports", "plugins", "workspace")


def local_root(
    category: str, *, data_dir: Path, workspace_dir: Path,
) -> Path:
    if category == "attachments":
        return data_dir / "attachments"
    if category == "exports":
        return data_dir / "exports"
    if category == "plugins":
        return data_dir / "plugins"
    if category == "workspace":
        return workspace_dir
    raise AppError("VALIDATION_FAILED", details={"field": "category"})


def s3_prefix(category: str, base_prefix: str) -> str:
    clean = str(base_prefix or "").strip("/")
    if category == "workspace":
        return clean
    if category not in CATEGORIES:
        raise AppError("VALIDATION_FAILED", details={"field": "category"})
    return f"{clean}/{category}" if clean else category


def cache_root(
    category: str, *, data_dir: Path, backend_id: str,
) -> Path:
    return data_dir / "storage-cache" / backend_id / category


def workspace_scope_key(
    *, tenant_id: str, user_id: str, agent_id: str | None = None,
) -> str:
    base = f"tenants/{tenant_id}/users/{user_id}/workspaces"
    if agent_id:
        return f"{base}/agents/{agent_id}"
    return f"{base}/default"


def workspace_key(
    *, tenant_id: str, user_id: str, agent_id: str | None, rel: str,
) -> str:
    clean = str(rel or "").replace("\\", "/").strip().strip("/")
    if not clean:
        raise AppError("VALIDATION_FAILED", details={"field": "path"})
    return f"{workspace_scope_key(tenant_id=tenant_id, user_id=user_id, agent_id=agent_id)}/{clean}"


__all__ = [
    "CATEGORIES",
    "cache_root",
    "local_root",
    "s3_prefix",
    "workspace_key",
    "workspace_scope_key",
]

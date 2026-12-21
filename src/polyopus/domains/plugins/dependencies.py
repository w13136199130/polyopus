"""Plugin version constraints and dependency validation (LV1-06A)."""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from polyopus.platform.errors import AppError

_PLUGIN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_VERSION = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?(?:[-+].*)?$")


def is_valid_version(value: str) -> bool:
    return bool(_VERSION.match((value or "").strip()))


def parse_version(value: str) -> tuple[int, int, int, int]:
    match = _VERSION.match((value or "").strip())
    if not match:
        raise ValueError(f"invalid version: {value!r}")
    parts = [int(part) if part is not None else 0 for part in match.groups()]
    return (parts[0], parts[1], parts[2], parts[3])


def _compare(left: tuple[int, int, int, int], right: tuple[int, int, int, int]) -> int:
    return (left > right) - (left < right)


def _single_satisfies(version: tuple[int, int, int, int], token: str) -> bool:
    text = token.strip()
    if not text or text in ("*", "any"):
        return True
    match = re.match(r"^(>=|<=|==|>|<|=|\^|~)?\s*(.+)$", text)
    if not match:
        raise ValueError(f"invalid version constraint: {token!r}")
    op = match.group(1) or "="
    target_raw = match.group(2).strip()
    target = parse_version(target_raw)
    if op in ("=", "=="):
        return version[:3] == target[:3]
    if op == ">=":
        return version >= target
    if op == ">":
        return version > target
    if op == "<=":
        return version <= target
    if op == "<":
        return version < target
    if op == "~":
        return version[:2] == target[:2] and version >= target
    if op == "^":
        if target[0] > 0:
            return version[0] == target[0] and version >= target
        if target[1] > 0:
            return version[:2] == target[:2] and version >= target
        return version[:3] == target[:3] and version >= target
    return False


def validate_constraint(constraint: str) -> None:
    clean = (constraint or "").strip()
    if not clean or clean in ("*", "any"):
        return
    for alternative in re.split(r"\s*\|\|\s*", clean):
        for clause in re.split(r"[,\s]+", alternative.strip()):
            if not clause or clause in ("*", "any"):
                continue
            match = re.match(r"^(>=|<=|==|>|<|=|\^|~)?\s*(.+)$", clause)
            if not match:
                raise ValueError(f"invalid version constraint: {clause!r}")
            parse_version(match.group(2).strip())


def version_satisfies(version: str, constraint: str) -> bool:
    clean = (constraint or "").strip()
    if not clean or clean in ("*", "any"):
        return True
    try:
        parsed = parse_version(version)
        for alternative in re.split(r"\s*\|\|\s*", clean):
            clauses = [
                item for item in re.split(r"[,\s]+", alternative.strip())
                if item
            ]
            if clauses and all(
                _single_satisfies(parsed, clause) for clause in clauses
            ):
                return True
    except ValueError:
        return False
    return False


def parse_dependencies(manifest: dict[str, Any]) -> dict[str, str]:
    raw = manifest.get("dependencies")
    if raw is None:
        return {}
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        items: list[tuple[Any, Any]] = list(raw.items())
    elif isinstance(raw, list):
        items = []
        for entry in raw:
            if isinstance(entry, str):
                if "@" in entry:
                    dep_id, constraint = entry.split("@", 1)
                else:
                    dep_id, constraint = entry, "*"
                items.append((dep_id, constraint))
            elif isinstance(entry, dict):
                dep_id = entry.get("id") or entry.get("pluginId") or ""
                constraint = (
                    entry.get("version")
                    or entry.get("constraint")
                    or entry.get("range")
                    or "*"
                )
                items.append((dep_id, constraint))
            else:
                raise ValueError("dependencies entries must be strings/objects")
    else:
        raise ValueError("dependencies must be an object or array")
    for dep_raw, constraint_raw in items:
        dep_id = str(dep_raw or "").strip()
        if not _PLUGIN_ID.match(dep_id):
            raise ValueError(f"invalid dependency plugin id: {dep_raw!r}")
        constraint = str(constraint_raw or "*").strip() or "*"
        validate_constraint(constraint)
        if dep_id in out:
            raise ValueError(f"duplicate dependency: {dep_id}")
        out[dep_id] = constraint
    return out


def check_dependencies(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    plugin_id: str,
    manifest: dict[str, Any],
) -> None:
    """Fail closed when any direct/transitive dependency is missing/disabled."""
    issues: list[dict[str, Any]] = []
    visited: set[str] = set()

    def walk(
        owner: str, deps: dict[str, str], stack: tuple[str, ...],
    ) -> None:
        for dep_id, constraint in deps.items():
            if dep_id in stack:
                issues.append({
                    "dependency": dep_id,
                    "reason": "cycle",
                    "path": list(stack) + [dep_id],
                })
                continue
            if dep_id in visited:
                continue
            visited.add(dep_id)
            row = conn.execute(
                "SELECT version, status, manifest_json FROM plugins"
                " WHERE tenant_id = ? AND plugin_id = ?",
                (tenant_id, dep_id),
            ).fetchone()
            if row is None:
                issues.append({
                    "dependency": dep_id,
                    "required": constraint,
                    "reason": "missing",
                })
                continue
            version = str(row["version"])
            status = str(row["status"])
            if status not in ("ready", "enabled"):
                issues.append({
                    "dependency": dep_id,
                    "required": constraint,
                    "installed": version,
                    "status": status,
                    "reason": "not_enabled",
                })
            if not version_satisfies(version, constraint):
                issues.append({
                    "dependency": dep_id,
                    "required": constraint,
                    "installed": version,
                    "reason": "version_mismatch",
                })
            revoked = conn.execute(
                "SELECT 1 FROM plugin_revocations"
                " WHERE tenant_id = ? AND plugin_id = ?"
                " AND version IN ('', ?) LIMIT 1",
                (tenant_id, dep_id, version),
            ).fetchone()
            if revoked is not None:
                issues.append({
                    "dependency": dep_id,
                    "installed": version,
                    "reason": "revoked",
                })
            try:
                import json

                dep_manifest = json.loads(str(row["manifest_json"] or "{}"))
                nested = parse_dependencies(dep_manifest)
            except (ValueError, TypeError):
                nested = {}
            if nested:
                walk(dep_id, nested, stack + (dep_id,))

    deps = parse_dependencies(manifest)
    walk(plugin_id, deps, (plugin_id,))
    if issues:
        raise AppError(
            "PLUGIN_DEPENDENCY_MISSING",
            details={"pluginId": plugin_id, "issues": issues},
        )


__all__ = [
    "check_dependencies",
    "is_valid_version",
    "parse_dependencies",
    "parse_version",
    "validate_constraint",
    "version_satisfies",
]

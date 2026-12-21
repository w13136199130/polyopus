"""Plugin revocation list (LV1-06A).

A revocation row with empty ``version`` blocks every version of a plugin; a
specific version row blocks only that release. Revoking disables installed
tools immediately and is re-checked on install, reload, enable and every call.
"""

from __future__ import annotations

import re
import sqlite3
import time
from typing import Any, cast

from polyopus.platform.errors import AppError

_PLUGIN_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
_ID_RE = re.compile(_PLUGIN_ID)


def _now() -> int:
    return int(time.time())


def _clean_id(plugin_id: str) -> str:
    clean = (plugin_id or "").strip()
    if not _ID_RE.match(clean):
        raise AppError(
            "VALIDATION_FAILED",
            details={"field": "pluginId", "reason": "invalid"},
        )
    return clean


def _disable_tools(
    conn: sqlite3.Connection, tenant_id: str, plugin_id: str,
) -> None:
    now = _now()
    conn.execute(
        "UPDATE plugin_tools SET enabled = 0, updated_at = ?"
        " WHERE tenant_id = ? AND plugin_id = ?",
        (now, tenant_id, plugin_id),
    )
    conn.execute(
        "UPDATE tools SET enabled_global = 0, updated_at = ?"
        " WHERE source = 'plugin'"
        " AND json_extract(spec_json, '$.pluginId') = ?",
        (now, plugin_id),
    )


def _enable_tools(
    conn: sqlite3.Connection, tenant_id: str, plugin_id: str,
) -> None:
    now = _now()
    conn.execute(
        "UPDATE plugin_tools SET enabled = 1, updated_at = ?"
        " WHERE tenant_id = ? AND plugin_id = ?",
        (now, tenant_id, plugin_id),
    )
    conn.execute(
        "UPDATE tools SET enabled_global = 1, updated_at = ?"
        " WHERE source = 'plugin'"
        " AND json_extract(spec_json, '$.pluginId') = ?",
        (now, plugin_id),
    )


def find_revocation(
    conn: sqlite3.Connection, tenant_id: str, plugin_id: str, version: str,
) -> sqlite3.Row | None:
    return cast(sqlite3.Row | None, conn.execute(
        "SELECT * FROM plugin_revocations"
        " WHERE tenant_id = ? AND plugin_id = ? AND version IN ('', ?)"
        " ORDER BY CASE WHEN version = ? THEN 0 ELSE 1 END LIMIT 1",
        (tenant_id, plugin_id, version, version),
    ).fetchone())


def is_revoked(
    conn: sqlite3.Connection, tenant_id: str, plugin_id: str, version: str,
) -> sqlite3.Row | None:
    return find_revocation(conn, tenant_id, plugin_id, version)


def list_revocations(
    conn: sqlite3.Connection, tenant_id: str, *,
    plugin_id: str | None = None,
) -> list[dict[str, Any]]:
    if plugin_id:
        rows = conn.execute(
            "SELECT * FROM plugin_revocations WHERE tenant_id = ?"
            " AND plugin_id = ? ORDER BY revoked_at DESC",
            (tenant_id, plugin_id),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM plugin_revocations WHERE tenant_id = ?"
            " ORDER BY revoked_at DESC LIMIT 500",
            (tenant_id,),
        ).fetchall()
    return [{
        "pluginId": str(row["plugin_id"]),
        "version": str(row["version"] or ""),
        "reason": str(row["reason"] or ""),
        "revokedBy": str(row["revoked_by"] or ""),
        "revokedAt": int(row["revoked_at"]),
    } for row in rows]


def revoke_plugin(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    plugin_id: str,
    version: str = "",
    reason: str = "",
    by: str = "",
) -> dict[str, Any]:
    clean_id = _clean_id(plugin_id)
    clean_version = str(version or "").strip()[:80]
    clean_reason = str(reason or "").strip()[:300]
    now = _now()
    conn.execute(
        "INSERT INTO plugin_revocations"
        " (tenant_id, plugin_id, version, reason, revoked_by, revoked_at)"
        " VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(tenant_id, plugin_id, version) DO UPDATE SET"
        " reason = excluded.reason, revoked_by = excluded.revoked_by,"
        " revoked_at = excluded.revoked_at",
        (tenant_id, clean_id, clean_version, clean_reason, by[:80], now),
    )
    applied = False
    rows = conn.execute(
        "SELECT plugin_id, version FROM plugins"
        " WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, clean_id),
    ).fetchall()
    for row in rows:
        current_version = str(row["version"])
        if clean_version and current_version != clean_version:
            continue
        conn.execute(
            "UPDATE plugins SET status = 'disabled', last_error = ?"
            " WHERE tenant_id = ? AND plugin_id = ?",
            (f"revoked:{clean_reason or 'policy'}", tenant_id, clean_id),
        )
        _disable_tools(conn, tenant_id, clean_id)
        applied = True
    conn.commit()
    return {
        "pluginId": clean_id,
        "version": clean_version,
        "reason": clean_reason,
        "revokedBy": by[:80],
        "revokedAt": now,
        "applied": applied,
    }


def unrevoke_plugin(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    plugin_id: str,
    version: str = "",
    by: str = "",
) -> dict[str, Any]:
    clean_id = _clean_id(plugin_id)
    clean_version = str(version or "").strip()[:80]
    if clean_version:
        conn.execute(
            "DELETE FROM plugin_revocations WHERE tenant_id = ?"
            " AND plugin_id = ? AND version = ?",
            (tenant_id, clean_id, clean_version),
        )
    else:
        conn.execute(
            "DELETE FROM plugin_revocations WHERE tenant_id = ?"
            " AND plugin_id = ?",
            (tenant_id, clean_id),
        )
    row = conn.execute(
        "SELECT version, status, last_error, runtime_kind FROM plugins"
        " WHERE tenant_id = ? AND plugin_id = ?",
        (tenant_id, clean_id),
    ).fetchone()
    restored = False
    if row is not None:
        current_version = str(row["version"])
        if find_revocation(
            conn, tenant_id, clean_id, current_version,
        ) is None:
            last_error = str(row["last_error"] or "")
            if str(row["status"]) == "disabled" and last_error.startswith("revoked:"):
                status = (
                    "ready" if str(row["runtime_kind"] or "none") == "mcp"
                    else "enabled"
                )
                conn.execute(
                    "UPDATE plugins SET status = ?, last_error = NULL"
                    " WHERE tenant_id = ? AND plugin_id = ?",
                    (status, tenant_id, clean_id),
                )
                _enable_tools(conn, tenant_id, clean_id)
                restored = True
    conn.commit()
    return {
        "pluginId": clean_id,
        "version": clean_version,
        "unrevokedBy": by[:80],
        "restored": restored,
    }


__all__ = [
    "find_revocation",
    "is_revoked",
    "list_revocations",
    "revoke_plugin",
    "unrevoke_plugin",
]

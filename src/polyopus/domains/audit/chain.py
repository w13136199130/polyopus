"""Tamper-evident audit hash chain (LV3-04).

Each hashed audit row commits to its predecessor hash (per tenant) and the
latest hash is anchored in ``audit_chain_heads``. Sanctioned operations
(anonymization, retention purge) rebuild the chain; any direct SQL mutation,
middle deletion or tail deletion is detected by ``verify_chain``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import Any

HASH_FIELDS = (
    "tenant_id", "audit_id", "actor_id", "action", "resource_type",
    "resource_id", "result", "detail_json", "ip", "trace_id", "created_at",
    "prev_hash",
)


def entry_hash(**values: Any) -> str:
    body = {name: values.get(name) for name in HASH_FIELDS}
    return hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _last_hash(conn: sqlite3.Connection, tenant_id: str) -> str:
    row = conn.execute(
        "SELECT entry_hash FROM audit_log WHERE tenant_id = ?"
        " AND entry_hash != '' ORDER BY id DESC LIMIT 1",
        (tenant_id,),
    ).fetchone()
    return str(row[0]) if row is not None and row[0] else ""


def _set_head(
    conn: sqlite3.Connection, tenant_id: str, value: str, now: int,
) -> None:
    conn.execute(
        "INSERT INTO audit_chain_heads (tenant_id, entry_hash, updated_at)"
        " VALUES (?, ?, ?) ON CONFLICT(tenant_id) DO UPDATE SET"
        " entry_hash = excluded.entry_hash, updated_at = excluded.updated_at",
        (tenant_id, value, now),
    )


def append(
    conn: sqlite3.Connection,
    *,
    tenant_id: str,
    audit_id: str,
    actor_id: str | None,
    action: str,
    resource_type: str | None,
    resource_id: str | None,
    result: str,
    detail_json: str,
    ip: str | None,
    trace_id: str | None,
    created_at: int,
) -> str:
    """Insert one chained audit row and advance the tenant head anchor."""
    from polyopus.platform.db.tx import transaction

    with transaction(conn):
        prev_hash = _last_hash(conn, tenant_id)
        digest = entry_hash(
            tenant_id=tenant_id, audit_id=audit_id, actor_id=actor_id,
            action=action, resource_type=resource_type,
            resource_id=resource_id, result=result, detail_json=detail_json,
            ip=ip, trace_id=trace_id, created_at=created_at,
            prev_hash=prev_hash,
        )
        conn.execute(
            """
            INSERT INTO audit_log
              (tenant_id, audit_id, actor_id, action, resource_type,
               resource_id, result, detail_json, ip, trace_id, created_at,
               prev_hash, entry_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (tenant_id, audit_id, actor_id, action, resource_type,
             resource_id, result, detail_json, ip, trace_id, created_at,
             prev_hash, digest),
        )
        _set_head(conn, tenant_id, digest, created_at)
    return digest


def rebuild_chain(conn: sqlite3.Connection, tenant_id: str) -> int:
    """Recompute one tenant's chain after sanctioned anonymization/purge."""
    rows = conn.execute(
        "SELECT id, tenant_id, audit_id, actor_id, action, resource_type,"
        " resource_id, result, detail_json, ip, trace_id, created_at"
        " FROM audit_log WHERE tenant_id = ? ORDER BY id",
        (tenant_id,),
    ).fetchall()
    prev_hash = ""
    now = int(time.time())
    for row in rows:
        digest = entry_hash(
            tenant_id=row["tenant_id"], audit_id=row["audit_id"],
            actor_id=row["actor_id"], action=row["action"],
            resource_type=row["resource_type"],
            resource_id=row["resource_id"], result=row["result"],
            detail_json=row["detail_json"] or "{}", ip=row["ip"],
            trace_id=row["trace_id"], created_at=row["created_at"],
            prev_hash=prev_hash,
        )
        conn.execute(
            "UPDATE audit_log SET prev_hash = ?, entry_hash = ? WHERE id = ?",
            (prev_hash, digest, row["id"]),
        )
        prev_hash = digest
    if rows:
        _set_head(conn, tenant_id, prev_hash, now)
    else:
        conn.execute(
            "DELETE FROM audit_chain_heads WHERE tenant_id = ?", (tenant_id,),
        )
    return len(rows)


def verify_chain(
    conn: sqlite3.Connection, *, tenant_id: str | None = None,
) -> dict[str, Any]:
    """Verify row hashes, inter-row links and per-tenant head anchors."""
    params: list[object] = []
    where = "WHERE entry_hash != ''"
    if tenant_id:
        where += " AND tenant_id = ?"
        params.append(tenant_id)
    rows = conn.execute(
        "SELECT id, tenant_id, audit_id, actor_id, action, resource_type,"
        " resource_id, result, detail_json, ip, trace_id, created_at,"
        " prev_hash, entry_hash FROM audit_log " + where
        + " ORDER BY tenant_id, id",
        params,
    ).fetchall()
    errors: list[dict[str, Any]] = []
    checked = 0
    heads: dict[str, str] = {}
    previous: dict[str, str] = {}
    for row in rows:
        checked += 1
        tid = str(row["tenant_id"])
        expected = entry_hash(
            tenant_id=tid, audit_id=row["audit_id"], actor_id=row["actor_id"],
            action=row["action"], resource_type=row["resource_type"],
            resource_id=row["resource_id"], result=row["result"],
            detail_json=row["detail_json"] or "{}", ip=row["ip"],
            trace_id=row["trace_id"], created_at=row["created_at"],
            prev_hash=row["prev_hash"],
        )
        if expected != str(row["entry_hash"]):
            errors.append({
                "tenantId": tid, "auditId": row["audit_id"],
                "issue": "hash_mismatch",
            })
        if tid in previous:
            if str(row["prev_hash"]) != previous[tid]:
                errors.append({
                    "tenantId": tid, "auditId": row["audit_id"],
                    "issue": "broken_link",
                })
        elif str(row["prev_hash"]):
            errors.append({
                "tenantId": tid, "auditId": row["audit_id"],
                "issue": "broken_genesis",
            })
        previous[tid] = str(row["entry_hash"])
        heads[tid] = str(row["entry_hash"])
    head_rows = conn.execute(
        "SELECT tenant_id, entry_hash FROM audit_chain_heads"
        + (" WHERE tenant_id = ?" if tenant_id else ""),
        [tenant_id] if tenant_id else [],
    ).fetchall()
    known = {str(row["tenant_id"]): str(row["entry_hash"]) for row in head_rows}
    for tid, head_hash in heads.items():
        if known.get(tid) != head_hash:
            errors.append({
                "tenantId": tid, "issue": "head_mismatch",
                "expected": known.get(tid), "actual": head_hash,
            })
    for tid, head_hash in known.items():
        if tid not in heads and head_hash:
            errors.append({
                "tenantId": tid, "issue": "tail_deleted", "head": head_hash,
            })
    return {
        "ok": not errors,
        "checked": checked,
        "tenants": sorted(heads),
        "errors": errors,
    }


__all__ = ["append", "entry_hash", "rebuild_chain", "verify_chain"]

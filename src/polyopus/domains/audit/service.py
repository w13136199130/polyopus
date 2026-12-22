"""Append-only audit log (V05-19).

`record()` is deliberately best-effort: audit must never roll back or block
the business action (docs/48 V05-19 risk). Secrets/tokens and absolute paths
are redacted before the JSON detail is stored.

`query()` is read-only and supports the admin filters (actor/action/result/
ticket). A ticket query also matches the ticket's originating trigger, so
gate + assessment rows are reachable from the ticket they admitted.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import secrets
import sqlite3
import time
from typing import Any

from polyopus.domains.audit import chain
from polyopus.platform.db.tx import transaction
from polyopus.platform.security import pii
from polyopus.platform.telemetry import log as tlog

TENANT = "default"

_SENSITIVE_KEY = re.compile(
    r"(secret|token|password|api[_-]?key|authorization|cookie|credential)", re.I
)
_ABSOLUTE_PATH_RE = re.compile(
    r"(?<![A-Za-z])[A-Za-z]:[\\/][^\s\"']*"  # windows drive paths
    r"|/(?:home|Users|tmp|etc|var|root|opt|srv)/[^\s\"']*"  # unix prefixes
)

CSV_COLUMNS = (
    "auditId", "createdAt", "actorId", "action", "resourceType",
    "resourceId", "result", "ticketId", "detailJson",
)


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "[redacted]" if _SENSITIVE_KEY.search(str(key)) else _redact(val)
            for key, val in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        return pii.mask_pii(_ABSOLUTE_PATH_RE.sub("[path]", value))
    return value


def record(
    conn: sqlite3.Connection,
    *,
    action: str,
    result: str,
    tenant_id: str = TENANT,
    actor_id: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    ticket_id: str | None = None,
    detail: dict[str, Any] | None = None,
    ip: str | None = None,
    trace_id: str | None = None,
) -> str | None:
    """Append one audit row; returns None (and logs) on any failure."""
    try:
        payload = dict(detail or {})
        if ticket_id:
            payload.setdefault("ticketId", ticket_id)
        audit_id = "au_" + secrets.token_hex(8)
        detail_json = json.dumps(
            _redact(payload), ensure_ascii=False, separators=(",", ":"),
        )
        chain.append(
            conn,
            tenant_id=tenant_id, audit_id=audit_id, actor_id=actor_id,
            action=action, resource_type=resource_type,
            resource_id=resource_id, result=result, detail_json=detail_json,
            ip=ip, trace_id=trace_id, created_at=int(time.time()),
        )
        return audit_id
    except Exception as exc:  # noqa: BLE001 - audit must never block business
        tlog.log(tlog.get_logger("polyopus.audit"), 30, "audit.write_failed",
                 action=action, error=str(exc))
        return None


def verify_chain(
    conn: sqlite3.Connection, *, tenant_id: str | None = None,
) -> dict[str, Any]:
    """Verify the tamper-evident audit hash chain (LV3-04)."""
    return chain.verify_chain(conn, tenant_id=tenant_id)


def capability_digest(value: Any) -> str:
    """Stable hash for before/after capability payloads (no secrets copied)."""
    body = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def record_capability_change(
    conn: sqlite3.Connection,
    *,
    action: str,
    tenant_id: str = TENANT,
    actor_id: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    before: Any = None,
    after: Any = None,
    extra: dict[str, Any] | None = None,
) -> str | None:
    """Audit one capability mutation with before/after hashes.

    Full payloads are intentionally not stored: instructions and file contents
    can be large/sensitive. The hashes prove what changed; `extra` may carry
    short ids/counts for readability.
    """
    before_hash = capability_digest(before)
    after_hash = capability_digest(after)
    detail: dict[str, Any] = {
        "beforeHash": before_hash,
        "afterHash": after_hash,
        "changed": before_hash != after_hash,
    }
    if extra:
        detail.update(extra)
    return record(
        conn,
        action=action,
        result="ok",
        tenant_id=tenant_id,
        actor_id=actor_id,
        resource_type=resource_type,
        resource_id=resource_id,
        detail=detail,
    )


def _where(
    *,
    tenant_id: str,
    actor_id: str | None,
    action: str | None,
    result: str | None,
    ticket_id: str | None,
    resource_type: str | None,
    resource_id: str | None,
    since: int | None = None,
    until: int | None = None,
) -> tuple[str, list[object]]:
    clauses = ["tenant_id = ?"]
    params: list[object] = [tenant_id]
    if actor_id:
        clauses.append("actor_id = ?")
        params.append(actor_id)
    if action:
        clauses.append("action = ?")
        params.append(action)
    if result:
        clauses.append("result = ?")
        params.append(result)
    if resource_type:
        clauses.append("resource_type = ?")
        params.append(resource_type)
    if resource_id:
        clauses.append("resource_id = ?")
        params.append(resource_id)
    if since is not None:
        clauses.append("created_at >= ?")
        params.append(int(since))
    if until is not None:
        clauses.append("created_at <= ?")
        params.append(int(until))
    if ticket_id:
        clauses.append(
            "((resource_type = 'ticket' AND resource_id = ?) "
            "OR json_extract(detail_json, '$.ticketId') = ? "
            "OR resource_id = (SELECT trigger_id FROM tickets "
            "WHERE tenant_id = ? AND ticket_id = ?))"
        )
        params.extend([ticket_id, ticket_id, tenant_id, ticket_id])
    return " AND ".join(clauses), params


def _item(row: sqlite3.Row) -> dict[str, Any]:
    detail = json.loads(row["detail_json"] or "{}")
    return {
        "auditId": row["audit_id"],
        "createdAt": row["created_at"],
        "actorId": row["actor_id"],
        "action": row["action"],
        "resourceType": row["resource_type"],
        "resourceId": row["resource_id"],
        "result": row["result"],
        "ticketId": detail.get("ticketId"),
        "detail": detail,
        "ip": row["ip"],
        "traceId": row["trace_id"],
    }


def query(
    conn: sqlite3.Connection,
    *,
    tenant_id: str = TENANT,
    actor_id: str | None = None,
    action: str | None = None,
    result: str | None = None,
    ticket_id: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    limit: int = 100,
    offset: int = 0,
    order: str = "desc",
    since: int | None = None,
    until: int | None = None,
) -> list[dict[str, Any]]:
    """Read-only filter. `order=asc` replays a ticket chronologically."""
    where, params = _where(
        tenant_id=tenant_id, actor_id=actor_id, action=action, result=result,
        ticket_id=ticket_id, resource_type=resource_type,
        resource_id=resource_id, since=since, until=until,
    )
    direction = "ASC" if order == "asc" else "DESC"
    rows = conn.execute(
        "SELECT audit_id, created_at, actor_id, action, resource_type,"
        " resource_id, result, detail_json, ip, trace_id"
        f" FROM audit_log WHERE {where} "
        f"ORDER BY created_at {direction}, id {direction} LIMIT ? OFFSET ?",
        [*params, max(1, min(limit, 500)), max(0, offset)],
    ).fetchall()
    items = [_item(row) for row in rows]
    actor_ids = sorted({
        str(item["actorId"]) for item in items if item.get("actorId")
    })
    if actor_ids:
        placeholders = ",".join("?" for _ in actor_ids)
        try:
            user_rows = conn.execute(
                f"SELECT user_id, username, display_name FROM users"
                f" WHERE tenant_id = ? AND user_id IN ({placeholders})",
                [tenant_id, *actor_ids],
            ).fetchall()
        except sqlite3.Error:
            user_rows = []
        names = {
            str(row["user_id"]): str(
                row["display_name"] or row["username"] or row["user_id"]
            )
            for row in user_rows
        }
        for item in items:
            if item.get("actorId"):
                item["actorName"] = names.get(str(item["actorId"]))
    return items


def export_csv(items: list[dict[str, Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for item in items:
        writer.writerow(
            {
                **item,
                "ticketId": item.get("ticketId") or "",
                "detailJson": json.dumps(item.get("detail") or {},
                                         ensure_ascii=False, separators=(",", ":")),
            }
        )
    return buffer.getvalue()


def export_jsonl(items: list[dict[str, Any]]) -> str:
    """One JSON object per line; same filters/columns as `export_csv`."""
    return "".join(
        json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
        for item in items
    )


def anonymize_actor(
    conn: sqlite3.Connection, *, tenant_id: str, actor_id: str,
) -> int:
    """Replace a deleted user's actor id, keeping the audit row.

    A stable hash keeps rows correlatable across exports without storing the
    user id. The audit trail itself is never deleted by an account deletion.
    """
    replacement = "deleted:" + hashlib.sha256(
        f"{tenant_id}:{actor_id}".encode()
    ).hexdigest()[:12]
    with transaction(conn):
        cur = conn.execute(
            "UPDATE audit_log SET actor_id = ? WHERE tenant_id = ? AND actor_id = ? "
            "AND actor_id NOT LIKE 'deleted:%'",
            (replacement, tenant_id, actor_id),
        )
        chain.rebuild_chain(conn, tenant_id)
    return int(cur.rowcount)


def anonymize_tenant(conn: sqlite3.Connection, tenant_id: str) -> int:
    """Erase tenant PII from audit rows while keeping the audit trail."""
    with transaction(conn):
        cur = conn.execute(
            "UPDATE audit_log SET actor_id = NULL, ip = NULL, detail_json = '{}' "
            "WHERE tenant_id = ?",
            (tenant_id,),
        )
        chain.rebuild_chain(conn, tenant_id)
    return int(cur.rowcount)


def purge_expired(
    conn: sqlite3.Connection, *, retention_days: int, now: int | None = None,
) -> int:
    """Apply the configured audit retention window. 0 keeps forever."""
    if retention_days <= 0:
        return 0
    cutoff = (now or int(time.time())) - retention_days * 86400
    with transaction(conn):
        affected = [
            str(row[0]) for row in conn.execute(
                "SELECT DISTINCT tenant_id FROM audit_log WHERE created_at < ?",
                (cutoff,),
            ).fetchall()
        ]
        cur = conn.execute("DELETE FROM audit_log WHERE created_at < ?", (cutoff,))
        for tenant in affected:
            chain.rebuild_chain(conn, tenant)
    return int(cur.rowcount)


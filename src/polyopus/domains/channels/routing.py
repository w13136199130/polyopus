"""Channel multi-expert routing (v1.1).

One channel can route a message to different experts by command/mention/
keyword/sender. The chosen expert sticks to the external thread; only an
explicit command/mention may switch it. The router is read-only during intake
and writes `channel_route_state` after a ticket/thread is opened.
"""

from __future__ import annotations

import secrets
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from polyopus.domains.audit import service as audit
from polyopus.platform.errors import AppError

MATCH_TYPES = ("command", "mention", "keyword", "sender", "default")
EXPLICIT_TYPES = ("command", "mention")
_TYPE_RANK = {"command": 0, "mention": 1, "keyword": 2, "sender": 3, "default": 9}


@dataclass(frozen=True)
class RouteDecision:
    agent_id: str
    route_id: str
    match_type: str
    source: str  # explicit|sticky|rule|binding|none
    stale: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "agentId": self.agent_id,
            "routeId": self.route_id,
            "matchType": self.match_type,
            "source": self.source,
            "stale": self.stale,
        }


def _now() -> int:
    return int(time.time())


def _agent_exists(conn: sqlite3.Connection, tenant_id: str, agent_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM agents WHERE tenant_id = ? AND agent_id = ?"
        " AND deleted_at IS NULL", (tenant_id, agent_id),
    ).fetchone()
    return row is not None


def _binding(conn: sqlite3.Connection, tenant_id: str, channel_id: str) -> str:
    row = conn.execute(
        "SELECT agent_id FROM agent_channels WHERE tenant_id = ?"
        " AND channel_id = ? AND enabled = 1", (tenant_id, channel_id),
    ).fetchone()
    return str(row[0]) if row is not None and row[0] else ""


def list_routes(
    conn: sqlite3.Connection, *, tenant_id: str, channel_id: str,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT route_id, channel_id, priority, match_type, pattern, agent_id,"
        " enabled, created_at, updated_at FROM channel_routes"
        " WHERE tenant_id = ? AND channel_id = ? ORDER BY priority, id", (tenant_id, channel_id),
    ).fetchall()
    return [
        {
            "routeId": row["route_id"],
            "channelId": row["channel_id"],
            "priority": int(row["priority"]),
            "matchType": row["match_type"],
            "pattern": row["pattern"],
            "agentId": row["agent_id"],
            "enabled": bool(row["enabled"]),
            "createdAt": int(row["created_at"]),
            "updatedAt": int(row["updated_at"]),
        }
        for row in rows
    ]


def set_routes(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    channel_id: str,
    items: list[dict[str, Any]],
    by: str = "system",
) -> list[dict[str, Any]]:
    channel = conn.execute(
        "SELECT 1 FROM channels WHERE tenant_id = ? AND channel_id = ?",
        (tenant_id, channel_id),
    ).fetchone()
    if channel is None:
        raise AppError("NOT_FOUND", details={"channelId": channel_id})
    seen: set[int] = set()
    clean: list[tuple[int, str, str, str, bool]] = []
    for item in items:
        match_type = str(item.get("matchType") or item.get("match_type") or "")
        if match_type not in MATCH_TYPES:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "matchType", "value": match_type},
            )
        try:
            priority = int(item.get("priority", 100))
        except (TypeError, ValueError):
            raise AppError(
                "VALIDATION_FAILED", details={"field": "priority"},
            ) from None
        if priority in seen:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "priority", "reason": "duplicate",
                         "value": priority},
            )
        seen.add(priority)
        pattern = str(item.get("pattern") or "").strip()
        if match_type != "default" and not pattern:
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "pattern", "matchType": match_type},
            )
        agent_id = str(item.get("agentId") or item.get("agent_id") or "")
        if not _agent_exists(conn, tenant_id, agent_id):
            raise AppError(
                "VALIDATION_FAILED",
                details={"field": "agentId", "unknown": agent_id},
            )
        clean.append((
            priority, match_type, pattern, agent_id,
            bool(item.get("enabled", True)),
        ))
    before = list_routes(conn, tenant_id=tenant_id, channel_id=channel_id)
    conn.execute(
        "DELETE FROM channel_routes WHERE tenant_id = ? AND channel_id = ?",
        (tenant_id, channel_id),
    )
    now = _now()
    for priority, match_type, pattern, agent_id, enabled in clean:
        conn.execute(
            "INSERT INTO channel_routes (tenant_id, route_id, channel_id,"
            " priority, match_type, pattern, agent_id, enabled, created_at,"
            " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (tenant_id, "cr_" + secrets.token_hex(8), channel_id, priority,
             match_type, pattern, agent_id, int(enabled), now, now),
        )
    conn.commit()
    after = list_routes(conn, tenant_id=tenant_id, channel_id=channel_id)
    audit.record(
        conn, tenant_id=tenant_id, action="channel.routes", result="ok",
        actor_id=by, resource_type="channel", resource_id=channel_id,
        detail={"before": before, "after": after},
    )
    return after


def state_of(
    conn: sqlite3.Connection, *,
    tenant_id: str, channel_id: str, thread_key: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM channel_route_state WHERE tenant_id = ?"
        " AND channel_id = ? AND thread_key = ?",
        (tenant_id, channel_id, thread_key),
    ).fetchone()
    if row is None:
        return None
    return {
        "agentId": str(row["agent_id"]),
        "routeId": str(row["route_id"] or ""),
        "threadKey": str(row["thread_key"]),
        "updatedAt": int(row["updated_at"]),
    }


def set_state(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    channel_id: str,
    thread_key: str,
    agent_id: str,
    route_id: str = "",
    commit: bool = True,
) -> None:
    conn.execute(
        "INSERT INTO channel_route_state (tenant_id, channel_id, thread_key,"
        " agent_id, route_id, updated_at) VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(tenant_id, channel_id, thread_key) DO UPDATE SET"
        " agent_id = excluded.agent_id, route_id = excluded.route_id,"
        " updated_at = excluded.updated_at",
        (tenant_id, channel_id, thread_key, agent_id, route_id, _now()),
    )
    if commit:
        conn.commit()


def clear_state(
    conn: sqlite3.Connection, *,
    tenant_id: str, channel_id: str, thread_key: str,
) -> None:
    conn.execute(
        "DELETE FROM channel_route_state WHERE tenant_id = ?"
        " AND channel_id = ? AND thread_key = ?",
        (tenant_id, channel_id, thread_key),
    )
    conn.commit()


def _command(text: str) -> str:
    cleaned = text.strip()
    while cleaned.startswith("@"):
        parts = cleaned.split(maxsplit=1)
        cleaned = parts[1].strip() if len(parts) > 1 else ""
    token = cleaned.split(maxsplit=1)[0] if cleaned else ""
    return token.lstrip("/").lower()


def _rules(conn: sqlite3.Connection, tenant_id: str, channel_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, route_id, channel_id, priority, match_type, pattern, agent_id,"
        " enabled, created_at, updated_at FROM channel_routes"
        " WHERE tenant_id = ? AND channel_id = ? AND enabled = 1"
        " ORDER BY priority, id",
        (tenant_id, channel_id),
    ).fetchall()


def _matches(
    row: sqlite3.Row, *, text: str, actor: str, mentions: tuple[str, ...],
) -> bool:
    match_type = str(row["match_type"])
    pattern = str(row["pattern"] or "")
    folded = pattern.casefold()
    if match_type == "default":
        return True
    if match_type == "command":
        return _command(text) == folded.lstrip("/")
    if match_type == "mention":
        haystack = [item.casefold() for item in mentions]
        return any(folded in item or item in folded for item in haystack) or (
            f"@{folded}" in text.casefold()
        )
    if match_type == "keyword":
        return folded in text.casefold()
    if match_type == "sender":
        return actor.casefold() == folded or actor.casefold().endswith(folded)
    return False


def _decision(
    conn: sqlite3.Connection, *,
    tenant_id: str, row: sqlite3.Row, source: str, stale: bool = False,
) -> RouteDecision:
    return RouteDecision(
        agent_id=str(row["agent_id"]),
        route_id=str(row["route_id"]),
        match_type=str(row["match_type"]),
        source=source,
        stale=stale,
    )


def resolve(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    channel_id: str,
    thread_key: str,
    text: str,
    actor: str = "",
    mentions: tuple[str, ...] = (),
) -> RouteDecision:
    rules = _rules(conn, tenant_id, channel_id)
    explicit = [
        row for row in rules
        if str(row["match_type"]) in EXPLICIT_TYPES
        and _matches(row, text=text, actor=actor, mentions=mentions)
        and _agent_exists(conn, tenant_id, str(row["agent_id"]))
    ]
    if explicit:
        explicit.sort(key=lambda row: (
            _TYPE_RANK[str(row["match_type"])], int(row["priority"]), int(row["id"]),
        ))
        return _decision(conn, tenant_id=tenant_id, row=explicit[0], source="explicit")

    state = state_of(
        conn, tenant_id=tenant_id, channel_id=channel_id, thread_key=thread_key,
    )
    stale_state = False
    if state is not None:
        agent_id = str(state["agentId"])
        if _agent_exists(conn, tenant_id, agent_id):
            return RouteDecision(
                agent_id=agent_id, route_id=str(state["routeId"]),
                match_type="sticky", source="sticky",
            )
        clear_state(
            conn, tenant_id=tenant_id, channel_id=channel_id,
            thread_key=thread_key,
        )
        stale_state = True

    candidates = [
        row for row in rules
        if str(row["match_type"]) not in EXPLICIT_TYPES
        and _matches(row, text=text, actor=actor, mentions=mentions)
        and _agent_exists(conn, tenant_id, str(row["agent_id"]))
    ]
    if candidates:
        candidates.sort(key=lambda row: (
            _TYPE_RANK[str(row["match_type"])], int(row["priority"]), int(row["id"]),
        ))
        return _decision(
            conn, tenant_id=tenant_id, row=candidates[0], source="rule",
            stale=stale_state,
        )

    bound = _binding(conn, tenant_id, channel_id)
    if bound and _agent_exists(conn, tenant_id, bound):
        return RouteDecision(
            agent_id=bound, route_id="", match_type="binding",
            source="binding", stale=stale_state,
        )
    return RouteDecision(
        agent_id="", route_id="", match_type="none", source="none",
        stale=stale_state,
    )


def test_route(
    conn: sqlite3.Connection, *,
    tenant_id: str,
    channel_id: str,
    thread_key: str,
    text: str,
    actor: str = "",
    mentions: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    decision = resolve(
        conn, tenant_id=tenant_id, channel_id=channel_id,
        thread_key=thread_key, text=text, actor=actor,
        mentions=tuple(mentions),
    )
    return decision.to_dict()


__all__ = [
    "MATCH_TYPES", "RouteDecision", "clear_state", "list_routes", "resolve",
    "set_routes", "set_state", "state_of", "test_route",
]

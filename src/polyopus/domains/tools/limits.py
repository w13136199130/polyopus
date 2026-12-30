"""G-CAP-02 tool governance: shared TTL cache, rate limits, cost caps.

Read-only, idempotent tools can opt into a TTL cache via
``ToolSpec.cache_ttl_seconds``. Production tool loops pass their DB connection
so cached results live in ``tool_cache`` and are shared across worker
instances; an in-process LRU cache remains the fallback for callers without a
connection. Cache keys are scoped by tenant, thread, workspace, tool key and
canonicalised arguments so user-specific reads never leak across conversations
or workspaces. Policy obligations can override the ToolSpec defaults and add
cost ceilings without changing the policy engine.
"""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from polyopus.kernel.models.gateway import ToolSpec
from polyopus.platform.db.tx import transaction
from polyopus.platform.security.rate_limit import SqliteRateLimitStore

DEFAULT_MAX_ENTRIES = 512
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_ITEM_BYTES = 256 * 1024


@dataclass(frozen=True)
class ToolLimits:
    cache_ttl_seconds: float = 0.0
    rate_limit_per_minute: int = 0
    cost_micros: int = 0
    max_cost_micros: int | None = None
    tool_cost_cap_micros: int | None = None
    cacheable: bool = False


def parse_obligations(obligations: Iterable[str]) -> dict[str, str]:
    """Parse ``key=value`` obligation strings (bare keys mean true)."""
    parsed: dict[str, str] = {}
    for raw in obligations:
        text = str(raw).strip()
        if not text:
            continue
        if "=" in text:
            key, value = text.split("=", 1)
            parsed[key.strip().lower()] = value.strip()
        else:
            parsed[text.lower()] = "true"
    return parsed


def _float_value(raw: str | None, default: float) -> float:
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return max(0.0, value)


def _int_value(raw: str | None, default: int) -> int:
    if raw is None:
        return default
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        return default
    return max(0, value)


def _optional_int(raw: str | None) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        return None
    return max(0, value)


def resolve_limits(
    spec: ToolSpec | None,
    *,
    side_effects: bool,
    obligations: Iterable[str] = (),
) -> ToolLimits:
    overrides = parse_obligations(obligations)
    ttl = float(spec.cache_ttl_seconds) if spec is not None else 0.0
    ttl = _float_value(
        overrides.get("cache_ttl", overrides.get("cache_ttl_seconds")), ttl,
    )
    rate = int(spec.rate_limit_per_minute) if spec is not None else 0
    rate = _int_value(
        overrides.get("rate_limit_per_minute", overrides.get("rate_limit")),
        rate,
    )
    cost = int(spec.cost_micros) if spec is not None else 0
    cost = _int_value(overrides.get("cost_micros"), cost)
    max_cost = _optional_int(overrides.get("max_cost_micros"))
    tool_cap = _optional_int(
        overrides.get("tool_cost_cap_micros")
        or overrides.get("cost_cap_micros")
        or overrides.get("daily_cost_cap_micros")
    )
    # Side-effecting tools are never cached even if a manifest sets a TTL.
    cacheable = (not side_effects) and ttl > 0
    return ToolLimits(
        cache_ttl_seconds=ttl if cacheable else 0.0,
        rate_limit_per_minute=max(0, rate),
        cost_micros=max(0, cost),
        max_cost_micros=max_cost,
        tool_cost_cap_micros=tool_cap,
        cacheable=cacheable,
    )


@dataclass(frozen=True)
class _CacheEntry:
    value: dict[str, object]
    expires_at: float
    size: int


class ToolCache:
    """Bounded LRU TTL cache for sanitised tool outputs."""

    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_item_bytes: int = DEFAULT_MAX_ITEM_BYTES,
        clock: Any | None = None,
    ) -> None:
        self._entries: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._max_entries = max(1, int(max_entries))
        self._max_bytes = max(1, int(max_bytes))
        self._max_item_bytes = max(1, int(max_item_bytes))
        self._clock = clock or time.monotonic
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key: str) -> dict[str, object] | None:
        now = float(self._clock())
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at <= now:
                self._entries.pop(key, None)
                self._bytes -= entry.size
                return None
            self._entries.move_to_end(key)
            return copy.deepcopy(entry.value)

    def set(
        self, key: str, value: dict[str, object], ttl_seconds: float,
    ) -> int:
        """Store a copy; returns the number of evicted entries."""
        if ttl_seconds <= 0:
            return 0
        try:
            size = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        except (TypeError, ValueError):
            return 0
        if size > self._max_item_bytes:
            return 0
        now = float(self._clock())
        evicted = 0
        stored = copy.deepcopy(value)
        with self._lock:
            expired = [
                item_key for item_key, entry in self._entries.items()
                if entry.expires_at <= now
            ]
            for item_key in expired:
                entry = self._entries.pop(item_key)
                self._bytes -= entry.size
                evicted += 1
            existing = self._entries.pop(key, None)
            if existing is not None:
                self._bytes -= existing.size
            while (
                self._entries
                and (
                    len(self._entries) >= self._max_entries
                    or self._bytes + size > self._max_bytes
                )
            ):
                _, dropped = self._entries.popitem(last=False)
                self._bytes -= dropped.size
                evicted += 1
            if self._bytes + size > self._max_bytes:
                return evicted
            self._entries[key] = _CacheEntry(
                stored, now + float(ttl_seconds), size,
            )
            self._bytes += size
        return evicted

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class SqliteToolCache:
    """Shared TTL cache in the application DB (multi-instance consistent).

    The in-process ``ToolCache`` remains the fallback for callers without a DB
    connection; production tool loops pass the request connection so workers
    sharing the database see each other's cached read-only results.
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_item_bytes: int = DEFAULT_MAX_ITEM_BYTES,
        clock: Any | None = None,
    ) -> None:
        self._conn = conn
        self._max_entries = max(1, int(max_entries))
        self._max_bytes = max(1, int(max_bytes))
        self._max_item_bytes = max(1, int(max_item_bytes))
        self._clock = clock or time.time

    def get(
        self, key: str, *, tenant_id: str = "default",
    ) -> dict[str, object] | None:
        now = float(self._clock())
        row = self._conn.execute(
            "SELECT value_json, expires_at FROM tool_cache"
            " WHERE tenant_id = ? AND cache_key = ?",
            (tenant_id, key),
        ).fetchone()
        if row is None:
            return None
        if float(row["expires_at"]) <= now:
            with transaction(self._conn):
                self._conn.execute(
                    "DELETE FROM tool_cache WHERE tenant_id = ? AND cache_key = ?",
                    (tenant_id, key),
                )
            return None
        try:
            parsed = json.loads(str(row["value_json"]))
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None

    def set(
        self,
        key: str,
        value: dict[str, object],
        ttl_seconds: float,
        *,
        tenant_id: str = "default",
    ) -> int:
        if ttl_seconds <= 0:
            return 0
        try:
            payload = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return 0
        size = len(payload.encode("utf-8"))
        if size > self._max_item_bytes:
            return 0
        now = float(self._clock())
        expires_at = int(now + float(ttl_seconds))
        evicted = 0
        with transaction(self._conn):
            cursor = self._conn.execute(
                "DELETE FROM tool_cache WHERE tenant_id = ? AND expires_at <= ?",
                (tenant_id, now),
            )
            evicted += max(0, int(cursor.rowcount or 0))
            self._conn.execute(
                "INSERT INTO tool_cache"
                " (tenant_id, cache_key, value_json, size_bytes, expires_at,"
                "  updated_at) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(tenant_id, cache_key) DO UPDATE SET"
                " value_json = excluded.value_json,"
                " size_bytes = excluded.size_bytes,"
                " expires_at = excluded.expires_at,"
                " updated_at = excluded.updated_at",
                (tenant_id, key, payload, size, expires_at, int(now)),
            )
            rows = self._conn.execute(
                "SELECT cache_key, size_bytes FROM tool_cache"
                " WHERE tenant_id = ? ORDER BY updated_at DESC, cache_key",
                (tenant_id,),
            ).fetchall()
            total_bytes = sum(int(row["size_bytes"]) for row in rows)
            excess = list(rows[self._max_entries:])
            remaining = list(rows[: self._max_entries])
            while remaining and total_bytes > self._max_bytes:
                dropped = remaining.pop()
                excess.append(dropped)
                total_bytes -= int(dropped["size_bytes"])
            for drop in excess:
                self._conn.execute(
                    "DELETE FROM tool_cache WHERE tenant_id = ? AND cache_key = ?",
                    (tenant_id, str(drop["cache_key"])),
                )
                evicted += 1
        return evicted

    def clear(self, *, tenant_id: str | None = None) -> None:
        with transaction(self._conn):
            if tenant_id is None:
                self._conn.execute("DELETE FROM tool_cache")
            else:
                self._conn.execute(
                    "DELETE FROM tool_cache WHERE tenant_id = ?", (tenant_id,),
                )


_CACHE = ToolCache()


def tool_cache() -> ToolCache:
    return _CACHE


def reset_tool_cache(conn: sqlite3.Connection | None = None) -> None:
    _CACHE.clear()
    if conn is not None:
        try:
            SqliteToolCache(conn).clear()
            conn.commit()
        except sqlite3.Error:
            pass


def cache_key(
    *,
    tenant_id: str,
    thread_id: str,
    tool_key: str,
    arguments_json: str,
    workspace: Path | None,
    context: str = "",
) -> str:
    try:
        args: object = json.loads(arguments_json or "{}")
    except (TypeError, ValueError):
        args = arguments_json
    ws = ""
    if workspace is not None:
        try:
            ws = str(Path(workspace).resolve())
        except OSError:
            ws = str(workspace)
    payload = {
        "tenant": tenant_id,
        "thread": thread_id,
        "tool": tool_key,
        "args": args,
        "workspace": ws,
        "context": context,
    }
    canonical = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def lookup_cached(
    prepared: dict[str, Any],
    conn: sqlite3.Connection | None = None,
) -> dict[str, object] | None:
    if not prepared.get("cacheable"):
        return None
    key = str(prepared.get("cache_key") or "")
    if not key:
        return None
    if conn is not None:
        try:
            return SqliteToolCache(conn).get(
                key, tenant_id=str(prepared.get("tenant_id") or "default"),
            )
        except sqlite3.Error:
            pass
    return _CACHE.get(key)


def store_cached(
    prepared: dict[str, Any],
    output: dict[str, object],
    conn: sqlite3.Connection | None = None,
) -> int:
    if not prepared.get("cacheable") or prepared.get("cache_hit"):
        return 0
    key = str(prepared.get("cache_key") or "")
    ttl = float(prepared.get("cache_ttl_seconds") or 0)
    if not key or ttl <= 0:
        return 0
    if conn is not None:
        try:
            return SqliteToolCache(conn).set(
                key, output, ttl,
                tenant_id=str(prepared.get("tenant_id") or "default"),
            )
        except sqlite3.Error:
            pass
    return _CACHE.set(key, output, ttl)


def check_cost_limit(
    conn: sqlite3.Connection,
    prepared: dict[str, Any],
    *,
    now: int | None = None,
) -> tuple[bool, str]:
    limits: ToolLimits = prepared["limits"]
    cost = int(limits.cost_micros)
    if limits.max_cost_micros is not None and cost > limits.max_cost_micros:
        return False, (
            f"单次工具调用成本 {cost} micros 超过上限 "
            f"{limits.max_cost_micros} micros"
        )
    if limits.tool_cost_cap_micros is not None:
        ts = int(now if now is not None else time.time())
        day_start = (ts // 86400) * 86400
        row = conn.execute(
            "SELECT COALESCE(SUM(cost_micros), 0) FROM usage_ledger"
            " WHERE tenant_id = ? AND source = 'tool' AND created_at >= ?",
            (str(prepared["tenant_id"]), day_start),
        ).fetchone()
        spent = int(row[0] or 0) if row is not None else 0
        if spent + cost > limits.tool_cost_cap_micros:
            return False, (
                f"今日工具成本已达上限：已用 {spent} + 本次 {cost} > "
                f"{limits.tool_cost_cap_micros} micros"
            )
    return True, ""


def consume_rate_limit(
    conn: sqlite3.Connection,
    prepared: dict[str, Any],
    *,
    now: float | None = None,
) -> tuple[bool, int]:
    limits: ToolLimits = prepared["limits"]
    limit = int(limits.rate_limit_per_minute)
    if limit <= 0:
        return True, 0
    store = SqliteRateLimitStore(
        conn, clock=(lambda: float(now)) if now is not None else None,
    )
    decision = store.consume(
        f"tool:{prepared['internal']}",
        limit=limit,
        window_seconds=60.0,
        tenant_id=str(prepared["tenant_id"]),
    )
    return decision.allowed, decision.retry_after


def charge_tool_cost(
    conn: sqlite3.Connection,
    prepared: dict[str, Any],
) -> int:
    limits: ToolLimits = prepared["limits"]
    if prepared.get("cache_hit") or int(limits.cost_micros) <= 0:
        return 0
    from polyopus.domains.usage import service as usage_svc

    return usage_svc.record_tool_usage(
        conn,
        tenant_id=str(prepared["tenant_id"]),
        tool_key=str(prepared["internal"]),
        cost_micros=int(limits.cost_micros),
        thread_id=str(prepared.get("thread_id") or "") or None,
        turn_id=str(prepared.get("turn_id") or "") or None,
    ).cost_micros


__all__ = [
    "SqliteToolCache",
    "ToolCache",
    "ToolLimits",
    "cache_key",
    "charge_tool_cost",
    "check_cost_limit",
    "consume_rate_limit",
    "lookup_cached",
    "parse_obligations",
    "reset_tool_cache",
    "resolve_limits",
    "store_cached",
    "tool_cache",
]

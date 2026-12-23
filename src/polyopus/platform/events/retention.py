"""Opt-in retention/archive for events and terminal tool_calls (O-16).

Events are the source of truth, so deletion is opt-in (``*_retention_days=0``
keeps everything by default). When a retention window is configured, expired
rows are first appended to a gzip-compressed JSONL archive and only then
deleted in bounded batches inside a transaction.
"""

from __future__ import annotations

import gzip
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from polyopus.platform.db.tx import transaction

TERMINAL_TOOL_CALL_STATUSES = ("completed", "failed", "denied", "cancelled", "timeout")


def _archive_path(archive_dir: Path, table: str, cutoff: int) -> Path:
    archive_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(cutoff))
    return archive_dir / f"{table}-before-{stamp}.jsonl.gz"


def _archive_rows(
    archive_dir: Path | None, table: str, cutoff: int, rows: list[sqlite3.Row],
) -> None:
    if archive_dir is None or not rows:
        return
    path = _archive_path(archive_dir, table, cutoff)
    with gzip.open(path, "at", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(dict(row), ensure_ascii=False) + "\n")


def _prune_table(
    conn: sqlite3.Connection,
    *,
    table: str,
    where: str,
    params: tuple[Any, ...],
    cutoff: int,
    archive_dir: Path | None,
    batch_size: int,
) -> int:
    deleted = 0
    while True:
        rows = conn.execute(
            f"SELECT * FROM {table} WHERE {where} ORDER BY id LIMIT ?",
            (*params, batch_size),
        ).fetchall()
        if not rows:
            break
        _archive_rows(archive_dir, table, cutoff, rows)
        ids = [int(row["id"]) for row in rows]
        marks = ",".join("?" for _ in ids)
        with transaction(conn):
            conn.execute(f"DELETE FROM {table} WHERE id IN ({marks})", ids)
        deleted += len(ids)
        if len(rows) < batch_size:
            break
    return deleted


def purge_expired(
    conn: sqlite3.Connection,
    *,
    event_retention_days: int = 0,
    tool_call_retention_days: int = 0,
    archive_dir: Path | None = None,
    now: int | None = None,
    batch_size: int = 2000,
    tenant_id: str | None = None,
) -> dict[str, int]:
    """Archive+delete expired events/tool_calls; returns per-table counts."""
    current = int(now if now is not None else time.time())
    counts: dict[str, int] = {"events": 0, "tool_calls": 0}
    if event_retention_days > 0:
        cutoff = current - int(event_retention_days) * 86400
        clauses = ["ts < ?"]
        params: list[Any] = [cutoff]
        if tenant_id:
            clauses.append("tenant_id = ?")
            params.append(tenant_id)
        counts["events"] = _prune_table(
            conn,
            table="events",
            where=" AND ".join(clauses),
            params=tuple(params),
            cutoff=cutoff,
            archive_dir=archive_dir,
            batch_size=max(1, int(batch_size)),
        )
    if tool_call_retention_days > 0:
        cutoff = current - int(tool_call_retention_days) * 86400
        status_marks = ",".join("?" for _ in TERMINAL_TOOL_CALL_STATUSES)
        clauses = [f"status IN ({status_marks})", "started_at < ?"]
        params_tc: list[Any] = [*TERMINAL_TOOL_CALL_STATUSES, cutoff]
        if tenant_id:
            clauses.append("tenant_id = ?")
            params_tc.append(tenant_id)
        counts["tool_calls"] = _prune_table(
            conn,
            table="tool_calls",
            where=" AND ".join(clauses),
            params=tuple(params_tc),
            cutoff=cutoff,
            archive_dir=archive_dir,
            batch_size=max(1, int(batch_size)),
        )
    return counts


def run_scheduled_retention(
    conn: sqlite3.Connection,
    *,
    data_dir: Path,
    event_retention_days: int,
    tool_call_retention_days: int,
    now: int | None = None,
) -> dict[str, int]:
    """Data-job worker entry point: archive under ``data_dir/archive``."""
    if event_retention_days <= 0 and tool_call_retention_days <= 0:
        return {"events": 0, "tool_calls": 0}
    archive_dir = (Path(data_dir) / "archive").resolve()
    return purge_expired(
        conn,
        event_retention_days=event_retention_days,
        tool_call_retention_days=tool_call_retention_days,
        archive_dir=archive_dir,
        now=now,
    )


__all__ = [
    "TERMINAL_TOOL_CALL_STATUSES",
    "purge_expired",
    "run_scheduled_retention",
]

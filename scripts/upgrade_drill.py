#!/usr/bin/env python
"""LV3-04 upgrade drill: historical schema -> latest with integrity checks.

Seeds a temporary SQLite database at an older migration version, records row
counts and sample rows, applies all newer migrations, then validates:
  - PRAGMA integrity_check == ok
  - PRAGMA foreign_key_check has no violations
  - row counts for every pre-existing table are preserved
  - key sample rows are byte-for-byte preserved
  - schema user_version/table count advanced to latest

Usage:
    uv run python scripts/upgrade_drill.py
    uv run python scripts/upgrade_drill.py --from-version 89 \
        --report docs/reports/lv3-04-upgrade-drill.json
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from polyopus.platform.db import migrator as m  # noqa: E402
from polyopus.platform.db.seed import ensure_admin  # noqa: E402

MIGRATIONS = ROOT / "migrations"
DEFAULT_FROM = 89
RTO_LIMIT_SECONDS = 30 * 60


def _tables(conn: Any) -> list[str]:
    return sorted(
        str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    )


def _seed(conn: Any, from_version: int) -> None:
    ensure_admin(conn, password="upgrade-drill-pw")
    owner = str(
        conn.execute(
            "SELECT user_id FROM users WHERE is_owner = 1"
        ).fetchone()[0]
    )
    now = 1_700_000_000
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES"
        " ('default', 'th_upgrade', ?, 'upgrade-title', 'active', ?, ?)",
        (owner, now, now),
    )
    conn.execute(
        "INSERT INTO messages (tenant_id, message_id, thread_id, role, content,"
        " status, seq, created_at, updated_at) VALUES"
        " ('default', 'msg_upgrade', 'th_upgrade', 'user',"
        " 'upgrade-message-content', 'completed', 1, ?, ?)",
        (now, now),
    )
    conn.execute(
        "INSERT INTO events (tenant_id, thread_id, seq, type, payload_json, ts)"
        " VALUES ('default', 'th_upgrade', 1, 'turn.queued', '{}', ?)",
        (now,),
    )
    conn.execute(
        "INSERT INTO tickets (tenant_id, ticket_id, title, state, bucket,"
        " strength, policy_version, scope_json, created_at, updated_at)"
        " VALUES ('default', 'tk_upgrade', 'upgrade-ticket', 'open', 'queued',"
        " 'explicit', 1, '[]', ?, ?)",
        (now, now),
    )
    if "audit_log" in _tables(conn):
        conn.execute(
            "INSERT INTO audit_log (tenant_id, audit_id, actor_id, action,"
            " resource_type, resource_id, result, detail_json, ip, trace_id,"
            " created_at) VALUES ('default', 'au_upgrade', ?, 'upgrade.seed',"
            " 'thread', 'th_upgrade', 'ok', '{}', NULL, NULL, ?)",
            (owner, now),
        )
    if from_version >= 24:
        # Touch the backup catalog baseline used by DR drills.
        conn.execute(
            "INSERT INTO backup_settings (tenant_id, auto_enabled,"
            " interval_hours, retention_count, includes_json, updated_at)"
            " VALUES ('system', 0, 24, 7, '{\"db\":true}', ?)",
            (now,),
        )
    conn.commit()


def _counts(conn: Any, tables: list[str]) -> dict[str, int]:
    return {
        name: int(conn.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0])
        for name in tables
    }


def _samples(conn: Any) -> dict[str, Any]:
    thread = conn.execute(
        "SELECT thread_id, title, status FROM threads WHERE thread_id = 'th_upgrade'"
    ).fetchone()
    message = conn.execute(
        "SELECT message_id, content, status FROM messages"
        " WHERE message_id = 'msg_upgrade'"
    ).fetchone()
    ticket = conn.execute(
        "SELECT ticket_id, title, state FROM tickets WHERE ticket_id = 'tk_upgrade'"
    ).fetchone()
    audit_row = conn.execute(
        "SELECT audit_id, action, result FROM audit_log"
        " WHERE audit_id = 'au_upgrade'"
    ).fetchone()
    return {
        "thread": list(thread) if thread else None,
        "message": list(message) if message else None,
        "ticket": list(ticket) if ticket else None,
        "audit": list(audit_row) if audit_row else None,
    }


def run_drill(
    *,
    from_version: int = DEFAULT_FROM,
    db_path: Path | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="poly-upgrade-drill-") as tmp:
        db = db_path or Path(tmp) / "upgrade.db"
        conn = m.connect(db)
        try:
            migrations = m.discover(MIGRATIONS)
            latest = max(item.version for item in migrations)
            pre_migrations = [item for item in migrations if item.version <= from_version]
            post_migrations = [item for item in migrations if item.version > from_version]
            if not pre_migrations:
                raise ValueError(f"no migrations <= {from_version}")
            applied_pre = m.apply(conn, pre_migrations)
            old_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            old_tables = _tables(conn)
            _seed(conn, from_version)
            before_counts = _counts(conn, old_tables)
            before_samples = _samples(conn)
            integrity_before = str(
                conn.execute("PRAGMA integrity_check").fetchone()[0]
            )
            started_apply = time.perf_counter()
            applied_post = m.apply(conn, post_migrations)
            apply_seconds = max(0.0, time.perf_counter() - started_apply)
            new_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            new_tables = _tables(conn)
            after_counts = _counts(conn, [name for name in old_tables if name in new_tables])
            after_samples = _samples(conn)
            integrity_after = str(
                conn.execute("PRAGMA integrity_check").fetchone()[0]
            )
            fk_violations = [
                list(row) for row in conn.execute("PRAGMA foreign_key_check").fetchall()
            ]
            sample_tables = [
                name for name in (
                    "users", "threads", "messages", "events", "tickets",
                    "audit_log", "backup_settings",
                ) if name in before_counts
            ]
            preserved_counts = all(
                before_counts.get(name) == after_counts.get(name)
                for name in old_tables
                if name != "schema_migrations"
            )
            preserved_samples = before_samples == after_samples
            rto = time.perf_counter() - started
            ok = (
                old_version == max(item.version for item in applied_pre)
                and new_version == latest
                and len(applied_post) == len(post_migrations)
                and integrity_before == "ok"
                and integrity_after == "ok"
                and not fk_violations
                and preserved_counts
                and preserved_samples
                and rto <= RTO_LIMIT_SECONDS
            )
            return {
                "ok": ok,
                "fromVersion": old_version,
                "toVersion": new_version,
                "appliedPre": len(applied_pre),
                "appliedPost": [item.version for item in applied_post],
                "applySeconds": round(apply_seconds, 4),
                "rtoSeconds": round(rto, 4),
                "rtoLimitSeconds": RTO_LIMIT_SECONDS,
                "rpoSeconds": 0,
                "integrityBefore": integrity_before,
                "integrityAfter": integrity_after,
                "foreignKeyViolations": len(fk_violations),
                "tableCountBefore": len(old_tables),
                "tableCountAfter": len(new_tables),
                "sampleTables": sample_tables,
                "rowCountsBefore": before_counts,
                "rowCountsAfter": after_counts,
                "countsPreserved": preserved_counts,
                "samplesPreserved": preserved_samples,
                "samples": after_samples,
            }
        finally:
            conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="upgrade rehearsal drill")
    parser.add_argument("--from-version", type=int, default=DEFAULT_FROM)
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)
    report = run_drill(from_version=args.from_version)
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.report:
        path = Path(args.report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

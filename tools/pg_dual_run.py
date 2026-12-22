"""PostgreSQL dual-run / shadow-read / rollback drill CLI (LV2-02).

Usage:
    python tools/pg_dual_run.py compare --source data/polyopus.db \\
        --target postgresql://user:pass@host/db
    python tools/pg_dual_run.py shadow --source data/polyopus.db \\
        --target postgresql://... --query "SELECT status, count(*) c FROM threads GROUP BY status"
    python tools/pg_dual_run.py sync --source data/polyopus.db \\
        --target postgresql://... [--tables threads,messages] [--dry-run]
    python tools/pg_dual_run.py verify --sqlite data/polyopus.db
    python tools/pg_dual_run.py rollback --sqlite data/polyopus.db \\
        [--config config.json] [--report docs/reports/LV2-02-pg-drill.md]
    python tools/pg_dual_run.py migrate-pg --url postgresql://... [--check]

SQLite stays the source of truth; the PG target is a shadow. Exit code is
non-zero when a compare/shadow/verify check reports drift.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from polyopus.platform.db import dual_run, migrator  # noqa: E402
from polyopus.platform.db.connection import (  # noqa: E402
    DatabaseConnectionError,
    open_connection,
)


def _parse_tables(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    items = [item.strip() for item in raw.split(",") if item.strip()]
    return items or None


def _emit(payload: dict[str, object], output: str | None = None) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    print(text)
    if output:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")


def cmd_compare(args: argparse.Namespace) -> int:
    source = open_connection(args.source, readonly=True)
    target = open_connection(args.target, readonly=True)
    try:
        report = dual_run.compare_databases(
            source, target, tables=_parse_tables(args.tables),
        )
        _emit(report, args.json_out)
        return 0 if report["ok"] else 1
    finally:
        source.close()
        target.close()


def cmd_shadow(args: argparse.Namespace) -> int:
    queries = list(args.query or [])
    if args.query_file:
        text = Path(args.query_file).read_text(encoding="utf-8")
        queries.extend(
            item.strip() for item in text.split(";") if item.strip()
        )
    if not queries:
        print("shadow requires --query or --query-file", file=sys.stderr)
        return 2
    source = open_connection(args.source, readonly=True)
    target = open_connection(args.target, readonly=True)
    try:
        report = dual_run.shadow_read(source, target, queries)
        _emit(report, args.json_out)
        return 0 if report["ok"] else 1
    finally:
        source.close()
        target.close()


def cmd_sync(args: argparse.Namespace) -> int:
    source = open_connection(args.source, readonly=True)
    target = open_connection(args.target)
    try:
        report = dual_run.sync_to_target(
            source, target, tables=_parse_tables(args.tables),
            dry_run=bool(args.dry_run),
        )
        _emit(report, args.json_out)
        return 0
    finally:
        source.close()
        target.close()


def cmd_verify(args: argparse.Namespace) -> int:
    migrations = Path(args.migrations) if args.migrations else ROOT / "migrations"
    report = dual_run.verify_sqlite_rollback(args.sqlite, migrations_dir=migrations)
    _emit(report, args.json_out)
    return 0 if report["ready"] else 1


def cmd_rollback(args: argparse.Namespace) -> int:
    migrations = Path(args.migrations) if args.migrations else ROOT / "migrations"
    verify = dual_run.verify_sqlite_rollback(args.sqlite, migrations_dir=migrations)
    changed: dict[str, object] | None = None
    if verify["ready"] and args.config:
        changed = dual_run.rollback_config_to_sqlite(
            args.config, sqlite_path=args.sqlite,
        )
    report = {
        "verify": verify,
        "configUpdated": changed is not None,
        "config": args.config,
    }
    _emit(report, args.json_out)
    return 0 if verify["ready"] else 1


def cmd_migrate_pg(args: argparse.Namespace) -> int:
    migrations_dir = Path(args.migrations) if args.migrations else ROOT / "migrations"
    migrations = migrator.discover(migrations_dir, dialect="postgresql")
    if args.sql:
        print(migrator.render(migrations), end="")
        return 0
    conn = open_connection(args.url, readonly=bool(args.check))
    try:
        if args.check:
            pend = migrator.pending(conn, migrations)
            report = {
                "ok": not pend,
                "pending": [item.path.name for item in pend],
                "total": len(migrations),
            }
            _emit(report, args.json_out)
            return 0 if not pend else 1
        applied = migrator.apply(conn, migrations)
        report = {
            "ok": True,
            "applied": [item.path.name for item in applied],
            "total": len(migrations),
        }
        _emit(report, args.json_out)
        return 0
    finally:
        conn.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pg_dual_run.py", description="SQLite -> PostgreSQL dual-run drill",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    compare = sub.add_parser("compare", help="compare row sets per table")
    compare.add_argument("--source", required=True)
    compare.add_argument("--target", required=True)
    compare.add_argument("--tables", default=None, help="comma-separated tables")
    compare.add_argument("--json-out", default=None)
    compare.set_defaults(func=cmd_compare)

    shadow = sub.add_parser("shadow", help="run read queries on both databases")
    shadow.add_argument("--source", required=True)
    shadow.add_argument("--target", required=True)
    shadow.add_argument("--query", action="append", default=None)
    shadow.add_argument("--query-file", default=None)
    shadow.add_argument("--json-out", default=None)
    shadow.set_defaults(func=cmd_shadow)

    sync = sub.add_parser("sync", help="copy/refresh source rows into target")
    sync.add_argument("--source", required=True)
    sync.add_argument("--target", required=True)
    sync.add_argument("--tables", default=None)
    sync.add_argument("--dry-run", action="store_true")
    sync.add_argument("--json-out", default=None)
    sync.set_defaults(func=cmd_sync)

    verify = sub.add_parser("verify", help="verify SQLite rollback readiness")
    verify.add_argument("--sqlite", required=True)
    verify.add_argument("--migrations", default=None)
    verify.add_argument("--json-out", default=None)
    verify.set_defaults(func=cmd_verify)

    rollback = sub.add_parser("rollback", help="verify SQLite and switch config back")
    rollback.add_argument("--sqlite", required=True)
    rollback.add_argument("--config", default=None)
    rollback.add_argument("--migrations", default=None)
    rollback.add_argument("--json-out", default=None)
    rollback.set_defaults(func=cmd_rollback)

    migrate_pg = sub.add_parser("migrate-pg", help="apply PG twin migrations")
    migrate_pg.add_argument("--url", required=True)
    migrate_pg.add_argument("--check", action="store_true")
    migrate_pg.add_argument("--sql", action="store_true")
    migrate_pg.add_argument("--migrations", default=None)
    migrate_pg.add_argument("--json-out", default=None)
    migrate_pg.set_defaults(func=cmd_migrate_pg)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except DatabaseConnectionError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 3
    except migrator.MigratorError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

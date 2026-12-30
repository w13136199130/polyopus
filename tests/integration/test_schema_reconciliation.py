"""D-01 schema reconciliation and upgrade rehearsal."""

from __future__ import annotations

import json
from pathlib import Path

from contracts import schema_reconciliation as reconcile
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _tables(conn) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }


def test_repository_schema_reconciliation_passes() -> None:
    assert reconcile.check(ROOT) == []
    status = reconcile.load_status(ROOT)
    assert len(status["planned_tables"]) == 17
    assert len(status["runtime_extra_tables"]) == 39
    manifest = reconcile.load_manifest(ROOT)
    actual_tables, _ = reconcile.actual_schema(ROOT)
    assert "source_actors" in actual_tables
    assert "schema_migrations" in actual_tables
    assert len(manifest["tables"]) == 104


def test_upgrade_rehearsal_from_0089_to_latest_preserves_data_and_integrity(
    tmp_path: Path,
) -> None:
    db = tmp_path / "upgrade.db"
    conn = m.connect(db)
    try:
        migrations = m.discover(MIGRATIONS)
        pre = m.apply(
            conn, [item for item in migrations if item.version <= 89],
        )
        assert pre and max(item.version for item in pre) == 89
        assert "source_actors" not in _tables(conn)
        created, _password = ensure_admin(conn, password="pw")
        assert created
        applied = m.apply(
            conn, [item for item in migrations if item.version > 89],
        )
        assert [item.version for item in applied] == [90, 91, 92, 93, 94, 95, 96, 97, 98, 99, 100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115, 116, 117, 118, 119, 120, 121, 122, 123, 124, 125, 126, 127, 128, 129, 130, 131, 132, 133, 134, 135, 136]
        assert "source_actors" in _tables(conn)
        assert "rate_limit_buckets" in _tables(conn)
        assert "secrets" in _tables(conn)
        assert "plugin_revocations" in _tables(conn)
        assert "jobs" in _tables(conn)
        assert "context_snapshots" in _tables(conn)
        assert "context_calibrations" in _tables(conn)
        assert "attachments" in _tables(conn)
        assert "steer_queue" in _tables(conn)
        assert "expert_templates" in _tables(conn)
        assert "tool_cache" in _tables(conn)
        assert "audit_chain_heads" in _tables(conn)
        assert "team_runs" in _tables(conn)
        assert "tool_ledger" in _tables(conn)
        indexes = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
        }
        assert {
            "idx_actor_link", "idx_actor_status",
            "idx_chmsg_thread", "idx_chmsg_actor",
            "idx_attachments_thread", "idx_steer_turn",
            "idx_turns_thread_status", "idx_deleg_child_thread",
            "idx_toolcall_status_heartbeat", "idx_events_ts",
        } <= indexes
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute(
            "SELECT count(*) FROM users WHERE username = 'admin'"
        ).fetchone()[0] == 1
        assert conn.execute("PRAGMA user_version").fetchone()[0] == max(
            item.version for item in migrations
        )
    finally:
        conn.close()


def test_reconciliation_blocks_code_reference_to_unmigrated_table(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    migrations_dir = root / "migrations"
    migrations_dir.mkdir(parents=True)
    (migrations_dir / "0001_demo.sql").write_text(
        "CREATE TABLE one (id INTEGER PRIMARY KEY);\n", encoding="utf-8",
    )
    (migrations_dir / "_manifest.json").write_text(
        json.dumps({
            "tables": {
                "schema_migrations": {},
                "one": {},
                "planned_table": {},
            },
            "indexes": {},
        }),
        encoding="utf-8",
    )
    status_dir = root / "contracts"
    status_dir.mkdir(parents=True)
    (status_dir / "schema_status.json").write_text(
        json.dumps({
            "planned_tables": {"planned_table": "not migrated yet"},
            "runtime_extra_tables": {},
        }),
        encoding="utf-8",
    )
    source_dir = root / "src" / "polyopus"
    source_dir.mkdir(parents=True)
    source = source_dir / "demo.py"
    source.write_text(
        'SQL = "SELECT * FROM one"\n', encoding="utf-8",
    )
    assert reconcile.check(root) == []

    source.write_text(
        'SQL = "SELECT * FROM planned_table"\n', encoding="utf-8",
    )
    errors = reconcile.check(root)
    assert any(
        "references table without migration: planned_table" in error
        for error in errors
    )


def test_reconciliation_flags_unregistered_runtime_extra_table(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    migrations_dir = root / "migrations"
    migrations_dir.mkdir(parents=True)
    (migrations_dir / "0001_demo.sql").write_text(
        "CREATE TABLE one (id INTEGER PRIMARY KEY);\n"
        "CREATE TABLE surprise (id INTEGER PRIMARY KEY);\n",
        encoding="utf-8",
    )
    (migrations_dir / "_manifest.json").write_text(
        json.dumps({
            "tables": {"schema_migrations": {}, "one": {}},
            "indexes": {},
        }),
        encoding="utf-8",
    )
    (root / "contracts").mkdir(parents=True)
    (root / "contracts" / "schema_status.json").write_text(
        json.dumps({
            "planned_tables": {},
            "runtime_extra_tables": {},
        }),
        encoding="utf-8",
    )
    errors = reconcile.check(root)
    assert any("not declared runtime_extra" in error and "surprise" in error
               for error in errors)

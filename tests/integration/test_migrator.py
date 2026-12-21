"""M0-07 / M0-08: migrator correctness on the generated core schema."""

# covers: T-OPS-03

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from polyopus.platform.db import migrator as m

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"

CORE = {
    "tenants",
    "users",
    "threads",
    "messages",
    "turns",
    "runs",
    "steps",
    "events",
    "tickets",
    "attentions",
    "usage_ledger",
    "schema_migrations",
}


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return {str(r[0]) for r in rows}


def test_core_migration_creates_thirteen_tables(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "t.db")
    try:
        applied = m.apply(conn, m.discover(MIGRATIONS))
        assert [x.version for x in applied] == list(range(1, 102))
        assert CORE <= _tables(conn)
        assert {"sources", "triggers", "evals", "mandates", "reports", "outbox", "sessions", "approvals", "providers", "models"} <= _tables(conn)
        assert {"tool_calls", "artifacts", "data_jobs", "backups", "backup_settings", "notifications", "agents", "agent_versions", "tools", "tool_settings", "connector_instances", "connector_oauth_states", "plugins", "plugin_signatures"} <= _tables(conn)
        count = conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
        assert count == 101
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 101
    finally:
        conn.close()


def test_second_apply_is_noop(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "t.db")
    try:
        migrations = m.discover(MIGRATIONS)
        m.apply(conn, migrations)
        assert m.apply(conn, migrations) == []
        assert m.pending(conn, migrations) == []
    finally:
        conn.close()


def test_pending_before_apply(tmp_path: Path) -> None:
    conn = m.connect(tmp_path / "t.db")
    try:
        migrations = m.discover(MIGRATIONS)
        assert [x.version for x in m.pending(conn, migrations)] == list(range(1, 102))
    finally:
        conn.close()


def test_checksum_mismatch_is_rejected(tmp_path: Path) -> None:
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    shutil.copy(MIGRATIONS / "0001_core.sql", mig_dir / "0001_core.sql")
    db = tmp_path / "t.db"

    conn = m.connect(db)
    try:
        m.apply(conn, m.discover(mig_dir))
        (mig_dir / "0001_core.sql").write_text(
            (mig_dir / "0001_core.sql").read_text(encoding="utf-8") + "\n-- tampered\n",
            encoding="utf-8",
        )
        with pytest.raises(m.MigratorError) as exc:
            m.apply(conn, m.discover(mig_dir))
        assert exc.value.code == "MIGRATION_CHECKSUM_MISMATCH"
    finally:
        conn.close()


def test_render_contains_all_migrations() -> None:
    text = m.render(m.discover(MIGRATIONS))
    assert "CREATE TABLE tenants" in text
    assert "CREATE TABLE events" in text
    assert "sha256" in text


def test_invalid_migration_name_rejected(tmp_path: Path) -> None:
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    (mig_dir / "core.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(m.MigratorError) as exc:
        m.discover(mig_dir)
    assert exc.value.code == "MIGRATION_NAME_INVALID"


def _copy(tmp_path: Path, *names: str) -> Path:
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir(exist_ok=True)
    for name in names:
        shutil.copy(MIGRATIONS / name, mig_dir / name)
    return mig_dir


def test_partial_upgrade_applies_only_new(tmp_path: Path) -> None:
    mig_dir = _copy(tmp_path, "0001_core.sql", "0002_seed.sql")
    conn = m.connect(tmp_path / "t.db")
    try:
        all_migrations = m.discover(mig_dir)
        assert [x.version for x in m.apply(conn, [all_migrations[0]])] == [1]
        assert [x.version for x in m.apply(conn, all_migrations)] == [2]
        assert m.pending(conn, all_migrations) == []
    finally:
        conn.close()


def test_failed_migration_rolls_back(tmp_path: Path) -> None:
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    (mig_dir / "0001_ok.sql").write_text("CREATE TABLE ok (id INTEGER);", encoding="utf-8")
    (mig_dir / "0002_bad.sql").write_text(
        "CREATE TABLE bad (id INTEGER);\nINSERT INTO missing_table VALUES (1);",
        encoding="utf-8",
    )
    conn = m.connect(tmp_path / "t.db")
    try:
        with pytest.raises(m.MigratorError) as exc:
            m.apply(conn, m.discover(mig_dir))
        assert exc.value.code == "MIGRATION_FAILED"
        assert "ok" in _tables(conn)
        assert "bad" not in _tables(conn)
        versions = [r[0] for r in conn.execute("SELECT version FROM schema_migrations")]
        assert versions == [1]
    finally:
        conn.close()


def test_schema_too_new_is_rejected(tmp_path: Path) -> None:
    mig_dir = _copy(tmp_path, "0001_core.sql", "0002_seed.sql")
    conn = m.connect(tmp_path / "t.db")
    try:
        migrations = m.discover(mig_dir)
        m.apply(conn, migrations)
        with pytest.raises(m.MigratorError) as exc:
            m.pending(conn, [migrations[0]])
        assert exc.value.code == "SCHEMA_TOO_NEW"
    finally:
        conn.close()


def _write_migrations(directory: Path, names: list[str]) -> None:
    directory.mkdir(exist_ok=True)
    for index, name in enumerate(names, start=1):
        (directory / name).write_text(
            f"CREATE TABLE t{index} (id INTEGER);", encoding="utf-8"
        )


def test_migration_version_gap_is_rejected(tmp_path: Path) -> None:
    mig_dir = tmp_path / "migrations"
    _write_migrations(mig_dir, ["0001_a.sql", "0003_c.sql"])
    with pytest.raises(m.MigratorError) as exc:
        m.discover(mig_dir)
    assert exc.value.code == "MIGRATION_VERSION_GAP"
    assert "[2]" in exc.value.message


def test_applied_version_missing_from_code_is_rejected(tmp_path: Path) -> None:
    mig_dir = tmp_path / "migrations"
    _write_migrations(mig_dir, ["0001_a.sql", "0002_b.sql", "0003_c.sql"])
    conn = m.connect(tmp_path / "t.db")
    try:
        migrations = m.discover(mig_dir)
        m.apply(conn, migrations)
        with pytest.raises(m.MigratorError) as exc:
            m.pending(conn, [migrations[0], migrations[2]])
        assert exc.value.code == "MIGRATION_MISSING"
        assert "[2]" in exc.value.message
    finally:
        conn.close()


def test_concurrent_apply_is_serialized(tmp_path: Path) -> None:
    import concurrent.futures
    import threading

    mig_dir = tmp_path / "migrations"
    _write_migrations(mig_dir, ["0001_a.sql", "0002_b.sql", "0003_c.sql"])
    db = tmp_path / "t.db"
    migrations = m.discover(mig_dir)
    barrier = threading.Barrier(2)

    def worker() -> int:
        conn = m.connect(db)
        try:
            barrier.wait(timeout=5)
            return len(m.apply(conn, migrations))
        finally:
            conn.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        counts = sorted(pool.map(lambda _: worker(), range(2)))
    # Each migration commits in its own transaction, so two threads may
    # alternate migrations. What matters is every migration is applied once
    # and both calls complete without duplicate/checksum errors.
    assert sum(counts) == 3
    assert all(0 <= count <= 3 for count in counts)
    check = m.connect(db)
    try:
        rows = check.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
        assert [int(row[0]) for row in rows] == [1, 2, 3]
    finally:
        check.close()


def test_empty_database_seeds_owner_once(tmp_path: Path) -> None:
    from polyopus.platform.db.seed import ensure_admin, has_owner

    mig_dir = _copy(tmp_path, "0001_core.sql", "0002_seed.sql")
    conn = m.connect(tmp_path / "t.db")
    try:
        m.apply(conn, m.discover(mig_dir))
        assert has_owner(conn) is False
        created, password = ensure_admin(conn, password="pw")
        assert created is True and password == "pw"
        assert has_owner(conn) is True
        again, second_password = ensure_admin(conn, password="pw2")
        assert again is False and second_password == ""
    finally:
        conn.close()

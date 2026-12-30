"""LV2-02: dialect abstraction, PG migration twins, dual-run and rollback drill."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from polyopus.config import (
    Settings,
    app_config_json,
    deployment_diagnostics,
    deployment_fingerprint,
    normalize_app_config,
    open_config_database_url,
    read_config_database_url,
    seal_config_database_url,
)
from polyopus.platform.db import dual_run, migrator
from polyopus.platform.db.connection import (
    DatabaseConnectionError,
    driver_available,
    open_connection,
    runtime_target_of,
    sqlite_path_of_target,
)
from polyopus.platform.db.dialect import (
    DatabaseTarget,
    day_bucket_sql,
    dialect_of_dsn,
    json_extract_sql,
    now_epoch_sql,
    split_statements,
    translate_sql,
)
from polyopus.platform.events.pg_notify import notify_payload, pg_notify

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


def _db(tmp_path: Path, name: str = "a.db") -> tuple[Path, sqlite3.Connection]:
    path = tmp_path / name
    conn = migrator.connect(path)
    migrator.apply(conn, migrator.discover(MIGRATIONS))
    return path, conn


def test_dialect_translation_helpers() -> None:
    assert dialect_of_dsn("postgresql://u:p@h/db") == "postgresql"
    assert dialect_of_dsn("data/polyopus.db") == "sqlite"
    assert now_epoch_sql("sqlite") == "CAST(strftime('%s','now') AS INTEGER)"
    assert "EXTRACT(EPOCH" in now_epoch_sql("postgresql")
    assert json_extract_sql("payload_json", "$.thread_id", "sqlite") == (
        "json_extract(payload_json, '$.thread_id')"
    )
    assert json_extract_sql("payload_json", "$.thread_id", "postgresql") == (
        "(payload_json::jsonb ->> 'thread_id')"
    )
    assert "strftime" in day_bucket_sql("created_at", "sqlite")
    assert "to_char" in day_bucket_sql("created_at", "postgresql")
    sql = (
        "SELECT * FROM jobs WHERE queue = ? AND note = 'what?' "
        "AND created_at >= CAST(strftime('%s','now') AS INTEGER) "
        "AND json_extract(payload_json, '$.id') = ?"
    )
    pg = translate_sql(sql, "postgresql")
    assert "%s" in pg and "?" not in pg.replace("'what?'", "")
    assert "EXTRACT(EPOCH FROM NOW())" in pg
    assert "(payload_json::jsonb ->> 'id')" in pg
    assert translate_sql("SELECT 1 WHERE x = ?", "sqlite") == (
        "SELECT 1 WHERE x = ?"
    )
    converted = translate_sql(
        "INSERT OR IGNORE INTO models (model_id, name) VALUES (?, ?);"
        "SELECT 1;",
        "postgresql",
    )
    assert "INSERT OR IGNORE" not in converted
    assert "ON CONFLICT DO NOTHING" in converted
    assert "%s" in converted
    statements = split_statements(
        "-- comment;\nSELECT ';'; SELECT 2;\nSELECT 3"
    )
    assert len(statements) == 3


def test_pg_twins_convert_json_extract_without_dollar_prefix() -> None:
    for path in sorted(MIGRATIONS.glob("*.pg.sql")):
        text = path.read_text(encoding="utf-8")
        assert "json_extract(" not in text, path.name
        assert "->> '$.", path.name
        assert "strftime(" not in text, path.name
        assert "AUTOINCREMENT" not in text.upper(), path.name


def test_database_url_config_and_target_resolution(tmp_path: Path) -> None:
    default = Settings()
    target = default.resolved_database_target()
    assert target.dialect == "sqlite"
    assert target.is_postgres is False

    pg = Settings(database_url="postgresql://u:p@localhost/polyopus")
    pg_target = pg.resolved_database_target()
    assert pg_target.dialect == "postgresql"
    assert pg_target.url == "postgresql://u:p@localhost/polyopus"
    assert "***" in pg_target.describe()

    raw = app_config_json(default)
    assert raw["database"]["driver"] == "sqlite"
    normalized, updates = normalize_app_config({
        **raw,
        "database": {
            "driver": "postgresql",
            "sqlite_path": str(tmp_path / "fallback.db"),
            "url": "postgresql://u:p@localhost/polyopus",
        },
    })
    assert normalized["database"]["driver"] == "postgresql"
    assert updates["database_url"] == "postgresql://u:p@localhost/polyopus"
    with pytest.raises(ValueError):
        normalize_app_config({
            **raw,
            "database": {"driver": "postgresql", "url": "", "sqlite_path": "x.db"},
        })
    with pytest.raises(ValueError):
        normalize_app_config({
            **raw,
            "database": {"driver": "oracle", "sqlite_path": "x.db"},
        })
    with pytest.raises(RuntimeError):
        Settings(db_driver="postgresql", database_url="").resolved_database_target()
    with pytest.raises(RuntimeError):
        Settings(db_driver="mysql").resolved_database_target()


def test_database_url_is_sealed_in_config_and_can_be_reopened() -> None:
    url = "postgresql://postgres:s3cret-pass@127.0.0.1:5432/polyopus"
    raw = app_config_json(Settings())
    raw["database"] = {
        "driver": "postgresql",
        "sqlite_path": "data/polyopus.db",
        "url": url,
    }
    sealed = seal_config_database_url(raw, "settings-key")
    encoded = json.dumps(sealed)
    assert "s3cret-pass" not in encoded
    assert sealed["database"]["url"] == (
        "postgresql://postgres:***@127.0.0.1:5432/polyopus"
    )
    assert "url_enc" in sealed["database"]
    assert read_config_database_url(sealed, "settings-key") == url
    opened = open_config_database_url(sealed, "settings-key")
    assert opened["database"]["url"] == url
    assert "url_enc" not in opened["database"]


def test_deployment_fingerprint_detects_instance_drift() -> None:
    base = Settings(
        secret_key="deployment-key-one",
        database_url="postgresql://postgres:pw@127.0.0.1:5432/polyopus",
    )
    same = Settings(
        secret_key="deployment-key-one",
        database_url="postgresql://postgres:pw@127.0.0.1:5432/polyopus",
    )
    other_key = Settings(
        secret_key="deployment-key-two",
        database_url="postgresql://postgres:pw@127.0.0.1:5432/polyopus",
    )
    other_db = Settings(
        secret_key="deployment-key-one",
        database_url="postgresql://postgres:pw@127.0.0.1:5432/other",
    )
    assert deployment_fingerprint(base) == deployment_fingerprint(same)
    assert deployment_fingerprint(base) != deployment_fingerprint(other_key)
    assert deployment_fingerprint(base) != deployment_fingerprint(other_db)
    diagnostics = deployment_diagnostics(base)
    assert diagnostics["databaseDriver"] == "postgresql"
    assert "***" in diagnostics["databaseTarget"]
    assert "pw@" not in diagnostics["databaseTarget"]
    assert diagnostics["keyId"].startswith("k_")


def test_postgres_connection_fails_clearly_without_driver() -> None:
    if driver_available():
        pytest.skip("psycopg is installed; missing-driver path not testable")
    with pytest.raises(DatabaseConnectionError) as exc:
        open_connection("postgresql://u:p@127.0.0.1:1/db")
    assert exc.value.code == "PG_DRIVER_MISSING"
    assert "psycopg" in exc.value.message


def test_pg_notify_publishes_only_on_postgres() -> None:
    class FakeConn:
        dialect = "postgresql"

        def __init__(self) -> None:
            self.sql: list[tuple[str, tuple[Any, ...] | None]] = []
            self.commits = 0
            self.in_transaction = False

        def execute(self, sql: str, params: Any = None) -> Any:
            self.sql.append((sql, params))
            return None

        def commit(self) -> None:
            self.commits += 1

    conn = FakeConn()
    assert pg_notify(conn, "th_1") is True
    assert conn.sql and "pg_notify" in conn.sql[0][0]
    assert conn.sql[0][1][0] == "polyopus_thread_events"
    assert json.loads(conn.sql[0][1][1]) == {"threadId": "th_1"}
    assert notify_payload("th_1") == '{"threadId": "th_1"}'

    conn.dialect = "sqlite"
    assert pg_notify(conn, "th_1") is False


def test_list_tables_skips_fts_and_replace_clears_target(tmp_path: Path) -> None:
    source_path, source = _db(tmp_path, "fts-source.db")
    target_path, target = _db(tmp_path, "fts-target.db")
    try:
        source.execute(
            'CREATE VIRTUAL TABLE "kb_chunks_fts_kb_x" USING fts5(content)',
        )
        now = 1000
        source.execute(
            "INSERT INTO tenants (tenant_id, name, status, plan, created_at,"
            " updated_at) VALUES ('t1', '租户一', 'active', 'free', ?, ?)",
            (now, now),
        )
        target.execute(
            "INSERT INTO tenants (tenant_id, name, status, plan, created_at,"
            " updated_at) VALUES ('stale', '旧租户', 'active', 'free', ?, ?)",
            (now, now),
        )
        source.commit()
        target.commit()
        tables = dual_run.list_tables(source)
        assert "kb_chunks_fts_kb_x" not in tables
        assert not any(name.startswith("kb_chunks_fts_kb_x_") for name in tables)
        report = dual_run.sync_to_target(
            source, target, tables=["tenants"], replace=True,
        )
        assert report["tables"]["tenants"]["inserted"] >= 1
        rows = [
            str(row[0]) for row in target.execute(
                "SELECT tenant_id FROM tenants",
            ).fetchall()
        ]
        assert "t1" in rows
        assert "stale" not in rows
    finally:
        source.close()
        target.close()


def test_dual_run_compare_shadow_sync_and_rollback_drill(
    tmp_path: Path,
) -> None:
    source_path, source = _db(tmp_path, "source.db")
    target_path, target = _db(tmp_path, "target.db")
    try:
        now = 1000
        source.execute(
            "INSERT INTO tenants (tenant_id, name, status, plan, created_at,"
            " updated_at) VALUES ('t1', '租户一', 'active', 'free', ?, ?)",
            (now, now),
        )
        source.execute(
            "INSERT INTO users (tenant_id, user_id, username, status,"
            " is_owner, created_at, updated_at)"
            " VALUES ('t1', 'u1', 'alice', 'active', 1, ?, ?)",
            (now, now),
        )
        source.commit()

        before = dual_run.compare_databases(
            source, target, tables=["tenants", "users"],
        )
        assert before["ok"] is False
        by_table = {item["table"]: item for item in before["tables"]}
        assert by_table["tenants"]["missing"] == 1
        assert by_table["users"]["missing"] == 1

        dry = dual_run.sync_to_target(
            source, target, tables=["tenants", "users"], dry_run=True,
        )
        assert dry["dryRun"] is True
        assert dry["tables"]["tenants"]["inserted"] == 1
        # dry-run must not write
        assert dual_run.compare_databases(
            source, target, tables=["tenants"],
        )["tables"][0]["missing"] == 1

        synced = dual_run.sync_to_target(
            source, target, tables=["tenants", "users"],
        )
        assert synced["tables"]["tenants"]["inserted"] == 1
        assert synced["tables"]["users"]["inserted"] == 1
        after = dual_run.compare_databases(
            source, target, tables=["tenants", "users"],
        )
        assert after["ok"] is True
        # idempotent replay skips unchanged rows
        replay = dual_run.sync_to_target(
            source, target, tables=["tenants", "users"],
        )
        assert replay["tables"]["tenants"]["skipped"] == 2

        # shadow read catches the same drift before sync
        shadow = dual_run.shadow_read(
            source, target,
            ["SELECT tenant_id, name FROM tenants ORDER BY tenant_id"],
        )
        assert shadow["ok"] is True

        source.execute(
            "UPDATE tenants SET name = '租户一改' WHERE tenant_id = 't1'",
        )
        source.commit()
        drift = dual_run.compare_databases(
            source, target, tables=["tenants"],
        )
        assert drift["ok"] is False
        assert drift["tables"][0]["changed"] == 1
        mismatch = dual_run.shadow_read(
            source, target,
            ["SELECT tenant_id, name FROM tenants ORDER BY tenant_id"],
        )
        assert mismatch["ok"] is False
        assert mismatch["queries"][0]["ok"] is False

        # update flows through sync without duplicating rows
        updated = dual_run.sync_to_target(source, target, tables=["tenants"])
        assert updated["tables"]["tenants"]["updated"] == 1
        final = dual_run.compare_databases(
            source, target, tables=["tenants", "users"],
        )
        assert final["ok"] is True
        assert target.execute("SELECT count(*) FROM tenants").fetchone()[0] == 2

        # rollback readiness: complete SQLite is ready, missing/incomplete is not
        ready = dual_run.verify_sqlite_rollback(
            source_path, migrations_dir=MIGRATIONS,
        )
        assert ready["ready"] is True
        assert ready["integrityCheck"] == "ok"
        assert ready["appliedVersion"] == ready["expectedVersion"] == 134

        missing = dual_run.verify_sqlite_rollback(
            tmp_path / "missing.db", migrations_dir=MIGRATIONS,
        )
        assert missing["ready"] is False

        config_path = tmp_path / "config.json"
        config_path.write_text(json.dumps({
            "database": {
                "driver": "postgresql",
                "sqlite_path": str(source_path),
                "url": "postgresql://u:p@localhost/polyopus",
            },
        }), encoding="utf-8")
        rolled = dual_run.rollback_config_to_sqlite(
            config_path, sqlite_path=source_path,
        )
        assert rolled["database"]["driver"] == "sqlite"
        assert rolled["database"]["url"] == "postgresql://u:p@localhost/polyopus"

        # CLI wrapper works against two SQLite databases
        result = subprocess.run(
            [
                sys.executable, str(ROOT / "tools" / "pg_dual_run.py"),
                "compare", "--source", str(source_path),
                "--target", str(target_path), "--tables", "tenants,users",
            ],
            capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, result.stderr
        report = json.loads(result.stdout)
        assert report["ok"] is True
    finally:
        source.close()
        target.close()


def test_pg_migration_discovery_and_render() -> None:
    sqlite = migrator.discover(MIGRATIONS)
    pg = migrator.discover(MIGRATIONS, dialect="postgresql")
    assert len(sqlite) == len(pg) == 134
    assert all(item.path.name.endswith(".pg.sql") for item in pg)
    text = migrator.render(pg)
    assert "CREATE TABLE" in text
    assert "AUTOINCREMENT" not in text.upper()


def test_runtime_switch_routes_api_and_worker_connections_through_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    from polyopus.api.app import create_app
    from polyopus.platform.db import connection
    from polyopus.platform.db.seed import ensure_admin
    from polyopus.workers.worker_loop import run_worker_loop

    sqlite_path = tmp_path / "runtime-fallback.db"
    seeded = migrator.connect(sqlite_path)
    try:
        migrator.apply(seeded, migrator.discover(MIGRATIONS))
        ensure_admin(seeded, password="runtime-pw")
    finally:
        seeded.close()

    original = connection.open_connection
    targets: list[object] = []

    def fake_open_connection(target: Any, *, readonly: bool = False) -> Any:
        targets.append(target)
        if isinstance(target, DatabaseTarget) and target.is_postgres:
            return migrator.connect(sqlite_path)
        return original(target, readonly=readonly)

    monkeypatch.setattr(connection, "open_connection", fake_open_connection)
    settings = Settings(
        env="test",
        db_driver="postgresql",
        database_url="postgresql://u:p@localhost/polyopus",
        db_path=sqlite_path,
        data_dir=tmp_path / "data",
        workspace_dir=tmp_path / "workspace",
        secret_key="s",
        embedded_worker=False,
    )
    target = settings.resolved_database_target()
    assert target.is_postgres
    assert sqlite_path_of_target(target) is None

    with TestClient(create_app(settings)) as client:
        ready = client.get("/readyz")
        assert ready.status_code == 200, ready.text
        assert ready.json()["status"] == "ready"
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": "runtime-pw",
        })
        assert login.status_code == 200, login.text

    assert targets
    assert all(
        isinstance(item, DatabaseTarget) and item.is_postgres
        for item in targets
    )

    before = len(targets)
    stop = threading.Event()
    worker = threading.Thread(
        target=run_worker_loop,
        args=(settings.resolved_database_target,),
        kwargs={"stop": stop, "poll_seconds": 0.01, "max_turns": 1},
        daemon=True,
    )
    worker.start()
    deadline = time.time() + 3.0
    while time.time() < deadline and len(targets) <= before:
        time.sleep(0.01)
    stop.set()
    worker.join(timeout=2.0)
    assert len(targets) > before
    assert all(
        isinstance(item, DatabaseTarget) and item.is_postgres
        for item in targets[before:]
    )

    class FakePg:
        dialect = "postgresql"
        dsn = "postgresql://u:p@localhost/polyopus"

    assert runtime_target_of(FakePg()) == FakePg.dsn

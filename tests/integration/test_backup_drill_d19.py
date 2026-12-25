"""D-19: in-app restore drill scheduling, isolation and audit history."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from polyopus.api.app import create_app
from polyopus.config import Settings
from polyopus.domains.backup import service as backup
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
SECRET = "drill-secret"
PASSWORD = "drill-pass"


@pytest.fixture()
def world(
    tmp_path: Path,
) -> Iterator[tuple[sqlite3.Connection, Path, Path, Path]]:
    db = tmp_path / "drill.db"
    data_dir = tmp_path / "data"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "note.txt").write_text("drill data", encoding="utf-8")
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    yield conn, db, data_dir, workspace
    conn.close()


def _create_backup(
    conn: sqlite3.Connection, db: Path, data_dir: Path, workspace: Path,
) -> dict[str, object]:
    return backup.create_backup(
        conn, db_path=db, data_dir=data_dir, workspace_dir=workspace,
        includes={"db": True, "workspace": True, "artifacts": True},
        secret_key=SECRET,
    )


def test_restore_drill_verifies_backup_and_records_audit(
    world: tuple[sqlite3.Connection, Path, Path, Path],
) -> None:
    conn, db, data_dir, workspace = world
    created = _create_backup(conn, db, data_dir, workspace)
    backup_id = str(created["backupId"])

    result = backup.run_restore_drill(
        conn, data_dir=data_dir, secret_key=SECRET,
    )
    assert result["status"] == "ok", result
    assert result["backupId"] == backup_id
    assert result["integrity"] == "ok"
    assert result["schemaVersion"] == max(
        item.version for item in m.discover(MIGRATIONS)
    )
    assert result["workspaceFiles"] >= 1
    assert result["durationMs"] >= 1

    drills = backup.list_drills(conn)["items"]
    assert drills and drills[0]["backupId"] == backup_id
    assert drills[0]["status"] == "ok"
    row = conn.execute(
        "SELECT action, result, resource_id FROM audit_log"
        " WHERE action = 'backup.drill' ORDER BY id DESC LIMIT 1",
    ).fetchone()
    assert row is not None
    assert (str(row[0]), str(row[1]), str(row[2])) == (
        "backup.drill", "ok", backup_id,
    )


def test_maybe_run_drill_respects_interval_and_handles_failure(
    world: tuple[sqlite3.Connection, Path, Path, Path],
) -> None:
    conn, db, data_dir, workspace = world
    created = _create_backup(conn, db, data_dir, workspace)
    backup_id = str(created["backupId"])
    now = int(time.time())
    first = backup.maybe_run_drill(
        conn, data_dir=data_dir, interval_days=90, secret_key=SECRET, now=now,
    )
    assert first is not None and first["status"] == "ok"
    early = backup.maybe_run_drill(
        conn, data_dir=data_dir, interval_days=90, secret_key=SECRET,
        now=now + 89 * 86400,
    )
    assert early is None
    due = backup.maybe_run_drill(
        conn, data_dir=data_dir, interval_days=90, secret_key=SECRET,
        now=now + 91 * 86400,
    )
    assert due is not None and due["status"] == "ok"

    # Corrupting the encrypted DB blob is detected and recorded as failed.
    root = Path(str(created["storageRef"]))
    db_blob = root / "db.sqlite.enc"
    assert backup_id and db_blob.is_file()
    db_blob.write_bytes(b"corrupted")
    failed = backup.run_restore_drill(
        conn, data_dir=data_dir, backup_id=backup_id, secret_key=SECRET,
    )
    assert failed["status"] == "failed"
    assert failed["error"] == "checksum_mismatch"
    assert backup.list_drills(conn)["items"][0]["status"] == "failed"


def test_backup_drill_api_lists_and_runs(tmp_path: Path) -> None:
    db = tmp_path / "api-drill.db"
    data_dir = tmp_path / "data"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    conn = m.connect(db)
    m.apply(conn, m.discover(MIGRATIONS))
    ensure_admin(conn, password=PASSWORD)
    conn.close()
    settings = Settings(
        db_path=db, data_dir=data_dir, workspace_dir=workspace,
        secret_key=SECRET, access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        empty = client.get("/api/v1/admin/backup/drills")
        assert empty.status_code == 200, empty.text
        assert empty.json()["items"] == []
        created = client.post("/api/v1/admin/backup", json={})
        assert created.status_code == 201, created.text
        ran = client.post("/api/v1/admin/backup/drills/run")
        assert ran.status_code == 200, ran.text
        assert ran.json()["status"] == "ok"
        listed = client.get("/api/v1/admin/backup/drills")
        assert listed.status_code == 200, listed.text
        assert listed.json()["items"][0]["status"] == "ok"
        client.cookies.clear()
        assert client.get("/api/v1/admin/backup/drills").status_code == 401

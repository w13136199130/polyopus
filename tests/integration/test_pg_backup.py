"""PostgreSQL pg_dump backup creation and isolated restore drill."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from polyopus.domains.backup import service as backup
from polyopus.platform.db import migrator as m
from polyopus.platform.db.connection import open_connection
from polyopus.platform.errors import AppError

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PG_DSN = os.environ.get("POLY_TEST_PG_DSN", "").strip()

pytestmark = pytest.mark.skipif(
    not PG_DSN, reason="POLY_TEST_PG_DSN not configured",
)


@pytest.fixture(scope="module")
def pg_conn() -> Iterator[object]:
    conn = open_connection(PG_DSN)
    try:
        m.apply(conn, m.discover(MIGRATIONS, dialect="postgresql"))
        yield conn
    finally:
        conn.close()


def test_pg_backup_create_and_isolated_restore_drill(
    pg_conn: object, tmp_path: Path,
) -> None:
    conn = pg_conn
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "note.txt").write_text("backup drill", encoding="utf-8")
    created = backup.create_backup(
        conn,
        db_path=Path("postgresql"),
        data_dir=tmp_path,
        workspace_dir=workspace,
        includes={"workspace": True, "artifacts": True},
        secret_key="pg-backup-secret",
    )
    assert created["status"] == "ready"
    manifest = created["manifest"]
    assert manifest["dbEngine"] == "postgresql"
    assert manifest["dbFormat"] == "pg_dump-custom"
    assert manifest["encryption"]["files"]["db"] == "db.pgdump.enc"
    root = Path(created["storageRef"])
    assert (root / "db.pgdump.enc").is_file()
    assert (root / "workspace.tar.gz.enc").is_file()
    assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))[
        "dbEngine"
    ] == "postgresql"

    drill = backup.run_restore_drill(
        conn, data_dir=tmp_path, backup_id=created["backupId"],
        secret_key="pg-backup-secret",
    )
    assert drill["status"] == "ok", drill
    assert drill["engine"] == "postgresql"
    assert drill["integrity"] == "ok"
    assert drill["schemaVersion"] == m.discover(MIGRATIONS)[-1].version
    assert drill["tables"] > 0

    backup.update_auto(
        conn, auto_enabled=True, interval_hours=24, retention_count=2,
        includes={"workspace": True, "artifacts": True},
    )
    auto = backup.run_auto(
        conn, db_path=Path("postgresql"), data_dir=tmp_path,
        workspace_dir=workspace, secret_key="pg-backup-secret",
    )
    assert auto["status"] == "ready"

    with pytest.raises(AppError) as exc:
        backup.restore_backup(
            conn, created["backupId"], data_dir=tmp_path,
            workspace_dir=workspace, secret_key="pg-backup-secret",
        )
    assert exc.value.details["reason"] == "pg_restore_requires_new_database"

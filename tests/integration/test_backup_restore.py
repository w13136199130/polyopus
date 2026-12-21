"""V1-07: SQLite consistency snapshot, checksum/schema checks, restore."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tarfile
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
from polyopus.platform.errors import AppError
from polyopus.platform.security import secretbox

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"
PASSWORD = "admin-pw"


def _seed(db: Path, workspace: Path) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "hello.txt").write_text("workspace-data", encoding="utf-8")
    conn = m.connect(db)
    try:
        m.apply(conn, m.discover(MIGRATIONS))
        ensure_admin(conn, password=PASSWORD)
        now = int(time.time())
        conn.execute(
            "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
            " created_at, updated_at) VALUES ('default', 'th_bk', 'system',"
            " 'backup', 'active', ?, ?)", (now, now),
        )
        for seq in (1, 2):
            conn.execute(
                "INSERT INTO events (tenant_id, thread_id, seq, type,"
                " payload_json, ts) VALUES ('default', 'th_bk', ?,"
                " 'turn.queued', '{}', ?)", (seq, now),
            )
        conn.execute(
            "INSERT INTO tickets (tenant_id, ticket_id, title, state, bucket,"
            " strength, policy_version, scope_json, created_at, updated_at)"
            " VALUES ('default', 'tk_bk', 'backup ticket', 'open', 'queued',"
            " 'explicit', 1, '[]', ?, ?)", (now, now),
        )
        conn.execute(
            "INSERT INTO reports (report_id, tenant_id, ticket_id,"
            " assignment_id, state, summary, progress, facts_json, created_at)"
            " VALUES ('rp_bk', 'default', 'tk_bk', 'as_bk', 'ready',"
            " 'all good', 1.0, '{}', ?)", (now,),
        )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture()
def env(tmp_path: Path) -> Iterator[tuple[Path, Path, Path]]:
    db = tmp_path / "backup.db"
    workspace = tmp_path / "workspace"
    data_dir = tmp_path / "data"
    _seed(db, workspace)
    yield db, data_dir, workspace


def test_backup_delete_restore_keeps_events_and_reports(
    env: tuple[Path, Path, Path]
) -> None:
    db, data_dir, workspace = env
    conn = m.connect(db)
    try:
        made = backup.create_backup(
            conn, db_path=db, data_dir=data_dir, workspace_dir=workspace,
            secret_key="backup-test-key",
        )
    finally:
        conn.close()
    assert made["status"] == "ready"
    assert made["manifest"]["schemaVersion"] == max(
        migration.version for migration in m.discover(MIGRATIONS)
    )
    encryption = made["manifest"]["encryption"]
    assert encryption["algorithm"] == "AES-256-GCM"
    assert encryption["purpose"] == "backup"
    assert encryption["keyId"].startswith("k_")
    assert encryption["keyVersion"] == 1
    root = Path(str(made["storageRef"]))
    assert (root / "db.sqlite.enc").is_file()
    assert (root / "workspace.tar.gz.enc").is_file()
    assert not (root / "db.sqlite").exists()
    assert not (root / "workspace.tar.gz").exists()
    assert b"SQLite format 3" not in (root / "db.sqlite.enc").read_bytes()

    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db) + suffix)
        if path.exists():
            path.unlink()
    workspace_file = workspace / "hello.txt"
    workspace_file.unlink()
    workspace.rmdir()

    restored_conn = m.connect(db)
    try:
        restored = backup.restore_backup(
            restored_conn, str(made["backupId"]), workspace_dir=workspace,
            data_dir=data_dir, secret_key="backup-test-key",
        )
        assert restored["status"] == "restored"
        seqs = [
            int(row[0]) for row in restored_conn.execute(
                "SELECT seq FROM events WHERE thread_id = 'th_bk' ORDER BY seq"
            ).fetchall()
        ]
        ticket = restored_conn.execute(
            "SELECT state FROM tickets WHERE ticket_id = 'tk_bk'"
        ).fetchone()
        report = restored_conn.execute(
            "SELECT state, summary FROM reports WHERE report_id = 'rp_bk'"
        ).fetchone()
        version = restored_conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        restored_conn.close()
    assert seqs == [1, 2]
    assert ticket is not None and ticket[0] == "open"
    assert report is not None and report[0] == "ready" and report[1] == "all good"
    assert version == max(migration.version for migration in m.discover(MIGRATIONS))
    assert workspace_file.read_text(encoding="utf-8") == "workspace-data"


def test_restore_rejects_checksum_and_schema_mismatch(
    env: tuple[Path, Path, Path]
) -> None:
    db, data_dir, workspace = env
    conn = m.connect(db)
    try:
        made = backup.create_backup(
            conn, db_path=db, data_dir=data_dir, workspace_dir=workspace,
            secret_key="backup-test-key",
        )
        root = Path(str(made["storageRef"]))
        snapshot = root / "db.sqlite.enc"
        original = snapshot.read_bytes()
        snapshot.write_bytes(original + b"corrupt")
        with pytest.raises(AppError) as bad_checksum:
            backup.restore_backup(
                conn, str(made["backupId"]), secret_key="backup-test-key",
            )
        assert bad_checksum.value.details["reason"] == "checksum_mismatch"

        snapshot.write_bytes(original)
        plain = secretbox.decrypt_bytes(
            original, "backup-test-key", purpose="backup",
        )
        tmp = root.parent / "tmp_snapshot.sqlite"
        tmp.write_bytes(plain)
        source = sqlite3.connect(str(tmp))
        try:
            source.execute("PRAGMA user_version = 1")
            source.commit()
        finally:
            source.close()
        changed = tmp.read_bytes()
        tmp.unlink()
        new_blob = secretbox.encrypt_bytes(
            changed, "backup-test-key", purpose="backup",
        )
        snapshot.write_bytes(new_blob)
        digest = hashlib.sha256(changed).hexdigest()
        cipher_digest = hashlib.sha256(new_blob).hexdigest()
        manifest = made["manifest"]
        manifest["dbSha256"] = digest
        manifest["encryption"]["cipherSha256"]["db"] = cipher_digest
        conn.execute(
            "UPDATE backups SET checksum = ?, manifest_json = ? WHERE backup_id = ?",
            (digest, json.dumps(manifest, ensure_ascii=False), made["backupId"]),
        )
        conn.commit()
        with pytest.raises(AppError) as bad_schema:
            backup.restore_backup(
                conn, str(made["backupId"]), secret_key="backup-test-key",
            )
        assert bad_schema.value.details["reason"] == "schema_version_mismatch"
    finally:
        conn.close()


def test_backup_api_lists_and_deletes(env: tuple[Path, Path, Path]) -> None:
    db, data_dir, workspace = env
    settings = Settings(
        db_path=db, secret_key="s", access_ttl_seconds=3600,
        session_ttl_seconds=86400, embedded_worker=False,
        data_dir=data_dir, workspace_dir=workspace,
    )
    with TestClient(create_app(settings)) as client:
        login = client.post("/api/v1/auth/login", json={
            "username": "admin", "password": PASSWORD,
        })
        assert login.status_code == 200, login.text
        created = client.post("/api/v1/admin/backup", json={})
        assert created.status_code == 201, created.text
        backup_id = str(created.json()["backupId"])
        assert created.json()["status"] == "ready"

        listed = client.get("/api/v1/admin/backup")
        assert listed.status_code == 200
        assert any(
            row["backupId"] == backup_id for row in listed.json()["items"]
        )
        status = client.get("/api/v1/admin/backup/status")
        assert status.status_code == 200
        assert status.json()["busy"] is False

        auto = client.put("/api/v1/admin/backup/auto", json={
            "autoEnabled": True, "intervalHours": 12, "retentionCount": 3,
        })
        assert auto.status_code == 200, auto.text
        assert auto.json()["intervalHours"] == 12

        storage = Path(str(created.json()["storageRef"]))
        deleted = client.delete(f"/api/v1/admin/backup/{backup_id}")
        assert deleted.status_code == 200
        assert not any(
            row["backupId"] == backup_id
            for row in client.get("/api/v1/admin/backup").json()["items"]
        )
        assert not storage.exists()


def test_backup_encryption_requires_matching_key_and_supports_previous_key(
    env: tuple[Path, Path, Path],
) -> None:
    db, data_dir, workspace = env
    conn = m.connect(db)
    try:
        made = backup.create_backup(
            conn, db_path=db, data_dir=data_dir, workspace_dir=workspace,
            secret_key="old-backup-key",
        )
        with pytest.raises(AppError) as wrong:
            backup.restore_backup(
                conn, str(made["backupId"]), secret_key="wrong-key",
            )
        assert wrong.value.details["reason"] == "backup_decrypt_failed"

        keyring = secretbox.Keyring(
            secretbox.KeyEntry("k_new", "new-backup-key", 1),
            (secretbox.KeyEntry(
                secretbox.default_kid("old-backup-key"),
                "old-backup-key", 1,
            ),),
        )
        restored = backup.restore_backup(
            conn, str(made["backupId"]), secret_key=keyring,
        )
        assert restored["status"] == "restored"
    finally:
        conn.close()


def test_restore_integrity_check_runs_before_touching_live_db(
    env: tuple[Path, Path, Path],
) -> None:
    db, data_dir, workspace = env
    conn = m.connect(db)
    try:
        made = backup.create_backup(
            conn, db_path=db, data_dir=data_dir, workspace_dir=workspace,
            secret_key="backup-test-key",
        )
        root = Path(str(made["storageRef"]))
        enc_path = root / "db.sqlite.enc"
        plain = secretbox.decrypt_bytes(
            enc_path.read_bytes(), "backup-test-key", purpose="backup",
        )
        corrupt = b"not a sqlite database" + plain[22:]
        blob = secretbox.encrypt_bytes(
            corrupt, "backup-test-key", purpose="backup",
        )
        enc_path.write_bytes(blob)
        manifest = made["manifest"]
        manifest["dbSha256"] = hashlib.sha256(corrupt).hexdigest()
        manifest["encryption"]["cipherSha256"]["db"] = hashlib.sha256(blob).hexdigest()
        conn.execute(
            "UPDATE backups SET checksum = ?, manifest_json = ? WHERE backup_id = ?",
            (manifest["dbSha256"], json.dumps(manifest, ensure_ascii=False),
             made["backupId"]),
        )
        conn.commit()
        with pytest.raises(AppError) as bad:
            backup.restore_backup(
                conn, str(made["backupId"]), secret_key="backup-test-key",
            )
        assert bad.value.details["reason"] == "restore_integrity_failed"
        count = conn.execute(
            "SELECT count(*) FROM tickets WHERE ticket_id = 'tk_bk'"
        ).fetchone()[0]
        assert count == 1
    finally:
        conn.close()


def test_restore_failure_rolls_back_live_db_from_safety_copy(
    env: tuple[Path, Path, Path],
) -> None:
    db, data_dir, workspace = env
    conn = m.connect(db)
    try:
        made = backup.create_backup(
            conn, db_path=db, data_dir=data_dir, workspace_dir=workspace,
            secret_key="backup-test-key",
        )
        now = int(time.time())
        conn.execute(
            "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
            " created_at, updated_at) VALUES ('default', 'th_after', 'system',"
            " 'after backup', 'active', ?, ?)", (now, now),
        )
        conn.commit()
        root = Path(str(made["storageRef"]))
        ws_enc = root / "workspace.tar.gz.enc"
        ws_plain = b"not a gzip archive"
        ws_blob = secretbox.encrypt_bytes(
            ws_plain, "backup-test-key", purpose="backup",
        )
        ws_enc.write_bytes(ws_blob)
        manifest = made["manifest"]
        manifest["encryption"]["cipherSha256"]["workspace"] = hashlib.sha256(
            ws_blob
        ).hexdigest()
        conn.execute(
            "UPDATE backups SET manifest_json = ? WHERE backup_id = ?",
            (json.dumps(manifest, ensure_ascii=False), made["backupId"]),
        )
        conn.commit()
        with pytest.raises((tarfile.TarError, OSError, AppError)):
            backup.restore_backup(
                conn, str(made["backupId"]), workspace_dir=workspace,
                secret_key="backup-test-key",
            )
        marker = conn.execute(
            "SELECT title FROM threads WHERE thread_id = 'th_after'"
        ).fetchone()
        assert marker is not None and marker[0] == "after backup"
    finally:
        conn.close()

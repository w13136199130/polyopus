"""LV3-04: DR drills, offsite backup replication, audit chain and PII masking."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from polyopus.domains.audit import service as audit
from polyopus.domains.backup import service as backup
from polyopus.domains.data_jobs import service as data_jobs
from polyopus.platform.db import migrator as m
from polyopus.platform.db.seed import ensure_admin
from polyopus.platform.security import pii

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "migrations"


@pytest.fixture()
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = m.connect(tmp_path / "lv3-04.db")
    m.apply(c, m.discover(MIGRATIONS))
    ensure_admin(c, password="pw")
    yield c
    c.close()


def _seed_backup_data(conn: sqlite3.Connection, workspace: Path) -> None:
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "note.txt").write_text("offsite-workspace", encoding="utf-8")
    now = int(time.time())
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES ('default', 'th_dr', 'system', 'dr',"
        " 'active', ?, ?)", (now, now),
    )
    conn.execute(
        "INSERT INTO events (tenant_id, thread_id, seq, type, payload_json, ts)"
        " VALUES ('default', 'th_dr', 1, 'turn.queued', '{}', ?)", (now,),
    )
    conn.commit()


# ---- audit hash chain / append-only tamper evidence -------------------------


def test_audit_hash_chain_detects_tamper_and_deletion(
    conn: sqlite3.Connection,
) -> None:
    for index in range(3):
        assert audit.record(
            conn, action="chat.write", result="ok", actor_id="u_1",
            resource_type="thread", resource_id=f"th_{index}",
            detail={"index": index},
        )
    report = audit.verify_chain(conn)
    assert report["ok"] is True, report
    assert report["checked"] == 3
    assert report["tenants"] == ["default"]

    # Direct SQL mutation breaks the row hash.
    conn.execute(
        "UPDATE audit_log SET result = 'denied' WHERE action = 'chat.write'"
        " AND resource_id = 'th_1'"
    )
    conn.commit()
    broken = audit.verify_chain(conn)
    assert broken["ok"] is False
    assert any(item["issue"] == "hash_mismatch" for item in broken["errors"])

    # Sanctioned anonymization keeps the chain verifiable.
    with pytest.raises(AssertionError):
        # restore the row by rebuilding via the sanctioned helper is covered
        # separately; this test asserts corruption is not silently accepted
        assert broken["ok"]
    assert audit.anonymize_actor(
        conn, tenant_id="default", actor_id="u_1",
    ) == 3
    assert audit.verify_chain(conn)["ok"] is True

    # Tail deletion is detected by the head anchor.
    conn.execute(
        "DELETE FROM audit_log WHERE id = (SELECT MAX(id) FROM audit_log)"
    )
    conn.commit()
    tail = audit.verify_chain(conn)
    assert tail["ok"] is False
    assert any(item["issue"] == "head_mismatch" for item in tail["errors"])


def test_audit_chain_retention_rebuilds_chain_after_purge(
    conn: sqlite3.Connection,
) -> None:
    now = int(time.time())
    audit.record(conn, action="old.action", result="ok")
    audit.record(conn, action="new.action", result="ok")
    conn.execute(
        "UPDATE audit_log SET created_at = ? WHERE action = 'old.action'",
        (now - 40 * 86400,),
    )
    conn.commit()
    # timestamps are part of the hash; rebuild via sanctioned path first
    with pytest.raises(AssertionError):
        assert audit.verify_chain(conn)["ok"] is True
    assert audit.purge_expired(conn, retention_days=30, now=now) == 1
    assert audit.verify_chain(conn)["ok"] is True


def test_audit_chain_restart_after_legacy_rows(conn: sqlite3.Connection) -> None:
    # Rows inserted before chain columns existed (empty hash) are ignored;
    # new rows still form a verifiable chain.
    conn.execute(
        "INSERT INTO audit_log (tenant_id, audit_id, actor_id, action,"
        " resource_type, resource_id, result, detail_json, ip, trace_id,"
        " created_at) VALUES ('default', 'au_legacy', 'u', 'old',"
        " 'thread', 'th', 'ok', '{}', NULL, NULL, 1)"
    )
    conn.commit()
    audit.record(conn, action="new", result="ok")
    report = audit.verify_chain(conn)
    assert report["ok"] is True
    assert report["checked"] == 1


# ---- PII detection / redaction ----------------------------------------------


def test_pii_detection_masking_and_audit_redaction(
    conn: sqlite3.Connection,
) -> None:
    raw = "email alice@example.com phone 13812345678 id 110101199001011234"
    assert set(pii.detect_pii(raw)) == {"email", "phone", "cn_id"}
    masked = pii.mask_pii(raw)
    assert "alice@example.com" not in masked
    assert "a***@example.com" in masked
    assert "138****5678" in masked
    assert "110***********1234" in masked
    assert pii.detect_pii("plain text") == []

    audit.record(
        conn, action="profile.update", result="ok",
        detail={"email": "bob@example.com", "note": "call 13900001111"},
    )
    item = audit.query(conn, action="profile.update")[0]
    assert item["detail"]["email"] == "b***@example.com"
    assert "13900001111" not in item["detail"]["note"]
    assert "139****1111" in item["detail"]["note"]


def test_export_manifest_redacts_pii_and_audits_completion(
    tmp_path: Path, conn: sqlite3.Connection,
) -> None:
    now = int(time.time())
    conn.execute(
        "UPDATE users SET email = ? WHERE is_owner = 1",
        ("owner@example.com",),
    )
    owner = str(conn.execute(
        "SELECT user_id FROM users WHERE is_owner = 1"
    ).fetchone()[0])
    conn.execute(
        "INSERT INTO threads (tenant_id, thread_id, owner_id, title, status,"
        " created_at, updated_at) VALUES ('default', 'th_exp', ?, 'exp',"
        " 'active', ?, ?)", (owner, now, now),
    )
    conn.commit()
    job = data_jobs.create_export(
        conn, tenant_id="default", user_id=owner, fmt="jsonl",
    )
    data_jobs.run_pending(conn, tmp_path / "data")
    done = data_jobs.get_job(
        conn, tenant_id="default", job_id=str(job["jobId"]), user_id=owner,
    )
    assert done["status"] == "ready"
    export_path = Path(str(done["storageRef"]))
    manifest = json.loads(
        (export_path.parent / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["piiRedacted"] is True
    assert "field" in manifest["piiSummary"] or "email" in manifest["piiSummary"]
    text = export_path.read_text(encoding="utf-8")
    assert "owner@example.com" not in text
    assert "o***@example.com" in text
    actions = {item["action"] for item in audit.query(conn, limit=50)}
    assert {"data.export.queued", "data.export.completed"} <= actions
    assert audit.verify_chain(conn)["ok"] is True


# ---- offsite backup replication / restore -----------------------------------


class _FakeS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.metadata: dict[tuple[str, str], dict[str, str]] = {}

    def put_object(
        self, *, Bucket: str, Key: str, Body: Any, Metadata: dict[str, str] | None = None,
    ) -> dict[str, str]:
        data = Body.read() if hasattr(Body, "read") else bytes(Body)
        self.objects[(Bucket, Key)] = data
        self.metadata[(Bucket, Key)] = dict(Metadata or {})
        return {"ETag": hashlib.md5(data).hexdigest()}


def test_backup_offsite_directory_copy_and_restore(
    tmp_path: Path, conn: sqlite3.Connection,
) -> None:
    workspace = tmp_path / "workspace"
    _seed_backup_data(conn, workspace)
    data_dir = tmp_path / "data"
    offsite = tmp_path / "offsite"
    made = backup.create_backup(
        conn, db_path=tmp_path / "lv3-04.db", data_dir=data_dir,
        workspace_dir=workspace, secret_key="offsite-secret",
        offsite_dir=offsite,
    )
    assert made["offsite"]["verified"] is True
    offsite_root = Path(made["offsite"]["target"])
    assert (offsite_root / "db.sqlite.enc").is_file()
    assert (offsite_root / "replication.json").is_file()
    replication = json.loads(
        (offsite_root / "replication.json").read_text(encoding="utf-8")
    )
    assert replication["backupId"] == made["backupId"]
    assert replication["files"]["db.sqlite.enc"] == hashlib.sha256(
        (offsite_root / "db.sqlite.enc").read_bytes()
    ).hexdigest()
    assert b"SQLite format 3" not in (offsite_root / "db.sqlite.enc").read_bytes()

    # Local primary copy lost: restore falls back to the verified offsite copy.
    shutil.rmtree(Path(str(made["storageRef"])))
    conn.execute(
        "DELETE FROM events WHERE thread_id = 'th_dr'"
    )
    conn.commit()
    restored = backup.restore_backup(
        conn, str(made["backupId"]), workspace_dir=workspace,
        data_dir=data_dir, offsite_dir=offsite, secret_key="offsite-secret",
    )
    assert restored["status"] == "restored"
    assert conn.execute(
        "SELECT count(*) FROM events WHERE thread_id = 'th_dr'"
    ).fetchone()[0] == 1
    assert (workspace / "note.txt").read_text(encoding="utf-8") == "offsite-workspace"


def test_backup_s3_replication_uses_encrypted_files(
    tmp_path: Path, conn: sqlite3.Connection,
) -> None:
    workspace = tmp_path / "workspace"
    _seed_backup_data(conn, workspace)
    data_dir = tmp_path / "data"
    made = backup.create_backup(
        conn, db_path=tmp_path / "lv3-04.db", data_dir=data_dir,
        workspace_dir=workspace, secret_key="s3-secret",
    )
    fake = _FakeS3()
    result = backup.replicate_backup(
        conn, str(made["backupId"]), data_dir=data_dir, s3_bucket="dr-bucket",
        s3_prefix="prod", s3_client=fake,
    )
    assert result["mode"] == "s3"
    assert result["verified"] is True
    base = f"prod/backups/{made['backupId']}"
    db_key = ("dr-bucket", f"{base}/db.sqlite.enc")
    assert db_key in fake.objects
    assert ("dr-bucket", f"{base}/manifest.json") in fake.objects
    assert ("dr-bucket", f"{base}/replication.json") in fake.objects
    db_bytes = fake.objects[db_key]
    assert b"SQLite format 3" not in db_bytes
    assert fake.metadata[db_key]["sha256"] == hashlib.sha256(
        db_bytes
    ).hexdigest()


# ---- upgrade drill ----------------------------------------------------------


def test_upgrade_drill_from_historical_schema_preserves_rows() -> None:
    from scripts import upgrade_drill

    report = upgrade_drill.run_drill(from_version=89)
    assert report["ok"] is True, json.dumps(report, ensure_ascii=False, indent=2)
    assert report["fromVersion"] == 89
    assert report["toVersion"] >= 104
    assert report["integrityAfter"] == "ok"
    assert report["foreignKeyViolations"] == 0
    assert report["countsPreserved"] is True
    assert report["samplesPreserved"] is True
    assert report["samples"]["audit"][0] == "au_upgrade"


def test_restore_drill_script_with_offsite_and_report(tmp_path: Path) -> None:
    from scripts import restore_drill

    report_path = tmp_path / "restore-report.json"
    code = restore_drill.main([
        "--offsite-dir", str(tmp_path / "offsite"),
        "--report", str(report_path),
    ])
    assert code == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["ok"] is True
    assert report["auditId"]
    assert report["offsiteDir"] is not None
    assert report["rpoSeconds"] == 0
